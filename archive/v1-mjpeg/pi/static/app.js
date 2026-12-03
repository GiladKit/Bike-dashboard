"use strict";
const $ = (id) => document.getElementById(id);

// ============================== VIDEO ==============================
const cams = {};
function setupCam(name) {
  const img = $(`cam-${name}`), box = $(`box-${name}`);
  const load = () => { img.src = `/stream/${name}?t=${Date.now()}`; };
  img.onerror = () => { box.classList.add("offline"); setTimeout(load, 1500); };
  img.onload = () => box.classList.remove("offline");
  box.ondblclick = () => (document.fullscreenElement ? document.exitFullscreen() : box.requestFullscreen?.());
  cams[name] = { img, box, load, wasDown: false };
  load();
}
setupCam("front");
setupCam("rear");
const mirror = $("mirror-rear");
const applyMirror = () => $("cam-rear").classList.toggle("mirror", mirror.checked);
mirror.onchange = applyMirror; applyMirror();

function pill(id, cls, text) {
  const el = $(id); el.className = `pill ${cls}`; if (text) el.textContent = text;
}

async function pollStatus() {
  try {
    const s = await (await fetch("/api/status", { cache: "no-store" })).json();
    for (const [name, c] of Object.entries(cams)) {
      const st = s.cameras[name];
      const down = !st || st.frame_age === null || st.frame_age > 2;
      c.box.classList.toggle("offline", down);
      pill(`pill-${name}`, down ? "bad" : st.fps < 20 ? "warn" : "ok",
        `${name.toUpperCase()} ${down ? "--" : st.fps.toFixed(0) + " fps"}`);
      if (c.wasDown && !down) c.load();        // camera came back → reconnect the <img>
      c.wasDown = down;
    }
  } catch { /* server down; websocket pill shows that */ }
}
setInterval(pollStatus, 2000); pollStatus();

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
function setLean(roll) {
  bike.setAttribute("transform", `rotate(${roll.toFixed(1)} 100 180)`);
  // arc from vertical to the bike's current lean
  const r = 150, a = (roll * Math.PI) / 180;
  const x = 100 + r * Math.sin(a), y = 180 - r * Math.cos(a);
  arc.setAttribute("d", `M100 ${180 - r} A${r} ${r} 0 0 ${roll >= 0 ? 1 : 0} ${x.toFixed(1)} ${y.toFixed(1)}`);
  avatar.classList.toggle("danger", Math.abs(roll) > 45);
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

function onTelemetry(m) {
  const imuOk = m.imu && m.imu_age !== null && m.imu_age < 1;
  const gpsOk = m.gps && m.gps.fix && m.gps_age !== null && m.gps_age < 3;

  pill("pill-imu", imuOk ? "ok" : "bad", "IMU");
  pill("pill-gps", gpsOk ? "ok" : m.gps && m.gps_age < 3 ? "warn" : "bad",
    `GPS ${m.gps ? fmt(m.gps.sats) : "--"} sat`);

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
}

// ============================== EVENTS ==============================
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
    pill("pill-ws", "bad", "LINK");
    setTimeout(connect, backoff); backoff = Math.min(backoff * 2, 5000);
  };
  ws.onmessage = (ev) => {
    const m = JSON.parse(ev.data);
    if (m.type === "telemetry") onTelemetry(m);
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
