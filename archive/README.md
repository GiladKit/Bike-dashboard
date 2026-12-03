# Earlier versions

Kept for reference. They are not maintained; the current system is in `windows-nuc/` and
`raspberry-pi-sd/`. Each one also has a git tag: `git checkout v1-mjpeg` or `git checkout v2-mediamtx`
shows the repository as it was then.

| Folder | Tag | What it was | Why it was replaced |
|---|---|---|---|
| `v1-mjpeg/` | `v1-mjpeg` | Raspberry Pi 4 + ESP32 telemetry board (`esp32/telemetry_hat/`). The cameras' MJPEG frames go to the browser untouched: about 0.1 s delay at full quality. Its guide is `v1-mjpeg/README.md` | 25–50 Mbit/s per camera only works on a local network, not over 4G. The ESP32 was dropped: the Pi reads the sensors itself |
| `v2-bike-unit/` | `v2-mediamtx` | The Pi's hardware H.264 encoder → MediaMTX → WebRTC, a few Mbit/s, so it can be watched over 4G and Tailscale. Also records both cameras on the Pi in 10-minute MP4 files. GPS and IMU drivers in `sensors/`, switched off in `config.yaml`. Its guide is `v2-bike-unit/README.md` | Merged into one `server.py` that runs on both the Windows NUC and the Pi (`v7-nuc-pi`) |
