#!/usr/bin/env bash
# =============================================================================
# setup-relay.sh - make a Linux server the bike's video relay (docs/RELAY.md)
#
#   bike --SRT over 4G, once per camera--> this server (MediaMTX) --WebRTC--> every viewer
#
#   sudo bash setup-relay.sh              install or update, then check everything
#   sudo bash setup-relay.sh --check      only check: is the relay running and receiving the bike?
#   sudo bash setup-relay.sh --uninstall  remove the relay (Tailscale stays)
#
# Options: --hostname NAME   the server's name in the tailnet (default: bike-relay)
#          --no-peer-relay   don't make the server a Tailscale peer relay (UDP 40000)
#          TS_AUTHKEY=tskey-... in the environment joins the tailnet without opening a login link.
#
# Ubuntu or Debian, x86-64 or ARM64 (Oracle Cloud's free Ampere VMs are ARM64). Re-running it is safe.
# Nothing listens on the public internet: MediaMTX only uses the server's Tailscale address, so only
# devices in your tailnet can send or watch. The only public ports are Tailscale's own UDP 41641 and
# the peer relay's UDP 40000, both encrypted WireGuard traffic.
# =============================================================================
set -euo pipefail

MTX_VERSION="1.21.3"                      # the same version as the bike
declare -A MTX_SHA256=(                   # from the release's checksums.sha256
  [linux_arm64]="27f038237cb5f77a724f6afc58eca2798f2bc4edf9989895631a80eeb41a4fe2"
  [linux_amd64]="0a2ea7eba96023631efa1bea7804823a9145b043b6646a8a05798d4ac24ed635"
)
APP=/opt/bike-relay
UNIT=/etc/systemd/system/bike-relay.service
RELAY_PORT=40000                          # Tailscale peer relay (UDP)
TS_PORT=41641                             # Tailscale's own port (UDP): lets the bike connect directly

if [[ $(id -u) -ne 0 ]]; then exec sudo -E bash "$0" "$@"; fi

MODE=install; TS_HOSTNAME=bike-relay; PEER_RELAY=1
while [[ $# -gt 0 ]]; do
  case "$1" in
    --check) MODE=check ;;
    --uninstall) MODE=uninstall ;;
    --hostname) TS_HOSTNAME="${2:?--hostname needs a name}"; shift ;;
    --no-peer-relay) PEER_RELAY=0 ;;
    -h|--help) sed -n 2,20p "$0"; exit 0 ;;
    *) echo "unknown option: $1 (try --help)"; exit 2 ;;
  esac
  shift
done

G=$'\e[32m'; R=$'\e[31m'; Y=$'\e[33m'; B=$'\e[1m'; N=$'\e[0m'
[[ -t 1 ]] || { G=; R=; Y=; B=; N=; }
say()  { echo; echo "${B}== $*${N}"; }
ok()   { echo "  ${G}✓${N} $*"; }
bad()  { echo "  ${R}✗${N} $*"; PROBLEMS=$((PROBLEMS + 1)); }
warn() { echo "  ${Y}!${N} $*"; }
die()  { echo "${R}ERROR:${N} $*" >&2; exit 1; }
PROBLEMS=0

ts_ip() { { ip -4 -o addr show dev tailscale0 2>/dev/null || true; } | awk '{print $4}' | cut -d/ -f1 | head -1; }
listening() { ss -lnH "-$1" 2>/dev/null | awk -v a="$2" '{for (i = 1; i <= NF; i++) if ($i == a) f = 1} END {exit !f}'; }
ver_ge() { [[ "$(printf '%s\n%s\n' "$2" "$1" | sort -V | head -1)" == "$2" ]]; }    # $1 >= $2
ts_version() { tailscale version 2>/dev/null | head -1 | grep -oE '^[0-9]+\.[0-9]+(\.[0-9]+)?' || true; }

# ------------------------------------------------------------------ firewall (host)
# Oracle's Ubuntu images reject everything but SSH in iptables; ufw may be on elsewhere. Allow only
# Tailscale's traffic: its two UDP ports from outside, and anything that arrives through the tunnel.
open_firewall() {
  local ports=("$TS_PORT"); [[ $PEER_RELAY == 1 ]] && ports+=("$RELAY_PORT")
  if command -v ufw >/dev/null && ufw status 2>/dev/null | grep -q "Status: active"; then
    for p in "${ports[@]}"; do ufw allow "$p/udp" >/dev/null; done
    ufw allow in on tailscale0 >/dev/null
    ok "ufw: UDP ${ports[*]} and the tailscale0 interface allowed"
  elif command -v iptables >/dev/null && iptables -S INPUT 2>/dev/null | grep -qE -- '-j (REJECT|DROP)|-P INPUT DROP'; then
    iptables -C INPUT -i tailscale0 -j ACCEPT 2>/dev/null || iptables -I INPUT 1 -i tailscale0 -j ACCEPT
    for p in "${ports[@]}"; do
      iptables -C INPUT -p udp --dport "$p" -j ACCEPT 2>/dev/null || iptables -I INPUT 1 -p udp --dport "$p" -j ACCEPT
    done
    if command -v netfilter-persistent >/dev/null; then
      netfilter-persistent save >/dev/null 2>&1 && ok "iptables: UDP ${ports[*]} and tailscale0 allowed (saved)"
    else
      warn "iptables: UDP ${ports[*]} and tailscale0 allowed, but not saved for the next boot"
      warn "  (sudo apt install iptables-persistent saves them; or run this script again after a reboot)"
    fi
  else
    ok "no host firewall blocks Tailscale"
  fi
  if grep -qi oracle /sys/class/dmi/id/chassis_asset_tag /sys/class/dmi/id/sys_vendor 2>/dev/null; then
    warn "Oracle Cloud: also allow incoming UDP ${ports[*]} in the subnet's Security List"
    warn "  (Networking -> Virtual cloud networks -> your VCN -> Security Lists -> Add Ingress Rules:"
    warn "   source 0.0.0.0/0, IP protocol UDP, one rule per destination port: ${ports[*]})"
  fi
}

# ------------------------------------------------------------------ the check
check() {
  say "Tailscale"
  local ip v state name
  if ! command -v tailscale >/dev/null; then
    bad "Tailscale is not installed (run this script without --check)"
  else
    v=$(ts_version); state=$(tailscale status --json 2>/dev/null | python3 -c \
      'import json,sys; print(json.load(sys.stdin).get("BackendState",""))' 2>/dev/null || true)
    name=$(tailscale status --json 2>/dev/null | python3 -c \
      'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))' 2>/dev/null || true)
    ip=$(ts_ip)
    if [[ "$state" == Running && -n "$ip" ]]; then ok "logged in as ${B}${name:-?}${N}, address ${B}$ip${N} (version $v)"
    else bad "not connected (state: ${state:-unknown}). Run: sudo tailscale up --hostname=$TS_HOSTNAME"; fi
    if [[ $PEER_RELAY == 1 ]]; then
      if ! ver_ge "${v:-0}" 1.86; then warn "version $v is too old to be a peer relay (1.86+): sudo tailscale update"
      elif ss -lunH 2>/dev/null | grep -qE ":${RELAY_PORT}[[:space:]]"; then ok "peer relay listening on UDP $RELAY_PORT"
      else warn "not a peer relay yet: sudo tailscale set --relay-server-port=$RELAY_PORT"; fi
    fi
  fi

  say "MediaMTX relay service"
  if [[ ! -x $APP/mediamtx ]]; then
    bad "not installed (run this script without --check)"
  else
    ok "installed: $($APP/mediamtx --version 2>/dev/null || echo '?')"
    if systemctl is-active --quiet bike-relay; then
      ok "service running (restarted $(systemctl show -p NRestarts --value bike-relay 2>/dev/null || echo ?) times)"
    else
      bad "service not running. Last lines of its log:"
      journalctl -u bike-relay -n 15 --no-pager 2>/dev/null | sed 's/^/      /'
    fi
    local want=("u ${ip:-?}:8890 SRT from the bike" "t ${ip:-?}:8889 WebRTC handshake"
                "u ${ip:-?}:8189 WebRTC video" "t 127.0.0.1:9997 status API (this server only)")
    for w in "${want[@]}"; do
      read -r proto addr what <<<"$w"
      if listening "$proto" "$addr"; then ok "$what on $addr"
      else bad "nothing listening for $what on $addr"; fi
    done
  fi

  say "The bike's cameras"
  local j1 j2 srt
  if j1=$(curl -fsS --max-time 3 http://127.0.0.1:9997/v3/paths/list 2>/dev/null); then
    sleep 2
    j2=$(curl -fsS --max-time 3 http://127.0.0.1:9997/v3/paths/list 2>/dev/null || echo '{}')
    srt=$(curl -fsS --max-time 3 http://127.0.0.1:9997/v3/srtconns/list 2>/dev/null || echo '{}')
    J1="$j1" J2="$j2" SRT="$srt" python3 - <<'PY' || true
import json, os
a = {p["name"]: p for p in json.loads(os.environ["J1"]).get("items", [])}
b = {p["name"]: p for p in json.loads(os.environ["J2"]).get("items", [])}
srt = {c.get("path"): c for c in json.loads(os.environ.get("SRT") or "{}").get("items", [])}
for cam in ("front", "rear"):
    p, q = a.get(cam, {}), b.get(cam, {})
    if q.get("ready"):
        mbit = max(0, q.get("bytesReceived", 0) - p.get("bytesReceived", 0)) * 8 / 2 / 1e6
        c = srt.get(cam) or {}
        extra = f", from {c['remoteAddr']}, {c.get('msRTT', 0):.0f} ms round trip" if c.get("remoteAddr") else ""
        print(f"  ✓ {cam}: receiving from the bike, {mbit:.1f} Mbit/s{extra}, {len(q.get('readers') or [])} watching")
    else:
        print(f"  - {cam}: not receiving (normal while the bike is off or its relay setting is empty)")
PY
  else
    bad "the status API doesn't answer (is the service running?)"
  fi

  say "Devices in your tailnet (how this server reaches them)"
  tailscale status 2>/dev/null | grep -v '^#' | grep -vE '\boffline\b' | sed 's/^/  /' | head -15 || true

  echo
  if [[ $PROBLEMS -eq 0 ]]; then
    echo "${G}${B}THE RELAY IS RUNNING.${N}"
    echo "On the bike's dashboard: ⚙ Settings -> Video from the NUC -> Relay server: ${B}${ip}${N}"
  else
    echo "${R}${B}$PROBLEMS problem(s) above.${N} Fix them, or run: sudo bash $0  (installs and repairs)"
  fi
  [[ $PROBLEMS -eq 0 ]]
}

# ------------------------------------------------------------------ uninstall
if [[ $MODE == uninstall ]]; then
  say "Removing the bike relay"
  systemctl disable --now bike-relay 2>/dev/null || true
  rm -f "$UNIT"; systemctl daemon-reload
  rm -rf "$APP"
  command -v tailscale >/dev/null && tailscale set --relay-server-port="" 2>/dev/null || true
  ok "removed (Tailscale and the firewall rules stay)"
  exit 0
fi
if [[ $MODE == check ]]; then check; exit $?; fi

# ------------------------------------------------------------------ 1. packages
say "1. Packages"
command -v apt-get >/dev/null || die "this script needs Ubuntu or Debian (apt-get)"
case "$(uname -m)" in
  x86_64) MTX_ARCH=linux_amd64 ;;
  aarch64|arm64) MTX_ARCH=linux_arm64 ;;
  *) die "unsupported processor $(uname -m): use an x86-64 or ARM64 server" ;;
esac
need=()
for c in curl:curl tar:tar ip:iproute2 ss:iproute2 python3:python3; do
  command -v "${c%%:*}" >/dev/null || need+=("${c##*:}")
done
if [[ ${#need[@]} -gt 0 ]]; then
  apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "${need[@]}" ca-certificates >/dev/null
fi
ok "$(. /etc/os-release && echo "$PRETTY_NAME"), $MTX_ARCH"

# ------------------------------------------------------------------ 2. Tailscale
say "2. Tailscale"
if ! command -v tailscale >/dev/null; then
  curl -fsSL https://tailscale.com/install.sh | sh
fi
systemctl enable --now tailscaled >/dev/null 2>&1 || true
if [[ -z "$(ts_ip)" ]]; then
  echo "  Joining your tailnet as '$TS_HOSTNAME'. Open the link it prints and log in with YOUR account"
  echo "  (the same one the bike and the viewers use)."
  tailscale up --hostname="$TS_HOSTNAME" ${TS_AUTHKEY:+--auth-key="$TS_AUTHKEY"}
fi
for _ in $(seq 30); do [[ -n "$(ts_ip)" ]] && break; sleep 1; done
TS_IP=$(ts_ip); [[ -n $TS_IP ]] || die "Tailscale has no address yet: run 'sudo tailscale up', then this script again"
ok "in the tailnet: $TS_IP"
V=$(ts_version)
if [[ $PEER_RELAY == 1 ]]; then
  if ! ver_ge "${V:-0}" 1.86; then
    echo "  Tailscale $V is older than 1.86 (needed for a peer relay): updating"
    tailscale update --yes >/dev/null 2>&1 || warn "could not update; run: sudo tailscale update"
    V=$(ts_version)
  fi
  if ver_ge "${V:-0}" 1.86 && tailscale set --relay-server-port="$RELAY_PORT"; then
    ok "peer relay on UDP $RELAY_PORT (still needs the access rule - see the end)"
  else
    warn "peer relay not turned on (Tailscale $V)"
  fi
fi

# ------------------------------------------------------------------ 3. firewall
say "3. Firewall"
open_firewall

# ------------------------------------------------------------------ 4. MediaMTX
say "4. MediaMTX $MTX_VERSION"
mkdir -p "$APP"
if [[ -x $APP/mediamtx ]] && "$APP/mediamtx" --version 2>/dev/null | grep -q "v$MTX_VERSION"; then
  ok "already installed"
else
  TARBALL="mediamtx_v${MTX_VERSION}_${MTX_ARCH}.tar.gz"
  TMP=$(mktemp -d)
  curl -fsSL --retry 3 -o "$TMP/$TARBALL" \
    "https://github.com/bluenviron/mediamtx/releases/download/v${MTX_VERSION}/${TARBALL}" \
    || die "could not download MediaMTX"
  echo "${MTX_SHA256[$MTX_ARCH]}  $TMP/$TARBALL" | sha256sum -c --quiet - \
    || die "MediaMTX download is corrupt (SHA-256 mismatch). Run the script again."
  tar -xzf "$TMP/$TARBALL" -C "$TMP" mediamtx LICENSE
  install -m 0755 "$TMP/mediamtx" "$APP/mediamtx"
  install -m 0644 "$TMP/LICENSE" "$APP/LICENSE"
  rm -rf "$TMP"
  ok "installed: $("$APP/mediamtx" --version)"
fi

# The config. @TS_IP@ is filled in by start.sh each time the service starts, so a new Tailscale
# address (after re-joining the tailnet) needs nothing from you.
cat >"$APP/mediamtx.yml.in" <<'YML'
# Bike video relay - written by setup-relay.sh; start.sh fills in @TS_IP@ (this server's Tailscale address).
#
#   bike --SRT (8890/udp)--> MediaMTX --WebRTC (handshake 8889/tcp, video 8189/udp+tcp)--> viewers
#
# Everything listens on the Tailscale address only: devices outside your tailnet can't reach it.

logLevel: info
logDestinations: [stdout]
readTimeout: 10s
writeTimeout: 10s
writeQueueSize: 1024
udpMaxPayloadSize: 1200          # fits Tailscale's 1280-byte MTU; the same as the bike sends with

api: true
apiAddress: 127.0.0.1:9997       # status, for --check; this server only
metrics: false
pprof: false
playback: false
rtsp: false
rtmp: false
hls: false
moq: false

srt: true
srtAddress: @TS_IP@:8890          # the bike sends each camera here, once

webrtc: true
webrtcAddress: @TS_IP@:8889       # WHEP handshake; the bike's server.py forwards the viewers' offers here
webrtcLocalUDPAddress: @TS_IP@:8189
webrtcLocalTCPAddress: @TS_IP@:8189
webrtcIPsFromInterfaces: true
webrtcIPsFromInterfacesList: [tailscale0]
webrtcAdditionalHosts: []
webrtcICEServers2: []

# Only tailnet addresses (and this server) may send or watch; the API is for this server only.
authInternalUsers:
  - user: any
    pass:
    ips: ["127.0.0.1", "::1", "100.64.0.0/10", "fd7a:115c:a1e0::/48"]
    permissions:
      - action: publish
        path:
      - action: read
        path:
  - user: any
    pass:
    ips: ["127.0.0.1", "::1"]
    permissions:
      - action: api

paths:
  front:
    source: publisher
  rear:
    source: publisher
YML

cat >"$APP/start.sh" <<'SH'
#!/bin/sh
# Wait for this server's Tailscale address, put it in the config, start MediaMTX.
for i in $(seq 60); do
  IP=$(ip -4 -o addr show dev tailscale0 2>/dev/null | awk '{print $4}' | cut -d/ -f1 | head -1)
  [ -n "$IP" ] && break
  sleep 1
done
[ -n "$IP" ] || { echo "no Tailscale address after 60 s - is tailscaled running and logged in?"; exit 1; }
sed "s/@TS_IP@/$IP/g" /opt/bike-relay/mediamtx.yml.in > "$RUNTIME_DIRECTORY/mediamtx.yml"
echo "relay on $IP"
exec /opt/bike-relay/mediamtx "$RUNTIME_DIRECTORY/mediamtx.yml"
SH
chmod 0755 "$APP/start.sh"; chmod 0644 "$APP/mediamtx.yml.in"

# ------------------------------------------------------------------ 5. service
say "5. Service (starts at boot, restarts by itself)"
cat >"$UNIT" <<UNIT
[Unit]
Description=Bike video relay (MediaMTX on the Tailscale address)
After=network-online.target tailscaled.service
Wants=network-online.target tailscaled.service

[Service]
ExecStart=$APP/start.sh
Restart=always
RestartSec=3
DynamicUser=yes
RuntimeDirectory=bike-relay
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
LimitNOFILE=65536

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable bike-relay >/dev/null 2>&1
systemctl restart bike-relay
sleep 3
ok "bike-relay.service enabled and started"

# ------------------------------------------------------------------ 6. check
check || true

if [[ $PEER_RELAY == 1 ]]; then
  echo
  echo "${B}One thing only you can do - allow your devices to use this server as a peer relay:${N}"
  echo "  Tailscale admin console -> Access controls -> add to \"grants\" (see docs/RELAY.md):"
  echo "    {\"src\": [\"autogroup:member\"], \"dst\": [\"$TS_IP\"], \"app\": {\"tailscale.com/cap/relay\": []}}"
fi
