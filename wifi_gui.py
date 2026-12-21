#!/usr/bin/env python3

'''
 Author Jacob A. Psimos
'''

from dataclasses import dataclass
import json
import os
import subprocess
import sys
import threading
import time
import signal
import gi
import fcntl
gi.require_version("Gtk", "4.0")
gi.require_version("GLibUnix", "2.0")
from gi.repository import GLib, GLibUnix, Gtk, Pango

LOCK_PATH = "/run/router/wifi-gui.lock"
MIN_SPINNER_MS = 450
SPINNER_FRAMES = ("○", "◉", "●")
SIGNAL_ICONS = {
	"excellent": "network-wireless-signal-excellent-symbolic",
	"good": "network-wireless-signal-good-symbolic",
	"ok": "network-wireless-signal-ok-symbolic",
	"weak": "network-wireless-signal-weak-symbolic",
	"none": "network-wireless-signal-none-symbolic",
}


def ParseInt(val, default=None) -> int | None:
	if val is None or val == "":
		return default
	try:
		return int(float(str(val).strip()))
	except (TypeError, ValueError):
		return default


def SignalToIconName(signal) -> str:
	"""Map hostapd signal string (e.g. '-63') or dBm int to GTK symbolic icon."""
	dbm = ParseInt(signal)
	# hostapd reports '0' before the first valid RSSI sample arrives
	if dbm is None or dbm >= 0:
		level = "none"
	elif dbm >= -55:
		level = "excellent"
	elif dbm >= -67:
		level = "good"
	elif dbm >= -75:
		level = "ok"
	elif dbm >= -85:
		level = "weak"
	else:
		level = "none"
	return SIGNAL_ICONS[level]


def FormatDuration(seconds_val) -> str:
	secs = ParseInt(seconds_val)
	if secs is None or secs < 0:
		return "—"
	days, rem = divmod(secs, 86400)
	hours, rem = divmod(rem, 3600)
	mins, secs = divmod(rem, 60)
	if days:
		return f"{days}d {hours}h {mins}m {secs}s"
	if hours:
		return f"{hours}h {mins}m {secs}s"
	if mins:
		return f"{mins}m {secs}s"
	return f"{secs}s"


def FormatBytes(bytes_val) -> str:
	n = ParseInt(bytes_val)
	if n is None or n < 0:
		return "—"
	for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
		if n < 1024 or unit == "TiB":
			return f"{n} {unit}" if unit == "B" else f"{n:.1f} {unit}"
		n /= 1024.0
	return "—"


def FormatRateInfo(rate_str) -> str:
	"""hostapd rate_info leads with 100 kbps units (e.g. '6500 vhtmcs 7 ...' -> '650.0 Mbps')."""
	if not rate_str:
		return "—"
	parts = str(rate_str).strip().split(None, 1)
	raw = ParseInt(parts[0])
	if raw is None:
		return str(rate_str)
	mbps = raw / 10.0
	return f"{mbps:.1f} Mbps ({parts[1]})" if len(parts) > 1 else f"{mbps:.1f} Mbps"


def FormatSignal(details: dict) -> str:
	sig = ParseInt(details.get("signal"))
	ack = ParseInt(details.get("last_ack_signal"))
	sig_txt = f"{sig} dBm" if (sig is not None and sig < 0) else "—"
	if ack is not None and ack < 0:
		return f"{sig_txt} (last ACK: {ack} dBm)"
	return sig_txt


def FormatTraffic(pkts_val, bytes_val) -> str:
	pkts = ParseInt(pkts_val)
	pkt_txt = f"{pkts:,} pkts" if pkts is not None else "— pkts"
	return f"{pkt_txt} ({FormatBytes(bytes_val)})"


def FormatInactive(ms_val) -> str:
	ms = ParseInt(ms_val)
	if ms is None:
		return "—"
	return f"{ms / 1000.0:.2f} s" if ms >= 1000 else f"{ms} ms"


def FormatSecurity(details: dict) -> str:
	wpa = details.get("wpa")
	sae = details.get("sae_group")
	akm = details.get("AKMSuiteSelector")
	parts = []
	if sae:
		parts.append(f"WPA3-SAE (group {sae})")
	elif wpa:
		parts.append(f"WPA{wpa}")
	if akm:
		parts.append(f"AKM {akm}")
	return " · ".join(parts) if parts else "—"


# (field_id, label_text, formatter(details) -> str)
INFO_FIELDS = [
	("sta", "MAC Address", lambda d: d.get("sta") or "—"),
	("interface", "Interface", lambda d: d.get("interface") or "—"),
	("signal", "Signal", FormatSignal),
	("tx_rate_info", "TX Rate", lambda d: FormatRateInfo(d.get("tx_rate_info"))),
	("rx_rate_info", "RX Rate", lambda d: FormatRateInfo(d.get("rx_rate_info"))),
	("rx_traffic", "RX Traffic", lambda d: FormatTraffic(d.get("rx_packets"), d.get("rx_bytes"))),
	("tx_traffic", "TX Traffic", lambda d: FormatTraffic(d.get("tx_packets"), d.get("tx_bytes"))),
	("connected_time", "Connected", lambda d: FormatDuration(d.get("connected_time"))),
	("inactive_msec", "Inactive", lambda d: FormatInactive(d.get("inactive_msec"))),
	("security", "Security", FormatSecurity),
	("flags", "Flags", lambda d: d.get("flags") or "—"),
]


def NormalizeStas(stas) -> dict[str, dict]:
	"""
	Normalize wifi.py signals output (list of hostapd STA dicts) into {sta_mac: dict}.
	If a MAC appears twice (e.g. mid-roam across wlan0/wlan1), keep the newer timestamp.
	"""
	if not stas:
		return {}
	out: dict[str, dict] = {}

	if isinstance(stas, list):
		for entry in stas:
			if not isinstance(entry, dict):
				continue
			sta = entry.get("sta")
			if not sta:
				continue
			key = str(sta).strip().lower()
			prev = out.get(key)
			if prev is None or float(entry.get("timestamp") or 0) >= float(prev.get("timestamp") or 0):
				out[key] = entry
		return out

	if isinstance(stas, dict):
		for k, v in stas.items():
			if isinstance(v, dict):
				key = str(v.get("sta") or k).strip().lower()
				out[key] = v
		return out

	return {}


def StationDisplayName(key: str, details: dict) -> str:
	"""Prefer hostname if present; fall back to MAC ('sta')."""
	hostname = details.get("hostname")
	if hostname and str(hostname).strip():
		return str(hostname).strip()
	return str(details.get("sta") or key)


@dataclass
class RowEntry:
	row: Gtk.ListBoxRow
	icon: Gtk.Image
	label: Gtk.Label


class ListInfoApp(Gtk.Application):
	def __init__(self):
		super().__init__(application_id="org.psimos.wifi_gui")
		self._sig_ids: list[int] = []
		self._lock_fd: int | None = None
		
		self.connect("activate", self.on_activate)
		self.connect("shutdown", self.on_shutdown)

		self.stas: dict[str, dict] = {}
		self.listbox: Gtk.ListBox | None = None
		self.status_label: Gtk.Label | None = None
		self._row_entries: dict[str, RowEntry] = {}
		self._selected_key: str | None = None
		self._syncing: bool = False
		self._poll_in_flight: bool = False
		self._poll_started_at: float = 0.0
		self._poll_timer_id: int | None = None
		self._spinner_timer_id: int | None = None
		self._anim_timer_id: int | None = None
		self._anim_idx: int = 0

	def set_stas(self, stas):
		"""Safe to call before activate() or repeatedly on the GTK main thread."""
		self.stas = NormalizeStas(stas)
		if self.listbox is not None:
			self._sync_listbox()

	def set_stas_threadsafe(self, stas):
		"""Call this from background worker threads instead of set_stas()."""
		GLib.idle_add(self._apply_stas_idle, stas)

	def _apply_stas_idle(self, stas):
		self.set_stas(stas)
		return GLib.SOURCE_REMOVE
		
	def _on_unix_signal(self):
		self.quit()
		return GLib.SOURCE_REMOVE

	def _acquire_gui_lock(self):
		if self._lock_fd is not None:
			return
		try:
			fd = os.open(LOCK_PATH, os.O_CREAT | os.O_RDWR, 0o660)
			fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
			self._lock_fd = fd
		except OSError as exc:
			print(f"Could not acquire {LOCK_PATH}: {exc}", file=sys.stderr)

	def _release_gui_lock(self):
		if self._lock_fd is not None:
			try:
				fcntl.flock(self._lock_fd, fcntl.LOCK_UN)
				os.close(self._lock_fd)
			except OSError:
				pass
			self._lock_fd = None

	def on_activate(self, app):
		if not self._sig_ids:
			for sig in (signal.SIGINT, signal.SIGTERM):
				self._sig_ids.append(
					GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, sig, self._on_unix_signal)
				)
		self._acquire_gui_lock()
		
		win = Gtk.ApplicationWindow(application=app)
		win.set_title("Wi-Fi Stations")
		win.set_default_size(760, 480)

		# ----- Paned: resizable left/right split -----
		paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
		paned.set_position(220)
		paned.set_shrink_start_child(False)
		paned.set_shrink_end_child(False)
		win.set_child(paned)

		# ----- Left side: ListBox in a ScrolledWindow -----
		self.listbox = Gtk.ListBox()
		self.listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
		self.listbox.set_vexpand(True)
		self.listbox.set_hexpand(True)
		self.listbox.set_sort_func(self._sort_rows)
		self.listbox.connect("row-selected", self.on_row_selected)

		scrolled = Gtk.ScrolledWindow()
		scrolled.set_child(self.listbox)
		scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
		scrolled.set_min_content_width(160)
		scrolled.set_vexpand(True)
		scrolled.set_hexpand(True)
		paned.set_start_child(scrolled)

		# ----- Right side: Information panel (Gtk.Grid in ScrolledWindow) -----
		info_panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
		info_panel.set_margin_start(16)
		info_panel.set_margin_end(16)
		info_panel.set_margin_top(16)
		info_panel.set_margin_bottom(16)
		info_panel.set_hexpand(True)
		info_panel.set_vexpand(True)
		paned.set_end_child(info_panel)

		self.title_label = Gtk.Label(label="Select a station")
		self.title_label.set_halign(Gtk.Align.START)
		self.title_label.set_ellipsize(Pango.EllipsizeMode.END)
		self.title_label.add_css_class("title-2")
		info_panel.append(self.title_label)

		grid = Gtk.Grid()
		grid.set_column_spacing(12)
		grid.set_row_spacing(6)
		grid.set_hexpand(True)

		self.value_labels: dict[str, Gtk.Label] = {}
		for row_idx, (field_id, label_text, _fmt) in enumerate(INFO_FIELDS):
			key_lbl = Gtk.Label(label=f"{label_text}:")
			key_lbl.set_halign(Gtk.Align.START)
			key_lbl.set_valign(Gtk.Align.START)
			key_lbl.set_xalign(0.0)
			key_lbl.add_css_class("dim-label")

			val_lbl = Gtk.Label(label="—")
			val_lbl.set_halign(Gtk.Align.FILL)
			val_lbl.set_valign(Gtk.Align.START)
			val_lbl.set_xalign(0.0)
			val_lbl.set_hexpand(True)
			val_lbl.set_width_chars(1)
			val_lbl.set_selectable(True)
			val_lbl.set_wrap(True)
			val_lbl.set_wrap_mode(Pango.WrapMode.WORD_CHAR)

			grid.attach(key_lbl, 0, row_idx, 1, 1)
			grid.attach(val_lbl, 1, row_idx, 1, 1)
			self.value_labels[field_id] = val_lbl

		info_scroll = Gtk.ScrolledWindow()
		info_scroll.set_child(grid)
		info_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
		info_scroll.set_vexpand(True)
		info_scroll.set_hexpand(True)
		info_panel.append(info_scroll)

		info_panel.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))

		button_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
		button_box.set_margin_top(4)

		self.status_label = Gtk.Label(label=f"{SPINNER_FRAMES[0]} Refreshing…")
		self.status_label.set_halign(Gtk.Align.START)
		self.status_label.set_hexpand(True)
		self.status_label.add_css_class("dim-label")
		self.status_label.set_opacity(0.0)
		button_box.append(self.status_label)

		connect_btn = Gtk.Button(label="Connect")
		connect_btn.connect("clicked", self.on_connect_clicked)
		button_box.append(connect_btn)

		disconnect_btn = Gtk.Button(label="Disconnect")
		disconnect_btn.connect("clicked", self.on_disconnect_clicked)
		button_box.append(disconnect_btn)

		props_btn = Gtk.Button(label="Properties")
		props_btn.connect("clicked", self.on_properties_clicked)
		button_box.append(props_btn)

		info_panel.append(button_box)
		self.action_buttons = [connect_btn, disconnect_btn, props_btn]

		self._sync_listbox()
		win.present()

		self._start_poll()
		self._poll_timer_id = GLib.timeout_add_seconds(5, self._schedule_poll)

	def on_shutdown(self, app):
		ctx = GLib.MainContext.default()
		for sid in self._sig_ids:
			if ctx.find_source_by_id(sid) is not None:
				GLib.source_remove(sid)
		self._sig_ids.clear()
		for attr in ("_poll_timer_id", "_spinner_timer_id", "_anim_timer_id"):
			tid = getattr(self, attr, None)
			if tid is not None:
				GLib.source_remove(tid)
				setattr(self, attr, None)
		self._release_gui_lock()

	def _sort_rows(self, row1: Gtk.ListBoxRow, row2: Gtk.ListBoxRow) -> int:
		k1 = getattr(row1, "_sta_key", "")
		k2 = getattr(row2, "_sta_key", "")
		return -1 if k1 < k2 else (1 if k1 > k2 else 0)

	def _create_row(self, key: str, details: dict) -> RowEntry:
		row = Gtk.ListBoxRow()
		row._sta_key = key

		hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
		hbox.set_margin_start(12)
		hbox.set_margin_end(12)
		hbox.set_margin_top(6)
		hbox.set_margin_bottom(6)

		icon = Gtk.Image.new_from_icon_name(SignalToIconName(details.get("signal")))
		icon.set_pixel_size(16)
		icon.set_valign(Gtk.Align.CENTER)
		hbox.append(icon)

		label = Gtk.Label(label=StationDisplayName(key, details))
		label.set_halign(Gtk.Align.START)
		label.set_valign(Gtk.Align.CENTER)
		label.set_hexpand(True)
		label.set_ellipsize(Pango.EllipsizeMode.END)
		hbox.append(label)

		row.set_child(hbox)
		return RowEntry(row=row, icon=icon, label=label)

	def _sync_listbox(self):
		"""Incrementally diff self.stas against existing Gtk.ListBoxRow widgets."""
		if self.listbox is None:
			return

		self._syncing = True
		try:
			prev_key = self._selected_key
			new_keys = set(self.stas.keys())
			old_keys = set(self._row_entries.keys())

			for key in old_keys - new_keys:
				entry = self._row_entries.pop(key)
				self.listbox.remove(entry.row)

			for key in old_keys & new_keys:
				details = self.stas[key]
				entry = self._row_entries[key]
				entry.icon.set_from_icon_name(SignalToIconName(details.get("signal")))
				entry.label.set_text(StationDisplayName(key, details))

			for key in new_keys - old_keys:
				entry = self._create_row(key, self.stas[key])
				self._row_entries[key] = entry
				self.listbox.append(entry.row)

			self.listbox.invalidate_sort()

			if prev_key and prev_key in self._row_entries:
				self.listbox.select_row(self._row_entries[prev_key].row)
				self._selected_key = prev_key
			else:
				first = self.listbox.get_row_at_index(0)
				if first is not None:
					self.listbox.select_row(first)
					self._selected_key = getattr(first, "_sta_key", None)
				else:
					self._selected_key = None
		finally:
			self._syncing = False

		self._update_info_panel(self._selected_key)

	def _update_info_panel(self, key: str | None):
		if not key or key not in self.stas:
			self.title_label.set_text("Select a station")
			for lbl in self.value_labels.values():
				lbl.set_text("—")
			for btn in self.action_buttons:
				btn.set_sensitive(False)
			return

		details = self.stas[key]
		self.title_label.set_text(StationDisplayName(key, details))
		for field_id, _label_text, fmt in INFO_FIELDS:
			self.value_labels[field_id].set_text(fmt(details))
		for btn in self.action_buttons:
			btn.set_sensitive(True)

	def on_row_selected(self, listbox, row):
		if self._syncing:
			return
		self._selected_key = getattr(row, "_sta_key", None) if row is not None else None
		self._update_info_panel(self._selected_key)

	def _set_loading(self, loading: bool):
		if self.status_label is None:
			return
		if loading:
			self.status_label.set_opacity(1.0)
			if self._anim_timer_id is None:
				self._anim_idx = 0
				self.status_label.set_text(f"Refreshing {SPINNER_FRAMES[0]}")
				self._anim_timer_id = GLib.timeout_add(80, self._tick_spinner)
		else:
			if self._anim_timer_id is not None:
				GLib.source_remove(self._anim_timer_id)
				self._anim_timer_id = None
			self.status_label.set_opacity(0.0)

	def _tick_spinner(self):
		if self.status_label is None:
			self._anim_timer_id = None
			return GLib.SOURCE_REMOVE
		self._anim_idx = (self._anim_idx + 1) % len(SPINNER_FRAMES)
		self.status_label.set_text(f"Refreshing {SPINNER_FRAMES[self._anim_idx]}")
		return GLib.SOURCE_CONTINUE

	def _start_poll(self):
		if self._poll_in_flight:
			return
		if self._spinner_timer_id is not None:
			GLib.source_remove(self._spinner_timer_id)
			self._spinner_timer_id = None
		self._poll_in_flight = True
		self._poll_started_at = time.monotonic()
		self._set_loading(True)
		threading.Thread(target=self._poll_worker, daemon=True).start()

	def _schedule_poll(self):
		self._start_poll()
		return GLib.SOURCE_CONTINUE

	def _poll_worker(self):
		stas = FetchStas()
		GLib.idle_add(self._on_poll_complete, stas)

	def _on_poll_complete(self, stas):
		try:
			if stas is not None:
				self.set_stas(stas)
		finally:
			self._poll_in_flight = False
			elapsed_ms = int((time.monotonic() - self._poll_started_at) * 1000)
			remaining_ms = MIN_SPINNER_MS - elapsed_ms
			if remaining_ms > 0:
				self._spinner_timer_id = GLib.timeout_add(remaining_ms, self._stop_spinner_cb)
			else:
				self._set_loading(False)
		return GLib.SOURCE_REMOVE

	def _stop_spinner_cb(self):
		self._spinner_timer_id = None
		if not self._poll_in_flight:
			self._set_loading(False)
		return GLib.SOURCE_REMOVE

	def on_connect_clicked(self, button):
		print("Connect clicked for:", self._selected_key)

	def on_disconnect_clicked(self, button):
		print("Disconnect clicked for:", self._selected_key)

	def on_properties_clicked(self, button):
		print("Properties clicked for:", self._selected_key)


def FetchStas():
	try:
		proc = subprocess.run(
			["/opt/router/wifi.py", "stas"],
			capture_output=True,
			text=True,
			timeout=3,
			check=False,
		)
		if proc.returncode == 0 and proc.stdout.strip():
			return json.loads(proc.stdout)
	except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
		print(f"Failed to fetch signals: {exc}", file=sys.stderr)
	return None


def main():
	if "DISPLAY" not in os.environ and "WAYLAND_DISPLAY" not in os.environ:
		print("Must run in a graphical environment.", file=sys.stderr)
		sys.exit(1)

	app = ListInfoApp()
	app.run(None)


if __name__ == "__main__":
	main()
