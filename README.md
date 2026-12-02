# Bike Dashboard — dual camera + GPS/IMU telemetry

```
 [IMX291 front] ─USB─┐                                   ┌─ front cam  (MJPEG)
 [IMX291 rear ] ─USB─┤                                   ├─ rear cam   (MJPEG)
                     ├─ Raspberry Pi 4 ── server.py ─HTTP─┤
 [GPS]─UART─┐        │        ▲                          ├─ map, speed, heading
            ├─ ESP32 ─UART────┘                          ├─ lean avatar, G-meter
 [IMU]─I2C──┘   (200 Hz fusion, 50 Hz JSON)              └─ events (WebSocket)
```

| Folder | What |
|---|---|
| `esp32/telemetry_hat/` | ESP32 firmware: IMU at 200 Hz, lean/pitch fusion, peak tracking, GPS parsing, sends 50 Hz JSON to the Pi |
| `pi/server.py` | Pi server: camera pass-through, UART reader, event detector, WebSocket |
| `pi/static/` | Web GUI (open in any browser on the same network) |
| `windows-nuc/` | Same dashboard for a **Windows PC / Intel NUC** with the cameras and a USB GPS plugged into it. Setup guide: [windows-nuc/README-WINDOWS.md](windows-nuc/README-WINDOWS.md) |
| `raspberry-pi-sd/` | The new dashboard (WebRTC, Settings panel, rider view) for a **Raspberry Pi 4**: copy `bike-dashboard/` onto the SD card's bootfs drive and run its `install.sh`. Guide: [raspberry-pi-sd/bike-dashboard/README-PI.md](raspberry-pi-sd/bike-dashboard/README-PI.md). `server.py` is the same file as in `windows-nuc/` |

## Why it's built this way (latency vs. quality)

The IMX291 USB modules output **MJPEG** in hardware. The server forwards those JPEG frames
to the browser **untouched**: no decode and no re-encode. That gives:

* **Latency ≈ 80–150 ms** glass-to-glass on a LAN (one camera frame + network + browser paint)
* **Full sensor quality** at 1080p30, with **~2–5 % CPU** on the Pi
* Slow viewers **skip** frames instead of queueing them, so latency never builds up

The cost is **bandwidth**: about 25–50 Mbit/s per camera at 1080p. Two cameras is fine over
Ethernet or 5 GHz Wi-Fi at close range. If you see stutter over Wi-Fi, set `VIDEO_SIZE=1280x720`,
which roughly halves it. To stream over **cellular or the internet**, switch to H.264 over WebRTC
(see "Next steps").

## 1. Raspberry Pi setup

```bash
sudo apt update
sudo apt install -y ffmpeg python3-aiohttp python3-serial v4l-utils
```

Copy the `pi/` folder to the Pi (for example `/home/pi/bike-dashboard/pi`).

### UART to the ESP32
Wiring: Pi **GPIO14 (TXD, pin 8)** → ESP32 RX (GPIO26), Pi **GPIO15 (RXD, pin 10)** ← ESP32 TX (GPIO27), common GND.

```bash
sudo raspi-config        # Interface Options → Serial Port:
                         #   login shell over serial? → NO
                         #   serial hardware enabled? → YES
```
Add to `/boot/firmware/config.txt` so the fast PL011 UART is used instead of the mini-UART
(the mini-UART is unreliable at 460800 baud):
```
enable_uart=1
dtoverlay=disable-bt
```
Reboot. `/dev/serial0` is now the ESP32 link.

### Cameras: give each one a fixed name
Both cameras are identical, so `/dev/video0` and `/dev/video2` can **swap** after a reboot.
Use the USB-port path instead:
```bash
ls -l /dev/v4l/by-path/
# e.g. platform-fd500000.pcie-pci-0000:01:00.0-usb-0:1.1:1.0-video-index0  -> ../../video0
```
Plug the **front** camera into one port and note its `...video-index0` name. Do the same for the
rear camera. Put both paths in `bike-dashboard.service` (or export `CAM_FRONT` / `CAM_REAR`).
**Use the two blue USB 3 ports.**

Check what the camera supports, and lock the frame rate in the dark:
```bash
v4l2-ctl -d /dev/video0 --list-formats-ext   # confirm MJPG 1920x1080 30fps exists
v4l2-ctl -d /dev/video0 -l                   # list controls
# If fps drops at night, auto-exposure is lengthening the exposure. Disable that:
v4l2-ctl -d /dev/video0 -c exposure_dynamic_framerate=0   # (older kernels: exposure_auto_priority=0)
```

### Run
```bash
cd ~/bike-dashboard/pi
python3 server.py                 # real hardware
python3 server.py --sim           # fake cameras + fake ride — works on a laptop too
```
Open `http://raspberrypi.local:8080` (or the Pi's IP address) on a phone or laptop.
Start at boot: see the comments in `bike-dashboard.service`.

## 2. ESP32 firmware

1. Arduino IDE → Boards Manager → **esp32**. Library Manager → **TinyGPSPlus**.
2. Edit the `PINS` section at the top of `telemetry_hat.ino` to match your PCB.
3. If the IMU chip is rotated on the PCB, or the Pi is mounted sideways on the bike, fix `toBikeFrame()`.
   Check: at rest `az ≈ +1`, pushing the bike forward gives `ax > 0`, and leaning right gives `roll > 0`.
4. Flash it. **Keep the bike still for 2 s after power-up** while the gyro is calibrated.

Packet format (one line every 20 ms; `gps` is included when there is a new fix or every 1 s):
```json
{"t":123456,"imu_ok":1,"roll":12.3,"pitch":-1.0,"yaw_rate":8.2,
 "ax":-0.05,"ay":0.01,"az":1.02,"ax_min":-0.09,"ax_max":0.0,"az_min":0.95,"az_max":1.10,
 "gps":{"fix":1,"lat":32.08,"lon":34.78,"speed":24.5,"course":270.0,"alt":35,"sats":10,"hdop":0.9}}
```
If your IMU or GPS chips are different, only `imuInit()` / `imuRead()` (and `ubloxSetup()`) need
changing. The packet format stays the same, so the Pi side is unaffected.

### Lean angle note
In a turn, the accelerometer can't measure lean: gravity and centripetal force add up along the
bike's own vertical axis, so it reads ~0°. While moving, the firmware therefore corrects the gyro
with the **kinematic lean** `atan(speed × yaw_rate / g)`. When stopped, it uses gravity.

## 3. Events

| Event | Rule (thresholds at top of `server.py`) |
|---|---|
| Bump / Jolt | vertical spike > 0.45 g / > 1.0 g above what the current lean explains |
| Hard brake | deceleration > 0.45 g for > 0.2 s while moving |
| **Emergency stop** | hard brake that reaches standstill within 4 s → red flash + sound |
| Stop | below 3 km/h for 2 s after riding |
| **Possible fall** | lean > 60° for > 1 s |

The ESP32 sends the **min/max** acceleration from all 4 samples in each packet, so a 5 ms
pothole spike is not lost. Every event is also written to `pi/logs/events-YYYYMMDD.jsonl`
with time, speed and GPS position.

## 4. Troubleshooting

* **Video works but `NO SIGNAL`** → `curl localhost:8080/api/status` shows the ffmpeg error per camera.
* **"Device or resource busy" / "No space left on device"** with two cameras → USB bandwidth
  reservation. Try `VIDEO_FPS=25`, `VIDEO_SIZE=1280x720`, or plug one camera into a USB 2 port.
* **Broken/grey image in browser** → rare cameras send MJPEG without Huffman tables. Tell me the
  camera's `ffprobe` output and I'll add a transcode fallback.
* **No telemetry** → `cat /dev/serial0` should print JSON lines; check TX↔RX crossing and baud.
* **Map blank on the bike** → map tiles come from the internet. Use phone hotspot internet, or
  pre-download tiles for offline use (next step below).

## Next steps (ideas)

* **Remote viewing over cellular**: run [MediaMTX](https://github.com/bluenviron/mediamtx) with the Pi's
  hardware H.264 encoder (720p30 per camera) and WebRTC. Latency is ~200 ms at about 1/10 of the bandwidth.
* **Offline map tiles** served from the Pi (MBTiles + a small tile route).
* **Ride recording**: save telemetry at 50 Hz plus the video segments around each event (dash-cam style).
