#!/usr/bin/env bash
# =============================================================================
# install.sh — set up bike-unit on a Raspberry Pi (Raspberry Pi OS 64-bit)
#
# Usage (inside the bike-unit folder):
#   sudo bash install.sh                # normal install on the Pi
#   sudo bash install.sh --tailscale    # also install Tailscale
#   sudo bash install.sh --cameras      # only re-pick FRONT / REAR camera, then restart
#   sudo bash install.sh --sim          # any Linux PC: test-pattern cameras + fake ride
#   sudo bash install.sh --no-service   # install, but don't start at boot
#
# It installs packages + MediaMTX, lets you pick FRONT / REAR camera, prepares
# SPI + UART for the future sensor HAT, and creates the bike-unit boot service.
# Safe to run again.
# =============================================================================
set -euo pipefail

MEDIAMTX_VERSION="${MEDIAMTX_VERSION:-v1.21.4}"
SIM=0; TAILSCALE=0; SERVICE=1; CAMS_ONLY=0
for arg in "$@"; do
  case "$arg" in
    --sim) SIM=1 ;;
    --tailscale) TAILSCALE=1 ;;
    --no-service) SERVICE=0 ;;
    --cameras) CAMS_ONLY=1 ;;
    -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
    *) echo "Unknown option: $arg (use --help)"; exit 1 ;;
  esac
done

say()  { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m[!] %s\033[0m\n' "$*"; }
[[ $EUID -eq 0 ]] || { echo "Run with sudo:  sudo bash install.sh $*"; exit 1; }
command -v apt-get >/dev/null || { echo "Needs a Debian-based OS (Raspberry Pi OS, Debian, Ubuntu)."; exit 1; }

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_USER="${SUDO_USER:-$(logname 2>/dev/null || echo root)}"
LOCAL_CFG="$APP_DIR/config.local.yaml"
SERVICE_FILE=/etc/systemd/system/bike-unit.service
NEEDS_REBOOT=0
IS_PI=0; grep -qi "raspberry pi" /proc/device-tree/model 2>/dev/null && IS_PI=1
[[ -f "$APP_DIR/server.py" ]] || { echo "server.py not found next to install.sh"; exit 1; }

# ---------------------------------------------------------------- cameras
pick_cameras() {
  say "Choosing FRONT and REAR cameras"
  local CAMS=() p i f r
  for p in /dev/v4l/by-path/*-video-index0; do [[ -e "$p" ]] && CAMS+=("$(basename "$p")"); done
  if [[ ${#CAMS[@]} -eq 0 ]]; then
    warn "No USB cameras found. Plug them in and run:  sudo bash install.sh --cameras"
    return
  fi
  echo "Cameras found (each name = one USB port):"
  for i in "${!CAMS[@]}"; do
    local dev name mj
    dev=$(readlink -f "/dev/v4l/by-path/${CAMS[$i]}")
    name=$(v4l2-ctl -d "$dev" --info 2>/dev/null | awk -F': ' '/Card type/{print $2; exit}')
    mj=$(v4l2-ctl -d "$dev" --list-formats 2>/dev/null | grep -q MJPG && echo "MJPEG ok" || echo "NO MJPEG")
    echo "  [$i] ${CAMS[$i]}"
    echo "      $dev · ${name:-unknown} · $mj"
  done
  if [[ ${#CAMS[@]} -eq 1 ]]; then
    warn "Only one camera found — it will be FRONT. Plug in the second one and run: sudo bash install.sh --cameras"
  fi
  echo "Tip: to see which port is which, unplug one camera and run this again."
  if [[ -t 0 ]]; then
    read -rp "Number of the FRONT camera [0]: " f; f=${f:-0}
    read -rp "Number of the REAR camera  [1]: " r; r=${r:-1}
  else
    f=0; r=1
  fi
  local front="" rear=""
  [[ -n "${CAMS[$f]:-}" ]] && front="/dev/v4l/by-path/${CAMS[$f]}"
  [[ -n "${CAMS[$r]:-}" ]] && rear="/dev/v4l/by-path/${CAMS[$r]}"
  python3 - "$LOCAL_CFG" "$front" "$rear" <<'EOF'
import sys, os, yaml
path, front, rear = sys.argv[1:4]
d = (yaml.safe_load(open(path)) or {}) if os.path.exists(path) else {}
cams = d.setdefault("cameras", {})
if front: cams.setdefault("front", {})["device"] = front
if rear:  cams.setdefault("rear", {})["device"] = rear
with open(path, "w") as fh:
    fh.write("# Your local settings — they override config.yaml. Written by install.sh, safe to edit.\n")
    yaml.safe_dump(d, fh, sort_keys=False)
print(f"FRONT = {front or '(unchanged)'}\nREAR  = {rear or '(unchanged)'}\nsaved in {path}")
EOF
  chown "$RUN_USER" "$LOCAL_CFG" 2>/dev/null || true
}

if [[ $CAMS_ONLY == 1 ]]; then
  pick_cameras
  systemctl restart bike-unit 2>/dev/null && echo "bike-unit restarted." || true
  exit 0
fi

echo "Folder : $APP_DIR"
echo "User   : $RUN_USER"
echo "Device : $([[ $IS_PI == 1 ]] && tr -d '\0' </proc/device-tree/model || echo 'generic Linux')"
[[ $IS_PI == 0 && $SIM == 0 ]] && warn "Not a Raspberry Pi: the hardware encoder won't exist. Use --sim, or set encoder: sw in config.local.yaml."

# ---------------------------------------------------------------- 1. packages
say "Installing packages"
apt-get update -qq
apt-get install -y -qq ffmpeg python3 python3-aiohttp python3-yaml python3-serial v4l-utils curl ca-certificates >/dev/null
apt-get install -y -qq python3-spidev >/dev/null 2>&1 || warn "python3-spidev not available (only needed for the IMU later)"
python3 -c "import aiohttp, yaml, serial; print('Python packages OK')"
if ffmpeg -hide_banner -encoders 2>/dev/null | grep -q h264_v4l2m2m; then
  echo "ffmpeg has the Pi hardware H.264 encoder (h264_v4l2m2m)"
else
  warn "ffmpeg has no h264_v4l2m2m encoder — set encoder: sw for the cameras"
fi

# ---------------------------------------------------------------- 2. MediaMTX
say "Installing MediaMTX $MEDIAMTX_VERSION (video server)"
case "$(uname -m)" in
  aarch64|arm64) ARCH=arm64 ;;
  armv7l) ARCH=armv7 ;;
  armv6l) ARCH=armv6 ;;
  x86_64) ARCH=amd64 ;;
  *) echo "Unsupported CPU: $(uname -m)"; exit 1 ;;
esac
mkdir -p "$APP_DIR/bin"
if [[ -x "$APP_DIR/bin/mediamtx" ]] && "$APP_DIR/bin/mediamtx" --version 2>/dev/null | grep -q "$MEDIAMTX_VERSION"; then
  echo "already installed"
else
  TMP=$(mktemp -d)
  URL="https://github.com/bluenviron/mediamtx/releases/download/${MEDIAMTX_VERSION}/mediamtx_${MEDIAMTX_VERSION}_linux_${ARCH}.tar.gz"
  echo "downloading $URL"
  curl -fsSL "$URL" -o "$TMP/mtx.tgz"
  tar -xzf "$TMP/mtx.tgz" -C "$TMP" mediamtx
  install -m 755 "$TMP/mediamtx" "$APP_DIR/bin/mediamtx"
  rm -rf "$TMP"
  "$APP_DIR/bin/mediamtx" --version
fi

# ---------------------------------------------------------------- 3. permissions
say "Giving $RUN_USER access to cameras, serial port, SPI and GPIO"
GROUPS_OK=()
for g in video dialout spi gpio i2c; do getent group "$g" >/dev/null && GROUPS_OK+=("$g"); done
[[ "$RUN_USER" != root ]] && usermod -aG "$(IFS=,; echo "${GROUPS_OK[*]}")" "$RUN_USER"
echo "groups: ${GROUPS_OK[*]}"

# ---------------------------------------------------------------- 4. Pi: SPI + UART for the HAT
if [[ $IS_PI == 1 ]]; then
  say "Preparing SPI (IMU) and UART (GPS) for the sensor HAT"
  CONFIG=/boot/firmware/config.txt; [[ -f $CONFIG ]] || CONFIG=/boot/config.txt
  CMDLINE=/boot/firmware/cmdline.txt; [[ -f $CMDLINE ]] || CMDLINE=/boot/cmdline.txt
  for line in "dtparam=spi=on" "enable_uart=1" "dtoverlay=disable-bt"; do
    if ! grep -qx "$line" "$CONFIG"; then
      printf '\n# bike-unit: sensor HAT\n%s\n' "$line" >> "$CONFIG"
      echo "  added '$line' to $CONFIG"; NEEDS_REBOOT=1
    fi
  done
  if grep -qE 'console=(serial0|ttyAMA0|ttyS0),[0-9]+' "$CMDLINE"; then
    cp "$CMDLINE" "$CMDLINE.bak"
    sed -i -E 's/console=(serial0|ttyAMA0|ttyS0),[0-9]+ ?//g' "$CMDLINE"
    echo "  removed the serial login console (backup: $CMDLINE.bak)"; NEEDS_REBOOT=1
  fi
  systemctl disable --now hciuart 2>/dev/null || true
  echo "  note: on-board Bluetooth is now off (the GPS needs its UART)"
fi

# ---------------------------------------------------------------- 5. old version
if systemctl list-unit-files 2>/dev/null | grep -q '^bike-dashboard.service'; then
  say "Removing the old bike-dashboard service (replaced by bike-unit)"
  systemctl disable --now bike-dashboard 2>/dev/null || true
  rm -f /etc/systemd/system/bike-dashboard.service
fi

# ---------------------------------------------------------------- 6. cameras
[[ $SIM == 0 ]] && pick_cameras
mkdir -p "$APP_DIR/recordings" "$APP_DIR/logs" "$APP_DIR/run"
chown -R "$RUN_USER" "$APP_DIR/recordings" "$APP_DIR/logs" "$APP_DIR/run" "$APP_DIR/bin" 2>/dev/null || true

# ---------------------------------------------------------------- 7. service
if [[ $SERVICE == 1 ]]; then
  say "Creating the boot service (bike-unit)"
  EXTRA=""; [[ $SIM == 1 ]] && EXTRA=" --sim"
  cat > "$SERVICE_FILE" <<EOF
[Unit]
Description=bike-unit: cameras, recording, sensors, dashboard
After=network-online.target
Wants=network-online.target

[Service]
User=$RUN_USER
SupplementaryGroups=${GROUPS_OK[*]}
WorkingDirectory=$APP_DIR
Environment=PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3 $APP_DIR/server.py$EXTRA
Restart=always
RestartSec=3
TimeoutStopSec=15

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  systemctl enable bike-unit >/dev/null 2>&1
  systemctl restart bike-unit
  sleep 6
  if systemctl is-active --quiet bike-unit; then echo "bike-unit is running."
  else warn "bike-unit failed to start. See: journalctl -u bike-unit -n 50"; fi
fi

# ---------------------------------------------------------------- 8. Tailscale
if [[ $TAILSCALE == 1 ]]; then
  say "Installing Tailscale"
  command -v tailscale >/dev/null || curl -fsSL https://tailscale.com/install.sh | sh
  tailscale up --ssh --hostname=bike-pi || warn "run by hand: sudo tailscale up --ssh --hostname=bike-pi"
fi

# ---------------------------------------------------------------- done
say "Done"
TS_IP=$(tailscale ip -4 2>/dev/null | head -1 || true)
echo "Open the dashboard from your Mac / any computer on your Tailscale network:"
echo "   http://$(hostname):8080        (or http://${TS_IP:-<tailscale-ip>}:8080)"
echo "Live log:      journalctl -u bike-unit -f"
echo "Settings:      nano $LOCAL_CFG   then   sudo systemctl restart bike-unit"
echo "Recordings:    $APP_DIR/recordings/"
[[ $NEEDS_REBOOT == 1 ]] && warn "Reboot once to activate the SPI/UART changes:  sudo reboot"
exit 0
