#!/usr/bin/env bash
# /opt/router/firewall-base.sh: baseline IPv4 (and optional IPv6) firewall for the router project.
#
# Model:
#	 WAN (managed by NetworkManager): nothing may open a connection to the router.
#			 Only replies to the router's own traffic are allowed in (conntrack ESTABLISHED/RELATED),
#			 plus DHCP offers/acks so NetworkManager can get a lease. Unsolicited traffic is
#			 logged (rate-limited, grep-able prefixes) and dropped.
#	 LAN (bridge): clients may use DHCP + DNS on the local dnsmasq and ping the router. Nothing else
#			 on the router is reachable (including SSH, unless --allow-lan-ssh).
#	 LAN -> WAN forwarding is allowed and masqueraded. WAN -> LAN only for conntrack replies
#			 and for port forwards that iptables.py adds to router_nat.
#
# Log prefixes: WAN-INVALID: WAN-SPOOF: WAN-SCAN: WAN-SYNFLOOD: WAN-PORTSCAN: WAN-DROP: WAN-FWD-DROP:
#
# Apply atomically with iptables-restore: either the whole table is replaced or nothing is.
set -euo pipefail

PROG="${0##*/}"

# ---- Defaults ---------------------------------------------------------------------------------
WAN_IF="wan0"
LAN_IF="br0"
LAN_NET="192.168.1.0/24"	 # must match dnsmasq's dhcp-range / the bridge address
ALLOW_LAN_SSH=0						# 1 = allow SSH from LAN (otherwise you need console access)
MANAGE_IPV6=0							# 1 = also lock down IPv6 (only if nothing else, e.g. nftables, manages it)
DRY_RUN=0									# 1 = print rules + syntax check only, apply nothing
FLUSH=0

IPT_RESTORE=/usr/bin/iptables-restore
IP6T_RESTORE=/usr/bin/ip6tables-restore

usage() {
	cat <<EOF
Usage: $PROG [options]

Apply the router's baseline firewall (atomic iptables-restore).

Options:
	-w, --wan IFACE				WAN interface									(default: $WAN_IF)
	-l, --lan IFACE				LAN bridge interface					 (default: $LAN_IF)
	-n, --lan-net CIDR		 LAN subnet, e.g. 10.0.0.0/24	 (default: $LAN_NET)
	-s, --allow-lan-ssh		Allow SSH (tcp/22) from the LAN to the router
	-6, --ipv6						 Also apply the IPv6 lockdown ruleset
	-d, --dry-run					Print the rulesets and syntax-check them; apply nothing
	-f	--flush						Reset everything (use -6 for IPv4 and IPv6.)
	-h, --help						 Show this help

Examples:
	$PROG --wan wan0 --lan br0 --lan-net 192.168.1.0/24 --allow-lan-ssh
	$PROG -w enp3s0 -l br0 -n 10.10.0.0/24 -6 --dry-run
	$PROG -f
EOF
}

die() { echo "$PROG: $*" >&2; exit 2; }

# ---- Argument parsing (short + long options, "--opt=value" too) -------------------------------
while (($#)); do
	case "$1" in
		-w|--wan)				[[ $# -ge 2 ]] || die "$1 needs a value"; WAN_IF="$2"; shift 2 ;;
		--wan=*)				 WAN_IF="${1#*=}"; shift ;;
		-l|--lan)				[[ $# -ge 2 ]] || die "$1 needs a value"; LAN_IF="$2"; shift 2 ;;
		--lan=*)				 LAN_IF="${1#*=}"; shift ;;
		-n|--lan-net)		[[ $# -ge 2 ]] || die "$1 needs a value"; LAN_NET="$2"; shift 2 ;;
		--lan-net=*)		 LAN_NET="${1#*=}"; shift ;;
		-s|--allow-lan-ssh) ALLOW_LAN_SSH=1; shift ;;
		-6|--ipv6)			 MANAGE_IPV6=1; shift ;;
		-d|--dry-run)		DRY_RUN=1; shift ;;
		-f|--flush)			FLUSH=1; shift;;
		-h|--help)			 usage; exit 0 ;;
		--)							shift; break ;;
		-*)							die "unknown option: $1 (see --help)" ;;
		*)							 die "unexpected argument: $1 (see --help)" ;;
	esac
done
(($# == 0)) || die "unexpected arguments: $* (see --help)"

# ---- Flush ----
if ((FLUSH == 1)); then
	read -r -d '' RULES <<EOF || true
# --- filter: INPUT/FORWARD/OUTPUT, where base_* and router_forward live ---
*filter
:INPUT ACCEPT [0:0]
:FORWARD ACCEPT [0:0]
:OUTPUT ACCEPT [0:0]
COMMIT

# --- nat: router_nat (DNAT/port forwards) and the LAN MASQUERADE ---
# Removing MASQUERADE means NEW LAN->WAN connections are no longer NATed.
*nat
:PREROUTING ACCEPT [0:0]
:INPUT ACCEPT [0:0]
:OUTPUT ACCEPT [0:0]
:POSTROUTING ACCEPT [0:0]
COMMIT

# --- mangle: TCPMSS clamping, marks, TTL tweaks (if any) ---
*mangle
:PREROUTING ACCEPT [0:0]
:INPUT ACCEPT [0:0]
:FORWARD ACCEPT [0:0]
:OUTPUT ACCEPT [0:0]
:POSTROUTING ACCEPT [0:0]
COMMIT

# --- raw: NOTRACK and CT --helper rules (if any) ---
*raw
:PREROUTING ACCEPT [0:0]
:OUTPUT ACCEPT [0:0]
COMMIT

# --- security: SELinux SECMARK/CONNSECMARK. Delete this block if restore errors with
#		 "Table does not exist" (iptables-legacy on a kernel without iptable_security). ---
*security
:INPUT ACCEPT [0:0]
:FORWARD ACCEPT [0:0]
:OUTPUT ACCEPT [0:0]
COMMIT
EOF

	"$IPT_RESTORE" --test <<<"$RULES"
	"$IPT_RESTORE" -w 5 <<<"$RULES"

	if ((MANAGE_IPV6 == 1)); then
		"$IP6T_RESTORE" --test <<<"$RULES"
		"$IP6T_RESTORE" -w 5 <<<"$RULES"
	fi
	exit
fi

# ---- Validation -------------------------------------------------------------------------------
# Values are pasted into the iptables-restore text, so reject anything that could inject rules
# (newlines, spaces, quotes). Linux interface names: max 15 chars, no '/' or whitespace.
valid_ifname() { 
	[[ "$1" =~ ^[A-Za-z0-9_.-]{1,15}$ ]];
}
valid_ifname "$WAN_IF" || die "invalid WAN interface name: '$WAN_IF'"
valid_ifname "$LAN_IF" || die "invalid LAN interface name: '$LAN_IF'"
[[ "$WAN_IF" != "$LAN_IF" ]] || die "WAN and LAN interfaces must differ"

if [[ "$LAN_NET" =~ ^([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})/([0-9]{1,2})$ ]]; then
	for o in "${BASH_REMATCH[@]:1:4}"; do ((10#$o <= 255)) || die "invalid octet in --lan-net: $LAN_NET"; done
	((10#${BASH_REMATCH[5]} <= 32)) || die "invalid prefix length in --lan-net: $LAN_NET"
else
	die "--lan-net must be IPv4 CIDR like 192.168.1.0/24 (got '$LAN_NET')"
fi
# Normalize host bits (192.168.1.1/24 -> 192.168.1.0/24) if python3 is available.
if command -v python3 >/dev/null; then
	LAN_NET="$(python3 -c 'import ipaddress,sys; print(ipaddress.ip_network(sys.argv[1], strict=False))' "$LAN_NET")"
fi

if ((DRY_RUN == 0)) && [[ $EUID -ne 0 ]]; then
	die "must run as root (or use --dry-run)"
fi

# Interfaces may not exist yet at boot (rules match by name) -- warn, don't fail.
for ifc in "$WAN_IF" "$LAN_IF"; do
	[[ -e "/sys/class/net/$ifc" ]] || echo "$PROG: note: interface '$ifc' does not exist (yet); rules still match by name" >&2
done

# ---- Kernel settings (runtime; also put them in /etc/sysctl.d/90-router.conf) -----------------
if ((DRY_RUN == 0)); then
	sysctl -qw net.ipv4.ip_forward=1										# routing between LAN and WAN
	sysctl -qw net.ipv4.conf.all.rp_filter=1						# strict reverse-path filtering (anti-spoof)
	sysctl -qw net.ipv4.conf.default.rp_filter=1
	sysctl -qw net.ipv4.tcp_syncookies=1								# SYN-flood resilience
	sysctl -qw net.ipv4.conf.all.accept_redirects=0		 # ignore ICMP redirects
	sysctl -qw net.ipv4.conf.all.send_redirects=0
	sysctl -qw net.ipv4.conf.all.accept_source_route=0
	sysctl -qw net.ipv4.icmp_echo_ignore_broadcasts=1
fi

SSH_RULE="# (SSH from LAN disabled)"
if ((ALLOW_LAN_SSH == 1)); then
	SSH_RULE="-A base_lan_input -p tcp --dport 22 -m conntrack --ctstate NEW -m comment --comment \"ssh from lan\" -j ACCEPT"
fi

# ---- IPv4 ruleset -----------------------------------------------------------------------------
# iptables-restore ignores lines starting with '#'.
read -r -d '' RULES4 <<EOF || true
*nat
:PREROUTING ACCEPT [0:0]
:INPUT ACCEPT [0:0]
:OUTPUT ACCEPT [0:0]
:POSTROUTING ACCEPT [0:0]
# Hook for iptables.py: port forwards (DNAT) go in router_nat. Empty by default.
:router_nat - [0:0]
-A PREROUTING -j router_nat
#-A router_nat -i ${WAN_IF} -p tcp --dport 8888 -j DNAT --to-destination 192.168.1.6:80 -m conntrack --ctstate NEW,ESTABLISHED,RELATED
# Outbound NAT: LAN sources leaving via the WAN get the WAN address. MASQUERADE follows
# NetworkManager's DHCP address changes automatically (SNAT --to would not).
-A POSTROUTING -s ${LAN_NET} -o ${WAN_IF} -m comment --comment "lan masquerade" -j MASQUERADE
COMMIT

*filter
:INPUT DROP [0:0]
:FORWARD DROP [0:0]
:OUTPUT ACCEPT [0:0]
:base_wan_input - [0:0]
:base_lan_input - [0:0]
# Hook for iptables.py: extra forwarding policy. Empty by default.
:router_forward - [0:0]
# --- log-then-drop chains (one per category, so prefixes and rate limits differ) ---
:wan_flags - [0:0]
:wan_log_invalid - [0:0]
:wan_log_spoof - [0:0]
:wan_log_scan - [0:0]
:wan_log_synflood - [0:0]
:wan_log_portscan - [0:0]
:wan_log_drop - [0:0]
:wan_log_fwd - [0:0]

# ===== INPUT: traffic addressed to the router itself =====
-A INPUT -i lo -j ACCEPT
# Flag-based scans first: conntrack would otherwise classify NULL/XMAS/etc. as INVALID.
# Only NEW/INVALID packets are checked, so established traffic pays nothing.
-A INPUT -i ${WAN_IF} -p tcp -m conntrack --ctstate NEW,INVALID -j wan_flags
-A INPUT -i ${WAN_IF} -m conntrack --ctstate INVALID -j wan_log_invalid
-A INPUT -m conntrack --ctstate INVALID -j DROP
# Replies to the router's own DNS/NTP/updates, plus ICMP errors (PMTU) for those flows.
-A INPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
-A INPUT -i ${WAN_IF} -j base_wan_input
-A INPUT -i ${LAN_IF} -j base_lan_input
# Anything else (unknown interfaces) hits the DROP policy.

# ----- TCP flag scans (nmap -sN/-sX/-sF, malformed probes); RETURN = looks fine -----
-A wan_flags -p tcp --tcp-flags ALL NONE					 -j wan_log_scan
-A wan_flags -p tcp --tcp-flags ALL FIN,PSH,URG		-j wan_log_scan
-A wan_flags -p tcp --tcp-flags ALL ALL						-j wan_log_scan
-A wan_flags -p tcp --tcp-flags SYN,FIN SYN,FIN		-j wan_log_scan
-A wan_flags -p tcp --tcp-flags SYN,RST SYN,RST		-j wan_log_scan
-A wan_flags -p tcp --tcp-flags FIN,ACK FIN				-j wan_log_scan
# Non-SYN packet opening a "new" connection: ACK/window scans (also late packets of expired flows).
-A wan_flags -p tcp ! --syn -m conntrack --ctstate NEW -j wan_log_scan
-A wan_flags -j RETURN

# ----- WAN -> router (only NEW traffic reaches here) -----
# Anti-spoof: our LAN subnet can never legitimately arrive on the WAN.
-A base_wan_input -s ${LAN_NET} -j wan_log_spoof
# DHCP client: offers/acks from the upstream server (broadcast replies aren't conntrack-matched).
-A base_wan_input -p udp --sport 67 --dport 68 -m comment --comment "dhcp client" -j ACCEPT
# DNS and NTP *replies* are already accepted as ESTABLISHED above. Do NOT add "--sport 53 -j ACCEPT":
# anyone could reach any UDP port by sending from source port 53.
# Serving DNS/NTP to the WAN (strongly discouraged: amplification abuse):
#-A base_wan_input -p udp --dport 53	-m comment --comment "dns server on wan" -j ACCEPT
#-A base_wan_input -p udp --dport 123 -m comment --comment "ntp server on wan" -j ACCEPT
# ISP-segment noise (other customers' broadcasts, SSDP, mDNS): drop silently.
-A base_wan_input -m addrtype --dst-type BROADCAST,MULTICAST -j DROP
# SYN flood: more than 25 new SYN/s from one source.
-A base_wan_input -p tcp --syn -m hashlimit --hashlimit-above 25/sec --hashlimit-burst 50 --hashlimit-mode srcip --hashlimit-name wan_synflood -j wan_log_synflood
# Port scan: one source opening 15+ new connections/probes within 60 s (any proto).
# hitcount must be <= xt_recent ip_pkt_list_tot (see /etc/modprobe.d/xt_recent.conf).
-A base_wan_input -m recent --name wan_scan --rsource --set
-A base_wan_input -m recent --name wan_scan --rsource --rcheck --seconds 60 --hitcount 15 -j wan_log_portscan
# Everything else unsolicited: sampled log, then drop.
-A base_wan_input -j wan_log_drop

# ----- Logging chains: per-source cap (hashlimit) AND global cap (limit), then DROP -----
# A rate limit only suppresses the LOG line; the packet is always dropped.
-A wan_log_invalid	-m hashlimit --hashlimit-upto 2/min --hashlimit-burst 5 --hashlimit-mode srcip --hashlimit-name log_inv	-m limit --limit 10/min --limit-burst 20 -j LOG --log-prefix "[Router] WAN-INVALID: "	--log-level 6
-A wan_log_invalid	-j DROP
-A wan_log_spoof		-m limit --limit 6/min --limit-burst 10 -j LOG --log-prefix "[Router] WAN-SPOOF: " --log-level 6
-A wan_log_spoof		-j DROP
-A wan_log_scan		 -m hashlimit --hashlimit-upto 2/min --hashlimit-burst 5 --hashlimit-mode srcip --hashlimit-name log_scan -m limit --limit 10/min --limit-burst 20 -j LOG --log-prefix "[Router] WAN-SCAN: "		 --log-level 6
-A wan_log_scan		 -j DROP
-A wan_log_synflood -m hashlimit --hashlimit-upto 1/min --hashlimit-burst 1 --hashlimit-mode srcip --hashlimit-name log_syn	-m limit --limit 6/min	--limit-burst 10 -j LOG --log-prefix "[Router] WAN-SYNFLOOD: " --log-level 6
-A wan_log_synflood -j DROP
-A wan_log_portscan -m hashlimit --hashlimit-upto 1/min --hashlimit-burst 1 --hashlimit-mode srcip --hashlimit-name log_ps	 -m limit --limit 10/min --limit-burst 20 -j LOG --log-prefix "[Router] WAN-PORTSCAN: " --log-level 6
-A wan_log_portscan -j DROP
-A wan_log_drop		 -m hashlimit --hashlimit-upto 1/min --hashlimit-burst 3 --hashlimit-mode srcip --hashlimit-name log_drop -m limit --limit 20/min --limit-burst 30 -j LOG --log-prefix "[Router] WAN-DROP: "		 --log-level 6
-A wan_log_drop		 -j DROP
-A wan_log_fwd			-m hashlimit --hashlimit-upto 1/min --hashlimit-burst 3 --hashlimit-mode srcip --hashlimit-name log_fwd	-m limit --limit 10/min --limit-burst 20 -j LOG --log-prefix "[Router] WAN-FWD-DROP: " --log-level 6
-A wan_log_fwd			-j DROP

# ----- LAN -> router -----
# DHCP server (dnsmasq). Must come before the spoof check: DISCOVER/REQUEST come from 0.0.0.0.
-A base_lan_input -p udp --sport 68 --dport 67 -m comment --comment "dhcp server" -j ACCEPT
# Anti-spoof: everything else from the LAN must have a LAN source.
-A base_lan_input ! -s ${LAN_NET} -m comment --comment "spoofed src" -j DROP
# DNS on local dnsmasq. TCP is needed for large answers (DNSSEC, truncated replies).
-A base_lan_input -p udp --dport 53 -m comment --comment "dns" -j ACCEPT
-A base_lan_input -p tcp --dport 53 -m comment --comment "dns tcp" -j ACCEPT
# Ping the router, rate-limited.
-A base_lan_input -p icmp --icmp-type echo-request -m limit --limit 20/sec --limit-burst 50 -j ACCEPT
${SSH_RULE}
-A base_lan_input -s ${LAN_NET} -i ${LAN_IF} -p tcp --dport 445 -m comment --comment "smb fileshare" -j ACCEPT
# -A base_lan_input -s ${LAN_NET} -i ${LAN_IF} -p tcp --dport 9050 -m comment --comment "tor proxy" -j ACCEPT
# Reject (not drop) on the LAN so clients fail fast instead of timing out.
-A base_lan_input -p tcp -j REJECT --reject-with tcp-reset
-A base_lan_input -p udp -j REJECT --reject-with icmp-port-unreachable
-A base_lan_input -j DROP

# ===== FORWARD: traffic routed through the router =====
-A FORWARD -i ${WAN_IF} -m conntrack --ctstate INVALID -j wan_log_invalid
-A FORWARD -m conntrack --ctstate INVALID -j DROP
-A FORWARD -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
# Anti-spoof before any dynamic policy can accept it.
-A FORWARD -i ${LAN_IF} ! -s ${LAN_NET} -m comment --comment "spoofed lan src" -j DROP
-A FORWARD -i ${WAN_IF} -s ${LAN_NET} -j wan_log_spoof
# Dynamic rules from iptables.py.
-A FORWARD -j router_forward
# LAN <-> LAN only traverses iptables if br_netfilter is loaded; keep it working if it is.
-A FORWARD -i ${LAN_IF} -o ${LAN_IF} -j ACCEPT
# LAN -> internet.
-A FORWARD -i ${LAN_IF} -o ${WAN_IF} -s ${LAN_NET} -j ACCEPT
# WAN -> LAN only for connections the nat table deliberately port-forwarded (none by default).
-A FORWARD -i ${WAN_IF} -o ${LAN_IF} -m conntrack --ctstate DNAT -m comment --comment "port forwards" -j ACCEPT
# Unsolicited WAN -> LAN attempts (routing tricks, upstream misroutes): log + drop.
-A FORWARD -i ${WAN_IF} -j wan_log_fwd
COMMIT
EOF

# ---- Optional IPv6 ruleset --------------------------------------------------------------------
# Only use --ipv6 if nothing else (e.g. an nftables "table inet router") manages IPv6. Two firewalls on
# the same hook both have to accept a packet, so a DROP here would break that setup.
RULES6=""
if ((MANAGE_IPV6 == 1)); then
read -r -d '' RULES6 <<EOF || true
*filter
:INPUT DROP [0:0]
:FORWARD DROP [0:0]
:OUTPUT ACCEPT [0:0]
-A INPUT -i lo -j ACCEPT
# Neighbor discovery must come before the INVALID drop; hop limit 255 = on-link only.
-A INPUT -p ipv6-icmp --icmpv6-type router-advertisement	-m hl --hl-eq 255 -j ACCEPT
-A INPUT -p ipv6-icmp --icmpv6-type neighbor-solicitation	-m hl --hl-eq 255 -j ACCEPT
-A INPUT -p ipv6-icmp --icmpv6-type neighbor-advertisement -m hl --hl-eq 255 -j ACCEPT
-A INPUT -m conntrack --ctstate INVALID -j DROP
-A INPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
# DHCPv6 client on the WAN (server replies from link-local).
-A INPUT -i ${WAN_IF} -s fe80::/10 -p udp --sport 547 --dport 546 -j ACCEPT
-A INPUT -i ${LAN_IF} -p ipv6-icmp --icmpv6-type echo-request -m limit --limit 20/sec -j ACCEPT
# No IPv6 forwarding in this baseline.
COMMIT
EOF
fi

# ---- Apply ------------------------------------------------------------------------------------
if ((DRY_RUN == 1)); then
	echo "### IPv4 ruleset"; echo "$RULES4"
	[[ -n "$RULES6" ]] && { echo; echo "### IPv6 ruleset"; echo "$RULES6"; }
	# --test needs root to talk to the kernel; skip quietly if not root.
	if [[ $EUID -eq 0 ]]; then
		"$IPT_RESTORE" --test <<<"$RULES4"
		[[ -n "$RULES6" ]] && "$IP6T_RESTORE" --test <<<"$RULES6"
		echo "### syntax check passed (nothing applied)" >&2
	else
		echo "### not root: printed only, not syntax-checked" >&2
	fi
	exit 0
fi

"$IPT_RESTORE" --test <<<"$RULES4"			# syntax/module check; nothing is applied if this fails
"$IPT_RESTORE" -w 5 <<<"$RULES4"				# atomic replace of nat + filter (raw/mangle untouched)

ebtables -D FORWARD --logical-in ${LAN_IF} -p ipv6 -j DROP || true
ebtables -A FORWARD --logical-in ${LAN_IF} -p ipv6 -j DROP || true

if [[ -n "$RULES6" ]]; then
	"$IP6T_RESTORE" --test <<<"$RULES6"
	"$IP6T_RESTORE" -w 5 <<<"$RULES6"
fi

echo "$PROG: applied (wan=${WAN_IF} lan=${LAN_IF} net=${LAN_NET} ssh=${ALLOW_LAN_SSH} v6=${MANAGE_IPV6})"
