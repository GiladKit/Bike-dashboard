# Bike dashboard on a Raspberry Pi 4 - notes for Claude Code

This Pi rides on a motorcycle. It streams two USB cameras plus GPS/IMU telemetry to a web
dashboard that a guide watches live from another computer, usually over Tailscale.

## Files (installed in /opt/bike-dashboard)
- `server.py`: the whole server (aiohttp). The same file also runs on the Windows NUC, so keep
  both code paths working (`IS_WINDOWS`, `IS_PI`).
  - Cameras: one ffmpeg per camera.
  - Telemetry: serial (NMEA GPS and/or the ESP32 HAT's 50 Hz JSON), plus event detection.
  - Web: `/ws` WebSocket, `/api/status`, `/api/settings`, and the WHEP proxy (`/whep/<cam>`) to MediaMTX.
- `static/`: the GUI (index.html, app.js, style.css). No build step.
- `mediamtx.yml` + `mediamtx/mediamtx`: WebRTC video. server.py starts MediaMTX itself.
- `settings.json`: the user's settings (camera IDs, video, GPS port). The GUI's Settings panel
  writes it. **Don't overwrite it.**
- `ai/`: AI toolkit (`ai/venv`, made with `--system-site-packages`), `ai/check_ai.py` example.
- `esp32/telemetry_hat/`: ESP32 firmware (IMU + GPS -> JSON over the UART at 460800 baud).

## Video modes ("video_mode")
- `webrtc` (default): camera MJPEG -> ffmpeg -> H.264 on the Pi 4 hardware encoder
  (`h264_v4l2m2m`, 720p for both cameras) -> RTSP 127.0.0.1:8554/{front,rear} -> MediaMTX -> WebRTC
  on UDP/TCP 8189.
- `mjpeg`: the camera's JPEG frames passed through. Same network only.

## Run and inspect
```bash
sudo systemctl status bike-dashboard
journalctl -u bike-dashboard -f
curl -s localhost:8080/api/status | python3 -m json.tool
sudo systemctl restart bike-dashboard
python3 server.py --list-devices      # stop the service first: the cameras can only be opened once
python3 server.py --sim --port 8081   # fake cameras and ride, for trying changes
```
The service runs as the normal user, from /opt/bike-dashboard, and restarts on failure.

## Care
- Don't change /boot/firmware/config.txt or cmdline.txt without asking: the UART to the ESP32
  is set up there, and a mistake can stop the Pi booting.
- The cameras are exclusive: stop the service before testing ffmpeg on /dev/video*.
- This dashboard has no login. It must stay reachable only on the local network and Tailscale,
  never port-forwarded to the internet.
