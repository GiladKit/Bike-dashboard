#!/usr/bin/env python3
"""
bike-unit — runs on the Raspberry Pi.

  * Starts MediaMTX and one hardware H.264 encoder per USB camera
    -> live WebRTC video to any number of browsers (Mac, PC, phone) over Tailscale
    -> continuous recording of both cameras to the Pi
  * Reads the HAT sensors (IMU + GPS) when enabled in config.yaml (off for now)
  * Detects bumps, jolts, hard braking, emergency stops, stops and falls
  * Serves the dashboard on port 8080

Run:   python3 server.py                  real cameras, sensors as configured
       python3 server.py --sim-sensors    real cameras + fake ride data
       python3 server.py --sim            test-pattern cameras + fake ride (any Linux PC)
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import json
import logging
import math
import os
import shutil
import subprocess
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

import yaml
from aiohttp import web

from events import EventDetector
from sensors import start_sensors
from video import CameraEncoder, MediaMTX

BASE = Path(__file__).resolve().parent
STATIC = BASE / "static"
LOG_DIR = BASE / "logs"
log = logging.getLogger("bike")


# ============================================================ config
def deep_merge(a: dict, b: dict) -> dict:
    out = copy.deepcopy(a)
    for k, v in (b or {}).items():
        out[k] = deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load_config(path: Path) -> dict:
    cfg = yaml.safe_load(path.read_text())
    local = path.with_name("config.local.yaml")
    if local.exists():
        cfg = deep_merge(cfg, yaml.safe_load(local.read_text()) or {})
        log.info("loaded %s + %s", path.name, local.name)
    return cfg


def recordings_dir(cfg: dict) -> Path:
    p = Path(cfg["recording"]["path"])
    return p if p.is_absolute() else BASE / p


# ============================================================ health
def read_health(rec_dir: Path) -> dict:
    h = {}
    try:
        h["cpu_temp_c"] = round(int(Path("/sys/class/thermal/thermal_zone0/temp").read_text()) / 1000, 1)
    except (OSError, ValueError):
        h["cpu_temp_c"] = None
    h["load"] = round(os.getloadavg()[0], 2)
    h["cpus"] = os.cpu_count()
    try:
        mem = dict(l.split(":", 1) for l in Path("/proc/meminfo").read_text().splitlines())
        h["mem_free_mb"] = int(mem["MemAvailable"].split()[0]) // 1024
    except (OSError, KeyError, ValueError):
        h["mem_free_mb"] = None
    du = shutil.disk_usage(rec_dir if rec_dir.exists() else BASE)
    h["disk_free_gb"] = round(du.free / 1e9, 1)
    h["disk_total_gb"] = round(du.total / 1e9, 1)
    h["throttled"] = None
    if shutil.which("vcgencmd"):
        try:
            out = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True,
                                 text=True, timeout=2).stdout
            val = int(out.strip().split("=")[1], 16)
            now = [n for bit, n in ((0, "under-voltage"), (1, "freq capped"), (2, "throttled"),
                                    (3, "soft temp limit")) if val & (1 << bit)]
            past = [n for bit, n in ((16, "under-voltage"), (17, "freq capped"), (18, "throttled"),
                                     (19, "soft temp limit")) if val & (1 << bit)]
            h["throttled"] = {"raw": hex(val), "now": now, "since_boot": past}
        except Exception:
            pass
    return h


# ============================================================ recordings
def list_recordings(rec_dir: Path, cams) -> list[dict]:
    out, now = [], time.time()
    for cam in cams:
        d = rec_dir / cam
        if not d.is_dir():
            continue
        for f in d.glob("*.mp4"):
            try:
                st = f.stat()
                start = datetime.strptime(f.stem[:19], "%Y-%m-%d_%H-%M-%S").isoformat()
            except (OSError, ValueError):
                continue
            out.append({"cam": cam, "file": f.name, "start": start,
                        "size_mb": round(st.st_size / 1e6, 1),
                        "active": now - st.st_mtime < 5,
                        "url": f"/recordings/{cam}/{f.name}"})
    out.sort(key=lambda r: r["start"], reverse=True)
    return out


async def disk_guard(app):
    """Delete the oldest recordings when free space falls below recording.min_free_gb."""
    cfg, rec_dir = app["cfg"], app["rec_dir"]
    min_free = float(cfg["recording"]["min_free_gb"])
    while True:
        await asyncio.sleep(60)
        try:
            free = shutil.disk_usage(rec_dir).free / 1e9
            if free >= min_free:
                continue
            files = sorted((f for f in rec_dir.glob("*/*.mp4")
                            if time.time() - f.stat().st_mtime > 30),
                           key=lambda f: f.stat().st_mtime)
            for f in files:
                size = f.stat().st_size
                f.unlink()
                free += size / 1e9
                log.warning("disk low: deleted %s", f.name)
                if free >= min_free + 0.5:
                    break
        except OSError as e:
            log.warning("disk guard: %s", e)


# ============================================================ telemetry
async def broadcast(app, obj: dict):
    if not app["clients"]:
        return
    data = json.dumps(obj, separators=(",", ":"))
    for ws in list(app["clients"]):
        try:
            await ws.send_str(data)
        except Exception:
            app["clients"].discard(ws)


def log_event(e: dict):
    try:
        LOG_DIR.mkdir(exist_ok=True)
        with open(LOG_DIR / f"events-{time.strftime('%Y%m%d')}.jsonl", "a") as f:
            f.write(json.dumps(e) + "\n")
    except OSError as err:
        log.warning("event log: %s", err)


async def telemetry_consumer(app):
    q, st = app["queue"], app["tstate"]
    det = EventDetector(app["cfg"]["events"])
    while True:
        d = await q.get()
        now = time.monotonic()
        st["packets"] += 1
        g = d.get("gps")
        if g:
            st["gps"], st["gps_t"] = g, now
            if g.get("fix") and g.get("lat"):
                pt = [g["lat"], g["lon"]]
                if not app["track"] or app["track"][-1] != pt:
                    app["track"].append(pt)
        gps = st["gps"]
        gps_fresh = bool(gps) and now - st["gps_t"] < 3 and gps.get("fix")
        speed = float(gps.get("speed", 0.0)) if gps_fresh else 0.0
        if d.get("imu_ok"):
            pitch = math.radians(d.get("pitch", 0.0))
            st["imu"] = {
                "roll": d.get("roll", 0.0), "pitch": d.get("pitch", 0.0),
                "yaw_rate": d.get("yaw_rate", 0.0),
                "long_g": round(d.get("ax", 0.0) - math.sin(pitch), 3),
                "lat_g": round((speed / 3.6) * math.radians(d.get("yaw_rate", 0.0)) / 9.81, 3),
                "vert_g": round(max(d.get("az_max", 1) - 1, 1 - d.get("az_min", 1)), 3),
            }
            st["imu_t"] = now
            for kind, level, msg in det.update(d, speed, now):
                e = {"type": "event", "kind": kind, "level": level, "msg": msg,
                     "ts": time.time(), "speed": round(speed, 1),
                     "lat": gps.get("lat") if gps_fresh else None,
                     "lon": gps.get("lon") if gps_fresh else None}
                app["events"].append(e)
                log.info("EVENT %s: %s", kind, msg)
                log_event(e)
                await broadcast(app, e)
        st["seq"] += 1


async def ui_pusher(app):
    st, last = app["tstate"], -1
    period = 1 / app["cfg"]["server"]["ui_rate_hz"]
    while True:
        await asyncio.sleep(period)
        if st["seq"] == last:
            continue
        last = st["seq"]
        now = time.monotonic()
        await broadcast(app, {
            "type": "telemetry", "imu": st["imu"], "gps": st["gps"],
            "imu_age": round(now - st["imu_t"], 2) if st["imu"] else None,
            "gps_age": round(now - st["gps_t"], 2) if st["gps"] else None})


# ============================================================ HTTP
async def index(request):
    return web.FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


async def api_info(request):
    app = request.app
    cfg = app["cfg"]
    return web.json_response({
        "cameras": [{"name": n, "label": c.get("label", n), "mirror": bool(c.get("mirror"))}
                    for n, c in cfg["cameras"].items()],
        "webrtc_port": cfg["mediamtx"]["webrtc_port"],
        "sensors": app["sensor_status"],
        "simulated": app["sim_sensors"],
        "ui": cfg["ui"],
    })


async def api_status(request):
    app = request.app
    mtx: MediaMTX = app["mtx"]
    st, now = app["tstate"], time.monotonic()
    cams = {}
    for name, enc in app["encoders"].items():
        s = enc.status(mtx.paths.get(name), mtx.kbps.get(name))
        s["recording"] = app["recording"]
        cams[name] = s
    return web.json_response({
        "cameras": cams,
        "recording": app["recording"],
        "mediamtx": {"running": mtx.proc.running, "api": mtx.api_ok,
                     "restarts": mtx.proc.restarts, "error": mtx.proc.last_error},
        "sensors": app["sensor_status"],
        "telemetry": {"packets": st["packets"],
                      "imu_age": round(now - st["imu_t"], 2) if st["imu"] else None,
                      "gps_age": round(now - st["gps_t"], 2) if st["gps"] else None},
        "health": await asyncio.to_thread(read_health, app["rec_dir"]),
        "dashboards": len(app["clients"]),
    })


async def api_record(request):
    app = request.app
    body = await request.json()
    enabled = bool(body.get("enabled"))
    try:
        await app["mtx"].set_recording(enabled, app["cfg"]["cameras"].keys())
    except Exception as e:
        return web.json_response({"ok": False, "error": str(e)}, status=502)
    app["recording"] = enabled
    app["cfg"]["recording"]["enabled"] = enabled      # keep it if MediaMTX restarts
    log.info("recording %s", "ON" if enabled else "OFF")
    return web.json_response({"ok": True, "recording": enabled})


async def api_recordings(request):
    app = request.app
    items = await asyncio.to_thread(list_recordings, app["rec_dir"], app["cfg"]["cameras"].keys())
    return web.json_response({"items": items[:300]})


async def ws_handler(request):
    app = request.app
    ws = web.WebSocketResponse(heartbeat=10, compress=False)
    await ws.prepare(request)
    app["clients"].add(ws)
    try:
        await ws.send_str(json.dumps({"type": "hello", "events": list(app["events"]),
                                      "track": list(app["track"])}))
        async for _ in ws:
            pass
    finally:
        app["clients"].discard(ws)
    return ws


# ============================================================ lifecycle
async def start_background(app):
    cfg = app["cfg"]
    app["tasks"] = []
    mtx: MediaMTX = app["mtx"]
    app["tasks"].append(asyncio.create_task(mtx.proc.run()))
    if await mtx.wait_ready():
        log.info("MediaMTX is up — WebRTC on port %s", cfg["mediamtx"]["webrtc_port"])
    else:
        log.error("MediaMTX did not start: %s", mtx.proc.last_error or "see log above")
    app["tasks"].append(asyncio.create_task(mtx.poll()))
    for enc in app["encoders"].values():
        app["tasks"].append(asyncio.create_task(enc.proc.run()))

    app["queue"] = asyncio.Queue()
    app["tasks"] += start_sensors(cfg, asyncio.get_running_loop(), app["queue"],
                                  app["sensor_status"], app["stop"], force_sim=app["sim_sensors"])
    app["tasks"].append(asyncio.create_task(telemetry_consumer(app)))
    app["tasks"].append(asyncio.create_task(ui_pusher(app)))
    app["tasks"].append(asyncio.create_task(disk_guard(app)))


async def stop_background(app):
    app["stop"].set()
    for enc in app["encoders"].values():
        await enc.proc.stop()
    await app["mtx"].proc.stop()
    for t in app["tasks"]:
        t.cancel()
    for ws in list(app["clients"]):
        await ws.close()


def build_app(cfg: dict, sim_video: bool, sim_sensors: bool) -> web.Application:
    app = web.Application()
    app["cfg"] = cfg
    app["sim_sensors"] = sim_sensors
    app["rec_dir"] = recordings_dir(cfg)
    app["rec_dir"].mkdir(parents=True, exist_ok=True)
    app["recording"] = bool(cfg["recording"]["enabled"])
    app["mtx"] = MediaMTX(cfg, BASE)
    app["encoders"] = {n: CameraEncoder(n, c, cfg, sim=sim_video) for n, c in cfg["cameras"].items()}
    app["clients"] = set()
    app["events"] = deque(maxlen=100)
    app["track"] = deque(maxlen=5000)
    app["tstate"] = {"imu": None, "imu_t": 0.0, "gps": {}, "gps_t": 0.0, "seq": 0, "packets": 0}
    app["sensor_status"] = {"imu": "disabled", "gps": "disabled"}
    app["stop"] = threading.Event()
    r = app.router
    r.add_get("/", index)
    r.add_get("/api/info", api_info)
    r.add_get("/api/status", api_status)
    r.add_post("/api/record", api_record)
    r.add_get("/api/recordings", api_recordings)
    r.add_get("/ws", ws_handler)
    r.add_static("/static", STATIC)
    r.add_static("/recordings", app["rec_dir"])
    app.on_startup.append(start_background)
    app.on_cleanup.append(stop_background)
    return app


def main():
    ap = argparse.ArgumentParser(description="bike-unit: cameras, recording, sensors, dashboard")
    ap.add_argument("--config", default=str(BASE / "config.yaml"))
    ap.add_argument("--sim", action="store_true", help="test-pattern cameras + fake ride data")
    ap.add_argument("--sim-sensors", action="store_true", help="real cameras + fake ride data")
    ap.add_argument("--port", type=int)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    cfg = load_config(Path(args.config))
    port = args.port or cfg["server"]["port"]
    app = build_app(cfg, sim_video=args.sim, sim_sensors=args.sim or args.sim_sensors)
    log.info("dashboard on http://0.0.0.0:%d", port)
    web.run_app(app, port=port, access_log=None, print=None)


if __name__ == "__main__":
    main()
