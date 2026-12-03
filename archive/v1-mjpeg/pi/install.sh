#!/usr/bin/env bash
# =============================================================================
# install.sh — set up and start the bike dashboard on a Raspberry Pi (or any
# Debian/Ubuntu Linux computer).
#
# Usage (from the bike-dashboard/pi folder):
#   sudo bash install.sh                 # real hardware (Raspberry Pi)
#   sudo bash install.sh --sim           # fake cameras + fake ride (any Linux PC)
#   sudo bash install.sh --tailscale     # also install Tailscale (combine with the above)
#   sudo bash install.sh --no-service    # install only, don't create the boot service
#
# What it does:
#   1. Installs ffmpeg, Python packages and camera tools (apt)
#   2. Gives your user access to the cameras and serial port
#   3. On a Raspberry Pi: enables the UART to the ESP32 (needs one reboot)
#   4. Lets you pick which camera is FRONT and which is REAR (by USB port)
#   5. Creates a systemd service so the dashboard starts on every boot
#   6. Optional: installs Tailscale
# Re-running it is safe.
# =============================================================================
set -euo pipefail

SIM=0; TAILSCALE=0; SERVICE=1
for arg in "$@"; do
  case "$arg" in
    --sim) SIM=1 ;;
    --tailscale) TAILSCALE=1 ;;
    --no-service) SERVICE=0 ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "Unknown option: $arg (use --help)"; exit 1 ;;
  esac
done

say()  { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m[!] %s\033[0m\n' "$*"; }

if [[ $EUID -ne 0 ]]; then echo "Run with sudo:  sudo bash install.sh $*"; exit 1; fi
if ! command -v apt-get >/dev/null; then echo "This script needs a Debian-based OS (Raspberry Pi OS, Debian, Ubuntu)."; exit 1; fi

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_USER="${SUDO_USER:-$(logname 2>/dev/null || echo root)}"
ENV_FILE=/etc/default/bike-dashboard
SERVICE_FILE=/etc/systemd/system/bike-dashboard.service
NEEDS_REBOOT=0

IS_PI=0
if grep -qi "raspberry pi" /proc/device-tree/model 2>/dev/null; then IS_PI=1; fi

[[ -f "$APP_DIR/server.py" ]] || { echo "server.py not found next to install.sh ($APP_DIR)"; exit 1; }
echo "App folder : $APP_DIR"
echo "User       : $RUN_USER"
echo "Device     : $([[ $IS_PI == 1 ]] && tr -d '\0' </proc/device-tree/model || echo 'generic Linux')"
echo "Mode       : $([[ $SIM == 1 ]] && echo simulation || echo real hardware)"
if [[ $IS_PI == 0 && $SIM == 0 ]]; then
  warn "This is not a Raspberry Pi. Real mode needs USB cameras and a serial link; use --sim to test without them."
fi

# ---------------------------------------------------------------- 1. packages
say "Installing packages"
apt-get update -qq
apt-get install -y -qq ffmpeg python3 python3-aiohttp python3-serial v4l-utils curl >/dev/null
python3 -c "import aiohttp, serial; print('python packages OK, aiohttp', aiohttp.__version__)"

# ---------------------------------------------------------------- 2. permissions
say "Giving $RUN_USER access to cameras (video) and serial port (dialout)"
if [[ "$RUN_USER" != root ]]; then usermod -aG video,dialout "$RUN_USER"; fi

# ---------------------------------------------------------------- 3. UART (Pi only)
if [[ $IS_PI == 1 && $SIM == 0 ]]; then
  say "Enabling the UART to the ESP32 (GPIO14/15, /dev/serial0)"
  CONFIG=/boot/firmware/config.txt; [[ -f $CONFIG ]] || CONFIG=/boot/config.txt
  CMDLINE=/boot/firmware/cmdline.txt; [[ -f $CMDLINE ]] || CMDLINE=/boot/cmdline.txt

  for line in "enable_uart=1" "dtoverlay=disable-bt"; do
    if ! grep -qx "$line" "$CONFIG"; then
      printf '\n# bike-dashboard: fast UART to ESP32\n%s\n' "$line" >> "$CONFIG"
      echo "  added '$line' to $CONFIG"; NEEDS_REBOOT=1
    fi
  done
  # Remove the Linux login console from the serial port (it would garble ESP32 data)
  if grep -qE 'console=(serial0|ttyAMA0|ttyS0),[0-9]+' "$CMDLINE"; then
    cp "$CMDLINE" "$CMDLINE.bak"
    sed -i -E 's/console=(serial0|ttyAMA0|ttyS0),[0-9]+ ?//g' "$CMDLINE"
    echo "  removed serial login console from $CMDLINE (backup: $CMDLINE.bak)"; NEEDS_REBOOT=1
  fi
  systemctl disable --now hciuart 2>/dev/null || true   # Bluetooth UART helper, not needed with disable-bt
  systemctl disable --now serial-getty@ttyAMA0.service 2>/dev/null || true
fi

# ---------------------------------------------------------------- 4. cameras
CAM_FRONT=/dev/video0; CAM_REAR=/dev/video2
if [[ -f $ENV_FILE ]]; then
  # keep earlier choices when re-running
  CAM_FRONT=$(grep -oP '^CAM_FRONT=\K.*' "$ENV_FILE" || echo "$CAM_FRONT")
  CAM_REAR=$(grep -oP '^CAM_REAR=\K.*' "$ENV_FILE" || echo "$CAM_REAR")
fi

if [[ $SIM == 0 ]]; then
  say "Choosing FRONT and REAR cameras"
  CAMS=()
  for p in /dev/v4l/by-path/*-video-index0; do [[ -e "$p" ]] && CAMS+=("$(basename "$p")"); done
  if [[ ${#CAMS[@]} -eq 0 ]]; then
    warn "No USB cameras found. Plug them in and re-run this script (keeping: front=$CAM_FRONT rear=$CAM_REAR)."
  else
    echo "Cameras found (by USB port):"
    for i in "${!CAMS[@]}"; do
      dev=$(readlink -f "/dev/v4l/by-path/${CAMS[$i]}")
      name=$(v4l2-ctl -d "$dev" --info 2>/dev/null | awk -F': ' '/Card type/{print $2; exit}')
      mjpg=$(v4l2-ctl -d "$dev" --list-formats 2>/dev/null | grep -q MJPG && echo "MJPEG ok" || echo "no MJPEG!")
      echo "  [$i] ${CAMS[$i]}  ($dev, ${name:-unknown}, $mjpg)"
    done
    echo "Tip: unplug one camera and re-run to see which port is which."
    if [[ -t 0 ]]; then
      read -rp "Number of the FRONT camera [0]: " f; f=${f:-0}
      read -rp "Number of the REAR camera  [1]: " r; r=${r:-1}
    else
      f=0; r=1
    fi
    [[ -n "${CAMS[$f]:-}" ]] && CAM_FRONT="/dev/v4l/by-path/${CAMS[$f]}"
    [[ -n "${CAMS[$r]:-}" ]] && CAM_REAR="/dev/v4l/by-path/${CAMS[$r]}"
    # Stop auto-exposure from dropping the frame rate in low light (control name differs by kernel)
    for cam in "$CAM_FRONT" "$CAM_REAR"; do
      [[ -e "$cam" ]] || continue
      v4l2-ctl -d "$cam" -c exposure_dynamic_framerate=0 2>/dev/null \
        || v4l2-ctl -d "$cam" -c exposure_auto_priority=0 2>/dev/null || true
    done
  fi
  echo "FRONT = $CAM_FRONT"
  echo "REAR  = $CAM_REAR"
fi

# ---------------------------------------------------------------- 5. config + service
say "Writing settings to $ENV_FILE (edit this file to change them)"
cat > "$ENV_FILE" <<EOF
# bike-dashboard settings — restart after editing:  sudo systemctl restart bike-dashboard
CAM_FRONT=$CAM_FRONT
CAM_REAR=$CAM_REAR
VIDEO_SIZE=${VIDEO_SIZE:-1920x1080}
VIDEO_FPS=${VIDEO_FPS:-30}
SERIAL_PORT=/dev/serial0
SERIAL_BAUD=460800
PORT=8080
PYTHONUNBUFFERED=1
EOF

if [[ $SERVICE == 1 ]]; then
  say "Creating the boot service (bike-dashboard)"
  EXTRA=""; [[ $SIM == 1 ]] && EXTRA=" --sim"
  cat > "$SERVICE_FILE" <<EOF
[Unit]
Description=Bike dashboard (dual camera + telemetry)
After=network-online.target
Wants=network-online.target

[Service]
User=$RUN_USER
SupplementaryGroups=video dialout
WorkingDirectory=$APP_DIR
EnvironmentFile=$ENV_FILE
ExecStart=/usr/bin/python3 $APP_DIR/server.py$EXTRA
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  systemctl enable bike-dashboard >/dev/null 2>&1
  systemctl restart bike-dashboard
  sleep 3
  if systemctl is-active --quiet bike-dashboard; then
    echo "Service is running."
  else
    warn "Service failed to start. See: journalctl -u bike-dashboard -n 50"
  fi
fi

# ---------------------------------------------------------------- 6. Tailscale
if [[ $TAILSCALE == 1 ]]; then
  say "Installing Tailscale"
  command -v tailscale >/dev/null || curl -fsSL https://tailscale.com/install.sh | sh
  echo "Open the login link below and approve this device:"
  tailscale up --ssh --hostname=bike-pi || warn "tailscale up failed — run it again by hand: sudo tailscale up --ssh --hostname=bike-pi"
  echo "Remember: admin console → Machines → bike-pi → Disable key expiry."
fi

# ---------------------------------------------------------------- done
say "Done"
IPS=$(hostname -I 2>/dev/null | awk '{print $1}')
echo "Dashboard:   http://${IPS:-<this-computer-ip>}:8080"
command -v tailscale >/dev/null && tailscale status >/dev/null 2>&1 && echo "Via Tailscale: http://bike-pi:8080"
echo "Status:      curl -s localhost:8080/api/status"
echo "Live log:    journalctl -u bike-dashboard -f"
echo "Settings:    sudo nano $ENV_FILE   then   sudo systemctl restart bike-dashboard"
if [[ $NEEDS_REBOOT == 1 ]]; then
  warn "UART settings changed — reboot once to activate them:  sudo reboot"
fi
