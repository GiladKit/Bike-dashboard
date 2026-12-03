"use strict";
const $ = (id) => document.getElementById(id);
const fmt = (v, d = 0) => {
  if (v === undefined || v === null || Number.isNaN(Number(v))) return "--";
  const s = Number(v).toFixed(d);
  return /^-0(\.0+)?$/.test(s) ? s.slice(1) : s;
};
function pill(id, cls, text) {
  const el = $(id); if (!el) return;
  el.className = `pill ${cls}`; if (text !== undefined) el.textContent = text;
}
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

let INFO = null;

// ============================================================ WebRTC (WHEP) video
// MediaMTX on the Pi serves each camera at http://<pi>:8889/<name>/whep.
class WhepPlayer {
  constructor(name, tile) {
    this.name = name; this.tile = tile;
    this.video = tile.querySelector("video");
    this.stateEl = tile.querySelector(".state");
    this.statsEl = tile.querySelector(".vstats");
    this.pc = null; this.session = null; this.retry = 1000; this.timer = null;
    this.lastBytes = 0; this.lastT = 0; this.stats = {}; this.camDown = null;
  }
  url() { return `${location.protocol}//${location.hostname}:${INFO.webrtc_port}/${this.name}/whep`; }
  setState(text) { this.stateEl.textContent = text; this.tile.classList.toggle("playing", !text); }

  async start() {
    this.close();
    this.setState(this.camDown || "CONNECTING…");
    const pc = new RTCPeerConnection({ iceServers: [] });   // Tailscale/LAN: no STUN needed
    this.pc = pc;
    pc.addTransceiver("video", { direction: "recvonly" });
    pc.ontrack = (ev) => {
      // ask the browser to keep its jitter buffer as small as possible (lowest delay)
      try { ev.receiver.jitterBufferTarget = 0; } catch { /* not supported */ }
      try { ev.receiver.playoutDelayHint = 0; } catch { /* not supported */ }
      this.video.srcObject = ev.streams[0] || new MediaStream([ev.track]);
      this.video.play().catch(() => {});
    };
    pc.onconnectionstatechange = () => {
      const s = pc.connectionState;
      if (s === "connected") { this.retry = 1000; this.setState(""); }
      if (s === "failed" || s === "closed") this.schedule("CONNECTION LOST");
      if (s === "disconnected") {
        this.setState("RECONNECTING…");
        setTimeout(() => { if (pc.connectionState === "disconnected") this.schedule("CONNECTION LOST"); }, 3000);
      }
    };
    try {
      await pc.setLocalDescription(await pc.createOffer());
      await new Promise((resolve) => {                    // wait for local ICE candidates
        if (pc.iceGatheringState === "complete") return resolve();
        const t = setTimeout(resolve, 1500);
        pc.addEventListener("icegatheringstatechange", () => {
          if (pc.iceGatheringState === "complete") { clearTimeout(t); resolve(); }
        });
      });
      const res = await fetch(this.url(), {
        method: "POST", headers: { "Content-Type": "application/sdp" }, body: pc.localDescription.sdp,
      });
      if (res.status === 404) throw new Error("NO SIGNAL — camera not streaming");
      if (res.status !== 201) throw new Error(`video server said ${res.status}`);
      const loc = res.headers.get("Location");
      this.session = loc ? new URL(loc, this.url()).href : null;
      await pc.setRemoteDescription({ type: "answer", sdp: await res.text() });
    } catch (e) {
      this.schedule(e.message.startsWith("NO SIGNAL") ? e.message : `VIDEO SERVER UNREACHABLE (${e.message})`);
    }
  }
  schedule(msg) {
    if (this.timer) return;
    this.setState(this.camDown || msg);
    this.close();
    this.timer = setTimeout(() => { this.timer = null; this.start(); }, this.retry);
    this.retry = Math.min(this.retry * 2, 5000);
  }
  close() {
    if (this.session) { fetch(this.session, { method: "DELETE" }).catch(() => {}); this.session = null; }
    if (this.pc) { this.pc.ontrack = this.pc.onconnectionstatechange = null; this.pc.close(); this.pc = null; }
  }
  async updateStats() {
    if (!this.pc || this.pc.connectionState !== "connected") { this.statsEl.textContent = ""; return; }
    const r = await this.pc.getStats();
    let fps = 0, bytes = 0, w = 0, h = 0, jb = null, rtt = null;
    r.forEach((s) => {
      if (s.type === "inbound-rtp" && s.kind === "video") {
        fps = s.framesPerSecond || 0; bytes = s.bytesReceived || 0;
        w = s.frameWidth || 0; h = s.frameHeight || 0;
        if (s.jitterBufferEmittedCount) jb = (s.jitterBufferDelay / s.jitterBufferEmittedCount) * 1000;
      }
      if (s.type === "candidate-pair" && s.nominated && s.state === "succeeded" && s.currentRoundTripTime !== undefined)
        rtt = s.currentRoundTripTime * 1000;
    });
    const now = performance.now();
    const kbps = this.lastT ? ((bytes - this.lastBytes) * 8) / (now - this.lastT) : 0;
    this.lastBytes = bytes; this.lastT = now;
    this.stats = { fps, kbps, w, h, jb, rtt };
    this.statsEl.textContent = `${h ? h + "p" : ""} ${fmt(fps)} fps · ${fmt(kbps / 1000, 1)} Mbps`
      + (rtt !== null ? ` · ping ${fmt(rtt)} ms` : "") + (jb !== null ? ` · buffer ${fmt(jb)} ms` : "");
  }
}

const players = {};
function buildVideo() {
  const area = $("video-area");
  area.innerHTML = "";
  INFO.cameras.forEach((cam, i) => {
    const tile = document.createElement("figure");
    tile.className = `cam ${i === 0 ? "main" : "pip"}`;
    tile.id = `cam-${cam.name}`;
    tile.innerHTML = `
      <video autoplay muted playsinline></video>
      <figcaption class="label"><span class="recdot">●</span><span>${esc(cam.label)}</span>
        <label><input type="checkbox" class="mirror"> mirror</label><span class="viewers"></span></figcaption>
      <div class="vstats"></div>
      <div class="state">CONNECTING…</div>`;
    const video = tile.querySelector("video"), box = tile.querySelector(".mirror");
    box.checked = cam.mirror;
    const apply = () => video.classList.toggle("mirror", box.checked);
    box.onchange = apply; apply();
    box.onclick = (e) => e.stopPropagation();
    tile.onclick = () => { if (tile.classList.contains("pip")) swapCams(); };
    tile.ondblclick = () => (document.fullscreenElement ? document.exitFullscreen() : tile.requestFullscreen?.());
    area.appendChild(tile);
    players[cam.name] = new WhepPlayer(cam.name, tile);
    players[cam.name].start();
  });
}
function swapCams() {
  document.querySelectorAll(".cam").forEach((t) => {
    const main = t.classList.contains("main");
    t.classList.toggle("main", !main); t.classList.toggle("pip", main);
  });
}
setInterval(() => Object.values(players).forEach((p) => p.updateStats().catch(() => {})), 1000);

// ============================================================ status / system tab
let lastStatus = null;
async function pollStatus() {
  try {
    const s = await (await fetch("/api/status", { cache: "no-store" })).json();
    lastStatus = s;
    for (const [name, c] of Object.entries(s.cameras)) {
      const p = players[name];
      const viewerFps = p && p.stats.fps;
      const cls = !c.encoding ? "bad" : c.fps < c.target_fps * 0.8 ? "warn" : "ok";
      pill(`pill-${name}`, cls, `${c.label.toUpperCase()} ${c.encoding ? fmt(viewerFps || c.fps) + " fps" : "--"}`);
      const tile = $(`cam-${name}`);
      if (tile) tile.querySelector(".viewers").textContent = c.viewers ? `👁 ${c.viewers}` : "";
      // the camera itself isn't streaming: say why (more useful than a connection error)
      if (p) {
        p.camDown = c.encoding ? null : (c.error ? `NO SIGNAL — ${c.error}` : "NO SIGNAL");
        if (p.camDown && !(p.pc && p.pc.connectionState === "connected")) p.setState(p.camDown);
      }
    }
    setRecording(s.recording);
    const t = s.health.cpu_temp_c;
    pill("pill-temp", t === null ? "off" : t >= 80 ? "bad" : t >= 70 ? "warn" : "ok", `CPU ${fmt(t)}°`);
    if ($("tab-system").classList.contains("active")) renderSystem(s);
  } catch { /* server unreachable: LINK pill shows it */ }
}
setInterval(pollStatus, 2000);

function renderSystem(s) {
  const h = s.health, rows = [];
  const row = (k, v, cls = "") => rows.push(`<tr><td>${esc(k)}</td><td class="${cls}">${v}</td></tr>`);
  const head = (k) => rows.push(`<tr class="head"><td colspan="2">${esc(k)}</td></tr>`);
  head("Raspberry Pi");
  row("CPU temperature", `${fmt(h.cpu_temp_c, 1)} °C`,
    h.cpu_temp_c === null ? "" : h.cpu_temp_c >= 80 ? "bad" : h.cpu_temp_c >= 70 ? "warn" : "ok");
  row("CPU load (1 min)", `${fmt(h.load, 2)} of ${h.cpus} cores`, h.load > h.cpus * 0.8 ? "warn" : "");
  row("Free memory", `${fmt(h.mem_free_mb)} MB`);
  row("Free disk", `${fmt(h.disk_free_gb, 1)} of ${fmt(h.disk_total_gb, 0)} GB`, h.disk_free_gb < 5 ? "warn" : "");
  if (h.throttled) {
    const now = h.throttled.now.join(", "), past = h.throttled.since_boot.join(", ");
    row("Power / throttling", now ? `NOW: ${esc(now)}` : past ? `earlier: ${esc(past)}` : "OK",
      now ? "bad" : past ? "warn" : "ok");
  }
  head("Video");
  row("Video server (MediaMTX)", s.mediamtx.running && s.mediamtx.api ? "running" : `DOWN ${esc(s.mediamtx.error)}`,
    s.mediamtx.running && s.mediamtx.api ? "ok" : "bad");
  row("Recording", s.recording ? "ON" : "off", s.recording ? "ok" : "");
  for (const [name, c] of Object.entries(s.cameras)) {
    const p = players[name];
    const mine = p && p.stats.fps ? ` · this screen ${fmt(p.stats.fps)} fps` : "";
    row(`${c.label} camera`, c.encoding
      ? `${c.size} · encoding ${fmt(c.fps)}/${c.target_fps} fps · ${fmt(c.kbps)} kbps · ${c.encoder.toUpperCase()}
         · ${c.viewers} viewer(s)${mine}${c.restarts ? ` · restarted ${c.restarts}×` : ""}`
      : `NOT STREAMING ${esc(c.error || "")}`, c.encoding ? (c.fps < c.target_fps * 0.8 ? "warn" : "ok") : "bad");
  }
  head("Sensors");
  row("IMU", esc(s.sensors.imu), s.sensors.imu.startsWith("ok") || s.sensors.imu === "simulated" ? "ok" : s.sensors.imu === "disabled" ? "" : "warn");
  row("GPS", esc(s.sensors.gps), s.sensors.gps.startsWith("ok") || s.sensors.gps === "simulated" ? "ok" : s.sensors.gps === "disabled" ? "" : "warn");
  row("Dashboards open", s.dashboards);
  $("sys-table").innerHTML = rows.join("");
}

// ============================================================ recording
function setRecording(on) {
  $("btn-rec").classList.toggle("on", !!on);
  $("btn-rec").textContent = on ? "● REC" : "○ REC";
  $("video-area").classList.toggle("recording", !!on);
}
$("btn-rec").onclick = async () => {
  const want = !$("btn-rec").classList.contains("on");
  $("btn-rec").disabled = true;
  try {
    const r = await (await fetch("/api/record", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ enabled: want }),
    })).json();
    if (r.ok) setRecording(r.recording); else alert(`Could not change recording: ${r.error}`);
  } finally { $("btn-rec").disabled = false; }
};

async function loadRecordings() {
  const list = $("rec-list");
  try {
    const { items } = await (await fetch("/api/recordings", { cache: "no-store" })).json();
    const total = items.reduce((a, r) => a + r.size_mb, 0);
    $("rec-summary").textContent = `${items.length} files · ${fmt(total / 1000, 1)} GB`;
    if (!items.length) { list.innerHTML = '<li class="empty">No recordings yet.</li>'; return; }
    const label = Object.fromEntries(INFO.cameras.map((c) => [c.name, c.label]));
    let day = "", html = "";
    for (const r of items) {
      const d = r.start.slice(0, 10);
      if (d !== day) { day = d; html += `<li class="day">${d}</li>`; }
      html += `<li><span>${r.start.slice(11, 16)} · ${esc(label[r.cam] || r.cam)}
        ${r.active ? '<span class="live">● recording</span>' : ""}</span>
        <span class="meta">${fmt(r.size_mb)} MB · <a href="${r.url}" download>download</a></span></li>`;
    }
    list.innerHTML = html;
  } catch { list.innerHTML = '<li class="empty">Could not load recordings.</li>'; }
}
$("btn-rec-refresh").onclick = loadRecordings;

// ============================================================ tabs
document.querySelectorAll(".tabs button").forEach((b) => {
  b.onclick = () => {
    document.querySelectorAll(".tabs button").forEach((x) => x.classList.toggle("active", x === b));
    document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.id === `tab-${b.dataset.tab}`));
    if (b.dataset.tab === "recordings") loadRecordings();
    if (b.dataset.tab === "system" && lastStatus) renderSystem(lastStatus);
  };
});
setInterval(() => { if ($("tab-recordings").classList.contains("active")) loadRecordings(); }, 15000);

// ============================================================ map
let map = null, trackLine = null, bikeMarker = null, lastPos = null;
function setupMap() {
  if (!window.L) {
    $("map").innerHTML = '<div class="nomap">Map tiles need internet on this computer.</div>';
    return;
  }
  map = L.map("map").setView(INFO.ui.map_center, INFO.ui.map_zoom);
  L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png",
    { maxZoom: 19, attribution: "© OpenStreetMap" }).addTo(map);
  trackLine = L.polyline([], { color: "#4cc9f0", weight: 4, opacity: 0.8 }).addTo(map);
  bikeMarker = L.marker([0, 0], {
    icon: L.divIcon({ className: "bike-marker", html: '<div class="arrow"></div>', iconSize: [24, 28] }),
  });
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

// ============================================================ avatar + G-meter
const avatar = $("avatar"), bike = $("bike"), arc = $("lean-arc");
function setLean(roll) {
  bike.setAttribute("transform", `rotate(${roll.toFixed(1)} 100 180)`);
  const r = 150, a = (roll * Math.PI) / 180;
  const x = 100 + r * Math.sin(a), y = 180 - r * Math.cos(a);
  arc.setAttribute("d", `M100 ${180 - r} A${r} ${r} 0 0 ${roll >= 0 ? 1 : 0} ${x.toFixed(1)} ${y.toFixed(1)}`);
  avatar.classList.toggle("danger", Math.abs(roll) > 45);
}
const gm = $("gmeter"), gx = gm.getContext("2d"), gTrail = [];
function drawG(lat, long) {
  const W = gm.width, c = W / 2, scale = (W / 2 - 10) / 1.0;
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

// ============================================================ sensors on/off
function applySensorState(sensors) {
  const gpsOff = sensors.gps === "disabled", imuOff = sensors.imu === "disabled";
  $("gps-note").textContent = "GPS not installed — enable it in config.yaml";
  $("imu-note").textContent = "IMU not installed — enable it in config.yaml";
  document.querySelector(".map-panel").classList.toggle("sensor-off", gpsOff);
  document.querySelector(".dash").classList.toggle("sensor-off", imuOff && gpsOff);
  if (imuOff) pill("pill-imu", "off", "IMU off");
  if (gpsOff) pill("pill-gps", "off", "GPS off");
}

// ============================================================ telemetry
const COMPASS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"];
function onTelemetry(m) {
  const imuOk = m.imu && m.imu_age !== null && m.imu_age < 1;
  const gpsOk = m.gps && m.gps.fix && m.gps_age !== null && m.gps_age < 3;
  if (INFO.sensors.imu !== "disabled") pill("pill-imu", imuOk ? "ok" : "bad", "IMU");
  if (INFO.sensors.gps !== "disabled")
    pill("pill-gps", gpsOk ? "ok" : m.gps && m.gps_age < 3 ? "warn" : "bad", `GPS ${m.gps ? fmt(m.gps.sats) : "--"} sat`);
  $("speed").textContent = gpsOk ? fmt(m.gps.speed) : "--";
  $("speed").parentElement.classList.toggle("stale", !gpsOk);
  if (gpsOk) {
    const c = m.gps.course || 0;
    $("course").textContent = `${fmt(c)}° ${COMPASS[Math.round(c / 45) % 8]}`;
    $("alt").textContent = fmt(m.gps.alt);
    updateMap(m.gps);
  }
  $("sats").textContent = m.gps && m.gps_age !== null ? fmt(m.gps.sats) : "--";
  if (imuOk) {
    const i = m.imu;
    setLean(i.roll);
    $("roll").textContent = `${i.roll > 0 ? "R" : i.roll < 0 ? "L" : ""} ${fmt(Math.abs(i.roll))}°`;
    $("pitch").textContent = `${fmt(i.pitch)}°`;
    $("longg").textContent = fmt(i.long_g, 2);
    drawG(i.lat_g, i.long_g);
  }
  document.querySelector(".attitude").classList.toggle("stale", !imuOk);
}

// ============================================================ events
const ICON = { bump: "〰️", jolt: "💥", hard_brake: "🛑", emergency_stop: "🚨", stop: "⏸️", fall: "⚠️" };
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
  const list = $("event-list");
  list.querySelector(".empty")?.remove();
  const li = document.createElement("li");
  li.className = `${e.level}${live ? " new" : ""}`;
  const when = new Date(e.ts * 1000).toLocaleTimeString();
  li.innerHTML = `<span class="ico">${ICON[e.kind] || "•"}</span><span></span>
                  <span class="when">${when} · ${fmt(e.speed)} km/h</span>`;
  li.children[1].textContent = e.msg;
  if (e.lat && map) { li.style.cursor = "pointer"; li.onclick = () => map.setView([e.lat, e.lon], 18); }
  list.prepend(li);
  while (list.children.length > 100) list.lastChild.remove();
  if (e.lat && map) {
    L.circleMarker([e.lat, e.lon], { radius: e.level === "alarm" ? 9 : 6, color: COLOR[e.level],
      fillOpacity: 0.8, weight: 2 }).bindTooltip(`${esc(e.msg)}<br>${when}`).addTo(map);
  }
  if (live && e.level === "alarm") {
    const ov = $("alarm-overlay");
    ov.classList.remove("on"); void ov.offsetWidth; ov.classList.add("on");
    beep();
  }
}

// ============================================================ websocket
let backoff = 500;
function connect() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  ws.onopen = () => { backoff = 500; pill("pill-ws", "ok", "LINK"); };
  ws.onclose = () => {
    pill("pill-ws", "bad", "LINK");
    setTimeout(connect, backoff); backoff = Math.min(backoff * 2, 5000);
  };
  ws.onmessage = (ev) => {
    const m = JSON.parse(ev.data);
    if (m.type === "telemetry") onTelemetry(m);
    else if (m.type === "event") addEvent(m, true);
    else if (m.type === "hello") {
      const list = $("event-list");
      list.innerHTML = "";
      m.events.forEach((e) => addEvent(e, false));
      if (!m.events.length) list.innerHTML = INFO.sensors.imu === "disabled"
        ? '<li class="empty">Events appear here once the IMU is installed.</li>'
        : '<li class="empty">No events yet.</li>';
      if (trackLine && m.track.length) {
        trackLine.setLatLngs(m.track);
        map.fitBounds(trackLine.getBounds(), { maxZoom: 17 });
      }
    }
  };
}

// ============================================================ start
(async function init() {
  for (;;) {
    try { INFO = await (await fetch("/api/info", { cache: "no-store" })).json(); break; }
    catch { pill("pill-ws", "bad", "LINK"); await new Promise((r) => setTimeout(r, 2000)); }
  }
  buildVideo();
  setupMap();
  applySensorState(INFO.sensors);
  connect();
  pollStatus();
})();
