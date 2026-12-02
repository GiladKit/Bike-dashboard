# Bike Dashboard on the Windows NUC, watched from anywhere

This folder is the Windows version of `pi/`. It runs on the Intel NUC (NUC11TNHi5, Windows 11)
with the two Arducam USB cameras and the USB GPS plugged straight into it. The dashboard opens
in a browser:

- on the same network, by address;
- **from any network** (4G, a phone hotspot, home, office) through **Tailscale**.

```
 [Arducam front] ─USB─┐                                                ┌─ front + rear video (WebRTC)
 [Arducam rear ] ─USB─┤   NUC (Windows)                                ├─ map, speed, heading
                      ├─ ffmpeg → Quick Sync H.264 → MediaMTX ──┐      ├─ lean, G-meter (with IMU)
 [USB GPS] ─USB(COM3)─┘   server.py :8080 (page, data, events) ─┴─ Wi-Fi / 4G / Tailscale ─→ Mac, any PC
 (ESP32 IMU board: optional, section 7)                                └─ events
```

The GUI (`static/`) looks the same as on the Pi. What changed is how the video travels: see
"Two video modes" below.

## What changed from the Pi version

| Pi (Linux) | NUC (Windows) |
|---|---|
| Cameras through `v4l2`, `/dev/v4l/by-path/...` | Cameras through DirectShow. Each one is saved by its USB-port ID, so front and rear don't swap after a reboot, even though both are called "Arducam USB Camera" |
| MJPEG only, 20–40 Mbit/s per camera, local network | **WebRTC (default)**: the NUC's Intel Quick Sync makes H.264 at 3 + 1.5 Mbit/s, and MediaMTX sends it to the browser. That's light enough for 4G. The MJPEG mode is still there |
| ESP32 on the Pi's UART (`/dev/serial0`, 460800) | Any COM port. Reads a **USB GPS sending NMEA** (this NUC: `COM3`, 4800 baud) and/or the ESP32's JSON. The type and baud rate are detected automatically |
| Lean, G and braking from the ESP32 IMU | With the GPS only: speed, position, heading, stops, **hard braking and emergency stops worked out from GPS speed**. Lean, pitch, the G-meter and bump/jolt/fall events need the IMU (section 7) |
| `install.sh`, systemd service, `/etc/default/bike-dashboard` | `setup.ps1`, `Start Bike Cameras.cmd` on the Desktop, `settings.json` |
| ffmpeg killed by systemd | `server.py` puts ffmpeg and MediaMTX in a Windows job object, so they close with the server and the cameras are never left "busy" |

### Two video modes (`"video_mode"` in `settings.json`)

| | `webrtc` (default) | `mjpeg` |
|---|---|---|
| Works from | same network **and any other network through Tailscale** | same network only |
| Bandwidth per viewer | **about 4.5 Mbit/s** for both cameras (3 front + 1.5 rear, adjustable) | 40–80 Mbit/s for both cameras |
| Picture | 1080p30 H.264 from Intel Quick Sync, one keyframe per second | the camera's own JPEGs, full quality |
| Delay | roughly 0.2 s on the same network, plus the network's own delay over 4G (estimate, not measured yet) | about one frame on the same network |
| NUC CPU | low (Quick Sync does the encoding) | almost none |

Tested on this NUC on 2026-12-01 with both Arducams:
- 30 fps each, at 3.0 and 1.6 Mbit/s, playing over WebRTC through the NUC's Tailscale address;
- about 7 % CPU for both cameras together, because Quick Sync does the encoding.

The test viewer was on the NUC itself, so a viewer on another network is still to be tried.

## 1. Set up the NUC

Python, ffmpeg, aiohttp, pyserial and MediaMTX (in `mediamtx\`) are **already on this NUC**, and
`settings.json` has already been written. On another PC, `setup.ps1` checks each of these and
offers to install what's missing.

1. Plug each camera into its own **blue USB 3 port**. Plug the GPS in.
2. Open PowerShell in this folder (in File Explorer: right-click the folder, then *Open in Terminal*) and run:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\setup.ps1 -Firewall
   ```
   - A picture from each camera opens. Type the number of the **front** camera, then the **rear** one.
   - It finds the GPS port and its baud rate, then writes `settings.json`.
   - `-Firewall` asks once for administrator permission. It adds three rules, open only to
     devices on the same network and to Tailscale:
     - "Bike dashboard": TCP 8080, the page and data;
     - "Bike dashboard video": UDP and TCP 8189, the video, for `mediamtx.exe` only.

     **Without these, other computers get the page but no video.**
   - Firewall rule only, when the cameras are already set:
     ```powershell
     powershell -ExecutionPolicy Bypass -File .\setup.ps1 -NoSetup -Firewall
     ```
3. Start the dashboard: double-click **`Start Bike Cameras.cmd` on the Desktop** (it runs
   `start-dashboard.cmd` from this folder).
   - The window shows the addresses to open, on the same network and from anywhere.
   - Keep that window open while you want to watch, and close it to stop.
   - If the dashboard is already running, the window says so and starts nothing.
4. Check it on the NUC itself: <http://localhost:8080>.

Right now on this NUC, `--setup` chose these, and you can change them by running setup again:

| | |
|---|---|
| FRONT | Arducam on USB instance `6&33286965` (setup picture `camera-1.jpg`) |
| REAR | Arducam on USB instance `7&d2e721e` (setup picture `camera-2.jpg`) |
| Video | 1920x1080, 30 fps, WebRTC, Quick Sync, 3000 / 1500 kbit/s |
| GPS | `COM3` (Prolific PL2303GC), NMEA at 4800 baud, about 1 fix per second |

## 2. Watch from anywhere: Tailscale (one-time setup)

Tailscale puts the NUC and your viewing computers on a private, encrypted network that works
across the internet:

- no router setup or port forwarding;
- it keeps working when the NUC is on a phone hotspot or a 4G modem;
- Tailscale is free for personal use.

**On the NUC** (Tailscale is already installed):
1. In the Start menu, open **Tailscale**. Its icon appears in the taskbar tray, near the clock.
   Click it, choose **Log in**, and sign in in the browser window that opens (with a Google,
   Microsoft, GitHub or Apple account).
2. Click the tray icon again → **Preferences** → turn on **Run unattended**. That keeps the NUC
   connected even when nobody is logged in.
3. On <https://login.tailscale.com/admin/machines>, find the NUC (today it's `lab-orenm2-1`). Click **⋯ → Disable key expiry**, so
   it never asks to log in again.
4. Optional, while you're there: an old machine called `lab-orenm2` (offline since about a
   year) holds the NUC's natural name. That's why Tailscale named this one `lab-orenm2-1`.
   - Remove the old one: **⋯ → Remove**.
   - Then rename the NUC: **⋯ → Edit machine name**, to something easy like `bike-nuc`.
   - The start window always shows the current name.

**On the Mac:**
1. Install **Tailscale** from the Mac App Store or <https://tailscale.com/download>, and log in with
   **the same account**.
2. Open the "From anywhere" address that the start window shows. Today that's:
   ```
   http://lab-orenm2-1:8080        or        http://100.77.74.115:8080
   ```
   Both work from any network, as long as the NUC and the Mac are online and Tailscale is on.
   **Use the name from the start window, not the computer's Windows name:** Tailscale can give
   the NUC a different name, and `lab-orenm2` belongs to an old, offline machine.

**Another computer or phone:** install Tailscale there and log in with the same account.
To let another person watch, share the NUC with them: in the admin console, click
**⋯ → Share** on the NUC.

**Why not a public web link that opens without Tailscale?** The dashboard has no password. A
public link would show both cameras and the rider's live position to anyone who finds or guesses
the address. With Tailscale, only your own devices can open it. A public link is possible
(Tailscale Funnel or Cloudflare Tunnel), but only after adding a login to the dashboard first.

### On the bike: getting the NUC online

The NUC needs internet wherever it is. Use one of these:

- the rider's **phone hotspot**: connect the NUC to it once, and Windows reconnects by itself;
- a **4G USB modem**;
- a small **4G router**.

Tailscale and the dashboard keep running when the network changes. The video reconnects by itself
within a few seconds.

**Data use:** about 4.5 Mbit/s per viewer, which is about **2 GB per hour per viewer**. The NUC
uploads one copy per viewer, so two viewers need twice the upload. On a weak connection, lower
`bitrate_kbps` (section 4), for example to 1500 / 800.

## 3. Watch on the same network (no Tailscale needed)

On the same Wi-Fi as the NUC, open `http://192.168.1.233:8080` (the NUC's address today;
the start window prints the current one).

- Double-click a camera for full screen. Tick **mirror** on the rear view if you want it to read
  like a mirror. 🔇 turns on the alarm sound for emergency stops.
- In Safari, *File → Add to Dock* makes it open like an app.
- **Keep the address fixed:** give the NUC a DHCP reservation in your router, or use Tailscale's
  address (`lab-orenm2-1` / `100.77.74.115`) everywhere.

## 3a. The screen and the ⚙ Settings panel

**Layout.** The front camera is big and the rear camera small, top right. Speed, the G-meter and
the rider sit below the rear camera.
- **⇄** on either picture swaps them.
- *Settings → This screen only → Layout* offers two other layouts: the rear picture inside the
  front picture's corner, or both the same size.
- On a phone, everything stacks.

**Rider.** A rider seen from behind leans with the bike. The scale shows 15–60°, with a red band
from 45°. Orange marks show the highest lean to each side; click "max L / R" to reset them. Lean
needs the IMU (section 7).

**⚙ Settings** (top right). Changes in the first three parts are saved on the NUC and apply to
everyone watching. Press **Apply to the NUC**; the video pauses for 2–5 seconds while it restarts.

| Part | What you can change |
|---|---|
| Live link | Read-only: frames per second, Mbit/s, network round trip, playback buffer and lost packets, per camera |
| Quick choice | **Lowest delay**: 720p, 1.5 / 0.7 Mbit/s, fastest encoder, for weak 4G. **Balanced**: 1080p, 3 / 1.5 Mbit/s. **Best picture**: 1080p, 6 / 3 Mbit/s |
| Video from the NUC | Mode (Internet WebRTC / local MJPEG), resolution, frame rate (30–10 fps), bitrate per camera, how often a full picture is sent, encoder speed vs quality |
| Picture, per camera | Brightness, contrast, colour, **shadows (gamma)** (lifts dark areas, good for the darker front camera), sharpness, and upside down. In WebRTC mode it's made on the NUC, so it's in everyone's picture. In MJPEG mode the browser applies brightness, contrast and colour, and gamma and sharpness are off |
| This screen only | Layout, and **low-delay playback**: plays frames as soon as they arrive (Chrome and Edge; Safari manages this by itself) |

**What lowers delay, biggest first:**
1. A better connection: Wi-Fi or a stronger 4G signal.
2. Lower bitrate and resolution, when the connection is weak. Video that doesn't fit the
   connection waits in a queue.
3. Low-delay playback in Chrome or Edge.
4. The "Fastest" encoder: a few milliseconds less.

Frame rate barely changes the delay, but fewer frames means less data.

## 4. Settings (`settings.json`)

The ⚙ Settings panel writes the video and picture keys for you. For everything else, edit the file,
then restart the dashboard (close the window, double-click the desktop file).
Environment variables with the Pi's names (`CAM_FRONT`, `VIDEO_SIZE`, `SERIAL_PORT`, `PORT`, plus
`VIDEO_MODE` and `ENCODER`) override it.

| Key | Meaning |
|---|---|
| `video_mode` | `webrtc` (default: works over Tailscale/4G) or `mjpeg` (same network only, full JPEG quality) |
| `encoder` | webrtc only: `qsv` (Intel Quick Sync, default), `x264` (on the CPU, for a PC without Quick Sync), or `camera` (the camera's own H.264: no encoding, but no control over bitrate or keyframes) |
| `bitrate_kbps` | webrtc only: `{"front": 3000, "rear": 1500}`. What each viewer downloads. Lower it on weak 4G |
| `auto_quality` | webrtc: `true` (default) lets the NUC step quality down by itself when a viewer's video stops arriving or loses packets, and back up after 60 s of good video. The steps are: your setting → bitrate ×0.6 → 720p ×0.4 → 720p ×0.25 at 20 fps → 640x480 at 15 fps. Each change pauses the video for about 2 s. Settings → "Adapt to the connection" shows the current step and why |
| `rotate_180` | Cameras mounted upside down, turned the right way in the browser: `["rear"]`, `["front", "rear"]` or `[]` |
| `keyframe_s` | webrtc: a full picture every 0.5 / 1 / 2 / 4 s (default 1) |
| `quality` | webrtc: `fast`, `balanced` (default) or `best` encoder effort |
| `picture` | Per camera: `brightness` (−0.3…0.3), `contrast` (0.5…2), `saturation` (0…2), `gamma` (0.5…2.5), `sharpness` (0…1.5) |
| `camera_fps` | What the cameras deliver (30 for the Arducams). `video_fps` below it drops frames on the NUC |
| `cam_front`, `cam_rear` | Camera IDs from `py server.py --list-devices`. Empty = first / second camera found |
| `video_size` | `1920x1080` (default) or `1280x720`. Other sizes the Arducams send at 30 fps: `800x600`, `640x480`, `320x240` |
| `video_fps` | `30` |
| `serial_port` | `COM3`, several as `COM3,COM5`, or `auto` (every USB serial port) |
| `serial_baud` | `4800` for this GPS, `460800` for the ESP32, or `auto` |
| `port` | Web port, `8080` |
| `ffmpeg` | Optional full path to `ffmpeg.exe`, if it isn't on the PATH |

Handy commands:
```powershell
py server.py --list-devices      # cameras with their IDs, COM ports and what each one sends
py server.py --setup             # choose front/rear and find the GPS again
py server.py --sim               # test pictures and a fake ride, no hardware needed
```

## 5. Start by itself (optional)

To start the dashboard hidden every time someone logs in to the NUC, run:
```powershell
powershell -ExecutionPolicy Bypass -File .\setup.ps1 -NoSetup -Autostart
```
It restarts within a minute if it ever stops. For a NUC that runs without a keyboard, also set:

- **Log in automatically:** press Win+R, type `netplwiz`, then untick *Users must enter a user name and password*.
- **Never sleep:** *Settings → System → Power → Screen and sleep → Never* (when plugged in).
- **Power on when the power returns:** in the NUC BIOS (F2 at boot) → *Power → After Power Failure → Power On*.

Undo it with `.\setup.ps1 -NoSetup -RemoveAutostart`. Only one copy can run at a time.

## 6. GPS notes

- The GPS on COM3 sends NMEA (`$GNRMC`, `$GNGGA`, `$GNGSA`) at 4800 baud, about once per second.
  It works as it is. Nothing is ever sent to the GPS.
- It needs a **clear view of the sky**. Indoors it shows "GPS 0 sat". The first fix after a long
  time off can take a few minutes outdoors.
- If the GPS is unplugged and plugged back in, the dashboard picks it up again within a few
  seconds. No restart is needed.
- At 1 fix per second, braking is estimated over a whole second, so only firm braking (above
  0.45 g) gets flagged. The IMU (section 7) measures it properly.

## 7. Motion sensor (lean, pitch, G-meter, bumps)

### WitMotion HWT901B-TTL (connected now)

The HWT901B is on **COM5**, through a CH340 USB-to-TTL adapter.

**Set up on 2026-12-02:**
- It now sends 100 samples per second at 115200 baud. The factory setting was 10 per second at
  9600 baud. The setting is saved in the sensor.
- `settings.json` reads `"serial_port": "COM3,COM5"` with
  `"serial_baud": {"COM3": "4800", "COM5": "115200"}`.

To set up another HWT901B (or the same one after a factory reset), run the command below. It
changes the baud rate first and only then the rate, so a failure can't leave it unreadable.
```powershell
py server.py --imu-setup COM5
```
`py server.py --setup` also offers this when it finds a slow WitMotion sensor.

**How lean is worked out.** The dashboard doesn't use the sensor's own angles. It fuses the
sensor's gyro and accelerometer itself, the same way the ESP32 firmware does.
- **With a GPS fix, while riding:** the reference is the kinematic lean, atan(speed × turn rate / g).
  In a simulated steady 30° corner the dashboard showed **30.0°**.
- **Without GPS:** in a long corner, gravity and the cornering force point straight "down" through
  the bike. The sensor then can't see the lean, and the shown lean fades: **19° → 13° → 8°** after
  3 / 6 / 10 s of a 30° corner.
- **So keep the GPS connected** (COM3) for correct lean angles.

**Mounting** (⚙ Settings → Motion sensor):
1. Fix the sensor firmly to the frame. Avoid flexible mounts: vibration shows up as bumps.
2. Set **X arrow points** and **Z arrow points** to where the arrows printed on the sensor point on
   the bike, then Apply. The default is X forward, Z up.
3. Hold the bike upright (off the side stand), keep it still, and press **Set level now**. This
   corrects a sensor that isn't mounted perfectly flat. On the desk it measured −0.28° roll and 0.08° pitch.
4. Check:
   - leaning the bike to the right shows **R**, and to the left **L**;
   - braking moves the G-meter dot down.

   If one of these is wrong, an arrow direction is wrong.

### ESP32 telemetry board (alternative)

The ESP32 firmware (`esp32/telemetry_hat`) doesn't change. It sends its 50 Hz JSON on its pins
**GPIO27 (TX) / GPIO26 (RX)**, not on its own USB port. To connect it to the NUC:

1. Use a 3.3 V **USB-to-UART adapter** (CP2102, CH340 or FT232). Connect ESP32 GPIO27 → adapter
   RX, ESP32 GPIO26 → adapter TX, and GND → GND.
2. Plug the adapter into the NUC. It shows up as a new COM port.
3. Run `py server.py --setup` again. It finds both ports, for example `"serial_port": "COM3,COM5"`
   with `"serial_baud": "auto"`.

The IMU pill turns green, and lean, pitch, the G-meter and bump/fall events start working.

## 8. Troubleshooting

| Problem | What to check |
|---|---|
| **Another computer gets the page but "NO SIGNAL" on the cameras** (and it works on the NUC itself) | The video port is blocked. Run `.\setup.ps1 -NoSetup -Firewall` once |
| **The page keeps loading on the Mac and never opens** | Wrong name or address. Use exactly the "From anywhere" line from the start window (today `http://lab-orenm2-1:8080` or `http://100.77.74.115:8080`). `lab-orenm2` without `-1` is an old, offline machine in your Tailscale account. Also check that Tailscale is on (connected) on the Mac |
| Can't open it from outside at all | Is Tailscale connected on **both** the NUC and the Mac? Is the NUC online? Is the start window still open? The start window says "Tailscale is not connected" when the NUC isn't logged in |
| Video stutters or freezes over 4G | Keep "Adapt to the connection" on: it lowers the quality by itself. If it still struggles, lower `bitrate_kbps` (for example `{"front": 1500, "rear": 800}`) or set `video_size` to `1280x720`. Use the hotspot with the strongest signal |
| **On 4G the video keeps freezing, the log shows "losing NN% of packets"** | Seen on 2026-12-02: 25–75% loss even at very low bitrates. The cause is the route, not too little bandwidth: from 4G the video goes through a Tailscale relay, which drops bursts of packets. Fixes, in this order: **(1)** leave ⚙ Settings → This screen only → **Video transport** on Automatic: the browser switches to **TCP**, which re-sends lost packets (the camera labels then show "· TCP"); **(2)** use **one** 4G connection, not the USB modem and the iPhone hotspot at the same time (switch Wi-Fi off, or unplug the modem); **(3)** get a direct connection: on the **viewer's** router turn on UPnP/NAT-PMP, or forward UDP port 41641 to the viewing computer. `tailscale status` then shows `direct` instead of `relay`. The iPhone hotspot also gives the NUC IPv6, and a viewer with IPv6 can then usually connect directly |
| **On 4G one camera stays black, on Wi-Fi both work** | Seen on 2026-12-02. The 4G network blocks a direct Tailscale connection (`tailscale netcheck` shows `MappingVariesByDestIP: true`), so the video goes through a Tailscale relay server, and the 4G upload has to carry every viewer's copy. The Linux viewer had **two tabs** open, about 9 Mbit/s at full quality: the rear video didn't fit. The fix: automatic quality steps down (720p at 1.2 + 0.6 Mbit/s worked), and **close dashboard tabs you don't need**. `tailscale status` shows `relay "..."` for a relayed viewer and nothing for a direct one |
| Picture is black, but the pills show 30 fps | The video path works and no light reaches the sensor: lens caps, a covered lens, or a dark scene. If it's black in the Windows Camera app too, another program set the exposure very low |
| `NO SIGNAL` on the NUC too / FRONT `--` | Visit `http://localhost:8080/api/status`: each camera's `error` shows ffmpeg's message. "Could not run graph" or "I/O error" means **another program has the camera**: close the Windows Camera app, Teams/Zoom, or other scripts that start ffmpeg on these cameras. `video.mediamtx` should say `running`: if not, another MediaMTX may be using port 8189 or 8554 |
| Front and rear are swapped | `py server.py --setup` and pick the other number, or swap `cam_front`/`cam_rear` in `settings.json` |
| GPS pill red | The GPS is unplugged, or another program has COM3 open. Run `py server.py --list-devices` |
| IMU pill red | Is the motion sensor's adapter plugged in? `py server.py --list-devices` should list "WitMotion IMU (HWT901B) @ 115200 baud, 100 samples/s". Plugged into another USB socket, the CH340 adapter gets a new COM number (it was COM5, now COM9). The dashboard notices this within a few seconds, finds the sensor on its new port, and saves the port in `settings.json` |
| Lean shows L when the bike leans right | ⚙ Settings → Motion sensor: an arrow direction is wrong (often X is backward). Fix it, Apply, then press Set level now |
| A camera shows NO SIGNAL after cameras were swapped or replaced | Each camera is saved by its USB port. The dashboard now uses any free camera when a saved one is missing (front/rear may then be the wrong way round: press ⇄, or run `py server.py --setup`) |
| Both cameras through one USB hub | Works at 1080p30 for both (tested with this hub, a USB 2.0 hub 214B:7250). If one drops out, put it in its own USB port, or set 1280x720 |
| Map is blank | The map tiles come from the internet: the **viewing** computer needs internet access |
| Anything else | `logs\server.log`, and the events log `logs\events-YYYYMMDD.jsonl` |
