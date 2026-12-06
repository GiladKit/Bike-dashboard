# Keeping the video up while riding (v9)

## What was going wrong

The NUC's log (`windows-nuc/logs/server.log`, 1–2 December) shows the same sequence every time.

1. **The rear camera's stream dies mid-ride:** `Error during demuxing: I/O error`. The camera has dropped
   off USB.
2. **Then the front one goes too, and Windows sees no camera at all:** `Could not enumerate video devices`.
   The GPS on COM3 disappears from Windows in the same way.
3. **When a camera comes back, Windows sometimes gives it a new USB address.** The old version kept asking
   for the old address (`Could not find video device with name [...]`). On 2 December it did that every 8
   seconds for 30 minutes, until setup was run again. That is the "needs a full reboot" case.
4. **Automatic quality read a flapping camera as a weak connection.** It lowered the quality, and lowering
   it restarts *both* streams, so the front went black too.

Points 1 and 2 are **hardware**: power, connectors, cables or interference. Software can't stop a camera
falling off USB, but it can make sure the picture always comes back by itself, quickly, and tell you
why it went. Version 9 does that. The hardware checklist below removes the cause.

## What v9 does by itself

| Problem | What happens now |
|---|---|
| ffmpeg hangs on a half-disconnected camera without exiting | A **watchdog** restarts it after 6 s without a new picture, or 20 s without a first picture |
| The camera comes back under a new USB address | After 2 failed starts it **looks for the camera again**: a free camera of the same model. If that's unambiguous, it also saves the new address in `settings.json` |
| Windows still lists the camera but it won't stream | If the dashboard runs as administrator, it **restarts the camera's USB device**, the same as re-plugging it (at most once per 5 minutes) |
| A camera restarting looked like a bad connection to automatic quality | A camera that restarted in the last 20 s is ignored, so the other camera keeps streaming |
| The dashboard program itself stops | `start-dashboard.cmd` (and the desktop shortcut) **starts it again after 5 s**. The Pi's service already did |
| You couldn't tell what went wrong | **NO SIGNAL** now says why, for example "rear camera: USB connection dropped", or "reconnecting (connection to the bike)" when it's the 4G link |
| | Every drop and recovery is an **event** in the list (📷), with time, speed and place, and it also appears in the ride review |
| Pi only | Events (⚡) when the **supply voltage is too low** or the Pi **overheats**, the two most common causes of USB drops on a Pi |

The camera events are the main diagnostic tool. Look at what happened just before each 📷 in the event
list:

| What comes just before the drop | Likely cause |
|---|---|
| A bump or a jolt | A loose plug or cable |
| Revving the engine | Electrical noise or a power dip |
| Nothing, but always after a similar time | Heat |

## Hardware checklist

Most likely first.

1. **Secure every USB plug.** A USB-A plug held only by friction works loose with engine vibration.
   - Cable-tie each cable to a fixed point a few cm from the plug, so the cable can't lever the plug.
   - Add a dab of hot glue (removable) or a plug retainer clip.
   - Better still: USB cables with screw-locking or latching connectors.
2. **Rear camera cable:** use one good, shielded cable, as short as possible. No chains of extension cables.
   USB 2 is specified to 5 m per cable. For longer runs use an **active** USB extension, or a **powered**
   USB hub near the rear.
3. **Ferrite clamps** on both ends of each camera cable. Route the cables away from the ignition coil and
   spark-plug leads, the regulator/rectifier and the 4G antenna.
4. **Power.** The cameras take their power from the computer's USB ports, and a dip there resets them before
   anything else.
   - Feed the NUC from a supply with headroom: a DC-DC converter from the bike's battery, or a good USB-C PD
     power bank with a cable that can't wiggle.
   - On the Pi, use a 5 V 3 A+ supply. The Pi's four USB ports share 1.2 A, so two cameras, the GPS and the
     4G HAT need a **powered USB hub**.
5. **Mount the computer on rubber dampers** (or in foam), not bolted rigidly to the frame.
6. **Heat:** a closed box in the sun gets hot. Leave vents, or add a small fan.
7. **Windows power saving** (NUC, once): stop Windows switching off USB devices "to save power".

   ```powershell
   cd $HOME\Desktop\bike-dashboard\windows-nuc
   powershell -ExecutionPolicy Bypass -File .\usb-power.ps1
   ```

   It asks for administrator permission. `-Undo` puts the Windows defaults back.

### Test before the next ride

Bike on its stand, dashboard open on the Mac:
1. Wiggle each plug and cable in turn. Note which one makes a 📷 event.
2. Start the engine, then rev it.
3. Tap the computer box and the hub firmly.

Fix whatever makes the picture drop, then ride.

### Optional: automatic USB restart on the NUC

Restarting a stuck camera's USB device needs administrator rights. To get it, right-click
**Start Bike Cameras** → **Run as administrator**. Without that, everything else above still works. The
dashboard stays reachable only on the local network and Tailscale, as before.

## What to send for a diagnosis

After a ride with drops:
- **NUC:** `windows-nuc\logs\server.log` and `windows-nuc\logs\events-YYYYMMDD.jsonl`.
- **Pi:** run `journalctl -u bike-dashboard --since today > ride.log` and send `ride.log`.
