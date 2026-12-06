# Bike remote-accompaniment dashboard

EE final project. A motorcycle carries two USB cameras (front and rear), GPS, a motion sensor (IMU) and an
optional helmet sensor. An instructor watches the live video, map, speed, lean angle and events (jolts,
hard braking, emergency stops, falls) from any network. They tick driving tasks as the rider does them,
record the ride on their own computer, and review it afterwards.

```
 [front camera] ─USB─┐                                                   ┌─ front + rear video (WebRTC)
 [rear camera ] ─USB─┤   Windows NUC  or  Raspberry Pi 4                 ├─ map, speed, heading
 [USB GPS]     ──────┤   server.py: ffmpeg → H.264 → MediaMTX ──┐        ├─ lean, G-meter, events
 [IMU / HAT]   ──────┤              telemetry + events (WebSocket)┴─ 4G / Wi-Fi / Tailscale ─→ instructor's browser
 [helmet sensor] BT ─┘                                                   └─ ride tasks, recording, review
```

## What's where

| Folder | What | Guide |
|---|---|---|
| `windows-nuc/` | **The current version** for the Intel NUC (Windows 11) | [README-WINDOWS.md](windows-nuc/README-WINDOWS.md) |
| `raspberry-pi-sd/` | **The current version** for a Raspberry Pi 4: copy `bike-dashboard/` to the SD card, or clone this repo on the Pi | [READ-ME-FIRST.txt](raspberry-pi-sd/READ-ME-FIRST.txt), [README-PI.md](raspberry-pi-sd/bike-dashboard/README-PI.md) |
| `docs/` | Ride tasks, recording and review; keeping the video up while riding | [README-RIDE-TASKS.md](docs/README-RIDE-TASKS.md), [STABILITY.md](docs/STABILITY.md), [CONNECTIVITY.md](docs/CONNECTIVITY.md), [RELAY.md](docs/RELAY.md) |
| `relay-server/` | Sets up your own server as the video relay (Ubuntu/Debian, in your tailnet) | [RELAY.md](docs/RELAY.md) |
| `hardware/telemetry-hat/` | The custom HAT: schematic (PDF/PNG), BOM, and the script that draws them | [README.md](hardware/telemetry-hat/README.md) |
| `tools/sync_shared.py` | Keeps the files shared by the NUC and Pi versions identical (see below) | |
| `archive/` | Earlier versions, kept for reference | [README.md](archive/README.md) |
| `Start Bike Cameras.cmd` | Desktop shortcut for the NUC | |

`windows-nuc/` and `raspberry-pi-sd/bike-dashboard/` run the **same** `server.py`, `mediamtx.yml`,
`requirements.txt` and `static/` (the GUI). After changing one copy, run:

```bash
python tools/sync_shared.py nuc-to-pi    # or pi-to-nuc; with no argument it only lists differences
```

## Versions

Each version has a git tag. `git checkout v1-mjpeg` shows the repository as it was then;
`git switch main` brings you back.

| Tag | Date | What |
|---|---|---|
| `v1-mjpeg` | 2026-11-17 | Pi 4 + ESP32 telemetry board. The cameras' MJPEG goes untouched to the browser: lowest delay, but local network only. Now in `archive/v1-mjpeg/` |
| `v2-mediamtx` | 2026-11-22 | "bike-unit": H.264 through MediaMTX and WebRTC, so it can be watched over 4G and Tailscale. GPS and IMU are in the code but switched off. Now in `archive/v2-bike-unit/` |
| `hat-v1` | 2026-11-29 | HAT schematic with a u-blox NEO-M9N GPS and the ICM-20948 IMU |
| `hat-v2` | 2026-11-29 | HAT with the IMU only (1.8 V with a level shifter) and a stacking header. GPS and 4G come from a Waveshare SIM7600E-H HAT on top |
| `v7-nuc-pi` | 2026-12-02 | NUC and Pi versions with one shared `server.py`, adding: WebRTC (WHEP), Settings panel, automatic quality, picture controls, the USB GPS, the WitMotion IMU and the helmet sensor |
| `v8-ride-tasks` | 2026-12-03 | Ride-task checklist (Hebrew), recording on the instructor's computer, review player with jump-to-mark |
| `v9-stability` | 2026-12-06 | Cameras recover by themselves: stall watchdog, finds a camera again under a new USB address, USB restart, launcher restarts the dashboard; camera drop/back events and the reason on NO SIGNAL. See [STABILITY.md](docs/STABILITY.md) |
| `v10-4g-link` | 2026-12-06 | The 4G link on the dashboard (signal, round trip, Tailscale path per viewer), a coverage log, quality reacting to the signal; the rear camera small by default to save upload. See [CONNECTIVITY.md](docs/CONNECTIVITY.md) |
| `v11-cloud-relay` | 2026-12-06 | The video relay server: the bike uploads each camera once over SRT to MediaMTX on your own server in the tailnet, and remote viewers watch from there. `relay-server/setup-relay.sh` installs and checks the server. See [RELAY.md](docs/RELAY.md) |

The versions between v2 and v7 were made before the project was in git. Only their result, v7, was saved.
This history was imported on 2026-12-03 from the saved copies, and each commit carries the date its
version was made.

## Working on it from different computers

**Once per computer**

1. Install git:

   | Computer | How |
   |---|---|
   | Mac | `xcode-select --install`, or [GitHub Desktop](https://desktop.github.com) |
   | Windows | [Git for Windows](https://git-scm.com/download/win) or GitHub Desktop |
   | Raspberry Pi | `sudo apt install git gh` |

2. Clone the repository into an ordinary folder. **Not inside Google Drive, iCloud or Dropbox**: sync tools
   break the hidden `.git` folder.

   ```bash
   git clone https://github.com/<your-user>/bike-dashboard.git
   ```

   The repository is private, so git asks you to sign in:
   - GitHub Desktop does this for you.
   - In a terminal, run `gh auth login` once.
3. `settings.json` is **not** in git, because cameras, ports and choices differ on every machine. Create it
   with `python server.py --setup`, or copy `settings.example.json` to `settings.json`.

**Every time**

```bash
git pull                        # before you start: get what you changed on the other computers
# ... work ...
python tools/sync_shared.py     # NUC and Pi copies still the same?
git add -A
git commit -m "What I changed"
git push                        # when you finish
```

### Running it

**Any computer, no hardware.** Fake cameras and a fake ride; needs Python 3, `pip install -r requirements.txt`
and ffmpeg:

```bash
cd windows-nuc
python3 server.py --sim --port 8081   # Windows: py -3 server.py --sim --port 8081
# then open http://localhost:8081
```

**Windows NUC**

1. Clone the repo, for example to `Desktop\bike-dashboard`.
2. Put `mediamtx.exe` in `windows-nuc\mediamtx\`. It is not in git, because it's a 57 MB program: download
   `mediamtx_v1.21.3_windows_amd64.zip` from the
   [MediaMTX v1.21.3 release](https://github.com/bluenviron/mediamtx/releases/tag/v1.21.3), the same
   version the Pi installer uses.
3. Follow [README-WINDOWS.md](windows-nuc/README-WINDOWS.md).

`Start Bike Cameras.cmd` starts `Desktop\bike-dashboard 2\windows-nuc`. If your clone is somewhere else,
edit the path in it.

**Raspberry Pi**

```bash
git clone https://github.com/<your-user>/bike-dashboard.git ~/bike-dashboard
sudo bash ~/bike-dashboard/raspberry-pi-sd/bike-dashboard/install.sh            # first time
cd ~/bike-dashboard && git pull && sudo bash raspberry-pi-sd/bike-dashboard/install.sh --yes   # to update
```

`install.sh` copies the app to `/opt/bike-dashboard` and keeps the Pi's own `settings.json`.

## Safety

- **Keep this repository private.**
- The dashboard has **no login**. Keep it reachable only on the local network and Tailscale. Never
  port-forward it, and never use `tailscale funnel` (`tailscale serve` is fine: it stays inside your
  tailnet).
- Never commit `settings.json`, `logs/`, the camera snapshots in `setup/`, MediaMTX programs or ride
  recordings. `.gitignore` already leaves them out.
