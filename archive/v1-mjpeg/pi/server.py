#!/usr/bin/env python3
"""
Bike dashboard server — Raspberry Pi 4

  * Streams two USB MJPEG cameras to the browser WITHOUT re-encoding
    (the camera's own JPEG frames are forwarded → lowest latency, full quality, ~0% CPU).
  * Reads 50 Hz JSON telemetry lines from the ESP32 on the HAT (UART).
  * Detects bumps, jolts, hard braking, emergency stops, normal stops and falls.
  * Pushes telemetry + events to the web GUI over a WebSocket.

Run on the Pi:       python3 server.py
Test on any PC:      python3 server.py --sim      (fake cameras + fake ride, no hardware)
Then open:           http://<pi-address>:8080
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
import os
import random
import shutil
import threading
import time
from collections import deque
from pathlib import Path

from aiohttp import web

# ================================ CONFIG ================================
# Every value can be overridden with an environment variable (see bike-dashboard.service).
HTTP_PORT = int(os.environ.get("PORT", 8080))

# Use the /dev/v4l/by-path/... names so front/rear never swap after a reboot (see README).
CAM_DEVICES = {
    "front": os.environ.get("CAM_FRONT", "/dev/video0"),
    "rear": os.environ.get("CAM_REAR", "/dev/video2"),
}
VIDEO_SIZE = os.environ.get("VIDEO_SIZE", "1920x1080")   # 1280x720 = ~half the bandwidth
VIDEO_FPS = int(os.environ.get("VIDEO_FPS", 30))

SERIAL_PORT = os.environ.get("SERIAL_PORT", "/dev/serial0")
SERIAL_BAUD = int(os.environ.get("SERIAL_BAUD", 460800))

UI_RATE_HZ = 25          # telemetry pushes to the browser per second

# ---- event thresholds (1 g = 9.81 m/s²) — tune these on real rides ----
BUMP_G = 0.45            # vertical spike above normal → "bump"
JOLT_G = 1.0             # vertical spike above normal → "jolt"
BRAKE_G = 0.45           # deceleration → "hard brake"
BRAKE_MIN_S = 0.2        #   ...held at least this long
EMERGENCY_WINDOW_S = 4.0 # hard brake that reaches a standstill within this time → "emergency stop"
STOP_KMH = 3.0           # below this = stopped
MOVING_KMH = 8.0         # above this = riding
STOP_HOLD_S = 2.0        # stopped this long after riding → "stop"
FALL_DEG = 60            # lean beyond this...
FALL_HOLD_S = 1.0        #   ...for this long → "fall"

BASE = Path(__file__).resolve().parent
STATIC = BASE / "static"
LOG_DIR = BASE / "logs"

log = logging.getLogger("bike")


# ================================ CAMERAS ================================
def ffmpeg_camera_args(device: str) -> list[str]:
    """Grab MJPEG from a UVC camera and pass the JPEG frames through untouched."""
    return [
        "-hide_banner", "-loglevel", "error",
        "-fflags", "nobuffer", "-flags", "low_delay", "-probesize", "32", "-analyzeduration", "0",
        "-f", "v4l2", "-input_format", "mjpeg",
        "-video_size", VIDEO_SIZE, "-framerate", str(VIDEO_FPS),
        "-i", device,
        "-c:v", "copy", "-f", "mjpeg", "pipe:1",
    ]


def ffmpeg_test_args() -> list[str]:
    """Synthetic test pattern for --sim mode."""
    return [
        "-hide_banner", "-loglevel", "error", "-re",
        "-f", "lavfi", "-i", f"testsrc2=size=1280x720:rate={VIDEO_FPS}",
        "-c:v", "mjpeg", "-q:v", "5", "-f", "mjpeg", "pipe:1",
    ]


class Camera:
    """Runs one ffmpeg process and keeps only the LATEST frame.
    Slow viewers skip frames instead of building a queue, so latency never grows."""

    def __init__(self, name: str, ffmpeg_args: list[str]):
        self.name = name
        self.args = ffmpeg_args
        self.frame: bytes | None = None
        self.frame_id = 0
        self.frame_time = 0.0
        self.cond = asyncio.Condition()
        self.fps = 0.0
        self.viewers = 0
        self.error = ""

    async def run(self):
        backoff = 1.0
        while True:
            started = time.monotonic()
            try:
                proc = await asyncio.create_subprocess_exec(
                    "ffmpeg", *self.args,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            except Exception as e:
                self.error = str(e)
                log.error("[%s] cannot start ffmpeg: %s", self.name, e)
                await asyncio.sleep(5)
                continue
            log.info("[%s] capture started", self.name)
            err_task = asyncio.create_task(self._read_stderr(proc))
            try:
                await self._read_frames(proc)
            finally:
                if proc.returncode is None:
                    proc.kill()
                await proc.wait()
                err_task.cancel()
            self.fps = 0.0
            if time.monotonic() - started > 10:
                backoff = 1.0
            log.warning("[%s] capture stopped (%s) — restarting in %.0fs", self.name, self.error, backoff)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 15)

    async def _read_stderr(self, proc):
        async for line in proc.stderr:
            self.error = line.decode(errors="replace").strip()
            log.warning("[%s] ffmpeg: %s", self.name, self.error)

    async def _read_frames(self, proc):
        buf = bytearray()
        count, t0 = 0, time.monotonic()
        while True:
            chunk = await proc.stdout.read(256 * 1024)
            if not chunk:
                return
            buf += chunk
            while True:
                s = buf.find(b"\xff\xd8")                 # JPEG start
                if s < 0:
                    del buf[:-1]
                    break
                e = buf.find(b"\xff\xd9", s + 2)          # JPEG end (can't occur inside data)
                if e < 0:
                    if s > 0:
                        del buf[:s]
                    break
                frame = bytes(buf[s:e + 2])
                del buf[:e + 2]
                async with self.cond:
                    self.frame = frame
                    self.frame_id += 1
                    self.frame_time = time.monotonic()
                    self.cond.notify_all()
                self.error = ""
                count += 1
                dt = time.monotonic() - t0
                if dt >= 1.0:
                    self.fps, count, t0 = count / dt, 0, time.monotonic()


# ================================ TELEMETRY ================================
def serial_reader(loop: asyncio.AbstractEventLoop, q: asyncio.Queue, status: dict, stop: threading.Event):
    """Blocking UART reader in its own thread → hands parsed packets to the asyncio loop."""
    import serial  # pyserial
    while not stop.is_set():
        try:
            with serial.Serial(SERIAL_PORT, SERIAL_BAUD, timeout=0.5) as ser:
                status["serial"] = "open"
                log.info("serial %s @ %d open", SERIAL_PORT, SERIAL_BAUD)
                ser.reset_input_buffer()
                while not stop.is_set():
                    line = ser.readline()
                    if not line:
                        continue
                    try:
                        d = json.loads(line)
                    except ValueError:
                        status["bad_lines"] = status.get("bad_lines", 0) + 1
                        continue
                    loop.call_soon_threadsafe(q.put_nowait, d)
        except Exception as e:
            status["serial"] = f"error: {e}"
            log.warning("serial: %s (retrying)", e)
            time.sleep(2)


async def simulate_ride(q: asyncio.Queue):
    """Fake ESP32: rides in a 250 m circle, hits random bumps, emergency-brakes every ~45 s."""
    lat0, lon0, R = 32.0853, 34.7818, 250.0
    dt, t, theta, v = 0.02, 0.0, 0.0, 0.0
    next_bump, next_brake = 4.0, 25.0
    mode, stop_until, gps_timer = "ride", 0.0, 0.0
    while True:
        t += dt
        if mode == "ride":
            a = max(-1.5, min(1.5, (7.5 - v) * 0.6))          # cruise at ~27 km/h
            if t >= next_brake and v > 5:
                mode = "brake"
        elif mode == "brake":
            a = -0.7 * 9.81
            if v <= 0.05:
                v, a, mode, stop_until = 0.0, 0.0, "stopped", t + 3.0
        else:
            a = 0.0
            if t >= stop_until:
                mode, next_brake = "ride", t + 45.0
        v = max(0.0, v + a * dt)
        omega = v / R                                          # rad/s, CCW
        theta += omega * dt
        roll = math.degrees(math.atan2(-v * omega, 9.81))
        az_exp = 1.0 / math.cos(math.radians(roll))
        noise = lambda s: random.gauss(0, s)
        ax = a / 9.81 + noise(0.02)
        d = {
            "t": int(t * 1000), "imu_ok": 1,
            "roll": round(roll + noise(0.3), 1), "pitch": round(noise(0.3), 1),
            "yaw_rate": round(math.degrees(omega), 1),
            "ax": round(ax, 3), "ay": round(noise(0.02), 3), "az": round(az_exp + noise(0.03), 3),
            "ax_min": round(ax - 0.03, 3), "ax_max": round(ax + 0.03, 3),
            "az_min": round(az_exp - 0.08, 3), "az_max": round(az_exp + 0.08, 3),
        }
        if t >= next_bump and v > 3:
            spike = random.uniform(0.5, 1.6)
            d["az_max"] = round(az_exp + spike, 3)
            d["az_min"] = round(az_exp - spike * 0.6, 3)
            next_bump = t + random.uniform(6, 14)
        gps_timer += dt
        if gps_timer >= 0.1:                                   # 10 Hz GPS
            gps_timer = 0.0
            north, east = R * math.sin(theta), R * (math.cos(theta) - 1)
            course = (math.degrees(math.atan2(-math.sin(theta), math.cos(theta))) + 360) % 360
            d["gps"] = {
                "fix": 1, "lat": round(lat0 + north / 111320, 7),
                "lon": round(lon0 + east / (111320 * math.cos(math.radians(lat0))), 7),
                "speed": round(v * 3.6, 1), "course": round(course, 1),
                "alt": 35.0, "sats": 11, "hdop": 0.8,
            }
        q.put_nowait(d)
        await asyncio.sleep(dt)


class EventDetector:
    """Turns raw 50 Hz IMU packets + GPS speed into rider-meaningful events."""

    def __init__(self):
        self.cooldown: dict[str, float] = {}
        self.brake_t0 = None
        self.brake_last = 0.0
        self.brake_peak = 0.0
        self.brake_v0 = 0.0
        self.brake_logged = False
        self.emerg_logged = False
        self.moving = False
        self.slow_since = None
        self.last_emergency = -1e9
        self.fall_since = None

    def _ready(self, key: str, now: float, sec: float) -> bool:
        if now - self.cooldown.get(key, -1e9) < sec:
            return False
        self.cooldown[key] = now
        return True

    def update(self, d: dict, speed: float, now: float) -> list[tuple[str, str, str]]:
        ev: list[tuple[str, str, str]] = []
        roll = d.get("roll", 0.0)
        pitch = math.radians(d.get("pitch", 0.0))

        # --- bumps / jolts: vertical spike relative to what a lean already explains ---
        az_expected = 1.0 / max(math.cos(math.radians(roll)), 0.3)
        peak = max(d.get("az_max", az_expected) - az_expected, az_expected - d.get("az_min", az_expected))
        if peak >= JOLT_G and self._ready("vertical", now, 0.6):
            ev.append(("jolt", "warn", f"Jolt {peak:.2f} g"))
        elif BUMP_G <= peak < JOLT_G and self._ready("vertical", now, 0.6):
            ev.append(("bump", "info", f"Bump {peak:.2f} g"))

        # --- braking → hard brake → emergency stop ---
        decel = -(d.get("ax_min", 0.0) - math.sin(pitch))      # remove gravity from slopes
        if decel >= BRAKE_G and (speed > 5 or self.brake_t0 is not None):
            if self.brake_t0 is None:
                self.brake_t0, self.brake_v0 = now, speed
                self.brake_peak, self.brake_logged, self.emerg_logged = 0.0, False, False
            self.brake_last = now
            self.brake_peak = max(self.brake_peak, decel)
            if not self.brake_logged and now - self.brake_t0 >= BRAKE_MIN_S:
                self.brake_logged = True
                ev.append(("hard_brake", "warn", f"Hard braking {decel:.2f} g at {self.brake_v0:.0f} km/h"))
        if self.brake_t0 is not None:
            if (self.brake_logged and not self.emerg_logged and speed <= STOP_KMH
                    and now - self.brake_t0 <= EMERGENCY_WINDOW_S):
                self.emerg_logged = True
                self.last_emergency = now
                ev.append(("emergency_stop", "alarm",
                           f"EMERGENCY STOP from {self.brake_v0:.0f} km/h (peak {self.brake_peak:.2f} g)"))
            if now - self.brake_last > 1.5 and speed > STOP_KMH or now - self.brake_t0 > EMERGENCY_WINDOW_S + 1:
                self.brake_t0 = None

        # --- normal stops ---
        if speed >= MOVING_KMH:
            self.moving, self.slow_since = True, None
        elif speed <= STOP_KMH and self.moving:
            self.slow_since = self.slow_since or now
            if now - self.slow_since >= STOP_HOLD_S:
                self.moving = False
                if now - self.last_emergency > 6:
                    ev.append(("stop", "info", "Stopped"))

        # --- fall / bike on its side ---
        if abs(roll) >= FALL_DEG:
            self.fall_since = self.fall_since or now
            if now - self.fall_since >= FALL_HOLD_S and self._ready("fall", now, 10):
                ev.append(("fall", "alarm", f"POSSIBLE FALL — lean {roll:+.0f}°"))
        else:
            self.fall_since = None
        return ev


# ================================ APP STATE / BROADCAST ================================
async def broadcast(app: web.Application, obj: dict):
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


async def telemetry_consumer(app: web.Application):
    q: asyncio.Queue = app["queue"]
    st = app["state"]
    det = EventDetector()
    while True:
        d = await q.get()
        now = time.monotonic()
        st["packets"] += 1

        g = d.get("gps")
        if g:
            st["gps"] = g
            st["gps_t"] = now
            if g.get("fix") and g.get("lat"):
                pt = [g["lat"], g["lon"]]
                if not app["track"] or app["track"][-1] != pt:
                    app["track"].append(pt)

        gps = st["gps"]
        gps_fresh = gps and now - st["gps_t"] < 3 and gps.get("fix")
        speed = float(gps.get("speed", 0.0)) if gps_fresh else 0.0

        if d.get("imu_ok"):
            roll = d.get("roll", 0.0)
            pitch = math.radians(d.get("pitch", 0.0))
            st["imu"] = {
                "roll": roll,
                "pitch": d.get("pitch", 0.0),
                "yaw_rate": d.get("yaw_rate", 0.0),
                "long_g": round(d.get("ax", 0.0) - math.sin(pitch), 3),               # + accel / − brake
                "lat_g": round((speed / 3.6) * math.radians(d.get("yaw_rate", 0.0)) / 9.81, 3),
                "vert_g": round(max(d.get("az_max", 1) - 1, 1 - d.get("az_min", 1)), 3),
            }
            st["imu_t"] = now
            for kind, level, msg in det.update(d, speed, now):
                e = {"type": "event", "kind": kind, "level": level, "msg": msg, "ts": time.time(),
                     "speed": round(speed, 1),
                     "lat": gps.get("lat") if gps_fresh else None,
                     "lon": gps.get("lon") if gps_fresh else None}
                app["events"].append(e)
                log.info("EVENT %s: %s", kind, msg)
                log_event(e)
                await broadcast(app, e)
        st["seq"] += 1


async def ui_pusher(app: web.Application):
    st, last = app["state"], -1
    while True:
        await asyncio.sleep(1 / UI_RATE_HZ)
        if st["seq"] == last:
            continue
        last = st["seq"]
        now = time.monotonic()
        await broadcast(app, {
            "type": "telemetry",
            "imu": st["imu"], "gps": st["gps"],
            "imu_age": round(now - st["imu_t"], 2) if st["imu"] else None,
            "gps_age": round(now - st["gps_t"], 2) if st["gps"] else None,
        })


# ================================ HTTP HANDLERS ================================
async def index(request):
    return web.FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


async def mjpeg_stream(request):
    cam: Camera | None = request.app["cams"].get(request.match_info["name"])
    if cam is None:
        raise web.HTTPNotFound(text="unknown camera")
    resp = web.StreamResponse(headers={
        "Content-Type": "multipart/x-mixed-replace; boundary=frame",
        "Cache-Control": "no-cache, no-store, must-revalidate",
        "Pragma": "no-cache", "X-Accel-Buffering": "no",
    })
    await resp.prepare(request)
    cam.viewers += 1
    last = cam.frame_id
    try:
        await resp.write(b"--frame\r\n")
        while True:
            async with cam.cond:
                await cam.cond.wait_for(lambda: cam.frame_id != last)
                frame, last = cam.frame, cam.frame_id
            # Boundary is sent right AFTER each frame so browsers show it immediately
            # instead of waiting for the next one (saves one frame of latency).
            await resp.write(b"Content-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(frame)
                             + frame + b"\r\n--frame\r\n")
    except (ConnectionResetError, ConnectionError, asyncio.CancelledError):
        pass
    finally:
        cam.viewers -= 1
    return resp


async def snapshot(request):
    cam = request.app["cams"].get(request.match_info["name"])
    if cam is None or cam.frame is None:
        raise web.HTTPNotFound(text="no frame")
    return web.Response(body=cam.frame, content_type="image/jpeg",
                        headers={"Cache-Control": "no-store"})


async def ws_handler(request):
    app = request.app
    ws = web.WebSocketResponse(heartbeat=10, compress=False)
    await ws.prepare(request)
    app["clients"].add(ws)
    try:
        await ws.send_str(json.dumps({"type": "hello", "events": list(app["events"]),
                                      "track": list(app["track"]), "sim": app["sim"]}))
        async for _ in ws:
            pass
    finally:
        app["clients"].discard(ws)
    return ws


async def api_status(request):
    app, now = request.app, time.monotonic()
    st = app["state"]
    return web.json_response({
        "cameras": {n: {"fps": round(c.fps, 1), "viewers": c.viewers,
                        "frame_age": round(now - c.frame_time, 2) if c.frame else None,
                        "frame_kb": round(len(c.frame) / 1024) if c.frame else None,
                        "error": c.error} for n, c in app["cams"].items()},
        "serial": app["serial_status"], "packets": st["packets"],
        "imu_age": round(now - st["imu_t"], 2) if st["imu"] else None,
        "gps_age": round(now - st["gps_t"], 2) if st["gps"] else None,
        "clients": len(app["clients"]), "sim": app["sim"],
    })


# ================================ LIFECYCLE ================================
async def start_background(app: web.Application):
    loop = asyncio.get_running_loop()
    app["queue"] = asyncio.Queue()
    app["tasks"] = []

    if shutil.which("ffmpeg") is None:
        log.error("ffmpeg not found — install it with: sudo apt install ffmpeg")
    else:
        for name, dev in CAM_DEVICES.items():
            args = ffmpeg_test_args() if app["sim"] else ffmpeg_camera_args(dev)
            cam = Camera(name, args)
            app["cams"][name] = cam
            app["tasks"].append(asyncio.create_task(cam.run()))

    if app["sim"]:
        app["serial_status"]["serial"] = "simulated"
        app["tasks"].append(asyncio.create_task(simulate_ride(app["queue"])))
    else:
        t = threading.Thread(target=serial_reader, daemon=True,
                             args=(loop, app["queue"], app["serial_status"], app["stop"]))
        t.start()

    app["tasks"].append(asyncio.create_task(telemetry_consumer(app)))
    app["tasks"].append(asyncio.create_task(ui_pusher(app)))


async def stop_background(app: web.Application):
    app["stop"].set()
    for t in app["tasks"]:
        t.cancel()
    for ws in list(app["clients"]):
        await ws.close()


def build_app(sim: bool) -> web.Application:
    app = web.Application()
    app["sim"] = sim
    app["cams"] = {}
    app["clients"] = set()
    app["events"] = deque(maxlen=100)
    app["track"] = deque(maxlen=5000)
    app["state"] = {"imu": None, "imu_t": 0.0, "gps": {}, "gps_t": 0.0, "seq": 0, "packets": 0}
    app["serial_status"] = {"serial": "starting"}
    app["stop"] = threading.Event()
    app.router.add_get("/", index)
    app.router.add_get("/stream/{name}", mjpeg_stream)
    app.router.add_get("/snapshot/{name}", snapshot)
    app.router.add_get("/ws", ws_handler)
    app.router.add_get("/api/status", api_status)
    app.router.add_static("/static", STATIC)
    app.on_startup.append(start_background)
    app.on_cleanup.append(stop_background)
    return app


def main():
    ap = argparse.ArgumentParser(description="Bike dashboard server")
    ap.add_argument("--sim", action="store_true", help="fake cameras and telemetry (no hardware needed)")
    ap.add_argument("--port", type=int, default=HTTP_PORT)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    web.run_app(build_app(args.sim), port=args.port, access_log=None)


if __name__ == "__main__":
    main()
