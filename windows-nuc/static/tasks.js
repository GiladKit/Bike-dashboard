"use strict";
// ============================== RIDE TASKS + LOCAL RECORDING ==============================
// The "Ride tasks" panel (button in the header, or the T key):
//   - the instructor ticks a task when the rider does it: the time, speed and place are saved with it
//   - "Record" saves both camera pictures on THIS computer (the monitor), as video files
//   - the bike's own events (hard braking, jolts, head checks...) are added to the ride automatically
//   - after the ride, review.html plays the videos and jumps straight to each ticked task
// Needs: ride-tasks.js (the task list) loaded before this file, and app.js, which passes every
// WebSocket message on as a "bike:ws" window event. Nothing here talks to the bike's server except
// GET /static/review.html (copied next to the recordings so they can be watched offline).
(() => {
  const $id = (id) => document.getElementById(id);
  const CAMS = ["front", "rear"];
  const CAM_HE = { front: "קדמית", rear: "אחורית" };
  const LS_SESSION = "bike-ride-session";
  const LS_PREFS = "bike-ride-prefs";
  const QUALITY = {               // recording bitrate, kbit/s per camera
    saver: { front: 2000, rear: 1000, label: "חסכונית" },
    normal: { front: 4000, rear: 2000, label: "רגילה" },
    high: { front: 8000, rear: 4000, label: "גבוהה" },
  };
  const FS_OK = typeof window.showDirectoryPicker === "function";    // Chrome/Edge, on https or localhost
  const REC_OK = typeof window.MediaRecorder === "function";
  const CATALOG = (typeof RIDE_TASKS !== "undefined" && RIDE_TASKS.categories) || [];
  const TASK = {};
  for (const c of CATALOG) for (const t of c.tasks) TASK[t.id] = { ...t, cat: c.id };

  const readLS = (k) => { try { return JSON.parse(localStorage.getItem(k)); } catch { return null; } };
  const writeLS = (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); return true; } catch { return false; } };
  const prefs = Object.assign({ open: false, quality: "normal", segMin: 5, collapsed: {} }, readLS(LS_PREFS) || {});
  const savePrefs = () => writeLS(LS_PREFS, prefs);

  const pad = (n, w = 2) => String(n).padStart(w, "0");
  const clock = (t) => { const d = new Date(t); return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`; };
  const dur = (ms) => { const s = Math.max(0, Math.floor(ms / 1000));
    return `${pad(Math.floor(s / 3600))}:${pad(Math.floor(s / 60) % 60)}:${pad(s % 60)}`; };
  const uid = () => Math.random().toString(36).slice(2, 10);
  const rideId = (t) => { const d = new Date(t);
    return `ride-${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}_${pad(d.getHours())}${pad(d.getMinutes())}`; };
  const el = (tag, attrs = {}, ...kids) => {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === "class") e.className = v; else if (k === "text") e.textContent = v;
      else if (k.startsWith("on")) e[k] = v; else if (v !== false && v != null) e.setAttribute(k, v === true ? "" : v);
    }
    for (const k of kids) if (k != null) e.append(k);
    return e;
  };

  // ============================== THE RIDE (session) ==============================
  // Kept in localStorage all the time (a reload or a crash loses nothing), and written as session.json
  // next to the videos. review.html reads it.
  let S = readLS(LS_SESSION);
  if (S && (S.ended || S.version !== 1)) S = null;

  function newSession() {
    const now = Date.now();
    S = {
      app: "bike-dashboard ride tasks", version: 1, id: rideId(now), started: now, ended: null,
      rider: "", instructor: "", notes: "", storage: null,
      cams: {}, segments: [], segCount: { front: 0, rear: 0 }, marks: [], track: [],
      catalog: CATALOG.map((c) => ({ id: c.id, title: c.title,
        tasks: c.tasks.map((t) => ({ id: t.id, title: t.title, check: t.check || null })) })),
    };
    changed();
  }
  const ensureSession = () => { if (!S) newSession(); return S; };

  let lsTimer = null, fileTimer = null;
  function changed(now = false) {             // save soon (now: right away), and redraw what shows the ride
    clearTimeout(lsTimer);
    lsTimer = setTimeout(saveLocal, now ? 0 : 800);
    if (rec.dir) { clearTimeout(fileTimer); fileTimer = setTimeout(writeSessionFile, now ? 0 : 2000); }
    refreshAll();
  }
  function saveLocal() {
    if (!S) return;
    if (!writeLS(LS_SESSION, S)) {            // storage full (very long ride): keep the marks, drop the GPS track
      writeLS(LS_SESSION, { ...S, track: [] });
    }
  }

  let sessionWrite = Promise.resolve();
  function writeSessionFile() {               // session.json in the ride's folder (folder mode only)
    if (!S || !rec.dir) return sessionWrite;
    const dir = rec.dir, text = JSON.stringify(S);
    sessionWrite = sessionWrite.then(async () => {
      const w = await (await dir.getFileHandle("session.json", { create: true })).createWritable();
      await w.write(text);
      await w.close();
    }).catch((e) => setMsg(`session.json לא נשמר: ${e.message}`, true));
    return sessionWrite;
  }

  function downloadBlob(blob, name) {
    const a = el("a", { href: URL.createObjectURL(blob), download: name });
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 60000);
  }
  const downloadSession = () => S && downloadBlob(new Blob([JSON.stringify(S, null, 1)], { type: "application/json" }),
                                                   `${S.id}_session.json`);

  // ============================== MARKS ==============================
  const tel = { speed: null, lat: null, lon: null, roll: null, longg: null, head: 0, gps: 0,
                rsrp: null, sinr: null, rtt: null };
  window.addEventListener("bike:status", (ev) => {     // the 4G link, every 2 s (from app.js)
    const n = ev.detail && ev.detail.net;
    tel.rsrp = n && n.modem ? n.modem.rsrp ?? null : null;
    tel.sinr = n && n.modem ? n.modem.sinr ?? null : null;
    tel.rtt = n ? n.rtt_ms ?? null : null;
  });
  let lastTrack = 0;

  function addMark(kind, extra) {
    ensureSession();
    const m = { id: uid(), t: Date.now(), kind, rating: 0, note: "", rec: rec.active,
                speed: tel.gps ? tel.speed : null, lat: tel.gps ? tel.lat : null, lon: tel.gps ? tel.lon : null,
                roll: tel.roll, ...extra };
    S.marks.push(m);
    changed(true);
    return m;
  }
  const markTask = (id) => addMark("task", { task: id, label: TASK[id].title, cat: TASK[id].cat });
  const marksOf = (id) => (S ? S.marks.filter((m) => m.kind === "task" && m.task === id) : []);
  function removeMark(mid) {
    if (!S) return;
    S.marks = S.marks.filter((m) => m.id !== mid);
    changed(true);
  }

  window.addEventListener("bike:ws", (ev) => {
    const m = ev.detail;
    if (m.type === "telemetry") onTelemetry(m);
    else if (m.type === "event" && S) {
      addMark("event", { label: m.msg, ev: { kind: m.kind, level: m.level, ts: m.ts },
                         speed: m.speed ?? null, lat: m.lat ?? null, lon: m.lon ?? null });
    }
  });

  function onTelemetry(m) {
    const gpsOk = !!(m.gps && m.gps.fix && m.gps_age !== null && m.gps_age < 3);
    const imuOk = !!(m.imu && m.imu_age !== null && m.imu_age < 1);
    tel.gps = gpsOk ? 1 : 0;
    tel.speed = gpsOk && m.gps.speed != null ? m.gps.speed : null;
    tel.lat = gpsOk ? m.gps.lat : null;
    tel.lon = gpsOk ? m.gps.lon : null;
    tel.roll = imuOk ? m.imu.roll : null;
    tel.longg = imuOk ? m.imu.long_g : null;
    tel.head = m.head && m.head_age !== null && m.head_age < 1 ? 1 : 0;
    const now = Date.now();
    if (S && now - lastTrack >= 500) {        // 2 samples a second for the review page
      lastTrack = now;
      const r = (v, d) => (v == null ? null : +Number(v).toFixed(d));
      S.track.push([now, r(tel.lat, 6), r(tel.lon, 6), r(tel.speed, 1), r(tel.roll, 1), r(tel.longg, 2), tel.head,
                    tel.rsrp, tel.sinr, tel.rtt]);          // + the 4G link: RSRP dBm, SINR dB, round trip ms
      clearTimeout(lsTimer); lsTimer = setTimeout(saveLocal, 5000);
    }
  }

  // ============================== RECORDING ==============================
  // One MediaRecorder per camera records the picture this browser receives (WebRTC mode: the <video>'s
  // stream; MJPEG mode: the <img> drawn onto a canvas). Each camera's recording is cut into parts:
  // every few minutes (so a browser crash loses at most one part), and whenever the video reconnects.
  // session.json holds each part's start and end time, so review.html can line them all up.
  const rec = {
    active: false, starting: false, mode: null, mime: null, root: null, dir: null, t0: 0, timer: null,
    cams: { front: { seg: null, busy: false, pending: new Set(), offSince: 0 },
            rear: { seg: null, busy: false, pending: new Set(), offSince: 0 } },
  };

  function pickMime() {
    const list = ["video/mp4;codecs=avc1.640028", "video/mp4;codecs=avc1.4d401f", "video/mp4;codecs=avc1",
                  "video/mp4", "video/webm;codecs=h264", "video/webm;codecs=vp9", "video/webm;codecs=vp8", "video/webm"];
    return list.find((t) => { try { return MediaRecorder.isTypeSupported(t); } catch { return false; } }) || "";
  }
  const extOf = (mime) => (mime.startsWith("video/mp4") ? "mp4" : "webm");

  function sourceFor(cam) {                   // what is on screen for this camera right now, or null
    const vid = $id(`vid-${cam}`), img = $id(`cam-${cam}`), box = $id(`box-${cam}`);
    const offline = box && box.classList.contains("offline");
    if (vid && !vid.hidden) {
      const s = vid.srcObject, tr = s && s.getVideoTracks && s.getVideoTracks()[0];
      if (!tr || tr.readyState !== "live" || !vid.videoWidth) return null;
      return { kind: "webrtc", stream: s, track: tr, w: vid.videoWidth, h: vid.videoHeight, offline };
    }
    if (img && !img.hidden && img.naturalWidth) {
      return { kind: "mjpeg", img, w: img.naturalWidth, h: img.naturalHeight, offline };
    }
    return null;
  }

  function canvasStream(img, w, h) {          // MJPEG mode: draw the <img> into a canvas and record that
    let fps = 25;
    try { if (typeof srv !== "undefined" && srv && srv.video_fps) fps = Math.min(30, srv.video_fps); } catch { /* */ }
    const c = el("canvas", { width: w, height: h }), ctx = c.getContext("2d");
    const draw = () => { try { ctx.drawImage(img, 0, 0, w, h); } catch { /* frame not ready */ } };
    draw();
    const timer = setInterval(draw, 1000 / fps);
    return { stream: c.captureStream(fps), stop: () => clearInterval(timer) };
  }

  function camLook(cam) {                     // upside down / mirrored on screen: the review shows it the same way
    const vid = $id(`vid-${cam}`), img = $id(`cam-${cam}`);
    const e = vid && !vid.hidden ? vid : img;
    return { rot180: !!e && e.classList.contains("rot180"), mirror: !!e && e.classList.contains("mirror") };
  }

  async function startSegment(cam, src) {
    const c = rec.cams[cam];
    c.busy = true;
    let writable = null, canvas = null;
    try {
      const n = (S.segCount[cam] || 0) + 1;
      const base = `${cam}_${pad(n, 3)}.${extOf(rec.mime)}`;
      const file = rec.mode === "folder" ? base : `${S.id}_${base}`;
      if (rec.mode === "folder") writable = await (await rec.dir.getFileHandle(file, { create: true })).createWritable();
      if (!rec.active) {                      // recording was stopped while the file was being created
        if (writable) { await writable.close(); await rec.dir.removeEntry(file).catch(() => {}); }
        return;
      }
      let stream = src.stream;
      if (src.kind === "mjpeg") { canvas = canvasStream(src.img, src.w, src.h); stream = canvas.stream; }
      const mr = new MediaRecorder(stream, { mimeType: rec.mime, videoBitsPerSecond: QUALITY[prefs.quality][cam] * 1000 });
      const meta = { cam, n, file, mime: rec.mime, start: Date.now(), end: null, w: src.w, h: src.h, bytes: 0 };
      const seg = { cam, meta, kind: src.kind, stream: src.stream, track: src.track, w: src.w, h: src.h, mr, writable,
                    canvas, chunks: [], p: Promise.resolve(), bytes: 0, t0: Date.now(), finished: false };
      seg.done = new Promise((r) => { seg.resolve = r; });
      mr.ondataavailable = (e) => {
        if (!e.data || !e.data.size) return;
        seg.bytes += e.data.size; meta.bytes = seg.bytes;
        if (seg.writable) {
          const blob = e.data;
          seg.p = seg.p.then(() => seg.writable.write(blob)).catch((err) => recError(`כתיבה לקובץ ${file}: ${err.message}`));
        } else seg.chunks.push(e.data);
      };
      mr.onstart = () => { meta.start = Date.now(); seg.t0 = meta.start; };
      mr.onstop = () => finishSegment(seg);
      mr.onerror = (e) => { console.warn(`[rec ${cam}]`, e.error || e); if (c.seg === seg) endSegment(cam); };
      S.segCount[cam] = n;
      S.segments.push(meta);
      mr.start(1000);                         // a chunk every second
      c.seg = seg;
      changed();
    } catch (e) {
      if (canvas) canvas.stop();
      if (writable) writable.abort?.().catch?.(() => {});
      recError(`מצלמה ${CAM_HE[cam]}: ${e.message || e}`);
    } finally {
      c.busy = false;
    }
  }

  function endSegment(cam) {
    const c = rec.cams[cam], seg = c.seg;
    if (!seg) return;
    c.seg = null;
    c.pending.add(seg);
    try { if (seg.mr.state !== "inactive") seg.mr.stop(); else finishSegment(seg); } catch { finishSegment(seg); }
  }

  async function finishSegment(seg) {
    if (seg.finished) return;
    seg.finished = true;
    const c = rec.cams[seg.cam];
    if (c.seg === seg) c.seg = null;
    c.pending.add(seg);
    seg.meta.end = Date.now();
    if (seg.canvas) seg.canvas.stop();
    try {
      if (seg.writable) {
        await seg.p;
        await seg.writable.close();
      } else {
        const blob = new Blob(seg.chunks, { type: seg.meta.mime });
        seg.chunks = [];
        if (blob.size) downloadBlob(blob, seg.meta.file);
      }
      if (!seg.bytes) seg.meta.empty = true;
    } catch (e) {
      recError(`שמירת ${seg.meta.file}: ${e.message}`);
    }
    c.pending.delete(seg);
    seg.resolve();
    changed();
  }

  async function monitor() {                  // every second while recording
    if (!rec.active) return;
    for (const cam of CAMS) {
      const c = rec.cams[cam];
      if (c.busy) continue;
      const src = sourceFor(cam), seg = c.seg;
      c.offSince = src && !src.offline ? 0 : c.offSince || Date.now();
      const longOff = c.offSince && Date.now() - c.offSince > 5000;
      if (seg) {
        const stale = seg.mr.state === "inactive" || longOff
          || Date.now() - seg.t0 > prefs.segMin * 60000
          || (seg.kind === "webrtc" && src && (src.stream !== seg.stream || src.w !== seg.w || src.h !== seg.h))
          || (seg.kind === "webrtc" && seg.track && seg.track.readyState !== "live");
        if (stale) endSegment(cam);
      }
      if (!c.seg && src && !src.offline) await startSegment(cam, src);
    }
    refreshRec();
  }

  async function getRoot(interactive, pick = false) {
    let h = pick ? null : rec.root || (await idb("get", "rides-root"));
    if (h) {
      try {
        let p = await h.queryPermission({ mode: "readwrite" });
        if (p !== "granted" && interactive) p = await h.requestPermission({ mode: "readwrite" });
        if (p === "granted") { rec.root = h; return h; }
      } catch { /* handle no longer valid */ }
      if (!interactive) return null;
    }
    if (!interactive) return null;
    h = await window.showDirectoryPicker({ id: "bike-rides", mode: "readwrite", startIn: "videos" });
    rec.root = h;
    await idb("set", "rides-root", h).catch(() => {});
    return h;
  }

  async function copyReviewPage(root) {       // review.html next to the rides: watch them without the bike
    try {
      const html = await (await fetch("/static/review.html", { cache: "no-cache" })).text();
      const w = await (await root.getFileHandle("review.html", { create: true })).createWritable();
      await w.write(html); await w.close();
    } catch (e) { console.warn("review.html copy:", e.message); }
  }

  async function startRecording() {
    if (rec.active || rec.starting) return;
    if (!REC_OK) return setMsg("הדפדפן הזה לא יכול להקליט וידאו. השתמשו ב-Chrome או Edge.", true);
    rec.starting = true; refreshRec();
    try {
      rec.mime = pickMime();
      if (!rec.mime) throw new Error("הדפדפן לא תומך בהקלטת וידאו");
      ensureSession();
      let root = null;
      if (FS_OK) {
        try { root = await getRoot(true); } catch (e) {
          if (e.name === "AbortError") { setMsg("לא נבחרה תיקייה – ההקלטה לא התחילה."); return; }
          throw e;
        }
      }
      if (root) {
        rec.mode = "folder";
        rec.dir = await root.getDirectoryHandle(S.id, { create: true });
        S.storage = "folder"; S.folder = `${root.name}/${S.id}`;
        copyReviewPage(root);
      } else {
        rec.mode = "download"; rec.dir = null;
        S.storage = "download";
      }
      S.cams = { front: camLook("front"), rear: camLook("rear") };
      rec.active = true; rec.t0 = Date.now();
      rec.timer = setInterval(monitor, 1000);
      setMsg(rec.mode === "folder" ? `מקליט לתיקייה ${S.folder}`
        : "מקליט. הקבצים יורדו לתיקיית ההורדות בכל כמה דקות (אשרו ׳הורדת קבצים מרובים׳ אם הדפדפן שואל).");
      changed(true);
      monitor();
    } catch (e) {
      setMsg(`ההקלטה לא התחילה: ${e.message || e}`, true);
    } finally {
      rec.starting = false; refreshRec();
    }
  }

  async function stopRecording() {
    if (!rec.active) return;
    rec.active = false;
    clearInterval(rec.timer); rec.timer = null;
    const waits = [];
    for (const cam of CAMS) {
      endSegment(cam);
      for (const s of rec.cams[cam].pending) waits.push(s.done);
    }
    refreshRec();
    setMsg("עוצר ושומר…");
    await Promise.all(waits);
    await writeSessionFile();
    changed(true);
    setMsg(rec.mode === "folder" ? `ההקלטה נשמרה ב-${S ? S.folder : "תיקייה"}.` : "ההקלטה ירדה לתיקיית ההורדות.");
  }

  function recError(text) {
    console.warn("[rec]", text);
    setMsg(text, true);
  }

  async function finishRide() {
    if (!S) return setMsg("אין נסיעה פתוחה.");
    const n = S.marks.filter((m) => m.kind !== "event").length;
    if (!confirm(`לסיים את הנסיעה ולשמור? (${n} סימונים)\nאחרי השמירה הרשימה מתאפסת לנסיעה הבאה.`)) return;
    if (rec.active) await stopRecording();
    S.ended = Date.now();
    let where = "";
    try {
      if (!rec.dir && FS_OK && (S.storage === "folder" || S.storage === null)) {
        const root = await getRoot(true).catch(() => null);           // marks only, nothing recorded
        if (root) { rec.dir = await root.getDirectoryHandle(S.id, { create: true }); S.folder = `${root.name}/${S.id}`; }
      }
      if (rec.dir) { await writeSessionFile(); where = S.folder; }
      else { downloadSession(); where = "תיקיית ההורדות"; }
    } catch (e) {
      downloadSession(); where = "תיקיית ההורדות";
      console.warn(e);
    }
    const id = S.id;
    S = null; rec.dir = null;
    try { localStorage.removeItem(LS_SESSION); } catch { /* */ }
    buildList();
    refreshAll();
    setMsg(`הנסיעה ${id} נשמרה ב-${where}. לצפייה: ▶ צפייה.`);
  }

  // ============================== SMALL INDEXEDDB (keeps the chosen folder) ==============================
  function idb(op, key, val) {
    return new Promise((resolve, reject) => {
      if (!window.indexedDB) return resolve(null);
      const open = indexedDB.open("bike-ride-tasks", 1);
      open.onupgradeneeded = () => open.result.createObjectStore("kv");
      open.onerror = () => reject(open.error);
      open.onsuccess = () => {
        const tx = open.result.transaction("kv", op === "get" ? "readonly" : "readwrite");
        const st = tx.objectStore("kv");
        const r = op === "get" ? st.get(key) : st.put(val, key);
        r.onsuccess = () => resolve(op === "get" ? r.result : true);
        r.onerror = () => reject(r.error);
      };
    });
  }

  // ============================== THE PANEL ==============================
  const panel = el("aside", { id: "tasks", dir: "rtl", lang: "he", "aria-hidden": "true", "aria-label": "משימות רכיבה" });
  panel.innerHTML = `
    <div class="tk-head">
      <b>משימות רכיבה</b>
      <span class="tk-head-btns">
        <a class="tk-btn" href="/static/guide.html" target="_blank" rel="noopener" title="המדריך המלא בלשונית חדשה">📖 מדריך</a>
        <a class="tk-btn" href="/static/review.html" target="_blank" rel="noopener" title="צפייה בנסיעות שהוקלטו">▶ צפייה</a>
        <button id="tk-close" title="סגירה (T)">✕</button>
      </span>
    </div>
    <div class="tk-rec">
      <div class="tk-rec-line">
        <button id="tk-rec-btn" class="tk-rec-btn"></button>
        <span id="tk-rec-time" class="tk-rec-time"></span>
      </div>
      <div id="tk-rec-cams" class="tk-hint"></div>
      <details class="tk-rec-opts">
        <summary>הגדרות הקלטה</summary>
        <div class="tk-opt"><span>שמירה</span><span id="tk-store" class="tk-store"></span>
          <button id="tk-folder" hidden>בחירת תיקייה</button></div>
        <div class="tk-opt"><label for="tk-quality">איכות</label><select id="tk-quality"></select></div>
        <div class="tk-opt"><label for="tk-seg">קובץ חדש כל</label><select id="tk-seg"></select></div>
        <p id="tk-store-hint" class="tk-hint"></p>
      </details>
    </div>
    <div class="tk-mark">
      <input id="tk-note" type="text" placeholder="הערה חופשית (לא חובה)…" maxlength="200">
      <button id="tk-note-btn" title="סימון רגע חשוב עכשיו (M)">📍 סימון</button>
    </div>
    <div id="tk-notes" class="tk-notes"></div>
    <div class="tk-progress">
      <span id="tk-count"></span>
      <details class="tk-ride"><summary>פרטי הנסיעה</summary>
        <div class="tk-opt"><label for="tk-rider">רוכב/ת</label><input id="tk-rider" type="text" maxlength="60"></div>
        <div class="tk-opt"><label for="tk-instr">מלווה</label><input id="tk-instr" type="text" maxlength="60"></div>
      </details>
    </div>
    <div id="tk-list" class="tk-list"></div>
    <div class="tk-foot">
      <button id="tk-finish" class="primary">✔ סיום נסיעה ושמירה</button>
      <button id="tk-export" title="הורדת קובץ הסימונים עכשיו (גיבוי)">⬇ סימונים</button>
    </div>
    <p id="tk-msg" class="tk-hint tk-msg" role="status"></p>`;
  document.body.append(panel);

  for (const [k, q] of Object.entries(QUALITY)) {
    $id("tk-quality").append(el("option", { value: k, text: `${q.label} (${((q.front + q.rear) / 1000).toFixed(0)} Mbit/s)` }));
  }
  for (const m of [3, 5, 10, 15, 30]) $id("tk-seg").append(el("option", { value: m, text: `${m} דקות` }));
  $id("tk-quality").value = prefs.quality in QUALITY ? prefs.quality : "normal";
  $id("tk-seg").value = String(prefs.segMin);
  $id("tk-quality").onchange = (e) => { prefs.quality = e.target.value; savePrefs(); };
  $id("tk-seg").onchange = (e) => { prefs.segMin = Number(e.target.value); savePrefs(); };

  function setMsg(text, err = false) {
    const m = $id("tk-msg"); m.textContent = text; m.classList.toggle("err", err);
  }

  // ---- the task list: built once, then each row is refreshed on its own ----
  const rows = {};
  const openGuides = new Set();
  function buildList() {
    const list = $id("tk-list");
    list.innerHTML = "";
    for (const c of CATALOG) {
      const sec = el("section", { class: `tk-cat${prefs.collapsed[c.id] ? " collapsed" : ""}` });
      const count = el("span", { class: "tk-cat-n" });
      const h = el("button", { class: "tk-cat-h", "aria-expanded": String(!prefs.collapsed[c.id]),
        onclick: () => {
          prefs.collapsed[c.id] = !prefs.collapsed[c.id]; savePrefs();
          sec.classList.toggle("collapsed", prefs.collapsed[c.id]);
          h.setAttribute("aria-expanded", String(!prefs.collapsed[c.id]));
        } }, el("span", { text: c.title }), count);
      sec.append(h);
      const body = el("div", { class: "tk-cat-body" });
      for (const t of c.tasks) body.append(buildTask(t));
      sec.append(body);
      list.append(sec);
      rows[`cat:${c.id}`] = { count, tasks: c.tasks.map((t) => t.id) };
    }
    for (const id of Object.keys(TASK)) refreshTask(id);
    refreshCounts();
  }

  function buildTask(t) {
    const cb = el("input", { type: "checkbox", "aria-label": t.title });
    cb.onclick = (e) => {
      const ms = marksOf(t.id);
      if (!ms.length) markTask(t.id);
      else {
        e.preventDefault();                   // a ticked box stays ticked: undo removes the last time
        const last = ms[ms.length - 1];
        if (confirm(`להסיר את הסימון האחרון של ״${t.title}״ (${clock(last.t)})?`)) removeMark(last.id);
      }
      setTimeout(() => refreshTask(t.id));
    };
    const plus = el("button", { class: "tk-plus", title: "ביצוע נוסף של המשימה – סימון עכשיו",
                                onclick: () => { markTask(t.id); refreshTask(t.id); } }, "＋");
    const info = el("button", { class: "tk-info", title: "הסבר: מה בודקים", "aria-expanded": "false" }, "ⓘ");
    const chips = el("div", { class: "tk-chips" });
    const guide = el("div", { class: "tk-guide", hidden: !openGuides.has(t.id) });
    if (t.safety) guide.append(el("p", { class: "tk-safety", text: `⚠ ${t.safety}` }));
    if (t.goal) guide.append(el("p", { class: "tk-goal", text: t.goal }));
    if (t.watch && t.watch.length) {
      guide.append(el("b", { text: "מה לבדוק:" }));
      guide.append(el("ul", {}, ...t.watch.map((w) => el("li", { text: w }))));
    }
    guide.append(el("a", { href: `/static/guide.html#${t.id}`, target: "_blank", rel: "noopener", text: "ההסבר המלא ↗" }));
    info.onclick = () => {
      guide.hidden = !guide.hidden;
      guide.hidden ? openGuides.delete(t.id) : openGuides.add(t.id);
      info.setAttribute("aria-expanded", String(!guide.hidden));
    };
    if (openGuides.has(t.id)) info.setAttribute("aria-expanded", "true");
    const row = el("div", { class: "tk-task", "data-id": t.id },
      el("label", { class: "tk-row" }, cb, el("span", { class: "tk-title", text: t.title })), plus, info, chips, guide);
    rows[t.id] = { row, cb, chips };
    return row;
  }

  function chip(m) {
    const RATE = { 0: "", 1: " 👍", "-1": " 👎" };
    const c = el("span", { class: `tk-chip r${m.rating}` },
      el("button", { class: "tk-chip-t", title: "לחיצה: 👍 טוב / 👎 לשיפור / בלי דירוג",
        onclick: () => { m.rating = m.rating === 0 ? 1 : m.rating === 1 ? -1 : 0; changed(true); } },
        `${clock(m.t)}${RATE[m.rating]}`),
      el("button", { class: "tk-chip-x", title: "מחיקת הסימון",
        onclick: () => { if (confirm(`למחוק את הסימון של ${clock(m.t)}?`)) removeMark(m.id); } }, "✕"));
    if (m.kind === "note") c.prepend(el("span", { class: "tk-chip-l", text: m.label }));
    return c;
  }

  function refreshTask(id) {
    const r = rows[id];
    if (!r) return;
    const ms = marksOf(id);
    r.cb.checked = ms.length > 0;
    r.row.classList.toggle("done", ms.length > 0);
    r.chips.replaceChildren(...ms.map(chip));
  }

  function refreshCounts() {
    let done = 0, total = 0;
    for (const c of CATALOG) {
      const r = rows[`cat:${c.id}`];
      const d = r.tasks.filter((id) => marksOf(id).length).length;
      done += d; total += r.tasks.length;
      r.count.textContent = `${d}/${r.tasks.length}`;
    }
    const ev = S ? S.marks.filter((m) => m.kind === "event").length : 0;
    $id("tk-count").textContent = S
      ? `${S.id} · בוצעו ${done} מתוך ${total} משימות${ev ? ` · ${ev} אירועים מהחיישנים` : ""}`
      : `נסיעה חדשה · ${total} משימות. הסימון הראשון או ההקלטה פותחים נסיעה.`;
  }

  function refreshNotes() {
    const box = $id("tk-notes");
    const notes = S ? S.marks.filter((m) => m.kind === "note") : [];
    box.replaceChildren(...notes.slice(-8).map(chip));
    box.hidden = !notes.length;
  }

  function refreshRec() {
    const b = $id("tk-rec-btn");
    b.disabled = rec.starting || !REC_OK;
    b.classList.toggle("on", rec.active);
    b.textContent = rec.starting ? "…" : rec.active ? "⏹ עצירת הקלטה" : "⏺ התחלת הקלטה";
    $id("tk-rec-time").textContent = rec.active ? `⏺ ${dur(Date.now() - rec.t0)}` : "";
    const pillRec = $id("pill-rec");
    if (pillRec) {
      pillRec.hidden = !rec.active;
      pillRec.textContent = `REC ${dur(Date.now() - rec.t0)}`;
    }
    if (rec.active && S) {
      $id("tk-rec-cams").textContent = CAMS.map((cam) => {
        const seg = rec.cams[cam].seg;
        const all = S.segments.filter((s) => s.cam === cam).reduce((a, s) => a + (s.bytes || 0), 0);
        return `${CAM_HE[cam]}: ${seg ? "● מקליט" : "○ ממתין לתמונה"} · ${(all / 1e6).toFixed(0)} MB`;
      }).join("   ");
    } else {
      $id("tk-rec-cams").textContent = REC_OK ? "ההקלטה נשמרת במחשב הזה, לא על האופנוע."
        : "הדפדפן הזה לא תומך בהקלטה. השתמשו ב-Chrome או Edge.";
    }
    const store = $id("tk-store"), hint = $id("tk-store-hint");
    if (FS_OK) {
      store.textContent = rec.root ? `📁 ${rec.root.name}` : "📁 תיקייה שתבחרו";
      $id("tk-folder").hidden = false;
      $id("tk-folder").disabled = rec.active;
      hint.textContent = "כל נסיעה נשמרת בתת-תיקייה משלה, יחד עם review.html לצפייה.";
    } else {
      store.textContent = "⬇ תיקיית ההורדות";
      hint.textContent = "כדי לשמור ישר לתיקייה צריך Chrome או Edge בכתובת https (למשל tailscale serve) " +
                         "או במחשב של האופנוע עצמו (localhost). ראו README-RIDE-TASKS.md.";
    }
  }

  function refreshAll() {
    for (const id of Object.keys(TASK)) refreshTask(id);
    refreshCounts();
    refreshNotes();
    refreshRec();
    for (const [id, key] of [["tk-rider", "rider"], ["tk-instr", "instructor"]]) {
      const input = $id(id);
      if (document.activeElement !== input) input.value = S ? S[key] || "" : "";   // not while typing
    }
  }

  // ---- controls ----
  $id("tk-rec-btn").onclick = () => (rec.active ? stopRecording() : startRecording());
  $id("tk-folder").onclick = async () => {
    try { await getRoot(true, true); refreshRec(); setMsg(`הנסיעות יישמרו ב-${rec.root.name}.`); }
    catch (e) { if (e.name !== "AbortError") setMsg(e.message, true); }
  };
  const noteMark = () => {
    const input = $id("tk-note"), text = input.value.trim();
    addMark("note", { label: text || "סימון", note: text });
    input.value = "";
    setMsg(`סומן ${clock(Date.now())}${text ? `: ${text}` : ""}`);
  };
  $id("tk-note-btn").onclick = noteMark;
  $id("tk-note").onkeydown = (e) => { if (e.key === "Enter") noteMark(); };
  $id("tk-rider").onchange = (e) => { ensureSession().rider = e.target.value.trim(); changed(); };
  $id("tk-instr").onchange = (e) => { ensureSession().instructor = e.target.value.trim(); changed(); };
  $id("tk-finish").onclick = finishRide;
  $id("tk-export").onclick = () => (S ? downloadSession() : setMsg("אין נסיעה פתוחה."));

  function openPanel(open) {
    prefs.open = open; savePrefs();
    panel.classList.toggle("open", open);
    panel.setAttribute("aria-hidden", String(!open));
    document.body.classList.toggle("tasks-open", open);
    const btn = $id("btn-tasks");
    if (btn) btn.classList.toggle("on", open);
    setTimeout(() => window.dispatchEvent(new Event("resize")), 60);    // the map re-measures itself
  }
  $id("tk-close").onclick = () => openPanel(false);
  if ($id("btn-tasks")) $id("btn-tasks").onclick = () => openPanel(!panel.classList.contains("open"));

  addEventListener("keydown", (e) => {        // T: open/close the panel, M: mark this moment
    if (e.ctrlKey || e.metaKey || e.altKey || e.repeat) return;
    if (e.target.closest && e.target.closest("input, textarea, select, [contenteditable]")) return;
    if (e.code === "KeyT") { e.preventDefault(); openPanel(!panel.classList.contains("open")); }
    else if (e.code === "KeyM") { e.preventDefault(); noteMark(); }
  });
  addEventListener("beforeunload", (e) => {
    if (rec.active) { e.preventDefault(); e.returnValue = ""; }        // leaving now loses the current video part
  });
  setInterval(() => rec.active && refreshRec(), 1000);

  buildList();
  refreshAll();
  openPanel(!!prefs.open);
  if (FS_OK) {                                // the folder chosen last time (permission is asked again on Record)
    idb("get", "rides-root").then((h) => { if (h && !rec.root) { rec.root = h; refreshRec(); } }).catch(() => {});
  }
  if (S) setMsg(`הנסיעה ${S.id} עדיין פתוחה (${S.marks.length} סימונים). ההקלטה לא ממשיכה לבד אחרי טעינה מחדש.`);
})();
