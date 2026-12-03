# Ride tasks, local recording and review (dashboard v8)

This adds three things to the dashboard:

1. **A "📋 Ride tasks" panel** (header button, or the `T` key). It holds a Hebrew checklist of 27 tasks an
   instructor wants to see a newly licensed rider do, in 6 groups:
   - low-speed control
   - junctions, signs and right of way
   - lanes, overtaking and merging
   - out-of-town roads and curves
   - braking and emergencies
   - observation

   It includes the ones you listed: נסיעה איטית במרכז הנתיב, עקיפה מימין, מעבר בין נתיבים, השתלבות לנתיב,
   עצירה בתמרור עצור and מתן זכות קדימה. Each task has an ⓘ with what to watch for. **📖 מדריך** opens the
   full guide in its own tab, printable. For each task it shows the goal, the steps, what the instructor
   checks, where to practise, traffic-rule notes and safety warnings.
2. **Recording on the monitor computer.** **⏺ התחלת הקלטה** records both cameras in the instructor's browser
   and saves them on that computer. Nothing is stored on the bike.
3. **Timestamped marks and a review player.**
   - Ticking a task's checkbox saves the time, speed and position (**＋** adds another time).
   - **📍 סימון**, or the `M` key, saves a free note.
   - The bike's own events (hard braking, jolts, head checks…) are added automatically.
   - After the ride, **▶ צפייה** (review.html) plays both cameras in sync. A click on any mark jumps to it,
     a few seconds before it.

## What changed

All changes are in `static/`. `server.py`, `settings.json` and `mediamtx.yml` are not touched.

| File | |
|---|---|
| `static/index.html` | Changed: a header button, a REC pill, three script/style lines, version `?v=8` |
| `static/app.js` | Changed: one line passes each WebSocket message on to the panel (`bike:ws` event) |
| `static/ride-tasks.js` | New: the task list (edit this to change the tasks) |
| `static/tasks.js`, `static/tasks.css` | New: the panel, the recorder and the marks |
| `static/guide.html` | New: the full guide, opens as a tab |
| `static/review.html` | New: the review player (one self-contained file) |

## Install

In this repository the files are already in place in both `windows-nuc/static/` and
`raspberry-pi-sd/bike-dashboard/static/`.

- **NUC:** `git pull` is all it takes.
- **Pi:** `git pull`, then run `install.sh` again, which copies `static/` to `/opt/bike-dashboard/`.

There's no need to restart the service: static files are read from disk, and `?v=8` makes browsers fetch the
new ones.

## During the ride

1. Open the dashboard and press **📋 Ride tasks**. The panel docks on the right and the video moves over, so
   nothing is covered.
2. Optionally open **פרטי הנסיעה** and enter the rider's and the instructor's names.
3. Press **⏺ התחלת הקלטה**.
4. Each time the rider does a task, tick it. Tick it just after the action; the review starts a few seconds
   earlier.
   - **＋** marks a repeat.
   - Clicking a time chip cycles 👍 / 👎 / no rating.
   - **✕** deletes a mark.
   - Unticking asks whether to remove the last time.
5. **✔ סיום נסיעה ושמירה** stops the recording, saves the ride and clears the list for the next one.

The open ride is also kept in the browser's storage. If the page reloads, the ticks are still there, but the
**recording does not restart by itself**, so press Record again. The browser warns before leaving a page that
is recording.

## Where the recordings go

**In a folder (best):** in Chrome or Edge on a *secure* address, the first Record asks for a folder once
(for example `Videos/Bike rides`). Each ride gets its own sub-folder:

```
Bike rides/
├── review.html                 ← copied here automatically: double-click it to watch, even with the bike off
├── ride-2026-12-03_1405/
│   ├── session.json            ← the marks, times, GPS track (rewritten every few seconds)
│   ├── front_001.mp4  front_002.mp4 …
│   └── rear_001.mp4   rear_002.mp4 …
└── ride-2026-12-05_1730/ …
```

**As downloads (fallback):** on a plain `http://` address, and in Safari or Firefox, browsers don't allow
writing to a folder. Each video part is downloaded to the Downloads folder as soon as it is finished, named
`ride-…_front_001.mp4`. The `ride-…_session.json` downloads at **סיום נסיעה**. Allow "download multiple
files" the first time Chrome asks.

To get folder mode, open the dashboard on a secure address. Any one of these works:

- On the NUC itself: `http://localhost:8080` already counts as secure.
- Over Tailscale with HTTPS:
  1. In the Tailscale admin console, enable MagicDNS and HTTPS certificates (DNS page).
  2. On the bike computer, run `sudo tailscale serve --bg 8080`.
  3. Open `https://bike-pi.<your-tailnet>.ts.net` instead of `http://bike-pi:8080`.

  `serve` is reachable inside your tailnet only. **Never use `tailscale funnel`**: that puts the dashboard,
  which has no login, on the public internet. Live video is unchanged: WebRTC still connects straight to the
  bike.
- In Chrome only, on one computer: `chrome://flags/#unsafely-treat-insecure-origin-as-secure`, add
  `http://bike-pi:8080`, then restart Chrome.

## Panel settings (הגדרות הקלטה)

- **Quality** (bitrate of each camera's recording):

  | Setting | Front | Rear | Disk space, both cameras |
  |---|---|---|---|
  | חסכונית | 2 Mbit/s | 1 Mbit/s | about 1.4 GB/hour |
  | רגילה (default) | 4 Mbit/s | 2 Mbit/s | about 2.7 GB/hour |
  | גבוהה | 8 Mbit/s | 4 Mbit/s | about 5.4 GB/hour |

  The recording can't be better than the picture this computer receives.
- **New file every** 3–30 minutes (default 5). If the browser or computer crashes, at most that part is lost.
  A new part also starts whenever the video reconnects or changes resolution (automatic quality).

## After the ride: review

Open **▶ צפייה** from the panel, or double-click `review.html` in the rides folder. Then load the ride in one
of these ways:

- **📁 &lt;folder&gt;**: the folder the dashboard saves to (only when review.html is opened from the dashboard).
- **📂 פתיחת תיקייה**: a ride folder, or the folder of all rides, then pick the ride.
- **📄 בחירת קבצים**: the `…_session.json` plus that ride's video files, for example from Downloads.
- Drag and drop the folder or the files.

What you get:

- **The marks list.** Click a mark to jump to it. **להתחיל N לפני** sets how many seconds before the tick
  playback starts (default 10). Filters choose tasks, notes and sensor events (**גם קטנים** adds ordinary
  stops, head checks and bumps).
- **Sensor checks.** Under each ticked task, the bike's sensors are compared with what the task needs:

  | Task type | Check |
  |---|---|
  | Stop tasks | did the speed reach 0 (GPS)? |
  | Lane change, merge, overtaking | did the helmet sensor see a shoulder check? |
  | Curves | the largest lean |
  | Braking | the hardest braking in g |

- **Ratings and notes.** 👍/👎 and a note on every mark. **💾 שמירת הערות** writes them back to
  session.json, or downloads a new one when the ride was opened from Downloads.
- **🖨 סיכום להדפסה**: a one-page summary per group with times, ratings, sensor checks and notes. It also
  lists the tasks not done in this ride.
- **Playback.** Both cameras play in sync. A timeline shows the marks and the recorded parts. The speed, lean
  and g at each moment show on the video. The route and marks show on the map (needs internet).
- **Keys:** Space plays or pauses, ←/→ jump 5 s, ↑/↓ go to the previous or next mark.

## Changing the task list

Edit `static/ride-tasks.js`; the comment at the top explains each field. Keep each `id` unique, and don't
rename the id of a task that is already in recorded rides. Each ride stores the list as it was, so old rides
still show correctly.

## Good to know

- **It records what this computer receives.** If 4G drops, the recording has the same gap. The older
  `archive/v2-bike-unit` version recorded on the bike instead, with MediaMTX's own recorder at full quality;
  that could be brought back.
- **Keep the dashboard tab open while recording.** It can be in the background in WebRTC mode. In MJPEG mode
  the picture is copied through a canvas, so keep that tab in front.
- **File format.** Chrome and Edge save `.mp4` (H.264); others save `.webm`. Both play in review.html and in
  VLC.
- **If the browser closed while recording** in folder mode, the unfinished part is left as
  `front_003.mp4.crswap`. Rename it to `front_003.mp4` to keep it. review.html reads its length by itself.
- **Use a normal browser window, not a private one.** Private windows forget the chosen folder.
- **Several viewers can each record.** Each one saves on their own computer.
