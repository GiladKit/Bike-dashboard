# The video relay server

The bike uploads each camera **once**, to a small server of yours inside your tailnet. Every viewer away
from the bike watches from that server.

```
 bike (NUC or Pi) ──SRT over 4G, once per camera──► relay server (MediaMTX) ──WebRTC──► viewer 1, viewer 2, …
        │                                                 ▲
        └── telemetry, map, WebRTC handshake ─────────────┘ (the dashboard page still comes from the bike)
```

Why it helps on 4G:

- **The bike's upload no longer grows with the number of viewers.** Two viewers used to cost twice the upload.
- **SRT re-sends lost 4G packets** inside a fixed window (`relay_latency_ms`, 300 ms by default). WebRTC
  from the bike through Tailscale's shared DERP relays lost 25–75% of the packets on 2 December.
- **The carrier's NAT stops mattering.** The bike only connects out, to a server with a public IP and an
  open Tailscale port, so Tailscale can connect them directly instead of through DERP.
- **It stays private.** MediaMTX on the server listens only on its Tailscale address. Devices outside your
  tailnet can't send to it or watch it.

The cost is about 0.3–0.4 s more delay than a perfect direct connection: the SRT window plus one more hop.
Viewers on the bike's own network (Wi-Fi, Ethernet) keep watching the bike directly, with no extra delay.

## What you need

- A Linux server with a public IP: **Ubuntu or Debian, x86-64 or ARM64**.
  - Oracle Cloud's free tier has a Jerusalem region (il-jerusalem-1); its free Ampere VMs are ARM64.
  - Any VPS for a few dollars a month also works.
- About 6 Mbit/s of download on the server per bike, and 3–6 Mbit/s of upload per viewer.

## 1. Install it on the server

Copy `relay-server/setup-relay.sh` to the server and run it. From your Mac, in the repo folder:

```bash
scp relay-server/setup-relay.sh ubuntu@SERVER_PUBLIC_IP:
ssh ubuntu@SERVER_PUBLIC_IP
sudo bash setup-relay.sh
```

(On Oracle the user is `ubuntu`; elsewhere it may be `root` or your own. If the server is already in your
tailnet, `tailscale ssh` and its Tailscale name work too.)

The script:

1. **Installs Tailscale** and joins your tailnet as `bike-relay`. It prints a link: open it and log in with the
   **same account as the bike**.
2. **Makes the server a Tailscale peer relay** on UDP 40000. This helps the bike's other connections too.
3. **Opens the host firewall** for Tailscale only: UDP 41641, UDP 40000, and traffic that arrives through
   the tunnel. Oracle's images block everything else, and they stay blocked.
4. **Installs MediaMTX 1.21.3** (the bike's version, SHA-256 checked). It is set up to receive SRT on
   `<Tailscale IP>:8890` and serve WebRTC on `<Tailscale IP>:8889` and `:8189`.
5. **Adds a `bike-relay` service** that starts at boot and restarts by itself.
6. **Checks everything**, then prints the address to put in the dashboard:

```
THE RELAY IS RUNNING.
On the bike's dashboard: ⚙ Settings -> Video from the NUC -> Relay server: 100.x.y.z
```

You can run it again at any time: it repairs and updates. To remove it: `sudo bash setup-relay.sh --uninstall`.

## 2. Two things only you can do

**Cloud firewall (Oracle).** In the VCN's Security List, add ingress rules:

- source `0.0.0.0/0`, protocol UDP, destination port **41641**
- the same for port **40000**

Other providers usually have no cloud firewall, or one with the same idea.

**Tailscale access rule for the peer relay.** In the admin console, go to **Access controls** and add the
line the script printed to `"grants"`:

```json
{"src": ["autogroup:member"], "dst": ["100.x.y.z"], "app": {"tailscale.com/cap/relay": []}}
```

If your policy is not the default "allow all", it must also let the bike reach the server on UDP 8890 and
TCP 8889. The viewers need UDP/TCP 8189.

## 3. Turn it on in the dashboard

On the bike's dashboard: **⚙ Settings → Video from the NUC → Relay server**, enter the address, then
**Apply to the NUC**. MediaMTX on the bike restarts, so the picture is gone for a few seconds.

Within about 15 seconds:

- **Settings:** under the relay field it says `Now: front ✓ 2.4 Mbit/s, 80 ms · rear ✓ 0.6 Mbit/s, 80 ms`.
- **4G pill:** hovering over it shows the same line.
- **Live link table:** shows **From: relay server** for viewers away from the bike.

On the server, `sudo bash setup-relay.sh --check` lists what it receives:

```
✓ front: receiving from the bike, 2.4 Mbit/s, from 100.70.1.2:51234, 85 ms round trip, 1 watching
```

## How a viewer's picture is chosen

Each screen picks in ⚙ Settings → This screen only → **Video from**:

| Choice | What happens |
|---|---|
| **Automatic** (default) | Away from the bike: the relay, while the relay is receiving that camera. On the bike's own network: the bike. If the relay stops receiving, the next reconnect goes to the bike; once the relay has had the camera for 15 s again, the screen moves back. |
| **The bike directly** | As before the relay: no extra delay, but every viewer costs the bike upload. |
| **The relay server only** | Always the relay, even while it isn't receiving (for testing it). |

## Events and automatic quality

- **Events list:**
  - `Network: the front camera isn't reaching the relay server (…)` when a working camera's video hasn't
    reached the relay for 10 s;
  - `… reaches the relay server again` when it comes back.
- **Automatic quality:** it now also watches the upload to the relay. If SRT packets arrive too late to
  use, or the send buffer grows past the SRT window, it lowers quality as if a viewer's video had
  stopped arriving.

## Settings (`settings.json` on the bike)

| Key | Default | Meaning |
|---|---|---|
| `relay` | `""` | The relay's Tailscale address or name. Empty = no relay. Set from the dashboard. |
| `relay_latency_ms` | `300` | SRT's window for re-sending lost packets. 200 for less delay on a good link, 500 on a rough one. Restart the dashboard after changing it. |

The bike writes the MediaMTX config it really uses to `logs/mediamtx-relay.yml`. That file is
`mediamtx.yml` plus one `forward:` per camera and `udpMaxPayloadSize: 1200`, which makes the SRT packets fit
Tailscale's 1280-byte MTU without being split.

## When it doesn't work

| What you see | Likely cause |
|---|---|
| `isn't reaching the relay server (… connection refused)` | The relay service isn't running, or the address is wrong. Run `--check` on the server. |
| `… i/o timeout` / `no response` | The bike can't reach the server through Tailscale: is the server online in the admin console? Does your access policy allow UDP 8890? |
| Relay receives (`--check` ✓) but a viewer's picture stays black with **From: relay server** | The viewer can't reach the server on 8189: access policy, or the viewer isn't in the tailnet. Choose **The bike directly** meanwhile. |
| `--check`: nothing listening on 100.x…:8890 | MediaMTX didn't start: `journalctl -u bike-relay -n 50` |
| Peer relay: "version too old" | `sudo tailscale update`, then run the script again |
