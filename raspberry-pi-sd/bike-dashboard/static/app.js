"use strict";
const $ = (id) => document.getElementById(id);

function pill(id, cls, text) {
  const el = $(id); el.className = `pill ${cls}`; if (text) el.textContent = text;
}

// Per-browser preferences (layout, mirror, low-delay playback). Never required: works without storage.
const VIEW_KEY = "bike-dashboard-view";
const view = Object.assign({ layout: "side", swapped: false, mirrorRear: true, lowLat: false, transport: "auto",
                             autoTcpUntil: 0, via: "auto" },
  (() => { try { return JSON.parse(localStorage.getItem(VIEW_KEY)) || {}; } catch { return {}; } })());
const saveView = () => { try { localStorage.setItem(VIEW_KEY, JSON.stringify(view)); } catch { /* private mode */ } };

// ============================== VIDEO ==============================
// The NUC's settings ("video_mode") pick how the cameras reach the browser:
//   webrtc - H.264 over WebRTC (WHEP via /whep/<cam>), a few Mbit/s: works over Tailscale, 4G, any network
//   mjpeg  - the cameras' JPEG frames in an <img>: 20-40 Mbit/s per camera, local network only
const cams = {};
let srv = null;            // video settings as the NUC has them (GET /api/settings)
const LOWLAT_OK = typeof RTCRtpReceiver !== "undefined" && "jitterBufferTarget" in RTCRtpReceiver.prototype;
// Video transport: UDP is fastest; TCP re-sends lost packets (no broken pictures on 4G + a Tailscale relay,
// a little more delay). "auto" starts on UDP and moves this browser to TCP when packets keep getting lost.
let useTcp = view.transport === "tcp" || (view.transport === "auto" && view.autoTcpUntil > Date.now());
let lossRuns = 0;

function waitIce(pc, ms) {
  return new Promise((resolve) => {
    if (pc.iceGatheringState === "complete") return resolve();
    const t = setTimeout(resolve, ms);
    pc.addEventListener("icegatheringstatechange", () => {
      if (pc.iceGatheringState === "complete") { clearTimeout(t); resolve(); }
    });
  });
}

function applyLowLatency(pc) {
  if (!pc || !LOWLAT_OK) return;
  for (const r of pc.getReceivers()) {
    try { r.jitterBufferTarget = view.lowLat ? 0 : null; } catch { /* older browser */ }
  }
}

class WhepPlayer {
  constructor(name, video) {
    this.name = name; this.video = video; this.pc = null; this.session = null; this.timer = null;
    this.fps = 0; this.kbps = 0; this.playing = false; this.rtt = null; this.buffer = null; this.lost = 0;
    this.via = null;           // "bike" or "relay": where this picture comes from (the NUC decides in auto)
  }
  async start() {
    this.stop();
    this.lastFrames = 0; this.lastBytes = 0; this.lastT = 0; this.stuckSince = 0;
    this.lastJbDelay = 0; this.lastJbCount = 0; this.lastRecv = 0; this.lastLost = 0; this.lostPct = 0;
    const pc = new RTCPeerConnection();
    this.pc = pc;
    pc.addTransceiver("video", { direction: "recvonly" });
    pc.ontrack = (ev) => {
      this.video.srcObject = ev.streams[0] || new MediaStream([ev.track]);
      this.video.play().catch(() => {});
      applyLowLatency(pc);
    };
    pc.onconnectionstatechange = () => {
      if (pc === this.pc && (pc.connectionState === "failed" || pc.connectionState === "closed")) this.retry(2000);
    };
    try {
      await pc.setLocalDescription(await pc.createOffer());
      await waitIce(pc, 2000);
      const q = new URLSearchParams();
      if (useTcp) q.set("tcp", "1");
      if (view.via !== "auto") q.set("via", view.via);
      const qs = q.toString();
      const r = await fetch(`/whep/${this.name}${qs ? "?" + qs : ""}`, {
        method: "POST", headers: { "Content-Type": "application/sdp" }, body: pc.localDescription.sdp });
      if (r.status !== 201) throw new Error(`${r.status} ${await r.text()}`);
      this.session = r.headers.get("Location");
      this.via = r.headers.get("X-Video-Via") || "bike";
      await pc.setRemoteDescription({ type: "answer", sdp: await r.text() });
      applyLowLatency(pc);
    } catch (e) {
      console.warn(`[${this.name}] video:`, e.message || e);       // e.g. camera not publishing yet
      this.retry(2000);
    }
  }
  retry(ms) {
    if (this.timer) return;
    this.playing = false;
    this.timer = setTimeout(() => { this.timer = null; this.start(); }, ms);
  }
  stop() {
    if (this.timer) { clearTimeout(this.timer); this.timer = null; }
    if (this.pc) { const pc = this.pc; this.pc = null; pc.close(); }
    if (this.session) { fetch(this.session, { method: "DELETE", keepalive: true }).catch(() => {}); this.session = null; }
  }
  async check() {            // every 2 s: are frames really arriving? numbers for the pill and the settings panel
    if (!this.pc) return;
    let frames = 0, bytes = 0, fps = 0, jbDelay = 0, jbCount = 0, lost = 0, recv = 0, rtt = null;
    (await this.pc.getStats()).forEach((s) => {
      if (s.type === "inbound-rtp" && s.kind === "video") {
        frames = s.framesDecoded || 0; bytes = s.bytesReceived || 0; fps = s.framesPerSecond || 0;
        jbDelay = s.jitterBufferDelay || 0; jbCount = s.jitterBufferEmittedCount || 0; lost = s.packetsLost || 0;
        recv = s.packetsReceived || 0;
      } else if (s.type === "candidate-pair" && s.state === "succeeded" && s.nominated
                 && typeof s.currentRoundTripTime === "number") {
        rtt = s.currentRoundTripTime * 1000;
      }
    });
    const now = performance.now();
    if (this.lastT) this.kbps = ((bytes - this.lastBytes) * 8) / (now - this.lastT);   // bit/ms = kbit/s
    this.buffer = jbCount > this.lastJbCount ? ((jbDelay - this.lastJbDelay) / (jbCount - this.lastJbCount)) * 1000 : null;
    const dRecv = recv - this.lastRecv, dLost = Math.max(0, lost - this.lastLost);
    this.lostPct = dRecv + dLost > 0 ? (100 * dLost) / (dRecv + dLost) : 0;     // packets lost in the last 2 s
    this.lastRecv = recv; this.lastLost = lost;
    this.lastBytes = bytes; this.lastT = now; this.fps = fps; this.rtt = rtt; this.lost = lost;
    this.lastJbDelay = jbDelay; this.lastJbCount = jbCount;
    if (frames > this.lastFrames) { this.playing = true; this.stuckSince = 0; }
    else {
      this.playing = false;
      this.stuckSince = this.stuckSince || now;
      if (now - this.stuckSince > 6000) this.retry(0);             // frozen: reconnect
    }
    this.lastFrames = frames;
  }
}

function setupCam(name) {
  const img = $(`cam-${name}`), vid = $(`vid-${name}`), box = $(`box-${name}`);
  box.ondblclick = () => (document.fullscreenElement ? document.exitFullscreen() : box.requestFullscreen?.());
  const c = { name, img, vid, box, wasDown: false };
  if (srv.video_mode === "webrtc") {
    img.hidden = true; img.removeAttribute("src"); vid.hidden = false;
    c.player = new WhepPlayer(name, vid);
    c.player.start();
  } else {
    vid.hidden = true; img.hidden = false;
    c.load = () => { img.src = `/stream/${name}?t=${Date.now()}`; };
    img.onerror = () => { box.classList.add("offline"); setTimeout(c.load, 1500); };
    img.onload = () => box.classList.remove("offline");
    c.load();
  }
  cams[name] = c;
}

function reconnectVideo() {                       // after the NUC restarted its streams
  for (const c of Object.values(cams)) {
    if (c.player) { c.player.stop(); c.player.start(); } else if (c.load) c.load();
  }
}

// How each picture is shown: upside down, mirrored, and (MJPEG mode only) the picture settings,
// which in WebRTC mode are already made on the NUC.
function applyCamStyle() {
  if (!srv) return;
  for (const name of ["front", "rear"]) {
    const rot = srv.rotate_180.includes(name), mir = name === "rear" && view.mirrorRear;
    const p = srv.picture[name];
    const filter = srv.video_mode === "mjpeg"
      ? `brightness(${(1 + p.brightness * 1.6).toFixed(2)}) contrast(${p.contrast}) saturate(${p.saturation})` : "";
    for (const el of [$(`cam-${name}`), $(`vid-${name}`)]) {
      el.classList.toggle("rot180", rot);
      el.classList.toggle("mirror", mir);
      el.style.filter = filter;
    }
  }
}

function applyLayout() {
  document.body.classList.remove("layout-side", "layout-pip", "layout-equal");
  document.body.classList.add(`layout-${view.layout}`);
  document.body.classList.toggle("swapped", view.swapped);
  setTimeout(() => map && map.invalidateSize(), 60);
}

const mirror = $("mirror-rear");
mirror.checked = view.mirrorRear;
mirror.onchange = () => { view.mirrorRear = mirror.checked; saveView(); applyCamStyle(); };
document.querySelectorAll(".cam .swap").forEach((b) => {
  b.onclick = (e) => { e.stopPropagation(); view.swapped = !view.swapped; saveView(); applyLayout(); };
  b.ondblclick = (e) => e.stopPropagation();
});
applyLayout();

const live = {};               // latest numbers per camera, for the settings panel
const targetFps = (name) => (srv.target_fps && srv.target_fps[name]) || srv.video_fps;

// The relay server: what the NUC reports about sending each camera to it, and - with "Video from" on
// Automatic - moving this screen's picture to the relay once the relay has had that camera for 15 s.
let relayMoved = 0;
function showRelay(r) {
  const el = $("relay-now");
  if (!r || !r.host) { if (el) el.textContent = ""; return ""; }
  const line = ["front", "rear"].map((n) => {
    const c = r[n];
    return !c ? `${n}: waiting` : c.up ? `${n} ✓ ${(c.kbps / 1000).toFixed(1)} Mbit/s${c.rtt_ms != null ? `, ${Math.round(c.rtt_ms)} ms` : ""}`
                                       : `${n}: not reaching it (${c.error || c.state})`;
  }).join(" · ");
  if (el) el.textContent = `Now: ${line}.`;
  if (view.via === "auto" && !r.lan && srv && srv.video_mode === "webrtc" && Date.now() - relayMoved > 30000) {
    for (const [name, c] of Object.entries(cams)) {
      if (c.player && c.player.via === "bike" && c.player.playing && r[name] && r[name].up && r[name].up_s >= 15) {
        relayMoved = Date.now();
        c.player.stop(); c.player.start();
      }
    }
  }
  return `Relay server ${r.host}: ${line}`;
}

function showNet(n, relayLine) {        // the "4G" pill: modem signal, internet round trip, how each viewer is connected
  if (!n || !n.grade) return;
  const m = n.modem || {};
  const sig = m.rsrp != null ? `${m.rsrp.toFixed(0)} dBm` : m.bars != null ? `${m.bars} bars` : "";
  const label = (m.type || "NET").toString().replace(/^LTE.*$/i, "4G");
  pill("pill-net", { good: "ok", fair: "warn", poor: "bad", down: "bad" }[n.grade] || "",
       n.grade === "down" ? `${label} OFFLINE` : [label, sig, n.rtt_ms != null ? `${n.rtt_ms} ms` : ""].filter(Boolean).join(" · "));
  const viewers = (n.viewers || []).map((v) => `${v.name}: ${v.path}`).join("\n");
  $("pill-net").title = [`The bike's internet: ${n.grade}${n.why ? ` (${n.why})` : ""}`,
    m.operator ? `Operator: ${m.operator}${m.band ? `, ${m.band}` : ""}` : "",
    viewers ? `Viewers over Tailscale:\n${viewers}` : "", relayLine || ""].filter(Boolean).join("\n");
}

async function pollStatus() {
  try {
    const s = await (await fetch("/api/status", { cache: "no-store" })).json();
    window.dispatchEvent(new CustomEvent("bike:status", { detail: s }));    // for tasks.js (ride track)
    showNet(s.net, showRelay(s.relay));
    showImu(s.imu, s.head);
    for (const [name, c] of Object.entries(cams)) {
      const st = s.cameras[name];
      const srcDown = !st || st.frame_age === null || st.frame_age > 3;
      const ns = c.box.querySelector(".nosignal");
      if (ns) {          // why there is no picture: the camera on the bike, or the connection to it
        ns.textContent = srcDown ? `NO SIGNAL · ${name} camera: ${(st && st.hint) || "not found"}`
                                 : "NO SIGNAL · reconnecting (connection to the bike)";
      }
      if (c.player) {
        await c.player.check();
        const down = srcDown || !c.player.playing;
        const fps = c.player.fps || (st && st.fps) || 0;
        c.box.classList.toggle("offline", down);
        pill(`pill-${name}`, down ? "bad" : fps < 0.66 * targetFps(name) ? "warn" : "ok",
          `${name.toUpperCase()} ${down ? "--" : `${fps.toFixed(0)} fps · ${(c.player.kbps / 1000).toFixed(1)} Mb/s`}`
          + (useTcp ? " · TCP" : ""));
        live[name] = { fps: down ? null : fps, kbps: c.player.kbps, rtt: c.player.rtt, buffer: c.player.buffer,
                       lost: c.player.lost };
      } else {
        c.box.classList.toggle("offline", srcDown);
        pill(`pill-${name}`, srcDown ? "bad" : st.fps < 0.66 * targetFps(name) ? "warn" : "ok",
          `${name.toUpperCase()} ${srcDown ? "--" : st.fps.toFixed(0) + " fps"}`);
        if (c.wasDown && !srcDown) c.load();     // camera came back → reconnect the <img>
        c.wasDown = srcDown;
        live[name] = { fps: srcDown ? null : st.fps, kbps: st.frame_kb ? st.frame_kb * 8 * st.fps : null,
                       rtt: null, buffer: null, lost: null };
      }
    }
    liveAuto = s.video && s.video.auto;
    autoTransport(s);
    renderLive();
    reportToNuc();
  } catch { delete live.front; }
  renderPredictionTest();
}

// "auto" transport: after 3 checks in a row (6 s) with packet loss, or with the NUC sending but nothing
// arriving, move this browser's video to TCP (remembered for 30 min, then UDP is tried again).
function autoTransport(s) {
  if (view.transport !== "auto" || useTcp || srv.video_mode !== "webrtc") { lossRuns = 0; return; }
  const lossy = Object.entries(cams).some(([name, c]) => {
    if (!c.player || !c.player.pc) return false;
    const sending = s.cameras[name] && s.cameras[name].frame_age !== null && s.cameras[name].frame_age < 3;
    return c.player.lostPct > 5 || (sending && !c.player.playing && c.player.pc.connectionState === "connected");
  });
  lossRuns = lossy ? lossRuns + 1 : 0;
  if (lossRuns >= 3) {
    lossRuns = 0;
    useTcp = true;
    view.autoTcpUntil = Date.now() + 30 * 60 * 1000;
    saveView();
    console.info("video: packets keep getting lost on UDP - switching this browser to TCP");
    reconnectVideo();
  }
}

// Tell the NUC how the video arrives here, so it can lower or raise the quality by itself.
const VIEWER_ID = Math.random().toString(36).slice(2, 10);
let lastReport = 0, liveAuto = null;
function reportToNuc() {
  if (srv.video_mode !== "webrtc" || performance.now() - lastReport < 3900) return;
  lastReport = performance.now();
  const report = {};
  for (const [name, c] of Object.entries(cams)) if (c.player) {
    report[name] = { playing: c.player.playing, fps: Math.round(c.player.fps || 0), lost_pct: +c.player.lostPct.toFixed(1),
                     transport: useTcp ? "tcp" : "udp" };
  }
  fetch("/api/viewer-report", { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id: VIEWER_ID, visible: document.visibilityState === "visible", cams: report }) })
    .catch(() => {});
}

// ============================== SETTINGS PANEL ==============================
const panel = $("settings");
let draft = null;              // what the form shows; sent with "Apply to the NUC"
let picCam = "front";
const SIZE_LABEL = { "1920x1080": "1920 × 1080 (1080p)", "1280x720": "1280 × 720 (720p)",
                     "800x600": "800 × 600", "640x480": "640 × 480" };
const PRESETS = {
  lowdelay: { video_mode: "webrtc", video_size: "1280x720", video_fps: 30, bitrate_kbps: { front: 1500, rear: 700 },
              keyframe_s: 1, quality: "fast" },
  balanced: { video_mode: "webrtc", video_size: "1920x1080", video_fps: 30, bitrate_kbps: { front: 3000, rear: 1500 },
              keyframe_s: 1, quality: "balanced" },
  quality:  { video_mode: "webrtc", video_size: "1920x1080", video_fps: 30, bitrate_kbps: { front: 6000, rear: 3000 },
              keyframe_s: 2, quality: "best" },
};
const SEND_KEYS = ["video_mode", "video_size", "video_fps", "keyframe_s", "quality", "bitrate_kbps", "picture",
                   "rotate_180", "imu_x", "imu_z", "head_x", "head_z", "auto_quality", "rear_light", "relay"];
const clone = (o) => JSON.parse(JSON.stringify(o));
const fmtPic = {
  brightness: (v) => (v > 0 ? "+" : "") + v.toFixed(2), contrast: (v) => "×" + v.toFixed(2),
  saturation: (v) => "×" + v.toFixed(2), gamma: (v) => v.toFixed(2), sharpness: (v) => v.toFixed(1),
};

function fillSelect(id, values, label) {
  const el = $(id);
  el.innerHTML = "";
  for (const v of values) {
    const o = document.createElement("option");
    o.value = String(v); o.textContent = label(v); el.appendChild(o);
  }
}

function buildForm() {
  const o = srv.options;
  fillSelect("s-size", o.video_size, (v) => SIZE_LABEL[v] || v);
  fillSelect("s-fps", o.video_fps, (v) => `${v} fps`);
  fillSelect("s-key", o.keyframe_s, (v) => `${v} s`);
  for (const cam of ["front", "rear"]) {
    const r = $(`s-br-${cam}`); r.min = o.bitrate_kbps[0]; r.max = o.bitrate_kbps[1];
  }
  for (const [k, [lo, hi]] of Object.entries(o.picture)) { const r = $(`p-${k}`); r.min = lo; r.max = hi; }
  $("v-lowlat").disabled = !LOWLAT_OK;
  if (!LOWLAT_OK) $("lowlat-hint").textContent = "Not available in this browser: it manages its playback buffer by itself (Safari does).";
}

function showDraft() {
  $("s-mode").value = draft.video_mode;
  $("s-size").value = draft.video_size;
  $("s-fps").value = String(draft.video_fps);
  $("s-key").value = String(draft.keyframe_s);
  $("s-quality").value = draft.quality;
  $("s-auto").checked = draft.auto_quality !== false;
  $("s-rearlight").checked = draft.rear_light !== false;
  if (document.activeElement !== $("s-relay")) $("s-relay").value = draft.relay || "";
  for (const cam of ["front", "rear"]) {
    $(`s-br-${cam}`).value = draft.bitrate_kbps[cam];
    $(`o-br-${cam}`).textContent = `${(draft.bitrate_kbps[cam] / 1000).toFixed(1)} Mbit/s`;
  }
  const p = draft.picture[picCam];
  for (const k of Object.keys(fmtPic)) { $(`p-${k}`).value = p[k]; $(`o-${k}`).textContent = fmtPic[k](p[k]); }
  $("p-rot").checked = draft.rotate_180.includes(picCam);
  document.querySelectorAll("#pic-cam button").forEach((b) => b.classList.toggle("on", b.dataset.cam === picCam));

  const webrtc = draft.video_mode === "webrtc", encodes = webrtc && srv.encoder !== "camera";
  document.querySelectorAll(".webrtc-only").forEach((r) => r.classList.toggle("disabled", !encodes));
  document.querySelectorAll(".pic-src").forEach((r) => r.classList.toggle("disabled", !encodes));
  $("pic-tag").textContent = encodes ? "made on the NUC, everyone sees it" : "applied by each browser (MJPEG mode)";
  if (draft.imu_x) { $("i-x").value = draft.imu_x; $("i-z").value = draft.imu_z; }
  if (draft.head_x) { $("h-x").value = draft.head_x; $("h-z").value = draft.head_z; }
  $("v-layout").value = view.layout;
  $("v-lowlat").checked = view.lowLat;
  $("v-transport").value = view.transport;
  $("v-via").value = view.via;
  const changed = SEND_KEYS.some((k) => JSON.stringify(draft[k]) !== JSON.stringify(srv[k]));
  $("set-apply").disabled = !changed;
  if (changed) setMsg("Not applied yet.");
}

function setMsg(text, err = false) { const m = $("set-msg"); m.textContent = text; m.classList.toggle("err", err); }

function renderLive() {
  if (!panel.classList.contains("open")) return;
  const f = (v, unit, d = 0) => (v === null || v === undefined || Number.isNaN(v) ? "--" : `${v.toFixed(d)} ${unit}`);
  const rows = [["", "Front", "Rear"],
    ["Frames", ...["front", "rear"].map((n) => f(live[n]?.fps, "fps"))],
    ["Data", ...["front", "rear"].map((n) => f(live[n]?.kbps != null ? live[n].kbps / 1000 : null, "Mbit/s", 1))],
    ["Round trip", ...["front", "rear"].map((n) => f(live[n]?.rtt, "ms"))],
    ["Buffer", ...["front", "rear"].map((n) => f(live[n]?.buffer, "ms"))],
    ["Lost packets", ...["front", "rear"].map((n) => (live[n]?.lost ?? "--").toString())],
    ["Transport", ...["front", "rear"].map(() => (srv.video_mode !== "webrtc" ? "HTTP" : useTcp ? "TCP" : "UDP"))],
    ["From", ...["front", "rear"].map((n) => (cams[n]?.player?.via === "relay" ? "relay server" : "bike"))]];
  if (liveAuto) {
    const a = liveAuto;
    $("auto-now").textContent = !a.enabled ? `Automatic quality is off. Now: ${a.now}.`
      : a.step === 0 ? `Full quality (${a.now}). ${a.viewers} viewer${a.viewers === 1 ? "" : "s"}.`
      : `Lowered ${a.step} of ${a.steps} steps: ${a.now} - ${a.reason}. ${a.viewers} viewer${a.viewers === 1 ? "" : "s"}.`;
  }
  $("live").innerHTML = rows.map((r, i) => r.map((c, j) =>
    `<span class="${i === 0 || j === 0 ? "h" : "v"}">${c}</span>`).join("")).join("");
}

function openPanel(open) {
  panel.classList.toggle("open", open);
  panel.setAttribute("aria-hidden", String(!open));
  if (open) { draft = clone(srv); showDraft(); setMsg(""); renderLive(); $("set-close").focus(); }
}
$("btn-settings").onclick = () => openPanel(!panel.classList.contains("open"));
$("set-close").onclick = () => openPanel(false);
addEventListener("keydown", (e) => { if (e.key === "Escape" && panel.classList.contains("open")) openPanel(false); });

$("s-mode").onchange = (e) => { draft.video_mode = e.target.value; showDraft(); };
$("s-size").onchange = (e) => { draft.video_size = e.target.value; showDraft(); };
$("s-fps").onchange = (e) => { draft.video_fps = Number(e.target.value); showDraft(); };
$("s-key").onchange = (e) => { draft.keyframe_s = Number(e.target.value); showDraft(); };
$("s-quality").onchange = (e) => { draft.quality = e.target.value; showDraft(); };
$("s-auto").onchange = (e) => { draft.auto_quality = e.target.checked; showDraft(); };
$("s-rearlight").onchange = (e) => { draft.rear_light = e.target.checked; showDraft(); };
$("s-relay").oninput = (e) => { draft.relay = e.target.value.trim(); showDraft(); };
for (const cam of ["front", "rear"]) {
  $(`s-br-${cam}`).oninput = (e) => { draft.bitrate_kbps[cam] = Number(e.target.value); showDraft(); };
}
for (const k of Object.keys(fmtPic)) {
  $(`p-${k}`).oninput = (e) => { draft.picture[picCam][k] = Number(e.target.value); showDraft(); };
}
$("p-rot").onchange = (e) => {
  const set = new Set(draft.rotate_180);
  e.target.checked ? set.add(picCam) : set.delete(picCam);
  draft.rotate_180 = [...set].sort(); showDraft();
};
$("p-reset").onclick = () => { draft.picture[picCam] = clone(srv.options.picture_default); showDraft(); };
document.querySelectorAll("#pic-cam button").forEach((b) => { b.onclick = () => { picCam = b.dataset.cam; showDraft(); }; });
document.querySelectorAll(".presets button").forEach((b) => {
  b.onclick = () => { Object.assign(draft, clone(PRESETS[b.dataset.preset])); showDraft(); };
});
$("i-x").onchange = (e) => { draft.imu_x = e.target.value; showDraft(); };
$("i-z").onchange = (e) => { draft.imu_z = e.target.value; showDraft(); };
$("i-level").onclick = async () => {
  const msg = $("imu-msg");
  msg.classList.remove("err");
  msg.textContent = "Measuring…";
  try {
    const res = await (await fetch("/api/imu/level", { method: "POST" })).json();
    if (!res.ok) throw new Error(res.error);
    msg.textContent = `Level set (sensor tilt corrected: roll ${res.level.roll}°, pitch ${res.level.pitch}°).`;
  } catch (e) { msg.textContent = `Not set: ${e.message}`; msg.classList.add("err"); }
};
function showImu(imu, head) {
  if (imu) {
    $("imu-tag").textContent = imu.connected
      ? `${imu.src} on ${imu.port} · ${imu.rate_hz} samples/s` : "not connected";
    $("i-level").disabled = !imu.connected;
  }
  if (head) {
    $("head-tag").textContent = head.connected
      ? `${head.name || "connected"} · ${head.rate_hz} samples/s` : head.state || "not connected";
    $("h-center").disabled = !head.connected;
  }
}
$("h-x").onchange = (e) => { draft.head_x = e.target.value; showDraft(); };
$("h-z").onchange = (e) => { draft.head_z = e.target.value; showDraft(); };
$("h-center").onclick = async () => {
  const msg = $("head-msg");
  msg.classList.remove("err");
  msg.textContent = "Measuring…";
  try {
    const res = await (await fetch("/api/head/center", { method: "POST" })).json();
    if (!res.ok) throw new Error(res.error);
    msg.textContent = `Centred (helmet sensor tilt corrected: roll ${res.level.roll}°, pitch ${res.level.pitch}°).`;
  } catch (e) { msg.textContent = `Not centred: ${e.message}`; msg.classList.add("err"); }
};
$("v-layout").onchange = (e) => { view.layout = e.target.value; saveView(); applyLayout(); };
$("v-transport").onchange = (e) => {
  view.transport = e.target.value;
  view.autoTcpUntil = 0;
  saveView();
  useTcp = view.transport === "tcp";
  lossRuns = 0;
  reconnectVideo();
};
$("v-via").onchange = (e) => {
  view.via = e.target.value; saveView();
  relayMoved = 0;
  reconnectVideo();
};
$("v-lowlat").onchange = (e) => {
  view.lowLat = e.target.checked; saveView();
  Object.values(cams).forEach((c) => c.player && applyLowLatency(c.player.pc));
};

$("set-apply").onclick = async () => {
  const body = Object.fromEntries(SEND_KEYS.map((k) => [k, draft[k]]));
  $("set-apply").disabled = true;
  setMsg("Applying… the video pauses for a few seconds.");
  try {
    const r = await fetch("/api/settings", { method: "POST", headers: { "Content-Type": "application/json" },
                                             body: JSON.stringify(body) });
    const res = await r.json();
    if (!res.ok) throw new Error((res.errors || ["refused"]).join("; "));
    if (res.reload) { setMsg("Saved. Reloading for the new video mode…"); setTimeout(() => location.reload(), 2500); return; }
    srv = res.settings; draft = clone(srv);
    applyCamStyle(); showDraft();
    setMsg(res.restarted ? "Saved. The video is reconnecting…" : "Saved.");
    if (res.restarted) {
      setTimeout(reconnectVideo, 1500);
      setTimeout(() => { if ($("set-apply").disabled) setMsg("Saved."); }, 6000);
    }
  } catch (e) {
    setMsg(`Not applied: ${e.message}`, true);
    $("set-apply").disabled = false;
  }
};

(async function initVideo() {
  try { srv = await (await fetch("/api/settings", { cache: "no-store" })).json(); }
  catch { srv = null; }
  if (!srv || !srv.options) {             // older server: fall back to MJPEG with neutral settings
    const neutral = { brightness: 0, contrast: 1, saturation: 1, gamma: 1, sharpness: 0 };
    srv = { video_mode: "mjpeg", video_fps: 30, rotate_180: [], picture: { front: neutral, rear: neutral },
            options: null };
    $("btn-settings").disabled = true;
  } else {
    buildForm();
  }
  setupCam("front");
  setupCam("rear");
  applyCamStyle();
  setInterval(pollStatus, 2000); pollStatus();
})();
addEventListener("pagehide", () => Object.values(cams).forEach((c) => c.player && c.player.stop()));

// ============================== MAP ==============================
let map = null, trackLine = null, bikeMarker = null, lastPos = null;
if (window.L) {
  map = L.map("map", { zoomControl: true, attributionControl: true }).setView([32.08, 34.78], 16);
  L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png",
    { maxZoom: 19, attribution: "© OpenStreetMap" }).addTo(map);
  trackLine = L.polyline([], { color: "#4cc9f0", weight: 4, opacity: 0.8 }).addTo(map);
  bikeMarker = L.marker([0, 0], {
    icon: L.divIcon({ className: "bike-marker", html: '<div class="arrow"></div>', iconSize: [24, 28] }),
  });
} else {
  $("map").innerHTML = '<div class="nomap">Map tiles need internet.<br>(See README for offline maps.)</div>';
}

function updateMap(gps) {
  if (!map || !gps || !gps.fix || !gps.lat) return;
  const pos = [gps.lat, gps.lon];
  if (lastPos && lastPos[0] === pos[0] && lastPos[1] === pos[1]) return;
  lastPos = pos;
  if (!map.hasLayer(bikeMarker)) { bikeMarker.addTo(map); map.setView(pos, 17); }
  bikeMarker.setLatLng(pos);
  const arrow = bikeMarker.getElement()?.querySelector(".arrow");
  if (arrow) arrow.style.transform = `rotate(${gps.course || 0}deg)`;
  trackLine.addLatLng(pos);
  if ($("follow").checked) map.panTo(pos, { animate: false });
}

// ============================== AVATAR + G-METER ==============================
const avatar = $("avatar"), bike = $("bike"), arc = $("lean-arc");
const pt = (deg, r) => [100 + r * Math.sin((deg * Math.PI) / 180), 180 - r * Math.cos((deg * Math.PI) / 180)];

(function drawLeanScale() {             // ticks every 15°, labels, and a red band from 45° (fall risk)
  const g = $("lean-scale"), NS = "http://www.w3.org/2000/svg";
  const add = (tag, attrs, text) => {
    const e = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
    if (text) e.textContent = text;
    g.appendChild(e);
  };
  for (const s of [-1, 1]) {
    const [x1, y1] = pt(45 * s, 123), [x2, y2] = pt(65 * s, 123);
    add("path", { d: `M${x1.toFixed(1)} ${y1.toFixed(1)} A123 123 0 0 ${s > 0 ? 1 : 0} ${x2.toFixed(1)} ${y2.toFixed(1)}`,
                  class: "danger-band" });
  }
  for (let a = -60; a <= 60; a += 15) {
    const major = a % 30 === 0;
    const [x1, y1] = pt(a, 116), [x2, y2] = pt(a, major ? 131 : 126);
    add("line", { x1: x1.toFixed(1), y1: y1.toFixed(1), x2: x2.toFixed(1), y2: y2.toFixed(1),
                  class: major ? "tick major" : "tick" });
    if (Math.abs(a) >= 30) {                    // 15° has a tick only: its label would sit on the mirror
      const [tx, ty] = pt(a, 143);
      add("text", { x: tx.toFixed(1), y: (ty + 3.5).toFixed(1), class: "tick-label", "text-anchor": "middle" },
          `${Math.abs(a)}°`);
    }
  }
})();

let maxL = 0, maxR = 0;
function showMax() {
  for (const [id, v, sign] of [["max-l", maxL, -1], ["max-r", maxR, 1]]) {
    const m = $(id);
    m.setAttribute("visibility", v > 2 ? "visible" : "hidden");
    m.setAttribute("transform", `rotate(${(sign * v).toFixed(1)} 100 180)`);
  }
  $("maxlean").textContent = maxL > 2 || maxR > 2 ? `${maxL.toFixed(0)}° / ${maxR.toFixed(0)}°` : "--";
}
$("maxlean").onclick = () => { maxL = maxR = 0; showMax(); };

function setLean(roll) {
  bike.setAttribute("transform", `rotate(${roll.toFixed(1)} 100 180)`);
  const r = 120, [x, y] = pt(roll, r);           // arc from upright to the current lean
  arc.setAttribute("d", `M100 ${180 - r} A${r} ${r} 0 0 ${roll >= 0 ? 1 : 0} ${x.toFixed(1)} ${y.toFixed(1)}`);
  avatar.classList.toggle("danger", Math.abs(roll) > 45);
  if (roll < 0 && -roll > maxL) { maxL = -roll; showMax(); }
  if (roll > 0 && roll > maxR) { maxR = roll; showMax(); }
}

const gm = $("gmeter"), gx = gm.getContext("2d");
const gTrail = [];
function drawG(lat, long) {
  const W = gm.width, c = W / 2, scale = (W / 2 - 10) / 1.0;   // 1 g at the edge
  gx.clearRect(0, 0, W, W);
  gx.strokeStyle = "#30363d"; gx.lineWidth = 1;
  for (const g of [0.25, 0.5, 0.75, 1.0]) { gx.beginPath(); gx.arc(c, c, g * scale, 0, 2 * Math.PI); gx.stroke(); }
  gx.beginPath(); gx.moveTo(c, 4); gx.lineTo(c, W - 4); gx.moveTo(4, c); gx.lineTo(W - 4, c); gx.stroke();
  gx.fillStyle = "#8b949e"; gx.font = "10px system-ui";
  gx.fillText("accel", c + 3, 12); gx.fillText("brake", c + 3, W - 4);
  gTrail.push([lat, long]); if (gTrail.length > 40) gTrail.shift();
  gTrail.forEach(([la, lo], i) => {
    gx.fillStyle = `rgba(76,201,240,${(i / gTrail.length) * 0.5})`;
    gx.beginPath(); gx.arc(c + la * scale, c - lo * scale, 3, 0, 2 * Math.PI); gx.fill();
  });
  const mag = Math.hypot(lat, long);
  gx.fillStyle = mag > 0.6 ? "#f85149" : mag > 0.35 ? "#d29922" : "#4cc9f0";
  gx.beginPath(); gx.arc(c + lat * scale, c - long * scale, 7, 0, 2 * Math.PI); gx.fill();
}
drawG(0, 0); setLean(0);

// ============================== TELEMETRY ==============================
const fmt = (v, d = 0) => {
  if (v === undefined || v === null || Number.isNaN(Number(v))) return "--";
  const s = Number(v).toFixed(d);
  return /^-0(\.0+)?$/.test(s) ? s.slice(1) : s;      // no "-0"
};
const COMPASS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"];

let predictionGpsSpeed = null, predictionGpsExpires = 0;
function onTelemetry(m) {
  const imuOk = m.imu && m.imu_age !== null && m.imu_age < 1;
  const gpsOk = m.gps && m.gps.fix && m.gps_age !== null && m.gps_age < 3;

  pill("pill-imu", imuOk ? "ok" : "bad", "IMU");
  pill("pill-gps", gpsOk ? "ok" : m.gps && m.gps_age < 3 ? "warn" : "bad",
    `GPS ${m.gps ? fmt(m.gps.sats) : "--"} sat`);

  predictionGpsSpeed = gpsOk && Number.isFinite(m.gps.speed) && m.gps.speed >= 0 ? m.gps.speed : null;
  predictionGpsExpires = performance.now() + (3 - m.gps_age) * 1000;
  if ($("prediction-source").value === "gps") renderPredictionTest();
  $("speed").textContent = gpsOk ? fmt(m.gps.speed) : "--";
  $("speed").parentElement.classList.toggle("stale", !gpsOk);
  if (gpsOk) {
    const c = m.gps.course || 0;
    $("course").textContent = `${fmt(c)}° ${COMPASS[Math.round(c / 45) % 8]}`;
    $("alt").textContent = fmt(m.gps.alt);
    updateMap(m.gps);
  }
  $("sats").textContent = m.gps ? fmt(m.gps.sats) : "--";

  if (imuOk) {
    const i = m.imu;
    setLean(i.roll);
    $("roll").textContent = `${i.roll > 0 ? "R" : i.roll < 0 ? "L" : ""} ${fmt(Math.abs(i.roll))}°`;
    $("pitch").textContent = `${fmt(i.pitch)}°`;
    $("longg").textContent = fmt(i.long_g, 2);
    drawG(i.lat_g, i.long_g);
  }
  document.querySelector(".attitude").classList.toggle("stale", !imuOk);
  document.querySelector(".att-values").classList.toggle("stale", !imuOk);
  onHead(m);
}

// ============================== HEAD (helmet sensor) ==============================
const headGauge = $("head-gauge"), hvHead = $("hv-head"), helmet = $("helmet");
function onHead(m) {
  const ok = m.head && m.head_age !== null && m.head_age < 1;
  pill("pill-head", ok ? "ok" : "", "HEAD");
  headGauge.classList.toggle("stale", !ok);
  if (!ok) {
    $("head-look").textContent = "--"; $("head-more").textContent = "head";
    helmet.setAttribute("transform", "rotate(0 100 57)");
    return;
  }
  const h = m.head, yaw = Math.max(-100, Math.min(100, h.yaw));
  hvHead.setAttribute("transform", `rotate(${(-yaw).toFixed(1)} 60 66)`);        // + yaw = looking left
  helmet.setAttribute("transform", `rotate(${Math.max(-40, Math.min(40, h.tilt)).toFixed(1)} 100 57)`);
  $("head-look").textContent = Math.abs(h.yaw) < 8 ? "ahead" : `${h.yaw > 0 ? "L" : "R"} ${fmt(Math.abs(h.yaw))}°`;
  $("head-more").textContent = h.pitch < -8 ? `down ${fmt(-h.pitch)}°`
    : h.pitch > 8 ? `up ${fmt(h.pitch)}°`
    : Math.abs(h.tilt) >= 5 ? `tilt ${fmt(Math.abs(h.tilt))}° ${h.tilt > 0 ? "R" : "L"}` : "head level";
  headGauge.classList.toggle("away", Math.abs(h.yaw) > 35 || h.pitch < -25);
}

// ============================== EVENTS ==============================
const ICON = { bump: "〰️", jolt: "💥", hard_brake: "🛑", emergency_stop: "🚨", stop: "⏸️", fall: "⚠️",
               head_check: "👀", eyes_off: "🙈", camera: "📷", power: "⚡", network: "📶" };
const COLOR = { info: "#4cc9f0", warn: "#d29922", alarm: "#f85149" };
let soundOn = false, audioCtx = null;

$("btn-sound").onclick = () => {
  soundOn = !soundOn;
  $("btn-sound").textContent = soundOn ? "🔔" : "🔇";
  if (soundOn && !audioCtx) audioCtx = new AudioContext();
};
$("btn-clear").onclick = () => { $("event-list").innerHTML = ""; };

function beep() {
  if (!soundOn || !audioCtx) return;
  for (let k = 0; k < 3; k++) {
    const o = audioCtx.createOscillator(), g = audioCtx.createGain();
    o.frequency.value = 880; o.connect(g); g.connect(audioCtx.destination);
    const t = audioCtx.currentTime + k * 0.25;
    g.gain.setValueAtTime(0.25, t); g.gain.exponentialRampToValueAtTime(0.001, t + 0.2);
    o.start(t); o.stop(t + 0.2);
  }
}

function addEvent(e, live) {
  const li = document.createElement("li");
  li.className = `${e.level}${live ? " new" : ""}`;
  const when = new Date(e.ts * 1000).toLocaleTimeString();
  li.innerHTML = `<span class="ico">${ICON[e.kind] || "•"}</span><span></span>
                  <span class="when">${when} · ${fmt(e.speed)} km/h</span>`;
  li.children[1].textContent = e.msg;
  if (e.lat && map) li.style.cursor = "pointer", li.onclick = () => map.setView([e.lat, e.lon], 18);
  const list = $("event-list");
  list.prepend(li);
  while (list.children.length > 100) list.lastChild.remove();

  if (e.lat && map) {
    L.circleMarker([e.lat, e.lon], { radius: e.level === "alarm" ? 9 : 6, color: COLOR[e.level],
      fillOpacity: 0.8, weight: 2 }).bindTooltip(`${e.msg}<br>${when}`).addTo(map);
  }
  if (live && e.level === "alarm") {
    const ov = $("alarm-overlay");
    ov.classList.remove("on"); void ov.offsetWidth; ov.classList.add("on");
    beep();
  }
}

// ============================== WEBSOCKET ==============================
let backoff = 500;
function connect() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  ws.onopen = () => { backoff = 500; pill("pill-ws", "ok", "LINK"); };
  ws.onclose = () => {
    predictionGpsSpeed = null;
    renderPredictionTest();
    pill("pill-ws", "bad", "LINK");
    setTimeout(connect, backoff); backoff = Math.min(backoff * 2, 5000);
  };
  ws.onmessage = (ev) => {
    const m = JSON.parse(ev.data);
    window.dispatchEvent(new CustomEvent("bike:ws", { detail: m }));    // for tasks.js (ride tasks + recording)
    if (m.type === "telemetry") onTelemetry(m);
    else if (m.type === "video_restart") setTimeout(reconnectVideo, 1500);   // the NUC changed the quality
    else if (m.type === "event") addEvent(m, true);
    else if (m.type === "hello") {
      $("event-list").innerHTML = "";
      m.events.forEach((e) => addEvent(e, false));
      if (trackLine && m.track.length) {
        trackLine.setLatLngs(m.track);
        map.fitBounds(trackLine.getBounds(), { maxZoom: 17 });
      }
    }
  };
}
connect();
// Illustrative ground perspective. Distance is measured forward from the fixed near edge.
function renderPredictionTest() {
  const element = id => document.getElementById(id);
  const useGps = element("prediction-source").value === "gps";
  element("prediction-speed").disabled = useGps;
  const gpsSpeed = performance.now() < predictionGpsExpires ? predictionGpsSpeed : null;
  const speed = useGps ? gpsSpeed : Math.min(300, Math.max(0, Number(element("prediction-speed").value)));
  const source = element("prediction-delay").value;
  const front = live.front;
  const ready = front?.fps > 0 && Number.isFinite(front.rtt) && Number.isFinite(front.buffer);
  const delay = source === "live" ? (ready ? 100 + front.rtt / 2 + front.buffer : null) : Number(source);
  const metres = speed / 3.6 * delay / 1000;
  element("prediction-preview").hidden = !element("prediction-enabled").checked;
  const media = element("vid-front").hidden ? element("cam-front") : element("vid-front");
  const width = media.videoWidth || media.naturalWidth || 1600;
  const height = media.videoHeight || media.naturalHeight || 900;
  element("prediction-frame").setAttribute("viewBox", `0 0 ${width} ${height}`);
  const scale = 3 / (3 + metres);
  const imageBottom = 1000;
  const farY = imageBottom - 435 * (1 - scale);
  const farX = 500 + 285 * scale;
  element("prediction-strip").setAttribute("visibility", metres ? "visible" : "hidden");
  element("prediction-road").setAttribute("points", `215,${imageBottom} 785,${imageBottom} ${farX},${farY} ${1000-farX},${farY}`);
  element("prediction-arrow").setAttribute("d", `M${farX} ${farY} H796 M796 ${farY} V${imageBottom} m-5 -10 l5 10 5 -10 M791 ${farY+10} l5 -10 5 10`);
  const label = useGps ? "GPS" : "TEST";
  element("prediction-reading").textContent = speed === null ? "Waiting for GPS speed"
    : delay === null ? label + " · waiting for video latency"
    : `${label} · ${source === "live" ? "≈ " : ""}${Math.round(delay)} ms · ${metres.toFixed(2)} m`;
}
for (const id of ["prediction-enabled", "prediction-source", "prediction-speed", "prediction-delay"]) {
  document.getElementById(id).addEventListener("input", renderPredictionTest);
}
renderPredictionTest();
$("vid-front").addEventListener("resize", renderPredictionTest);
$("cam-front").addEventListener("load", renderPredictionTest);
