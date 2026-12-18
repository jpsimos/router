#!/usr/bin/env python3
"""
Simple GTK 4 GUI with a resizable left ListBox (~200 px initial width, full height)
and a right information panel showing a small key-value table.
Selecting a list item updates the info panel.
The left pane can be resized by dragging the separator.
"""

import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

# Sample data: name -> details dict
ITEMS = {
	"Project Alpha": {
		"Type": "Software",
		"Status": "In Progress",
		"Owner": "Alice",
		"Priority": "High",
		"Description": "Main product rewrite using modern stack.",
		"Signal": "excellent",
	},
	"Project Beta": {
		"Type": "Research",
		"Status": "Planning",
		"Owner": "Bob",
		"Priority": "Medium",
		"Description": "Exploratory work on new algorithms.",
		"Signal": "good",
	},
	"Project Gamma": {
		"Type": "Infrastructure",
		"Status": "Complete",
		"Owner": "Carol",
		"Priority": "Low",
		"Description": "Server migration and hardening finished.",
		"Signal": "ok",
	},
	"Project Delta": {
		"Type": "Design",
		"Status": "Review",
		"Owner": "Dave",
		"Priority": "High",
		"Description": "UI mockups awaiting stakeholder feedback.",
		"Signal": "weak",
	},
	"Project Epsilon": {
		"Type": "Documentation",
		"Status": "In Progress",
		"Owner": "Eve",
		"Priority": "Medium",
		"Description": "Updating user guides and API references.",
		"Signal": "none",
	},
}

# Map signal strength to standard GTK symbolic icon names
SIGNAL_ICONS = {
	"excellent": "network-wireless-signal-excellent-symbolic",
	"good": "network-wireless-signal-good-symbolic",
	"ok": "network-wireless-signal-ok-symbolic",
	"weak": "network-wireless-signal-weak-symbolic",
	"none": "network-wireless-signal-none-symbolic",
}


class ListInfoApp(Gtk.Application):
	def __init__(self):
		super().__init__(application_id="com.example.listinfo")
		self.connect("activate", self.on_activate)

	def on_activate(self, app):
		win = Gtk.ApplicationWindow(application=app)
		win.set_title("List & Information Panel")
		win.set_default_size(700, 450)

		# Paned: resizable left/right split
		paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
		paned.set_position(200)  # initial width of left pane
		paned.set_shrink_start_child(False)
		paned.set_shrink_end_child(False)
		win.set_child(paned)

		# ----- Left side: ListBox in a ScrolledWindow -----
		listbox = Gtk.ListBox()
		listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
		listbox.set_vexpand(True)
		listbox.set_hexpand(True)

		self.rows = {}
		for name in ITEMS:
			row = Gtk.ListBoxRow()

			# Horizontal box: icon + label
			hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
			hbox.set_margin_start(12)
			hbox.set_margin_end(12)
			hbox.set_margin_top(6)
			hbox.set_margin_bottom(6)

			# Wi-Fi icon based on signal strength
			signal = ITEMS[name].get("Signal", "none")
			icon_name = SIGNAL_ICONS.get(signal, "network-wireless-signal-none-symbolic")
			icon = Gtk.Image.new_from_icon_name(icon_name)
			icon.set_pixel_size(16)
			icon.set_valign(Gtk.Align.CENTER)
			hbox.append(icon)

			label = Gtk.Label(label=name)
			label.set_halign(Gtk.Align.START)
			label.set_valign(Gtk.Align.CENTER)
			label.set_hexpand(True)
			label.set_wrap(False)
			hbox.append(label)

			row.set_child(hbox)
			listbox.append(row)
			self.rows[row] = name

		scrolled = Gtk.ScrolledWindow()
		scrolled.set_child(listbox)
		scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
		scrolled.set_min_content_width(120)  # prevent collapsing too far
		scrolled.set_vexpand(True)
		scrolled.set_hexpand(True)
		paned.set_start_child(scrolled)

		# ----- Right side: Information panel -----
		info_panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
		info_panel.set_margin_start(16)
		info_panel.set_margin_end(16)
		info_panel.set_margin_top(16)
		info_panel.set_margin_bottom(16)
		info_panel.set_hexpand(True)
		info_panel.set_vexpand(True)
		paned.set_end_child(info_panel)

		# Title
		self.title_label = Gtk.Label(label="Select an item")
		self.title_label.set_halign(Gtk.Align.START)
		self.title_label.add_css_class("title-2")
		info_panel.append(self.title_label)

		# Key-value rows
		self.value_labels = {}
		fields = ["Type", "Status", "Owner", "Priority", "Description"]
		for field in fields:
			row_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
			row_box.set_margin_top(4)
			row_box.set_margin_bottom(4)

			key_lbl = Gtk.Label(label=f"{field}:")
			key_lbl.set_halign(Gtk.Align.START)
			key_lbl.add_css_class("dim-label")
			key_lbl.set_hexpand(False)
			key_lbl.set_wrap(False)

			val_lbl = Gtk.Label(label="—")
			val_lbl.set_halign(Gtk.Align.START)
			val_lbl.set_hexpand(True)
			val_lbl.set_wrap(False)

			row_box.append(key_lbl)
			row_box.append(val_lbl)
			info_panel.append(row_box)
			self.value_labels[field] = val_lbl

		# Spacer so buttons sit at the bottom
		spacer = Gtk.Box()
		spacer.set_vexpand(True)
		info_panel.append(spacer)

		# Separator above buttons
		sep = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
		info_panel.append(sep)

		# Action buttons
		button_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
		button_box.set_margin_top(8)
		button_box.set_halign(Gtk.Align.END)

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

		# Store buttons so we can enable/disable them later if needed
		self.action_buttons = [connect_btn, disconnect_btn, props_btn]
		listbox.connect("row-selected", self.on_row_selected)

		# Select first item by default
		first_row = listbox.get_row_at_index(0)
		if first_row:
			listbox.select_row(first_row)

		win.present()

	def on_row_selected(self, listbox, row):
		if row is None:
			self.title_label.set_text("Select an item")
			for lbl in self.value_labels.values():
				lbl.set_text("—")
			return

		name = self.rows.get(row)
		if not name or name not in ITEMS:
			return

		details = ITEMS[name]
		self.title_label.set_text(name)
		for field, lbl in self.value_labels.items():
			lbl.set_text(details.get(field, "—"))

	def on_connect_clicked(self, button):
		print("Connect clicked for:", self.title_label.get_text())

	def on_disconnect_clicked(self, button):
		print("Disconnect clicked for:", self.title_label.get_text())

	def on_properties_clicked(self, button):
		print("Properties clicked for:", self.title_label.get_text())


def main():
	app = ListInfoApp()
	app.run(None)


if __name__ == "__main__":
	main()
