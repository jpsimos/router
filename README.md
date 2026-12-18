# router

Python and systemd unit that builds a LAN bridge and attaches it to a WAN interface on Linux.

`router.service` owns the LAN side. It does not use `hostapd.service` or `dnsmasq.service`. It starts `hostapd` and `dnsmasq` itself and writes their configs under `/run/router`. NetworkManager keeps the WAN interface and gets an address from the ISP by DHCP. Every other interface in this config is expected to be unmanaged in NetworkManager so `ip`, `hostapd`, and `dnsmasq` are the only writers on those devices.

## Layout

Installed copy lives at `/opt/router`. This tree is the source of those files. The unit runs as `User=root` and `Group=router`, and `dnsmasq` is started with `-g router`, so that group must exist.

| File | Role |
|---|---|
| `service.py` | CLI. Parses `--start`, `--stop`, `--restart`, `--reload` (via argparse) and builds a `Router`. |
| `router.py` | Creates the bridge, applies the firewall via `firewall-base.sh`, generates and runs `dnsmasq` and `hostapd`. |
| `helpers.py` | Config load and validation, interface and address checks, `rfkill`, sanitization helpers. Imported by `router.py`, `service.py`, and `wifi.py`. |
| `wifi.py` | Queries running `hostapd` instances through `hostapd_cli` (`stas`, `signals`, `monitor`). |
| `wifi_gui.py` | GTK 4 sample GUI (resizable list + key-value panel). Currently uses placeholder data; intended for live station/signal viewing. |
| `config.json` | Interface map, DHCP instance, AP instances, and `firewall` section. |
| `router.service` | Oneshot unit. `RemainAfterExit=true`, `TimeoutStartSec=120`, `SyslogIdentifier=router`. |
| `firewall-base.sh` | Scripted atomic `iptables-restore` baseline (replaces static `firewall.ipt`). WAN locked down, LAN limited, rate-limited logging. |
| `dnsmasq-dhcp0.append` | Extra `dnsmasq` lines appended to the generated config. |
| `hostapd-ap0.append` | Extra `hostapd` lines for `ap0` (`wlan0`). |
| `hostapd-ap1.append` | Extra `hostapd` lines for `ap1` (`wlan1`). |
| `wifi-signal-monitor.service` | Simple service that runs `wifi.py ... signals`. |
| `wifi-signal-monitor.timer` | Timer that activates the signal monitor service (binds to `router.service`). |
| `.gitignore` | Ignores Python caches, runtime artifacts, secrets, and editor files. |

Runtime files (`dnsmasq-*.conf`, `dnsmasq-*.pid`, `hostapd-*.conf`, `hostapd-*.pid`) are created in `/run/router` by `RuntimeDirectory=router` (`RuntimeDirectoryMode=0770`). `wifi.py` also points `hostapd_cli` at that directory (`-p /run/router`), so the hostapd append files need a control interface there.

## What the unit does

`router.service` starts after `network-online.target` and `NetworkManager.service`. It conflicts with `wpa_supplicant.service` and `hostapd.service` so those units do not take the radios. It does not enable or talk to `dnsmasq.service`.

`ExecStart` runs:

```
/opt/router/service.py --start --config /opt/router/config.json
```

Start order in `Router.Start()`:

1. Bridges. For each enabled `type: bridge` interface, delete it if it already exists, create it with the configured MAC, bring it down, enslave `type: lan` members (down, master, up, promisc on), bring the bridge up, set STP, and add the bridge address. Wi-Fi members are not enslaved here. `hostapd` joins them with `bridge=`. Then set `net.ipv4.ip_forward=1`.
2. Firewall. Run the external script named in `config.json` (`firewall.external-script`, default `/opt/router/firewall-base.sh`). Applied atomically via `iptables-restore`. Stop does not flush the ruleset to ACCEPT.
3. `dnsmasq`. Write `/run/router/dnsmasq-<name>.conf` (interface, router and DNS options, DHCP range, domain records, then the append file), test it with `dnsmasq --test`, and start `dnsmasq -g router` with a pid file.
4. `hostapd`. `rfkill unblock` as needed, write `/run/router/hostapd-<name>.conf` (`interface`, `bridge`, then the append file), and start `hostapd` with a pid file.

`ExecStop` kills `dnsmasq` and `hostapd` from their pid files, unlinks those pid and conf files, detaches LAN slaves, flushes and deletes the bridge, and sets `net.ipv4.ip_forward=0`. It does not flush the iptables ruleset to an open state.

`ExecReload` re-applies the firewall, regenerates configs, and reloads/restarts the daemons as needed.

## Current config

`br0` is `192.168.1.1/24`, STP off, metric 55. Members: `lan0`, `lan1`, `lan2`, `lan3`, `wlan0`, `wlan1`. Only the `lan*` members are enslaved by `router.py`.

`dhcp0` listens on `br0`, serves `192.168.1.10`–`192.168.1.100`, lease 3600 seconds, domain `lan`. Generated options also set the router and DNS server to `192.168.1.1` and a host record for `/etc/hostname`. The append file sets group `router`, the resolver to OpenDNS (`208.67.220.220`, `208.67.222.222`), and `no-resolv`.

`ap0` is `wlan0` on `br0`. `ap1` is `wlan1` on `br0`. Both use SSID `salt` and passphrase `pepper`. `ap0` is 2.4 GHz channel 11 (`hw_mode=g`, `HT40-`). `ap1` is 5 GHz channel 36 (`hw_mode=a`, VHT 80 MHz centered on 42). Control interface is `/run/router`.

`firewall-base.sh` (driven by the `firewall` section in `config.json`) defaults INPUT and FORWARD to DROP and OUTPUT to ACCEPT. WAN allows only ESTABLISHED/RELATED replies plus DHCP for NetworkManager. LAN clients may use DHCP + DNS and ping the router; other inbound is dropped. LAN→WAN forwarding is allowed and masqueraded. Unsolicited WAN traffic is rate-limited and logged with prefixes such as `WAN-DROP:`, `WAN-SCAN:`, etc. Optional flags exist for allowing LAN SSH and managing IPv6.

## Wi-Fi signal monitor

`wifi-signal-monitor.service` is a `Type=simple` unit that runs:

```
/opt/router/wifi.py --config /opt/router/config.json signals
```

It prints a JSON list of STA signals (after polling each station) and exits. `wifi-signal-monitor.timer` activates after 7 s and then every 15 s. It binds to `router.service`. The timer description still refers to `router-periodic.service`.

`wifi.py` also supports `stas` (full STA details) and `monitor` (continuous loop). An optional `--interface` filter is available.

## Commands

```
service.py --start   --config /opt/router/config.json
service.py --stop    --config /opt/router/config.json
service.py --restart --config /opt/router/config.json
service.py --reload  --config /opt/router/config.json
```

Default config path is `config.json` next to `service.py`. The old `--no-bridges` / `--no-dnsmasq` / `--no-hostapd` flags have been removed; control is via the config file and service commands.

Station list from the running APs (`hostapd_cli -p /run/router`):

```
wifi.py --config /opt/router/config.json stas
wifi.py --config /opt/router/config.json signals
wifi.py --config /opt/router/config.json monitor
```

systemd:

```
systemctl start router.service
systemctl stop router.service
systemctl reload router.service
systemctl start wifi-signal-monitor.timer
```

## NetworkManager

Leave `wan0` managed so DHCP to the ISP keeps working. Ignore `lan0`–`lan3`, `wlan0`, `wlan1`, and `br0` in the NetworkManager config. If NetworkManager also writes those interfaces, it will fight `router.service`.
