# Notes for Claude Code (whole repository)

- `windows-nuc/` (Intel NUC, Windows) and `raspberry-pi-sd/bike-dashboard/` (Raspberry Pi 4) run the **same**
  `server.py`, `mediamtx.yml`, `requirements.txt` and `static/`. Change one copy, then run
  `python tools/sync_shared.py nuc-to-pi` (or `pi-to-nuc`). `python tools/sync_shared.py` must report no
  differences before a commit.
- The rules in `raspberry-pi-sd/bike-dashboard/CLAUDE.md` apply to both copies: don't overwrite
  `settings.json`; keep the `IS_WINDOWS` and `IS_PI` code paths working; don't change the Pi's
  `/boot/firmware/config.txt` or `cmdline.txt` without asking; the dashboard has no login, so it stays on the
  local network and Tailscale (never port forwarding, never `tailscale funnel`).
- Never commit `settings.json`, `logs/`, `setup/camera-*.jpg`, MediaMTX binaries or ride recordings
  (`.gitignore` covers them).
- `relay-server/setup-relay.sh` sets up the video relay server (`docs/RELAY.md`). Keep its `MTX_VERSION` and
  SHA-256s the same as in the Pi's `install.sh`, and its config keys valid for that MediaMTX version.
- `archive/` holds old versions for reference only: don't edit them. `hardware/telemetry-hat/` is the HAT.
- Test without hardware: `cd windows-nuc && python3 server.py --sim --port 8081`.
- When `static/app.js`, `style.css` or `tasks.*` change, raise the `?v=N` in `static/index.html` (both copies).
- Tag a new version as `vN-short-name` (see the version table in `README.md`).
