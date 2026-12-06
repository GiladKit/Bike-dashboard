# The 4G link: what the dashboard shows, and how to make it better (v10)

## What the dashboard shows now

- **The 4G pill** (top bar): the modem's network type, signal power (RSRP) and the bike's round trip to the
  internet, for example `4G · -92 dBm · 48 ms`.
  - Colour: green good, orange fair, red poor or offline.
  - Hover over it for the signal quality (SINR), operator, band, and how each viewer is connected over
    Tailscale: `direct`, `peer relay`, or `Tailscale relay (...)`.
- **Events (📶):**
  - "the bike has no internet connection", and "internet back after N s";
  - a warning when a viewer gets the video through Tailscale's shared relay.
- **Coverage log:** `logs/net-YYYYMMDD.csv` gets a line every 2 s. Each line holds the time, GPS position,
  speed, network type, band, RSRP, RSRQ, SINR, round trip, grade and each viewer's path. Opened in a
  spreadsheet or plotted on a map, it shows where on your training routes the 4G is weak.
- **Ride review:** the recorded rides also store the signal, so review.html shows `4G -95 dBm · 60 ms` next
  to the speed.
- **Automatic quality** reacts to the 4G link as well as to the viewers' reports:
  - while the signal is poor, it doesn't step the quality up;
  - after 8 s of poor signal it steps down one step (at most two), before the picture starts freezing.

**The modem:** the signal is read from the ZTE modem's own web page at `http://192.168.0.1`, the usual ZTE
address. No login is needed on most models. If yours uses another address, set `"modem_url"` in
`settings.json`; `"off"` turns it off. Without a readable modem, the pill shows only the round trip.

### Grades

The two signal readings come from the modem:
- **RSRP** is the signal power, in dBm; closer to 0 is stronger.
- **SINR** is the signal over the noise, in dB; higher is cleaner.

| Grade | When |
|---|---|
| good | RSRP ≥ −95 dBm, SINR ≥ 10 dB and round trip ≤ 150 ms |
| fair | RSRP −95 to −105, or SINR 0–10, or round trip 150–300 ms |
| poor | RSRP below −105, or SINR below 0, or round trip over 300 ms |
| down | no internet |

## Using the upload well: the rear camera is small now

Upload is the scarce direction on 4G. The rear camera is for awareness, so by default it is now sent at
**360 lines, 15 fps and at most 600 kbit/s**. Before, it was 1080p at 30 fps and 1.5 Mbit/s. That frees
about 0.9 Mbit/s of upload per viewer for the front camera.

To change it: ⚙ Settings → **Rear camera small (360p, 15 fps)**. Untick it for the full-size rear picture.

## The ZTE modem

- **Keep it on USB rather than Wi-Fi.** USB also powers it, and it avoids Wi-Fi interference on the bike.
- **Use only one internet connection at a time.** If the NUC is also on Wi-Fi, two routes confuse it: turn
  the NUC's Wi-Fi off while riding. See the 2 December note in README-WINDOWS.md.
- **Set it to 4G only** in its web page (`http://192.168.0.1` → network settings → network mode), so it
  never drops to 3G, where the upload is far lower.
- **Placement:** mount the modem (or its antenna, if it has an external antenna socket) high and outside any
  metal box, away from the engine. A short USB extension lets the modem sit where the signal is better than
  where the NUC sits.

## Tailscale or your own server?

**Keep Tailscale, and add a small server of your own inside your tailnet.** The two do different jobs.

- **Tailscale does what you'd otherwise have to build:**
  - It makes the private, encrypted network. The dashboard has no login, so it must never be on the open
    internet, and Tailscale gives that protection without adding a login.
  - It decides which devices may connect: yours, and people you share the bike with.
  - It finds a path through home routers and NATs.
- **What a public server alone would need:** replacing Tailscale with one means building all of that
  yourself (login, HTTPS certificates, firewall), and one mistake exposes the cameras and the rider's live
  position.
- **Tailscale's weak spot is exactly your problem.** The 4G carrier blocks direct connections. Tailscale
  then falls back to its shared DERP relays, which are built for availability rather than video
  throughput, and on 2 December they dropped 25–75% of the video packets.
- **The fix:** a server of yours with a public IP, joined to the tailnet, gives Tailscale a fast path that
  doesn't depend on the carrier. It is still private: only tailnet devices can use it.

### Step 1: a peer relay (no code; fixes most of the packet loss)

A Tailscale **peer relay** is one of your own devices that relays traffic over UDP, instead of Tailscale's
shared DERP servers.

1. **Get a small Linux server with a public IP.**
   - Oracle Cloud has a Jerusalem region (il-jerusalem-1), and its free tier may cover a small VM there.
   - Any VPS at a few dollars a month also works.
   - A computer at the university or at home works too, if you can forward one UDP port to it.
2. Install Tailscale on it (`curl -fsSL https://tailscale.com/install.sh | sh`, then `sudo tailscale up`)
   and log in with your account.
3. Turn it into a relay:

   ```bash
   sudo tailscale set --relay-server-port=40000
   ```

4. In the server's cloud firewall (Oracle: the subnet's security list), allow incoming **UDP 40000**. Also
   allow UDP 41641, Tailscale's own port, which helps direct connections.
5. In the Tailscale admin console → **Access controls**, add a grant that allows your devices to use the
   relay. See Tailscale's "Peer Relays" documentation for the exact text; it needs Tailscale 1.86 or newer
   on every device.
6. **Check it:** while the video plays, hover over the dashboard's 4G pill. Viewers should show
   `peer relay` or `direct`, not `Tailscale relay (...)`. `tailscale status` on the viewer's computer shows
   the same.

### Step 2: a cloud video relay (code; the next step)

Today every viewer pulls their own copy of the video from the bike. Two viewers need twice the 4G upload.
With a cloud relay, the bike sends each camera **once** to MediaMTX on your server, and every viewer watches
from the server:

```
 bike ──SRT over 4G, once──► your server (MediaMTX, in your tailnet) ──WebRTC──► viewer 1, viewer 2, …
```

- **Upload stays the same however many people watch.**
- **SRT re-sends lost packets** within a fixed delay window (about 0.2–0.4 s). That handles 4G loss better
  than WebRTC from the bike over a relay.
- **The carrier's NAT stops mattering:** the bike only makes outgoing connections.
- **Viewers watch from a server with a fixed public IP,** so their connections are direct.
- **It stays private:** MediaMTX on the server listens only on its Tailscale address.
- **Cost:** about 0.2–0.4 s more delay than a perfect direct connection. The direct path would stay
  available as an option in ⚙ Settings.

What it involves:
- MediaMTX on the server, the same program the bike runs, with SRT enabled.
- On the bike, `server.py` sends each camera to `srt://<server's Tailscale IP>:8890` instead of the local
  MediaMTX.
- The dashboard page asks the server, not the bike, for the video.

The same server can do steps 1 and 2.

### Later: two carriers

- **Two connections:** pair the ZTE modem with a phone hotspot on a different carrier. Different carriers
  are rarely weak in the same place.
- **Bonding:** with the cloud relay in place, the bike can send over both connections at once (SRTLA
  bonding, as used by the BELABOX live-streaming setup). If one network drops, the picture continues.
