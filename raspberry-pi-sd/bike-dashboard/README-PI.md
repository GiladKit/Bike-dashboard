# Bike dashboard on a Raspberry Pi 4

This is the same dashboard as on the Windows NUC, for a Raspberry Pi 4:
- two USB cameras, GPS and the ESP32 IMU board;
- video over WebRTC through MediaMTX, so it can be watched from any network with Tailscale;
- the same GUI, with the Settings panel, the rider view and the picture controls.

`install.sh` installs and sets up everything: ffmpeg, Python, MediaMTX, Tailscale and the
start-at-boot service, plus optionally an AI toolkit and Claude Code.

> **Status:** written and checked on Windows (the server code is the same file the NUC runs, and
> was tested there). **The install script and the Pi-specific parts (V4L2 cameras, the Pi's
> hardware H.264 encoder) have not run on a real Pi yet.** If a step fails, the message says what
> to run, and `journalctl -u bike-dashboard -n 50` shows the server's errors.

## What you need

| | |
|---|---|
| Raspberry Pi 4 | **4 GB or 8 GB** if you want Claude Code (it needs 4 GB). 2 GB is enough for the dashboard alone |
| microSD card | 32 GB or more, "High Endurance" type: it's written to all the time |
| Power | Official 5 V / 3 A USB-C supply on the bench. On the bike: a 5 V / 3 A or better converter |
| Cooling | A heatsink case or a small fan. Encoding two cameras makes the Pi 4 warm |
| Cameras | The two Arducam USB cameras, one in each **blue USB 3** port |
| GPS / IMU | The USB GPS, plus a motion sensor: the **WitMotion HWT901B** on its USB-TTL adapter (it shows up as `/dev/ttyUSB…`), or the ESP32 telemetry HAT on the Pi's UART (GPIO14/15) |
| Internet | For the install (Wi-Fi or a network cable), and on the bike a phone hotspot or 4G modem |

## 1. Prepare the SD card (on the PC or Mac)

1. Install **Raspberry Pi Imager** (raspberrypi.com/software) and open it.
2. Choose **Raspberry Pi 4**, then **Raspberry Pi OS (64-bit)**.
   - Lite (no desktop) is enough and boots faster. Desktop works too.
   - **Use the 64-bit version**: the AI toolkit and Claude Code need it.
3. Choose the SD card. When asked about OS customisation, choose **Edit settings** and set:
   - **Hostname:** `bike-pi`. Your Tailscale account already has an old, offline `bike-pi`;
     remove it in the Tailscale admin console first, or the new Pi becomes `bike-pi-1`.
   - **Username and password:** your choice. This is the user the dashboard runs as.
   - **Wi-Fi:** name, password, country **IL**.
   - **Services → Enable SSH** (password).
4. Write the card. When Imager finishes, take the card out and put it back in. A drive called
   **bootfs** appears.
5. Copy the whole **`bike-dashboard`** folder (the one this file is in) onto **bootfs**.
6. Eject the card.

## 2. First boot and install (on the Pi)

1. Put the card in the Pi, plug in the cameras and the GPS, then power it on. Give it about two
   minutes the first time.
2. Log in from the Mac's Terminal (or PowerShell on the NUC):
   ```bash
   ssh yourname@bike-pi.local
   ```
3. Run the installer. Add the AI parts if you want them:
   ```bash
   sudo bash /boot/firmware/bike-dashboard/install.sh --ai --claude
   ```

   | Option | Meaning |
   |---|---|
   | *(none)* | The dashboard, MediaMTX, Tailscale and the boot service |
   | `--ai` | AI toolkit: OpenCV, NumPy, ONNX Runtime and LiteRT (TensorFlow Lite) in `/opt/bike-dashboard/ai/venv` |
   | `--claude` | Claude Code, the AI coding assistant, for your user. Then run `cd /opt/bike-dashboard && claude` |
   | `--hostname NAME` | A different Tailscale name |
   | `--no-uart` | Don't switch the Pi's UART to the ESP32 HAT. Keeps Bluetooth on; use it if there's no HAT |
   | `--no-tailscale` | Local network only |
   | `--sim` | Fake cameras and a fake ride, to try it without hardware |

4. What it asks along the way:
   - **Front and rear camera:** it saves a picture from each in `/opt/bike-dashboard/setup/`
     and asks for the number of the front one, then the rear one.
   - **Tailscale:** it prints a link. Open it on the Mac and log in with **the same account**
     as the NUC and the Mac.
   - At the end it prints the dashboard's addresses.
5. If it says so, reboot once (that switches the UART over to the HAT):
   ```bash
   sudo reboot
   ```

The install takes about 5–10 minutes, and 10–20 more with `--ai`.

## 3. Watch it

- Same network: `http://bike-pi.local:8080`
- From anywhere (with Tailscale on the Mac): `http://bike-pi:8080`. If it's `bike-pi-1`, use
  the "From anywhere" name the installer printed.

Everything in the GUI works as on the NUC: ⚙ Settings, layouts, picture controls, events and the map.

## 4. Everyday commands (over SSH)

```bash
systemctl status bike-dashboard              # is it running?
journalctl -u bike-dashboard -f              # live log
sudo systemctl restart bike-dashboard        # restart
curl -s localhost:8080/api/status            # cameras, GPS, MediaMTX at a glance
```
- **Update:** copy the new `bike-dashboard` folder onto bootfs (Pi off, card in the PC), boot
  it, and run the same install command again. Your `settings.json` is kept.
- **Choose cameras or GPS again:**
  ```bash
  sudo systemctl stop bike-dashboard
  cd /opt/bike-dashboard && python3 server.py --setup
  sudo systemctl start bike-dashboard
  ```

## 5. Pi 4 notes

- **Video:** each camera's MJPEG is decoded and then encoded to H.264 by the Pi 4's own encoder
  (`h264_v4l2m2m`). That encoder handles about one 1080p30 stream. So the default is **720p30
  for both cameras** at 2.5 + 1.2 Mbit/s. 1080p for both is likely too much.
- **If the video won't start** (`journalctl` shows `h264_v4l2m2m` errors), in ⚙ Settings or
  `settings.json` try, in this order:
  1. `"encoder": "camera"`: the cameras' own H.264, no encoding at all, but no bitrate control.
  2. `"encoder": "x264"` at `640x480` or `800x600`: CPU encoding.
  3. `"video_mode": "mjpeg"`: same network only.
- **GPS on the HAT vs. USB:** "auto" reads every USB serial port and the Pi's UART (`/dev/serial0`,
  where the ESP32 HAT sends 50 Hz JSON at 460800 baud).
- **WitMotion HWT901B:** found automatically, the same as on the NUC.
  - The one already set up sends 100 samples/s at 115200 baud. A new or factory-reset one starts
    at 10 samples/s. Set it up with (stop the service first):
    ```bash
    python3 server.py --imu-setup /dev/ttyUSB0
    ```
  - Then use ⚙ Settings → Motion sensor to enter how it's mounted, and press **Set level now**.
  - Lean angles in corners are right only with a GPS fix.
- **Power off safely:** `sudo poweroff`, or wire a shutdown button later. Cutting the power
  while it writes can damage the SD card.

## 6. The AI toolkit (`--ai`)

```bash
/opt/bike-dashboard/ai/venv/bin/python /opt/bike-dashboard/ai/check_ai.py
```
This shows what's installed, takes one frame from the running dashboard (front camera), measures
it, and saves it as `ai/last_front.jpg`. With `--model something.onnx` it also runs an ONNX image
model on the frame and prints how long it takes.
- Your own AI scripts can read the cameras the same way: from `rtsp://127.0.0.1:8554/front` (and
  `/rear`), without disturbing the viewers.
- Use the venv's Python, `/opt/bike-dashboard/ai/venv/bin/python`.
- A Pi 4 runs small models (MobileNet, YOLO-nano at 320 px) at a few frames per second. Real-time
  detection would need an accelerator such as a Coral USB or Hailo.

## 7. Claude Code (`--claude`)

After the install, log out and back in. Then:
```bash
cd /opt/bike-dashboard
claude
```
- The first start asks you to log in to your Claude account.
- `CLAUDE.md` in that folder tells Claude what this project is, where the logs are, and what not to touch.
- You can then ask it, over SSH from anywhere, to check logs or change settings.

## 8. Troubleshooting

| Problem | What to check |
|---|---|
| `ssh bike-pi.local` doesn't find it | Wait 2 more minutes. Check the Wi-Fi name and password in Imager. Look in the router for its address |
| A camera shows NO SIGNAL | `curl -s localhost:8080/api/status`: each camera's `error`. `python3 server.py --list-devices` (stop the service first). Use the blue USB 3 ports, one camera per port |
| Video stutters, or the Pi gets hot | Lower the bitrate or frame rate in ⚙ Settings. Add cooling. Check `vcgencmd get_throttled` (anything but `0x0` means power or heat trouble) |
| Mac gets the page but no video | Is Tailscale on, on both? Is the start-up finished? `journalctl -u bike-dashboard` should show "MediaMTX started" |
| No GPS | Indoors there's no fix. `python3 server.py --list-devices` shows each serial port and what it sends |
| The install stops with an error | Read the last red line, fix it (usually internet), and run the same command again: it's safe to repeat |
