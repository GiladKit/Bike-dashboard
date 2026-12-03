"""
Video: runs MediaMTX and one ffmpeg encoder per USB camera.

    USB camera (MJPEG) ──► ffmpeg: decode ► H.264 (Pi hardware encoder) ──RTSP──► MediaMTX
                                                                                   ├─ WebRTC to every viewer
                                                                                   └─ records fMP4 files

MediaMTX does the hard parts (WebRTC, many viewers, recording). This module
starts it with a config generated from config.yaml, keeps the encoders running,
and collects health numbers for the dashboard.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import signal
import time
import urllib.request
from pathlib import Path

log = logging.getLogger("video")


# ============================================================ process helper
class Supervised:
    """Runs a command forever: restarts it with back-off when it exits."""

    def __init__(self, name: str, argv_fn, on_stdout=None, on_stderr=None, before_start=None):
        self.name = name
        self.argv_fn = argv_fn            # called on every (re)start, so config changes apply
        self.on_stdout = on_stdout
        self.on_stderr = on_stderr or (lambda line: log.warning("[%s] %s", name, line))
        self.before_start = before_start
        self.proc: asyncio.subprocess.Process | None = None
        self.running = False
        self.restarts = 0
        self.last_error = ""
        self._stopping = False

    async def run(self):
        backoff = 1.0
        while not self._stopping:
            if self.before_start:
                try:
                    await self.before_start()
                except Exception as e:
                    log.warning("[%s] pre-start step failed: %s", self.name, e)
            argv = self.argv_fn()
            started = time.monotonic()
            try:
                self.proc = await asyncio.create_subprocess_exec(
                    *argv, stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                    start_new_session=True)
            except (FileNotFoundError, PermissionError) as e:
                self.last_error = f"cannot start {argv[0]}: {e}"
                log.error("[%s] %s", self.name, self.last_error)
                await asyncio.sleep(10)
                continue
            self.running = True
            log.info("[%s] started (pid %d)", self.name, self.proc.pid)
            readers = [asyncio.create_task(self._pump(self.proc.stdout, self.on_stdout)),
                       asyncio.create_task(self._pump(self.proc.stderr, self._err))]
            # Poll instead of proc.wait(): wait() also waits for the output pipes to close,
            # which never happens if a leftover child process still holds them.
            while self.proc.returncode is None:
                await asyncio.sleep(0.5)
            code = self.proc.returncode
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)    # clean up any leftover children
            except (ProcessLookupError, PermissionError):
                pass
            await asyncio.wait(readers, timeout=2)
            for r in readers:
                r.cancel()
            self.running = False
            if self._stopping:
                break
            self.restarts += 1
            if time.monotonic() - started > 30:
                backoff = 1.0
            log.warning("[%s] exited with code %s (%s) — restarting in %.0f s",
                        self.name, code, self.last_error or "no error text", backoff)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 20)

    def _err(self, line: str):
        self.last_error = line
        self.on_stderr(line)

    @staticmethod
    async def _pump(stream, handler):
        async for raw in stream:
            line = raw.decode(errors="replace").rstrip()
            if line and handler:
                handler(line)

    async def stop(self):
        self._stopping = True
        p = self.proc
        if p and p.returncode is None:
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except ProcessLookupError:
                return
            try:
                await asyncio.wait_for(p.wait(), 4)
            except asyncio.TimeoutError:
                os.killpg(p.pid, signal.SIGKILL)

    async def restart(self):
        """Kill the current process; run() starts a fresh one."""
        p = self.proc
        if p and p.returncode is None:
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass


# ============================================================ MediaMTX
def mediamtx_config(cfg: dict, base: Path) -> str:
    m, rec, cams = cfg["mediamtx"], cfg["recording"], cfg["cameras"]
    rec_dir = Path(rec["path"])
    if not rec_dir.is_absolute():
        rec_dir = base / rec_dir
    rec_dir.mkdir(parents=True, exist_ok=True)
    delete_after = f'{int(rec["delete_after_hours"])}h' if rec["delete_after_hours"] else "0s"
    conf = {
        "logLevel": "info",
        "logDestinations": ["stdout"],
        "authMethod": "internal",
        "authInternalUsers": [
            # anyone on your Tailscale network / LAN may watch
            {"user": "any", "pass": "", "ips": [],
             "permissions": [{"action": "read", "path": ""}, {"action": "playback", "path": ""}]},
            # only programs on the Pi itself may publish video or use the API
            {"user": "any", "pass": "", "ips": ["127.0.0.1", "::1"],
             "permissions": [{"action": "publish", "path": ""}, {"action": "api"}]},
        ],
        "api": True,
        "apiAddress": f'127.0.0.1:{m["api_port"]}',
        "metrics": False, "pprof": False, "playback": False,
        "rtsp": True,
        "rtspTransports": ["tcp"],
        "rtspAddress": f'127.0.0.1:{m["rtsp_port"]}',
        "rtmp": False, "hls": False, "srt": False,
        "webrtc": True,
        "webrtcAddress": f':{m["webrtc_port"]}',
        "webrtcAllowOrigins": ["*"],
        "webrtcLocalUDPAddress": f':{m["webrtc_udp_port"]}',
        "webrtcLocalTCPAddress": f':{m["webrtc_udp_port"]}' if m.get("webrtc_tcp_fallback") else "",
        "webrtcIPsFromInterfaces": True,
        "webrtcAdditionalHosts": [],
        "webrtcICEServers2": [],
        "pathDefaults": {
            "source": "publisher",
            "record": bool(rec["enabled"]),
            "recordPath": str(rec_dir) + "/%path/%Y-%m-%d_%H-%M-%S-%f",
            "recordFormat": "fmp4",
            "recordPartDuration": "1s",
            "recordSegmentDuration": f'{int(rec["segment_minutes"])}m',
            "recordDeleteAfter": delete_after,
        },
        "paths": {name: {} for name in cams},
    }
    # JSON is valid YAML, and avoids a YAML writer dependency/quoting surprises.
    return json.dumps(conf, indent=2)


class MediaMTX:
    def __init__(self, cfg: dict, base: Path):
        self.cfg, self.base = cfg, base
        self.conf_path = base / "run" / "mediamtx.yml"
        binary = Path(cfg["mediamtx"]["binary"])
        if not binary.is_absolute():
            binary = base / binary
        self.binary = str(binary) if binary.exists() else (shutil.which("mediamtx") or str(binary))
        self.proc = Supervised("mediamtx", self._argv, on_stdout=self._log_line,
                               on_stderr=self._log_line)
        self.api = f'http://127.0.0.1:{cfg["mediamtx"]["api_port"]}'
        self.paths: dict[str, dict] = {}
        self.kbps: dict[str, float] = {}      # incoming bitrate per camera, from bytesReceived
        self._last_bytes: dict[str, tuple[float, int]] = {}
        self.api_ok = False

    def _argv(self):
        self.conf_path.parent.mkdir(exist_ok=True)
        self.conf_path.write_text(mediamtx_config(self.cfg, self.base))
        return [self.binary, str(self.conf_path)]

    @staticmethod
    def _log_line(line: str):
        lvl = logging.WARNING if (" ERR " in line or " WAR " in line) else logging.INFO
        log.log(lvl, "[mediamtx] %s", line.split(" ", 2)[-1] if line[:4].isdigit() else line)

    # --- tiny HTTP client (stdlib, run in a thread so the event loop never blocks) ---
    def _http(self, method: str, path: str, body: dict | None = None, timeout=2.0):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.api + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}

    async def call(self, method: str, path: str, body: dict | None = None):
        return await asyncio.to_thread(self._http, method, path, body)

    async def wait_ready(self, timeout=20.0) -> bool:
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            try:
                await self.call("GET", "/v3/paths/list")
                self.api_ok = True
                return True
            except Exception:
                await asyncio.sleep(0.5)
        return False

    async def poll(self):
        """Refresh path status every 2 s (readers = viewers, bytes received...)."""
        while True:
            try:
                res = await self.call("GET", "/v3/paths/list")
                self.paths = {p["name"]: p for p in res.get("items", [])}
                now = time.monotonic()
                for name, p in self.paths.items():
                    b = int(p.get("inboundBytes") or p.get("bytesReceived") or 0)
                    t0, b0 = self._last_bytes.get(name, (now, b))
                    if now > t0 and b >= b0:
                        self.kbps[name] = (b - b0) * 8 / 1000 / (now - t0)
                    self._last_bytes[name] = (now, b)
                self.api_ok = True
            except Exception:
                self.api_ok = False
            await asyncio.sleep(2)

    async def set_recording(self, enabled: bool, names):
        for name in names:
            await self.call("PATCH", f"/v3/config/paths/patch/{name}", {"record": enabled})


# ============================================================ cameras
class CameraEncoder:
    """One camera: v4l2 controls + ffmpeg (MJPEG in -> H.264 -> RTSP to MediaMTX)."""

    def __init__(self, name: str, cam: dict, cfg: dict, sim: bool = False):
        self.name, self.cam, self.cfg, self.sim = name, cam, cfg, sim
        self.stats: dict = {}
        self.stats_time = 0.0
        self.proc = Supervised(f"cam-{name}", self.argv, on_stdout=self._progress,
                               before_start=self._apply_controls)

    def argv(self) -> list[str]:
        c = self.cam
        rtsp = f'rtsp://127.0.0.1:{self.cfg["mediamtx"]["rtsp_port"]}/{self.name}'
        size = f'{c["width"]}x{c["height"]}'
        if self.sim:
            src = ["-re", "-f", "lavfi", "-i", f'testsrc2=size={size}:rate={c["fps"]}']
        else:
            src = ["-f", "v4l2", "-input_format", "mjpeg", "-video_size", size,
                   "-framerate", str(c["fps"]), "-thread_queue_size", "16", "-i", c["device"]]
        kbps = int(c["bitrate_kbps"])
        rate = ["-b:v", f"{kbps}k", "-g", str(c["gop_frames"]), "-bf", "0"]
        encoder = "sw" if self.sim else c.get("encoder", "hw")
        if encoder == "hw":
            enc = ["-c:v", "h264_v4l2m2m", *rate, "-num_capture_buffers", "8"]
        else:
            enc = ["-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
                   "-profile:v", "baseline", *rate, "-maxrate", f"{kbps}k",
                   "-bufsize", f"{kbps // 2}k", "-keyint_min", str(c["gop_frames"]),
                   "-sc_threshold", "0", "-threads", "2"]
        return ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostats",
                "-progress", "pipe:1", "-stats_period", "1",
                "-fflags", "nobuffer", "-flags", "low_delay",
                *src,
                "-an", "-vf", "format=yuv420p",
                *enc,
                "-bsf:v", "dump_extra",          # repeat SPS/PPS so late viewers start fast
                *[str(a) for a in c.get("extra_ffmpeg_args", [])],
                "-f", "rtsp", "-rtsp_transport", "tcp", rtsp]

    def _progress(self, line: str):
        # ffmpeg -progress output: key=value lines, a block every second
        k, _, v = line.partition("=")
        if k in ("fps", "bitrate", "drop_frames", "dup_frames", "speed", "frame"):
            self.stats[k] = v.strip()
        elif k == "progress":
            self.stats_time = time.monotonic()

    async def _apply_controls(self):
        if self.sim or not self.cam.get("controls"):
            return
        if not os.path.exists(self.cam["device"]):
            raise RuntimeError(f'{self.cam["device"]} not found — is the camera plugged in?')
        for key, val in self.cam["controls"].items():
            p = await asyncio.create_subprocess_exec(
                "v4l2-ctl", "-d", self.cam["device"], "-c", f"{key}={val}",
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
            _, err = await p.communicate()
            if p.returncode != 0:
                log.info("[cam-%s] control %s=%s not applied (%s)", self.name, key, val,
                         err.decode().strip() or "unsupported")

    def status(self, mtx_path: dict | None, kbps: float | None = None) -> dict:
        fresh = time.monotonic() - self.stats_time < 3
        def num(k):
            try:
                return float(self.stats.get(k, "0").replace("kbits/s", ""))
            except ValueError:
                return 0.0
        online = bool(mtx_path and (mtx_path.get("online") or mtx_path.get("available")
                                    or mtx_path.get("ready")))
        error = "" if fresh else self.proc.last_error
        if not self.sim and not fresh and not os.path.exists(self.cam["device"]):
            error = f'camera not found ({self.cam["device"]})'
        return {
            "label": self.cam.get("label", self.name),
            "encoder": "sw" if self.sim else self.cam.get("encoder", "hw"),
            "size": f'{self.cam["width"]}x{self.cam["height"]}',
            "target_fps": self.cam["fps"],
            "fps": round(num("fps"), 1) if fresh else 0.0,
            "kbps": round(kbps) if (fresh and kbps) else 0,
            "dropped": int(num("drop_frames")),
            "encoding": self.proc.running and fresh,
            "online": online,
            "viewers": sum(1 for r in (mtx_path or {}).get("readers", [])
                           if r.get("type") == "webRTCSession"),
            "recording": None,
            "restarts": self.proc.restarts,
            "error": error,
        }
