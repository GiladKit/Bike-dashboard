#!/usr/bin/env bash
# =============================================================================
# install.sh - set up the bike dashboard on a Raspberry Pi 4
#              (64-bit Raspberry Pi OS; also works on other Debian/Ubuntu PCs)
#
# Copy this folder to the SD card's "bootfs" drive, boot the Pi, log in, then:
#
#   sudo bash /boot/firmware/bike-dashboard/install.sh                 # the dashboard + Tailscale
#   sudo bash /boot/firmware/bike-dashboard/install.sh --ai --claude   # + AI toolkit + Claude Code
#
# Options:
#   --ai              Python AI/vision toolkit: OpenCV, NumPy, ONNX Runtime, LiteRT (64-bit OS only)
#   --claude          Claude Code, the AI coding assistant, for this user (64-bit, 4 GB RAM or more)
#   --hostname NAME   Tailscale name for this Pi (default: the Pi's own hostname)
#   --no-tailscale    don't install Tailscale (local network only)
#   --no-uart         don't enable the Pi's UART for the ESP32 telemetry HAT (keeps Bluetooth on)
#   --no-service      don't create the start-at-boot service
#   --sim             run with fake cameras and a fake ride (for testing without hardware)
#   --yes             don't ask questions (use defaults)
#
# What it does:
#   1. Installs ffmpeg, Python 3 + aiohttp + pyserial, V4L2 tools (apt)
#   2. Copies the app to /opt/bike-dashboard (your settings.json is kept on re-runs)
#   3. Downloads MediaMTX (pinned version, SHA-256 checked) for WebRTC video
#   4. Gives your user access to the cameras and serial ports
#   5. On a Pi: enables the UART to the ESP32 HAT (needs one reboot)
#   6. Lets you pick the FRONT and REAR camera (by USB port) and finds the GPS
#   7. Installs Tailscale and logs this Pi in (watch from any network)
#   8. Creates a systemd service so the dashboard starts on every boot
#   9. Optional: AI toolkit, Claude Code
# Re-running it is safe; it is also how you update (copy the new folder, run it again).
# =============================================================================
set -euo pipefail

MTX_VERSION="1.21.3"
# SHA-256 of the MediaMTX v1.21.3 release files (from the release's checksums.sha256)
declare -A MTX_SHA256=(
  [linux_arm64]="27f038237cb5f77a724f6afc58eca2798f2bc4edf9989895631a80eeb41a4fe2"
  [linux_armv7]="134b53bf5b26583d02e1c27fc256d587cf3482e80c9e3b49083595e19a096284"
  [linux_armv6]="cbacd828dd7c8bb67954eee2b0b5590b1f1f6994faa6fcd86a3cf0ba50213095"
  [linux_amd64]="0a2ea7eba96023631efa1bea7804823a9145b043b6646a8a05798d4ac24ed635"
)

AI=0; CLAUDE=0; TAILSCALE=1; UART=1; SERVICE=1; SIM=0; YES=0; TS_HOSTNAME=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --ai) AI=1 ;;
    --claude) CLAUDE=1 ;;
    --hostname) TS_HOSTNAME="${2:-}"; if [[ $# -gt 1 ]]; then shift; fi ;;
    --no-tailscale) TAILSCALE=0 ;;
    --no-uart) UART=0 ;;
    --no-service) SERVICE=0 ;;
    --sim) SIM=1 ;;
    --yes|-y) YES=1 ;;
    -h|--help) sed -n '2,33p' "$0"; exit 0 ;;
    *) echo "Unknown option: $1 (see --help)"; exit 1 ;;
  esac
  shift
done

say()  { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m[!] %s\033[0m\n' "$*"; }
die()  { printf '\033[1;31m[x] %s\033[0m\n' "$*"; exit 1; }
ask()  { # ask "question" default -> echoes the answer
  local a=""
  if [[ $YES == 0 && -t 0 ]]; then read -rp "$1 [$2]: " a || true; fi
  echo "${a:-$2}"
}

[[ $EUID -eq 0 ]] || die "Run it with sudo:  sudo bash $0 $*"
command -v apt-get >/dev/null || die "This script needs Raspberry Pi OS, Debian or Ubuntu (apt)."

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR=/opt/bike-dashboard
RUN_USER="${SUDO_USER:-$(logname 2>/dev/null || echo root)}"
RUN_HOME="$(getent passwd "$RUN_USER" | cut -d: -f6)"
SERVICE_FILE=/etc/systemd/system/bike-dashboard.service
NEEDS_REBOOT=0
[[ -f "$SRC_DIR/server.py" ]] || die "server.py not found next to install.sh ($SRC_DIR)"
[[ "$RUN_USER" != root ]] || warn "Running for the root user. Better: log in as your normal user and use sudo."

MODEL="$(tr -d '\0' </proc/device-tree/model 2>/dev/null || echo 'not a Raspberry Pi')"
IS_PI=0
if [[ "$MODEL" == *"Raspberry Pi"* ]]; then IS_PI=1; fi
. /etc/os-release
DEB_ARCH="$(dpkg --print-architecture)"
case "$DEB_ARCH" in
  arm64) MTX_ARCH=linux_arm64 ;;
  amd64) MTX_ARCH=linux_amd64 ;;
  armhf) if [[ "$(uname -m)" == armv6* ]]; then MTX_ARCH=linux_armv6; else MTX_ARCH=linux_armv7; fi ;;
  *) die "Unsupported architecture: $DEB_ARCH" ;;
esac

echo "Bike dashboard installer"
echo "  Device : $MODEL"
echo "  System : ${PRETTY_NAME:-?} ($DEB_ARCH)"
echo "  User   : $RUN_USER"
echo "  App    : $SRC_DIR  ->  $APP_DIR"
echo "  Extras : tailscale=$TAILSCALE uart=$UART service=$SERVICE ai=$AI claude=$CLAUDE sim=$SIM"
if [[ "$DEB_ARCH" != arm64 && "$DEB_ARCH" != amd64 ]]; then
  warn "This is a 32-bit system. The dashboard works, but --ai and --claude need the 64-bit Raspberry Pi OS."
  AI=0; CLAUDE=0
fi
if [[ $IS_PI == 1 && "$MODEL" == *"Raspberry Pi 5"* ]]; then
  warn "A Pi 5 has no H.264 hardware encoder: the dashboard will use the CPU (x264) at 720p."
fi

# ---------------------------------------------------------------- 1. packages
say "Installing packages (ffmpeg, Python, camera tools)"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq ffmpeg python3 python3-aiohttp python3-serial v4l-utils curl ca-certificates tar >/dev/null
python3 -c "import aiohttp, serial; print('  Python', __import__('sys').version.split()[0], '- aiohttp', aiohttp.__version__, '- pyserial', serial.__version__)"
if ffmpeg -hide_banner -encoders 2>/dev/null | grep -q h264_v4l2m2m; then
  echo "  ffmpeg has the hardware H.264 encoder (h264_v4l2m2m)"
else
  warn "ffmpeg has no h264_v4l2m2m encoder here; the dashboard will fall back to x264 (CPU)."
fi

# ---------------------------------------------------------------- 2. app files
say "Copying the app to $APP_DIR"
mkdir -p "$APP_DIR"
if [[ "$SRC_DIR" != "$APP_DIR" ]]; then
  for f in server.py mediamtx.yml requirements.txt settings.example.json README-PI.md CLAUDE.md; do
    if [[ -f "$SRC_DIR/$f" ]]; then cp -f "$SRC_DIR/$f" "$APP_DIR/"; fi
  done
  for d in static ai esp32; do
    if [[ -d "$SRC_DIR/$d" ]]; then
      if [[ -d "$APP_DIR/$d/venv" ]]; then mv "$APP_DIR/$d/venv" "$APP_DIR/.venv-keep"; fi   # keep the AI venv
      rm -rf "${APP_DIR:?}/$d"
      cp -r "$SRC_DIR/$d" "$APP_DIR/"
      if [[ -d "$APP_DIR/.venv-keep" ]]; then mv "$APP_DIR/.venv-keep" "$APP_DIR/$d/venv"; fi
    fi
  done
  # a settings.json next to install.sh (e.g. prepared on a PC) is used only if the Pi has none yet
  if [[ -f "$SRC_DIR/settings.json" && ! -f "$APP_DIR/settings.json" ]]; then cp "$SRC_DIR/settings.json" "$APP_DIR/"; fi
fi
mkdir -p "$APP_DIR/logs" "$APP_DIR/mediamtx"
sed -i 's/\r$//' "$APP_DIR/server.py" "$APP_DIR/mediamtx.yml"     # in case an editor added Windows line ends
chown -R "$RUN_USER":"$RUN_USER" "$APP_DIR"                       # the service and setup run as this user

# ---------------------------------------------------------------- 3. MediaMTX
say "MediaMTX $MTX_VERSION (WebRTC video server)"
MTX_BIN="$APP_DIR/mediamtx/mediamtx"
if [[ -x "$MTX_BIN" ]] && "$MTX_BIN" --version 2>/dev/null | grep -q "v$MTX_VERSION"; then
  echo "  already installed"
else
  TARBALL="mediamtx_v${MTX_VERSION}_${MTX_ARCH}.tar.gz"
  TMP="$(mktemp -d)"
  if [[ -f "$SRC_DIR/$TARBALL" ]]; then
    cp "$SRC_DIR/$TARBALL" "$TMP/"                                   # offline: tarball shipped next to us
  else
    curl -fsSL --retry 3 -o "$TMP/$TARBALL" \
      "https://github.com/bluenviron/mediamtx/releases/download/v${MTX_VERSION}/${TARBALL}" \
      || die "Could not download MediaMTX (no internet?). Connect the Pi to the internet and run this again."
  fi
  echo "${MTX_SHA256[$MTX_ARCH]}  $TMP/$TARBALL" | sha256sum -c --quiet - \
    || die "MediaMTX download is corrupt (SHA-256 mismatch). Run the script again."
  tar -xzf "$TMP/$TARBALL" -C "$TMP" mediamtx LICENSE
  install -m 0755 "$TMP/mediamtx" "$MTX_BIN"
  install -m 0644 "$TMP/LICENSE" "$APP_DIR/mediamtx/LICENSE"
  rm -rf "$TMP"
  echo "  installed: $("$MTX_BIN" --version)"
fi

# ---------------------------------------------------------------- 4. permissions
if [[ "$RUN_USER" != root ]]; then
  say "Giving $RUN_USER access to cameras (video) and serial ports (dialout)"
  usermod -aG video,dialout "$RUN_USER"
fi

# ---------------------------------------------------------------- 5. UART for the ESP32 HAT (Pi only)
if [[ $IS_PI == 1 && $UART == 1 && $SIM == 0 ]]; then
  say "Enabling the UART to the ESP32 HAT (GPIO14/15 -> /dev/serial0, 460800 baud)"
  CONFIG=/boot/firmware/config.txt; [[ -f $CONFIG ]] || CONFIG=/boot/config.txt
  CMDLINE=/boot/firmware/cmdline.txt; [[ -f $CMDLINE ]] || CMDLINE=/boot/cmdline.txt
  for line in "enable_uart=1" "dtoverlay=disable-bt"; do
    if ! grep -qx "$line" "$CONFIG"; then
      printf '\n# bike-dashboard: fast UART to the ESP32 telemetry HAT\n%s\n' "$line" >> "$CONFIG"
      echo "  added '$line' to $CONFIG"; NEEDS_REBOOT=1
    fi
  done
  if grep -qE 'console=(serial0|ttyAMA0|ttyS0),[0-9]+' "$CMDLINE"; then
    cp "$CMDLINE" "$CMDLINE.bak"
    sed -i -E 's/console=(serial0|ttyAMA0|ttyS0),[0-9]+ ?//g' "$CMDLINE"
    echo "  removed the serial login console from $CMDLINE (backup: $CMDLINE.bak)"; NEEDS_REBOOT=1
  fi
  systemctl disable --now hciuart 2>/dev/null || true
  systemctl disable --now serial-getty@ttyAMA0.service 2>/dev/null || true
  echo "  (Bluetooth is off now. Use --no-uart if you need it and don't use the HAT.)"
fi

# ---------------------------------------------------------------- 6. cameras + GPS -> settings.json
if [[ $SIM == 0 ]]; then
  systemctl stop bike-dashboard 2>/dev/null || true                # it would hold the cameras
  say "Choosing FRONT and REAR camera, finding the GPS"
  if [[ -f "$APP_DIR/settings.json" ]]; then
    redo="$(ask "settings.json exists. Choose cameras and GPS again? (y/n)" n)"
  else
    redo=y
  fi
  if [[ "$redo" == [yY]* ]]; then
    SETUP_ARGS=(--setup)
    if [[ $YES == 1 || ! -t 0 ]]; then SETUP_ARGS+=(--yes); fi
    # sudo -u loads the user's groups fresh, so the video/dialout groups added above already count
    (cd "$APP_DIR" && sudo -u "$RUN_USER" python3 server.py "${SETUP_ARGS[@]}") \
      || warn "Camera/GPS setup did not finish. Run it later:  cd $APP_DIR && python3 server.py --setup"
    if [[ -d "$APP_DIR/setup" ]]; then echo "  Pictures from each camera: $APP_DIR/setup/camera-N.jpg"; fi
  fi
fi

# ---------------------------------------------------------------- 7. Tailscale
if [[ $TAILSCALE == 1 ]]; then
  say "Tailscale (watch the dashboard from any network)"
  if ! command -v tailscale >/dev/null; then
    curl -fsSL https://tailscale.com/install.sh | sh || warn "Tailscale install failed; run this script again later."
  fi
  if command -v tailscale >/dev/null; then
    systemctl enable --now tailscaled >/dev/null 2>&1 || true
    if tailscale status >/dev/null 2>&1; then
      echo "  already logged in"
    else
      TS_ARGS=()
      if [[ -n "$TS_HOSTNAME" ]]; then TS_ARGS+=(--hostname="$TS_HOSTNAME"); fi
      echo "  Open the link below in a browser and log in with the SAME account as the NUC and the Mac."
      tailscale up "${TS_ARGS[@]}" || warn "Not logged in yet. Later run:  sudo tailscale up"
    fi
    echo "  Tip: in https://login.tailscale.com/admin/machines click ... -> Disable key expiry for this Pi."
  fi
fi

# ---------------------------------------------------------------- 8. service
if [[ $SERVICE == 1 ]]; then
  say "Creating the start-at-boot service (bike-dashboard)"
  EXTRA=""
  if [[ $SIM == 1 ]]; then EXTRA=" --sim"; fi
  cat > "$SERVICE_FILE" <<EOF
[Unit]
Description=Bike dashboard (two cameras + GPS/IMU, web GUI on port 8080)
After=network-online.target tailscaled.service
Wants=network-online.target

[Service]
User=$RUN_USER
SupplementaryGroups=video dialout
WorkingDirectory=$APP_DIR
Environment=PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3 $APP_DIR/server.py$EXTRA
Restart=always
RestartSec=2
KillMode=control-group
TimeoutStopSec=10

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  systemctl enable bike-dashboard >/dev/null 2>&1
  systemctl restart bike-dashboard
  sleep 4
  if systemctl is-active --quiet bike-dashboard; then echo "  running"
  else warn "The service did not start. See:  journalctl -u bike-dashboard -n 50"; fi
fi

# ---------------------------------------------------------------- 9a. AI toolkit
if [[ $AI == 1 ]]; then
  say "AI toolkit (OpenCV, NumPy, ONNX Runtime, LiteRT) in $APP_DIR/ai/venv"
  apt-get install -y -qq python3-venv python3-pip python3-numpy python3-opencv python3-pil >/dev/null
  sudo -u "$RUN_USER" python3 -m venv --system-site-packages "$APP_DIR/ai/venv"
  PIP="$APP_DIR/ai/venv/bin/pip"
  sudo -u "$RUN_USER" "$PIP" install -q --upgrade pip || true
  for pkg in onnxruntime ai-edge-litert; do           # each one is optional: a missing wheel is not fatal
    if sudo -u "$RUN_USER" "$PIP" install -q "$pkg"; then echo "  $pkg installed"
    else warn "$pkg is not available for this Python version yet; skipped."; fi
  done
  sudo -u "$RUN_USER" "$APP_DIR/ai/venv/bin/python" "$APP_DIR/ai/check_ai.py" --no-camera || true
  echo "  Use it with:  $APP_DIR/ai/venv/bin/python your_script.py   (example: $APP_DIR/ai/check_ai.py)"
fi

# ---------------------------------------------------------------- 9b. Claude Code
if [[ $CLAUDE == 1 ]]; then
  say "Claude Code (AI coding assistant) for $RUN_USER"
  MEM_MB=$(( $(awk '/MemTotal/ {print $2}' /proc/meminfo) / 1024 ))
  if (( MEM_MB < 3500 )); then
    warn "This Pi has ${MEM_MB} MB RAM; Claude Code asks for 4 GB or more. It may be slow or fail."
  fi
  if sudo -u "$RUN_USER" -H bash -c 'curl -fsSL https://claude.ai/install.sh | bash'; then
    if ! grep -q '.local/bin' "$RUN_HOME/.bashrc" 2>/dev/null; then
      echo 'export PATH="$HOME/.local/bin:$PATH"' >> "$RUN_HOME/.bashrc"
      chown "$RUN_USER":"$RUN_USER" "$RUN_HOME/.bashrc"
    fi
    echo "  Installed. Log out and in again (or: source ~/.bashrc), then:  cd $APP_DIR && claude"
    echo "  The first start asks you to log in to your Claude account. $APP_DIR/CLAUDE.md tells it about this project."
  else
    warn "Claude Code install failed (internet?). Try later:  curl -fsSL https://claude.ai/install.sh | bash"
  fi
fi

# ---------------------------------------------------------------- firewall (only if one is active)
if command -v ufw >/dev/null && ufw status | grep -q "Status: active"; then
  ufw allow 8080/tcp >/dev/null; ufw allow 8189 >/dev/null
  echo "ufw: opened 8080/tcp (dashboard) and 8189 (video)"
fi

# ---------------------------------------------------------------- done
say "Done"
for ip in $(hostname -I 2>/dev/null); do
  if [[ "$ip" == *:* || "$ip" == 100.* ]]; then continue; fi     # skip IPv6 and Tailscale here
  echo "  Same network:   http://$ip:8080   (or http://$(hostname).local:8080)"
done
if command -v tailscale >/dev/null && tailscale status >/dev/null 2>&1; then
  TS_NAME="$(tailscale status --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"].split(".")[0])' 2>/dev/null || true)"
  TS_IP="$(tailscale ip -4 2>/dev/null | head -n1 || true)"
  echo "  From anywhere:  http://${TS_NAME:-?}:8080   or   http://${TS_IP:-?}:8080   (Tailscale on the viewing computer)"
fi
echo "  Status:         curl -s localhost:8080/api/status"
echo "  Live log:       journalctl -u bike-dashboard -f"
echo "  Restart:        sudo systemctl restart bike-dashboard"
echo "  Settings:       the Settings button in the dashboard, or $APP_DIR/settings.json"
if [[ $NEEDS_REBOOT == 1 ]]; then
  warn "UART settings changed: reboot once to activate them:  sudo reboot"
fi
