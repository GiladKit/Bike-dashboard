# bike-unit — Raspberry Pi: 2 cameras, recording, live view over Tailscale

```
 USB cam FRONT ─┐                         Raspberry Pi 4 (bike-pi)
 USB cam REAR  ─┼─► ffmpeg ► H.264 (Pi hardware encoder) ─► MediaMTX ─┬─► WebRTC live video ─┐
                │                                                     └─► recordings/*.mp4   │
 [HAT later]    │   IMU (SPI) + GPS (UART)  ─► events ─► dashboard :8080 ────────────────────┤
                                                                                             ▼
                                         Tailscale ───►  your Mac, other computers (just a browser)
```

* **Live video** of both cameras, low delay (WebRTC), to **any number of computers** at once.
* **Recording** of both cameras on the Pi, in 10-minute MP4 files; download them from the dashboard.
* **Dashboard**: front camera large and rear camera as picture-in-picture (click it to swap,
  double-click for full screen), REC button, recordings list, Pi health (temperature, power, disk).
* **Sensors** (GPS + IMU) are already in the code but **switched off** until the HAT exists.

Nothing needs to run on the Mac except Tailscale and a web browser.

---

## 1. Set up the Raspberry Pi (one time, ~15 min)

You already have: Raspberry Pi OS on the SD card, SSH working (`ssh giladkitsberg@bike-pi`),
and Tailscale on the Pi and on your Mac.

**a. Plug both USB cameras into the Pi**, ideally the two blue USB 3 ports.

**b. Copy this folder from the Mac to the Pi.** In Mac Terminal:
```bash
scp -r ~/Downloads/bike-unit giladkitsberg@bike-pi:~/
```

**c. Run the installer on the Pi:**
```bash
ssh giladkitsberg@bike-pi
cd ~/bike-unit
sudo bash install.sh
```
It installs the packages and MediaMTX, then lists the cameras and asks which one is **FRONT**
and which is **REAR**. Not sure which is which? Answer anything, open the dashboard, and if
they're swapped run `sudo bash install.sh --cameras` and pick the other way round.

**d. Reboot once** (the installer tells you; it prepares SPI and UART for the future HAT):
```bash
sudo reboot
```
After a minute everything starts by itself — on every boot from now on.

**e. Open the dashboard on your Mac:** **http://bike-pi:8080**
(if the name doesn't work: run `tailscale ip -4` on the Pi and open `http://100.x.x.x:8080`).

> The old `bike-dashboard` service is removed automatically by the installer. You can delete
> the old folder: `rm -rf ~/bike-dashboard`.

## 2. Letting other computers watch

Every viewer needs to reach the Pi through Tailscale:

* **Your own computers:** install Tailscale and sign in with the same account.
* **Other people:** in the Tailscale admin console → **Machines** → `bike-pi` → **Share…**.
  They accept the invite with their own (free) Tailscale account and can see **only** the Pi.

Then they open `http://bike-pi:8080` (or the 100.x address). No password yet — anyone you
share the Pi with can watch and use the REC button.

### How many viewers can 4G carry?
Each viewer receives both cameras: about **2.5 + 1.5 = 4 Mbit/s**. A 4G upload is typically
5–20 Mbit/s and changes as you ride, so plan for **1–3 viewers** at once. Recording happens
on the Pi and doesn't use the 4G link. To fit more viewers, lower `bitrate_kbps` (section 4).

## 3. Using it

| | |
|---|---|
| **REC button** (top right) | starts/stops recording of both cameras. Recording is ON at start-up (set in config) |
| **Recordings tab** | every file with time and size; **download** saves the MP4 (plays in QuickTime/VLC) |
| **System tab** | CPU temperature, power problems, free disk, each camera's fps/bitrate/viewers |
| **Video tiles** | `fps · Mbps · ping · buffer` = what *your* screen receives; 👁 = number of viewers |

Recordings are in `~/bike-unit/recordings/front/` and `.../rear/`. They're deleted after
48 hours, and the oldest are deleted early if free space drops below 3 GB.
Rough size: ~1.8 GB per hour for both cameras together.

## 4. Changing settings

Put your changes in `~/bike-unit/config.local.yaml` (it overrides `config.yaml`), then
`sudo systemctl restart bike-unit`. Examples:

```yaml
cameras:
  front:
    width: 1920          # try 1080p on the front camera
    height: 1080
    bitrate_kbps: 3500
  rear:
    bitrate_kbps: 1000   # less 4G upload per viewer
recording:
  delete_after_hours: 168   # keep a week
  path: /media/usb/recordings   # record to a USB SSD instead of the SD card
```

**Note on 1080p:** the Pi 4's hardware encoder is rated for one 1080p30 stream. Both cameras
at 720p is the safe default. If you set the front to 1080p, check the System tab: if
*encoding* drops below 30 fps, go back to 720p, or set the rear camera to `encoder: sw`
(software encoding on the CPU).

## 5. Checking and troubleshooting

```bash
journalctl -u bike-unit -f                 # live log (Ctrl+C to exit)
sudo systemctl restart bike-unit           # restart everything
curl -s localhost:8080/api/status          # all health numbers as JSON
v4l2-ctl --list-devices                    # are both cameras detected?
vcgencmd get_throttled                     # 0x0 = power and temperature OK
tailscale ping <your-mac-name>             # "direct" = best; "via DERP" = relayed (more delay)
```

| Symptom | Fix |
|---|---|
| Tile says `NO SIGNAL — camera not found` | camera unplugged or moved to another USB port → `sudo bash install.sh --cameras` |
| Tile says `VIDEO SERVER UNREACHABLE` | the Mac can't reach the Pi on ports 8889/8189 → check Tailscale is connected on both |
| Video stutters, fps low in System tab | encoder overloaded → lower resolution; or weak 4G → lower `bitrate_kbps` |
| "under-voltage" in System tab | the power bank / cable can't deliver 5 V 3 A → better cable or power bank |
| Dark video drops to 15 fps at night | camera's auto-exposure; check `v4l2-ctl -d <dev> -l` for an exposure/priority control |
| Want to test the video server alone | open `http://bike-pi:8889/front` — MediaMTX's own player |

## 6. Adding the sensor HAT later

Wiring (all 3.3 V):

| Sensor | Pi pin |
|---|---|
| IMU (ICM-42688-P) on SPI0 | MOSI GPIO10 (19) · MISO GPIO9 (21) · SCLK GPIO11 (23) · CS GPIO8 (24) |
| IMU interrupt (for later) | GPIO25 (22) |
| GPS UART | GPS TX → GPIO15 RXD (10) · GPS RX ← GPIO14 TXD (8) |
| GPS PPS (precise time, later) | GPIO18 (12) |

Then in `config.local.yaml`:
```yaml
sensors:
  imu: { enabled: true }
  gps: { enabled: true }
```
and `sudo systemctl restart bike-unit`. Keep the bike still for 2 s after start-up (gyro
calibration). Check the axes: leaning right must show **R** on the avatar; if not, fix
`axis_map` (e.g. `["y", "-x", "z"]`). The IMU driver is written from the ICM-42688-P datasheet
but **not tested on real hardware yet** — expect some bring-up work.

To see the dashboard with fake ride data meanwhile (real cameras, simulated sensors):
```bash
sudo systemctl stop bike-unit
python3 server.py --sim-sensors      # Ctrl+C to stop, then: sudo systemctl start bike-unit
```

## Files

| File | What |
|---|---|
| `install.sh` | installer (packages, MediaMTX, cameras, boot service) |
| `config.yaml` / `config.local.yaml` | all settings / your overrides |
| `server.py` | main program: starts everything, dashboard + API on port 8080 |
| `video.py` | MediaMTX + camera encoders, restarts them if they crash |
| `sensors/imu.py`, `sensors/gps.py` | IMU driver + lean-angle fusion, GPS (NMEA) — disabled |
| `events.py` | bump / jolt / hard brake / emergency stop / stop / fall detection |
| `static/` | the dashboard (HTML/JS/CSS) |
