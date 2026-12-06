#!/usr/bin/env python3
"""
Bike dashboard server - one file for the Windows NUC and the Raspberry Pi 4 (Linux)

  * Streams two USB cameras (DirectShow on Windows, V4L2 on Linux) to the browser, in one of two
    ways ("video_mode" in settings.json):
      - webrtc (default): H.264 made by the computer's hardware encoder (Intel Quick Sync on the NUC,
        the Pi 4's own encoder), served by MediaMTX over WebRTC. A few Mbit/s, about 0.2 s delay;
        works over Tailscale from any network (4G, hotspot, ...).
      - mjpeg: the cameras' own JPEG frames, untouched. 20-40 Mbit/s per camera: local network only.
  * Reads telemetry from serial (COM) ports:
      - a USB GPS that sends NMEA ($GNRMC, $GNGGA, ...), any baud rate, detected automatically
      - and/or the ESP32 telemetry HAT (50 Hz JSON lines, same format as on the Pi)
  * Detects bumps, jolts, hard braking, emergency stops, normal stops and falls.
    With a GPS only (no IMU), stops and hard braking are detected from the GPS speed.
  * Pushes telemetry + events to the web GUI over a WebSocket.

First time:          py server.py --setup        (pick front/rear camera, find the GPS)
Run:                 py server.py
Test without cams:   py server.py --sim
List devices:        py server.py --list-devices
Then open:           http://<nuc-ip-address>:8080   (on the Mac, phone or this PC)
"""
from __future__ import annotations

import argparse
import asyncio
import ipaddress
import json
import logging
import logging.handlers
import math
import os
import random
import re
import glob
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

from aiohttp import web

BASE = Path(__file__).resolve().parent
STATIC = BASE / "static"
LOG_DIR = BASE / "logs"
SETTINGS_FILE = Path(os.environ.get("BIKE_SETTINGS") or BASE / "settings.json")   # BIKE_SETTINGS: for test runs

# ================================ PLATFORM ================================
# The same file runs on the Windows NUC and on a Raspberry Pi 4 (Raspberry Pi OS / Debian).
IS_WINDOWS = os.name == "nt"


def _pi_model() -> str:
    try:
        return Path("/proc/device-tree/model").read_text(errors="ignore").strip("\x00 \n")
    except OSError:
        return ""


PI_MODEL = "" if IS_WINDOWS else _pi_model()
IS_PI = "raspberry pi" in PI_MODEL.lower()
# Pi 4: hardware H.264 encoder (bcm2835-codec, /dev/video11). Pi 5 has none: use x264 there.
HAS_V4L2M2M = not IS_WINDOWS and Path("/dev/video11").exists()
DEFAULT_ENCODER = "qsv" if IS_WINDOWS else ("v4l2m2m" if HAS_V4L2M2M else "x264")

# ================================ CONFIG ================================
# settings.json (written by --setup) holds the values; environment variables override them.
DEFAULTS = {
    "cam_front": "",            # Windows: DirectShow name; Linux: /dev/v4l/by-path/... ; "" = first camera found
    "cam_rear": "",             # "" = second camera found
    "video_size": "1280x720" if IS_PI else "1920x1080",   # capture size (Pi 4 encoder: 2 x 720p30 fits)
    "video_fps": 30,            # frame rate sent to viewers (the cameras capture at camera_fps)
    "camera_fps": 30,           # what the cameras deliver in MJPEG at these sizes (the Arducams: 30 only)
    "keyframe_s": 1.0,          # webrtc: a full picture every N s; shorter = faster recovery after a dropout
    "quality": "balanced",      # webrtc encoder effort: "fast" (least delay), "balanced", "best"
    "picture": {},              # per camera: brightness, contrast, saturation, gamma, sharpness (made on the NUC)
    # "webrtc": H.264 through MediaMTX - a few Mbit/s, works over Tailscale / 4G / any network.
    # "mjpeg":  the cameras' JPEG frames as they are - 20-40 Mbit/s per camera, local network only.
    "video_mode": "webrtc",
    # webrtc mode encoder: "qsv" (Intel Quick Sync, NUC), "v4l2m2m" (Raspberry Pi 4 hardware encoder),
    # "x264" (CPU, any computer) or "camera" (the camera's own H.264: no encoding, no bitrate control)
    "encoder": DEFAULT_ENCODER,
    "bitrate_kbps": ({"front": 2500, "rear": 1200} if IS_PI
                     else {"front": 3000, "rear": 1500}),   # what each viewer downloads (not for "camera")
    # webrtc: lower resolution / bitrate / frame rate by itself when a viewer's video stops arriving or loses
    # packets (weak 4G, a slow relay, several viewers), and go back up when the connection is good again
    "auto_quality": True,
    # webrtc: send the rear camera as a small picture (360 lines, 15 fps, at most 600 kbit/s), so most of the
    # 4G upload goes to the front camera. False: the rear gets the same size and frame rate as the front.
    "rear_light": True,
    # The 4G modem's web page, read for the signal strength: "auto" (a ZTE modem at its usual address),
    # an address like "http://192.168.0.1", or "off"
    "modem_url": "auto",
    # The relay server (docs/RELAY.md): its Tailscale name or IP, e.g. "bike-relay". The bike's MediaMTX then sends
    # each camera once to it over SRT, and viewers away from the bike watch from the server. "" = no relay.
    "relay": "",
    "relay_latency_ms": 300,           # SRT's window for re-sending lost packets (more = steadier, more delay)
    "rotate_180": [],           # cameras mounted upside down, e.g. ["rear"]; turned in the browser
    # Motion sensor (WitMotion HWT901B) mounting: where the X and Z arrows printed on it point on the bike
    "imu_x": "forward",         # forward / backward / left / right / up / down
    "imu_z": "up",
    "imu_level": {"roll": 0.0, "pitch": 0.0},   # set by "Set level now" (bike upright, standing still)
    # Head sensor: a WitMotion Bluetooth 5.0 sensor (e.g. WT901BLE) on the helmet, read with the NUC's own
    # Bluetooth (Python package "bleak"). "auto" = the first WitMotion sensor found, "off", or its address.
    "head_sensor": "auto",
    "head_x": "forward",        # where the arrows on the helmet sensor point, seen from the rider
    "head_z": "up",
    "head_level": {"roll": 0.0, "pitch": 0.0},  # set by "Center head now"
    # "COM3", "COM3,COM5", "/dev/ttyUSB0", "/dev/serial0" (Pi UART to the ESP32 HAT),
    # or "auto": every USB serial port, plus /dev/serial0 on a Pi
    "serial_port": "auto",
    "serial_baud": "auto",      # a number, or "auto" (try the usual rates)
    "port": 8080,
}
ENV = {"cam_front": "CAM_FRONT", "cam_rear": "CAM_REAR", "video_size": "VIDEO_SIZE", "video_fps": "VIDEO_FPS",
       "serial_port": "SERIAL_PORT", "serial_baud": "SERIAL_BAUD", "port": "PORT",
       "video_mode": "VIDEO_MODE", "encoder": "ENCODER"}


# Choices offered in the GUI's settings panel (and accepted by POST /api/settings)
SIZES = ["1920x1080", "1280x720", "800x600", "640x480"]
FPS_CHOICES = [30, 25, 20, 15, 10]
KEYFRAMES = [0.5, 1.0, 2.0, 4.0]
QUALITY_PRESETS = {"fast": ("veryfast", "ultrafast"), "balanced": ("medium", "superfast"),
                   "best": ("slower", "veryfast")}          # (Quick Sync preset, x264 preset)
PIC_DEFAULT = {"brightness": 0.0, "contrast": 1.0, "saturation": 1.0, "gamma": 1.0, "sharpness": 0.0}
PIC_RANGES = {"brightness": (-0.3, 0.3), "contrast": (0.5, 2.0), "saturation": (0.0, 2.0),
              "gamma": (0.5, 2.5), "sharpness": (0.0, 1.5)}
BITRATE_RANGE = (300, 12000)
# Directions in the bike frame (X forward, Y left, Z up), for the motion sensor's mounting
DIRS = {"forward": (1, 0, 0), "backward": (-1, 0, 0), "left": (0, 1, 0), "right": (0, -1, 0),
        "up": (0, 0, 1), "down": (0, 0, -1)}


def imu_axes_ok(x_dir: str, z_dir: str) -> bool:
    """The sensor's X and Z arrows must point along two different bike axes."""
    return (x_dir in DIRS and z_dir in DIRS
            and sum(p * q for p, q in zip(DIRS[x_dir], DIRS[z_dir])) == 0)


def clean_picture(p) -> dict:
    """{'front': {...}, 'rear': {...}} with every value present and inside its range."""
    out = {}
    for cam in ("front", "rear"):
        src = (p or {}).get(cam, {}) if isinstance(p, dict) else {}
        out[cam] = {}
        for k, d in PIC_DEFAULT.items():
            lo, hi = PIC_RANGES[k]
            try:
                v = float(src.get(k, d))
            except (TypeError, ValueError):
                v = d
            out[cam][k] = round(min(hi, max(lo, v)), 3)
    return out


def load_settings() -> dict:
    s = dict(DEFAULTS)
    if SETTINGS_FILE.exists():
        try:
            s.update(json.loads(SETTINGS_FILE.read_text(encoding="utf-8-sig")))   # -sig: Notepad's BOM is fine
        except ValueError as e:
            print(f"settings.json is not valid JSON ({e}); using defaults", file=sys.stderr or sys.stdout)
    for key, var in ENV.items():
        if os.environ.get(var):
            s[key] = os.environ[var]
    s["video_fps"] = int(s["video_fps"])
    s["port"] = int(s["port"])
    s["video_mode"] = str(s["video_mode"]).lower()
    s["encoder"] = str(s["encoder"]).lower()
    br = s["bitrate_kbps"]
    s["bitrate_kbps"] = ({k: int(v) for k, v in br.items()} if isinstance(br, dict)
                         else {"front": int(br), "rear": int(br)})
    rot = s["rotate_180"]
    s["rotate_180"] = [r.strip() for r in (rot.split(",") if isinstance(rot, str) else rot) if r.strip()]
    s["camera_fps"] = int(s["camera_fps"])
    s["video_fps"] = max(1, min(s["video_fps"], s["camera_fps"]))
    s["keyframe_s"] = float(s["keyframe_s"])
    s["quality"] = s["quality"] if s["quality"] in QUALITY_PRESETS else "balanced"
    s["picture"] = clean_picture(s["picture"])
    if not imu_axes_ok(s["imu_x"], s["imu_z"]):
        s["imu_x"], s["imu_z"] = "forward", "up"          # impossible combination: back to the default
    if not imu_axes_ok(s["head_x"], s["head_z"]):
        s["head_x"], s["head_z"] = "forward", "up"
    for key in ("imu_level", "head_level"):
        lv = s[key] if isinstance(s[key], dict) else {}
        s[key] = {"roll": float(lv.get("roll", 0.0)), "pitch": float(lv.get("pitch", 0.0))}
    s["head_sensor"] = str(s["head_sensor"]).strip() or "auto"
    s["auto_quality"] = str(s["auto_quality"]).strip().lower() not in ("false", "0", "no", "off")
    return s


def save_settings(updates: dict) -> None:
    """Write changed keys into settings.json, keeping everything else in the file as it is."""
    try:
        cur = json.loads(SETTINGS_FILE.read_text(encoding="utf-8-sig")) if SETTINGS_FILE.exists() else {}
    except ValueError:
        cur = {}
    cur.update(updates)
    tmp = SETTINGS_FILE.with_name(SETTINGS_FILE.name + ".tmp")
    tmp.write_text(json.dumps(cur, indent=2) + "\n", encoding="utf-8")
    tmp.replace(SETTINGS_FILE)


CFG = load_settings()
# Automatic quality (webrtc mode): lower video values used for a while on a weak connection, on top of CFG.
# Never saved: settings.json always keeps the quality you chose, which is the top step.
VIDEO_OVERRIDE: dict = {}


def vcfg(key: str):
    return VIDEO_OVERRIDE.get(key, CFG[key])


def find_ffmpeg() -> str:
    """settings.json "ffmpeg" or BIKE_FFMPEG if that file exists, else ffmpeg on the PATH.
    (A generic FFMPEG variable is ignored: other programs set it, sometimes to stale paths.)"""
    for cand in (CFG.get("ffmpeg"), os.environ.get("BIKE_FFMPEG")):
        if cand and Path(cand.strip().strip('"')).is_file():
            return cand.strip().strip('"')
    return shutil.which("ffmpeg") or "ffmpeg"


FFMPEG = find_ffmpeg()
MEDIAMTX = BASE / "mediamtx" / ("mediamtx.exe" if IS_WINDOWS else "mediamtx")
MEDIAMTX_CFG = BASE / "mediamtx.yml"
# Where server.py reaches its MediaMTX (must match mediamtx.yml; the BIKE_MTX_* overrides are for test runs
# next to a running dashboard, together with MediaMTX's own MTX_* variables)
MTX_API = os.environ.get("BIKE_MTX_API", "http://127.0.0.1:9997")
MTX_WHEP = os.environ.get("BIKE_MTX_WHEP", "http://127.0.0.1:8889")
MTX_RTSP = os.environ.get("BIKE_MTX_RTSP", "rtsp://127.0.0.1:8554")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)   # keep ffmpeg from opening console windows


def _die_with_parent():
    """Linux: ask the kernel to kill this child (ffmpeg, MediaMTX) when the server dies."""
    try:
        import ctypes
        ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGKILL)    # PR_SET_PDEATHSIG
    except Exception:
        pass


# extra arguments for every child process (Windows: no console window; Linux: dies with us)
CHILD = {"creationflags": NO_WINDOW} if IS_WINDOWS else {"preexec_fn": _die_with_parent}
INSTALL_HINT = ("winget install --id Gyan.FFmpeg -e  (then open a new window)" if IS_WINDOWS
                else "sudo apt install ffmpeg")

UI_RATE_HZ = 25          # telemetry pushes to the browser per second
BAUDS = (4800, 9600, 115200, 38400, 460800, 57600, 19200, 230400)

# ---- event thresholds (1 g = 9.81 m/s²) - tune these on real rides ----
BUMP_G = 0.45            # vertical spike above normal -> "bump"
JOLT_G = 1.0             # vertical spike above normal -> "jolt"
BRAKE_G = 0.45           # deceleration -> "hard brake"
BRAKE_MIN_S = 0.2        #   ...held at least this long
EMERGENCY_WINDOW_S = 4.0 # hard brake that reaches a standstill within this time -> "emergency stop"
STOP_KMH = 3.0           # below this = stopped
MOVING_KMH = 8.0         # above this = riding
STOP_HOLD_S = 2.0        # stopped this long after riding -> "stop"
FALL_DEG = 60            # lean beyond this...
FALL_HOLD_S = 1.0        #   ...for this long -> "fall"

log = logging.getLogger("bike")


# ================================ WINDOWS HELPERS ================================
_JOB = None


def kill_children_with_us():
    """Put this process in a Windows job object that kills every child (ffmpeg) when we exit.
    Without it, a crashed or closed server leaves ffmpeg running and the cameras stay 'busy'."""
    global _JOB
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes

        class BASIC(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class IO(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in ("r", "w", "o", "rb", "wb", "ob")]

        class EXTENDED(ctypes.Structure):
            _fields_ = [("Basic", BASIC), ("Io", IO), ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        job = k32.CreateJobObjectW(None, None)
        info = EXTENDED()
        info.Basic.LimitFlags = 0x2000                       # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)) and \
            k32.AssignProcessToJobObject(job, k32.GetCurrentProcess())
        if ok:
            _JOB = job
        else:
            log.warning("could not set up the job object (error %d); ffmpeg may outlive the server",
                        ctypes.get_last_error())
    except Exception as e:                                  # never fatal
        log.warning("job object: %s", e)


def list_cameras() -> list[dict]:
    """Video devices: [{'name': friendly name, 'id': what goes in cam_front / cam_rear}].
    The id contains the USB port, so front and rear never swap after a reboot.
    Windows: the DirectShow 'alternative name'. Linux: /dev/v4l/by-path/...-video-index0."""
    return _list_cameras_windows() if IS_WINDOWS else _list_cameras_linux()


def _list_cameras_linux() -> list[dict]:
    cams = []
    for path in sorted(glob.glob("/dev/v4l/by-path/*-video-index0")):
        if "usb" not in Path(path).name:                 # skip the Pi's own codec / ISP devices
            continue
        name, fmts = Path(path).name, []
        try:
            out = subprocess.run(["v4l2-ctl", "-d", path, "--info", "--list-formats"], capture_output=True,
                                 text=True, errors="replace", timeout=10).stdout
            m = re.search(r"Card type\s*:\s*(.+)", out)
            name = m.group(1).strip() if m else name
            fmts = re.findall(r"'(\w+)'", out)           # e.g. ['MJPG', 'YUYV', 'H264']
        except (OSError, subprocess.TimeoutExpired):
            pass                                         # no v4l2-ctl: keep the path as the name
        if fmts and "MJPG" not in fmts and "H264" not in fmts:
            continue
        cams.append({"name": name, "id": path, "formats": fmts})
    return cams


def _list_cameras_windows() -> list[dict]:
    try:
        out = subprocess.run([FFMPEG, "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
                             capture_output=True, text=True, errors="replace", timeout=20,
                             **CHILD).stderr
    except (OSError, subprocess.TimeoutExpired) as e:
        log.error("cannot run ffmpeg to list cameras: %s", e)
        return []
    cams, cur = [], None
    for line in out.splitlines():
        m = re.search(r'\]\s+"(.+)" \((video|audio|none)\)', line)
        if m:
            cur = {"name": m.group(1), "id": m.group(1)} if m.group(2) == "video" else None
            if cur:
                cams.append(cur)
            continue
        m = re.search(r'Alternative name "(.+)"', line)
        if m and cur:
            cur["id"] = m.group(1)
    return sorted(cams, key=lambda c: c["id"])


def lan_addresses() -> list[str]:
    ips = set()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))                     # no packet is sent; picks the main interface
            ips.add(s.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    return sorted(ip for ip in ips if not ip.startswith(("127.", "169.254.")))


# ================================ CAMERAS ================================
STALL_S = 6.0           # a camera that has been sending pictures and stops for this long is stuck: restart it
FIRST_FRAME_S = 20.0    # a freshly started ffmpeg must deliver its first picture within this time
FIND_AGAIN_AFTER = 2    # failed starts in a row before looking for the camera under a new USB address
USB_RESET_AFTER = 4     # failed starts in a row (camera still listed) before restarting its USB device


def camera_problem(error: str) -> str:
    """A short, plain reason why a camera has no picture, from ffmpeg's last error line."""
    e = (error or "").lower()
    if "could not enumerate video devices" in e or "none found" in e:
        return "no camera found on USB at all"
    if "could not find video device" in e or "no such file or directory" in e or "camera not found" in e:
        return "disconnected from USB"
    if "i/o error" in e or "input/output error" in e:
        return "USB connection dropped"
    if "could not run graph" in e or "device or resource busy" in e:
        return "camera not ready, retrying"
    if e.startswith("no picture"):
        return "picture froze, restarting"
    return "restarting" if e else "starting"


async def watch_frames(cam, proc, started: float):
    """Kill a camera's ffmpeg when it hangs. On a half-disconnected camera DirectShow / v4l2 can block
    forever instead of exiting, and the restart loop only restarts an ffmpeg that has exited."""
    while proc.returncode is None:
        await asyncio.sleep(1)
        now = time.monotonic()
        if cam.frame_time >= started:
            if now - cam.frame_time < STALL_S:
                continue
            cam.error = f"no picture for {STALL_S:.0f} s (camera stuck)"
        elif now - started < FIRST_FRAME_S:
            continue
        else:
            cam.error = f"no picture {FIRST_FRAME_S:.0f} s after starting"
        log.warning("[%s] %s - restarting it", cam.name, cam.error)
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        return


def is_admin() -> bool:
    try:
        if IS_WINDOWS:
            import ctypes
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        return os.geteuid() == 0
    except Exception:
        return False


def restart_usb_device(device: str) -> bool:
    """Windows only, and only when the dashboard runs as administrator: restart the camera's USB device,
    the same as unplugging and re-plugging it. Clears a camera that Windows still lists but that no longer
    streams ("Could not run graph", I/O errors), which otherwise needs a reboot."""
    m = re.search(r"\\\?\\(usb#[^#]+#[^#]+)#\{", device, re.I)
    if not (IS_WINDOWS and m and is_admin()):
        return False
    inst = m.group(1).replace("#", "\\").upper()
    try:
        r = subprocess.run(["pnputil", "/restart-device", inst], capture_output=True, text=True,
                           errors="replace", timeout=30, **CHILD)
        log.warning("restarted USB device %s: %s", inst, (r.stdout or r.stderr).strip().splitlines()[-1:] or "")
        return r.returncode == 0
    except (OSError, subprocess.TimeoutExpired) as e:
        log.warning("could not restart USB device %s: %s", inst, e)
        return False


async def find_camera_again(app, cam) -> None:
    """The camera keeps failing to start. If its saved USB address is gone (on Windows a camera that drops
    off USB often comes back under a new address), take a free camera of the same model instead. If it is
    still listed but will not stream, restart its USB device (Windows, as administrator)."""
    vs = app["video_state"]
    async with vs["find_lock"]:
        loop = asyncio.get_running_loop()
        found = await loop.run_in_executor(None, list_cameras)
        if any(cam.device in (c["id"], c["name"]) for c in found):
            now = time.monotonic()
            if cam.fails >= USB_RESET_AFTER and now - vs["usb_reset"].get(cam.name, -1e9) > 300:
                vs["usb_reset"][cam.name] = now
                if await loop.run_in_executor(None, restart_usb_device, cam.device):
                    await camera_event(app, "warn", f"{cam.name.title()} camera: restarted its USB device")
            return
        other = "rear" if cam.name == "front" else "front"
        oc = app["cams"].get(other)
        other_dev = oc.device if oc else vs["devices"].get(other, "")
        model = vs["models"].get(cam.device)
        free = [c for c in found if other_dev not in (c["id"], c["name"])]
        pool = [c for c in free if model and c["name"] == model] or free
        if not pool:
            return                                      # nothing connected to switch to: keep retrying
        new = pool[0]
        sure = len(pool) == 1 and any(other_dev in (c["id"], c["name"]) for c in found)
        log.warning("[%s] camera %s is gone; found it again as %s%s", cam.name, cam.device, new["id"],
                    "" if sure else " (front and rear may now be swapped)")
        vs["models"][new["id"]] = new["name"]
        vs["devices"][cam.name] = cam.device = new["id"]
        cam.args = cam.build(new["id"])
        if sure:                                        # unambiguous: remember it for the next start too
            CFG[f"cam_{cam.name}"] = new["id"]
            save_settings({f"cam_{cam.name}": new["id"]})
        else:
            await camera_event(app, "warn", f"{cam.name.title()} camera reconnected under a new USB address. "
                                            "If front and rear look swapped, run setup again after the ride")


def capture_input(device: str, codec: str = "mjpeg") -> list[str]:
    """ffmpeg input options for one UVC camera, in the camera's own MJPEG or H.264."""
    size, fps = vcfg("video_size"), str(CFG["camera_fps"])
    if IS_WINDOWS:
        return ["-f", "dshow", "-rtbufsize", "32M", "-vcodec", codec, "-video_size", size, "-framerate", fps,
                "-i", f"video={device}"]
    return ["-f", "v4l2", "-input_format", codec, "-video_size", size, "-framerate", fps, "-i", device]


def ffmpeg_camera_args(device: str) -> list[str]:
    """Grab MJPEG from a UVC camera and pass the JPEG frames through untouched."""
    return (["-hide_banner", "-loglevel", "error", "-fflags", "nobuffer", "-flags", "low_delay"]
            + capture_input(device, "mjpeg")
            + ["-c:v", "copy", "-f", "mjpeg", "pipe:1"])   # a lower video_fps: Camera skips frames


def ffmpeg_test_args() -> list[str]:
    """Synthetic test pattern for --sim mode."""
    return [
        "-hide_banner", "-loglevel", "error", "-re",
        "-f", "lavfi", "-i", f"testsrc2=size=1280x720:rate={CFG['video_fps']}",
        "-c:v", "mjpeg", "-q:v", "5", "-f", "mjpeg", "pipe:1",
    ]


class Camera:
    """Runs one ffmpeg process and keeps only the LATEST frame.
    Slow viewers skip frames instead of building a queue, so latency never grows."""

    def __init__(self, name: str, build, device: str = "", app=None):
        self.name = name
        self.build = build                          # device -> ffmpeg arguments (or a fixed list)
        self.args = build(device) if callable(build) else build
        self.device = device
        self.app = app
        self.last_start = 0.0
        self.fails = 0                              # failed starts in a row
        self.frame: bytes | None = None
        self.frame_id = 0
        self.frame_time = 0.0
        self.cond = asyncio.Condition()
        self.fps = 0.0
        self.viewers = 0
        self.error = ""
        self._last_logged = 0.0

    async def run(self):
        backoff = 1.0
        while True:
            if self.fails >= FIND_AGAIN_AFTER and self.app is not None and callable(self.build) \
                    and not self.app["sim"]:
                await find_camera_again(self.app, self)
            started = self.last_start = time.monotonic()
            try:
                proc = await asyncio.create_subprocess_exec(
                    FFMPEG, *self.args, stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                    **CHILD)
            except Exception as e:
                self.error = f"cannot start ffmpeg: {e}"
                log.error("[%s] %s", self.name, self.error)
                await asyncio.sleep(5)
                continue
            log.info("[%s] capture started", self.name)
            err_task = asyncio.create_task(self._read_stderr(proc))
            dog = asyncio.create_task(watch_frames(self, proc, started))
            try:
                await self._read_frames(proc)
            finally:
                dog.cancel()
                if proc.returncode is None:
                    proc.kill()
                await proc.wait()
                err_task.cancel()
            self.fps = 0.0
            ran = time.monotonic() - started
            self.fails = 0 if (self.frame_time >= started and ran > 10) else self.fails + 1
            if ran > 10:
                backoff = 1.0
            log.warning("[%s] capture stopped (%s) - restarting in %.0fs", self.name, self.error, backoff)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 15)

    async def _read_stderr(self, proc):
        async for line in proc.stderr:
            self.error = line.decode(errors="replace").strip()
            now = time.monotonic()
            if now - self._last_logged > 5:                  # dshow can repeat the same warning 30x a second
                self._last_logged = now
                log.warning("[%s] ffmpeg: %s", self.name, self.error)

    async def _read_frames(self, proc):
        buf = bytearray()
        count, t0 = 0, time.monotonic()
        last_pub = 0.0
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
                if CFG["video_fps"] < CFG["camera_fps"]:          # lower frame rate: skip frames
                    now = time.monotonic()
                    if now - last_pub < 1.0 / CFG["video_fps"] - 0.008:
                        continue
                    last_pub = now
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


def grab_frame(device: str, skip: int = 45, timeout: float = 10.0) -> bytes | None:
    """One JPEG from a camera, after `skip` frames so auto-exposure has settled (used by --setup)."""
    args = [FFMPEG] + ffmpeg_camera_args(device)
    try:
        p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **CHILD)
    except OSError:
        return None
    buf, n, t0, frame = bytearray(), 0, time.monotonic(), None
    try:
        while time.monotonic() - t0 < timeout:
            chunk = p.stdout.read1(256 * 1024)
            if not chunk:
                break
            buf += chunk
            while True:
                s = buf.find(b"\xff\xd8")
                e = buf.find(b"\xff\xd9", s + 2) if s >= 0 else -1
                if e < 0:
                    break
                frame = bytes(buf[s:e + 2])
                del buf[:e + 2]
                n += 1
            if n > skip:
                break
    finally:
        p.kill()
        p.wait()
    return frame


# ================================ WEBRTC MODE: H.264 -> MediaMTX ================================
REAR_LIGHT = {"height": 360, "fps": 15, "kbps": 600}


def rear_light(name: str) -> bool:
    return name == "rear" and bool(CFG.get("rear_light")) and CFG["video_mode"] == "webrtc"


def cam_fps(name: str) -> int:
    """The frame rate this camera is sent at (the rear camera is slower in light mode)."""
    fps = vcfg("video_fps")
    return min(fps, REAR_LIGHT["fps"]) if rear_light(name) else fps


def cam_kbps(name: str) -> int:
    kbps = vcfg("bitrate_kbps").get(name, 2000)
    return min(kbps, REAR_LIGHT["kbps"]) if rear_light(name) else kbps


def video_filters(name: str) -> list[str]:
    """Frame rate, size and picture adjustments, done on the NUC before encoding (so every viewer gets them)."""
    f = []
    if cam_fps(name) < CFG["camera_fps"]:
        f.append(f"fps={cam_fps(name)}")
    if rear_light(name) and int(vcfg("video_size").split("x")[1]) > REAR_LIGHT["height"]:
        f.append(f"scale=-2:{REAR_LIGHT['height']}")
    p = CFG["picture"].get(name, PIC_DEFAULT)
    eq = [f"{k}={p[k]:g}" for k in ("brightness", "contrast", "saturation", "gamma") if p[k] != PIC_DEFAULT[k]]
    if eq:
        f.append("eq=" + ":".join(eq))
    if p["sharpness"] > 0:
        f.append(f"unsharp=5:5:{p['sharpness']:g}:3:3:0")
    return ["-vf", ",".join(f)] if f else []


def encoder_args(name: str) -> list[str]:
    fps = cam_fps(name)
    kbps = cam_kbps(name)
    gop = max(1, round(fps * CFG["keyframe_s"]))
    qsv_preset, x264_preset = QUALITY_PRESETS[CFG["quality"]]
    # bufsize = 1/4 s: keyframes stay small, so they do not arrive as one big burst that a 4G link or a
    # Tailscale relay drops; no B-frames (WebRTC)
    rate = ["-b:v", f"{kbps}k", "-maxrate", f"{kbps}k", "-bufsize", f"{max(kbps // 4, 150)}k",
            "-g", str(gop), "-bf", "0"]
    if CFG["encoder"] == "x264":
        return video_filters(name) + ["-c:v", "libx264", "-preset", x264_preset, "-tune", "zerolatency",
                                      "-pix_fmt", "yuv420p", *rate]
    if CFG["encoder"] == "v4l2m2m":                       # Raspberry Pi 4 hardware encoder (no presets)
        return video_filters(name) + ["-c:v", "h264_v4l2m2m", "-pix_fmt", "yuv420p",
                                      "-b:v", f"{kbps}k", "-g", str(gop), "-bf", "0"]
    return video_filters(name) + ["-c:v", "h264_qsv", "-preset", qsv_preset, "-profile:v", "main",
                                  "-async_depth", "1", "-look_ahead", "0", "-low_delay_brc", "1",
                                  "-pix_fmt", "nv12", *rate]


def ffmpeg_publish_args(name: str, device: str, sim: bool) -> list[str]:
    """Camera -> H.264 -> RTSP into the local MediaMTX, with progress lines on stdout for the status."""
    head = ["-hide_banner", "-loglevel", "error", "-nostats", "-progress", "pipe:1", "-stats_period", "1"]
    out = ["-an", "-f", "rtsp", "-rtsp_transport", "tcp", f"{MTX_RTSP}/{name}"]
    if sim:
        src = ["-re", "-f", "lavfi", "-i", f"testsrc2=size={vcfg('video_size')}:rate={CFG['camera_fps']}"]
        return head + src + encoder_args(name) + out
    low = ["-fflags", "nobuffer", "-flags", "low_delay"]
    if CFG["encoder"] == "camera":                          # the camera's own H.264: no CPU, no control
        return head + low + capture_input(device, "h264") + ["-c:v", "copy"] + out
    return head + low + capture_input(device, "mjpeg") + encoder_args(name) + out


class Publisher:
    """One ffmpeg that sends a camera to MediaMTX as H.264. Same status fields as Camera."""

    def __init__(self, name: str, build, device: str = "", app=None):
        self.name, self.build, self.device, self.app = name, build, device, app
        self.args = build(device) if callable(build) else build
        self.last_start = 0.0
        self.fails = 0                          # failed starts in a row
        self.frame = None                       # no JPEG frames in this mode
        self.frame_time = 0.0
        self.fps = 0.0
        self.viewers = 0
        self.error = ""
        self._last_logged = 0.0

    async def run(self):
        backoff = 1.0
        while True:
            if self.fails >= FIND_AGAIN_AFTER and self.app is not None and callable(self.build) \
                    and not self.app["sim"]:
                await find_camera_again(self.app, self)
            started = self.last_start = time.monotonic()
            try:
                proc = await asyncio.create_subprocess_exec(
                    FFMPEG, *self.args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE, **CHILD)
            except Exception as e:
                self.error = f"cannot start ffmpeg: {e}"
                log.error("[%s] %s", self.name, self.error)
                await asyncio.sleep(5)
                continue
            log.info("[%s] H.264 publisher started (%s, %s, %s fps, %s kbit/s)", self.name, CFG["encoder"],
                     vcfg("video_size"), vcfg("video_fps"), vcfg("bitrate_kbps").get(self.name))
            err_task = asyncio.create_task(self._read_stderr(proc))
            dog = asyncio.create_task(watch_frames(self, proc, started))
            try:
                await self._read_progress(proc)
            finally:
                dog.cancel()
                if proc.returncode is None:
                    proc.kill()
                await proc.wait()
                err_task.cancel()
            self.fps = 0.0
            ran = time.monotonic() - started
            self.fails = 0 if (self.frame_time >= started and ran > 10) else self.fails + 1
            if ran > 10:
                backoff = 1.0
            log.warning("[%s] publisher stopped (%s) - restarting in %.0fs", self.name, self.error, backoff)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 8)

    async def _read_stderr(self, proc):
        async for line in proc.stderr:
            self.error = line.decode(errors="replace").strip()
            now = time.monotonic()
            if now - self._last_logged > 5:
                self._last_logged = now
                log.warning("[%s] ffmpeg: %s", self.name, self.error)

    async def _read_progress(self, proc):
        frame = 0
        async for raw in proc.stdout:
            key, _, val = raw.decode(errors="replace").strip().partition("=")
            if key == "frame" and val.isdigit():
                if int(val) > frame:
                    self.frame_time = time.monotonic()
                    self.error = ""
                frame = int(val)
            elif key == "fps":
                self.fps = _f(val)


def relay_host() -> str:
    h = str(CFG.get("relay") or "").strip()
    return h if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.:\-]*", h) else ""


def url_host(h: str) -> str:
    return f"[{h}]" if ":" in h else h


def mediamtx_config() -> Path:
    """The config MediaMTX starts with: mediamtx.yml as it is, or - with a relay server set - a copy in logs/
    in which each camera is also forwarded, once, to the relay over SRT (MediaMTX reconnects by itself)."""
    host = relay_host()
    if not host:
        return MEDIAMTX_CFG
    text = MEDIAMTX_CFG.read_text(encoding="utf-8").replace("\r\n", "\n").rstrip("\n") + "\n"
    lat = max(80, min(2000, int(CFG.get("relay_latency_ms") or 300)))
    if "udpMaxPayloadSize:" not in text:     # SRT packets that fit Tailscale's 1280-byte MTU without splitting
        text = "udpMaxPayloadSize: 1200\n" + text
    for cam in ("front", "rear"):
        old = f"  {cam}:\n    source: publisher\n"
        if old not in text:
            log.error("relay: %s has no plain '%s' path - not forwarding to the relay", MEDIAMTX_CFG.name, cam)
            return MEDIAMTX_CFG
        dest = f"srt://{url_host(host)}:8890?streamid=publish:{cam}&latency={lat}"
        text = text.replace(old, old + f'    forward:\n      - dest: "{dest}"\n')
    LOG_DIR.mkdir(exist_ok=True)
    out = LOG_DIR / "mediamtx-relay.yml"
    out.write_text("# Generated by server.py from mediamtx.yml (relay: " + host + "). Edit mediamtx.yml instead.\n"
                   + text, encoding="utf-8")
    return out


async def relay_poll(app, http):
    """State of each camera's forward to the relay server (MediaMTX API), plus events when it drops or returns."""
    rel = app["relay"]
    if not relay_host():
        rel.clear()
        return
    now = time.monotonic()
    for cam in ("front", "rear"):
        r = rel.setdefault(cam, {"up": False, "since": now, "told": False, "bytes": 0, "t": now, "dropped": 0})
        try:
            async with http.get(f"{MTX_API}/v3/paths/forward-dests/list", params={"path": cam}) as resp:
                items = (await resp.json()).get("items") or [] if resp.status == 200 else []
        except Exception:
            items = []
        d = items[0] if items else {}
        ts = d.get("typeSpecific") or {}
        sent = int(d.get("outboundBytes") or ts.get("bytesSent") or 0)
        dt = max(0.5, now - r["t"])
        kbps = max(0.0, (sent - r["bytes"]) * 8 / 1000 / dt) if sent >= r["bytes"] else 0.0
        state = d.get("state") or ("no stream yet" if not items else "?")
        up = state == "forwarding" and kbps > 30
        dropped = int(ts.get("packetsSendDrop") or 0)      # sent too late for the relay to use: uplink too slow
        r.update(state=state, error=(d.get("lastError") or "")[:160], kbps=round(kbps), bytes=sent, t=now,
                 rtt_ms=ts.get("msRTT"), loss_pct=round(float(ts.get("packetsSendLossRate") or 0), 1),
                 buf_ms=ts.get("msSendBuf"), new_drops=max(0, dropped - r["dropped"]) if up else 0,
                 dropped=dropped)
        if up and not r["up"]:
            if r["told"]:
                await camera_event(app, "info", f"Network: the {cam} camera reaches the relay server again")
            r.update(up=True, since=now, told=False, new_drops=0)
        elif not up and r["up"]:
            r.update(up=False, since=now)
        elif not up and not r["told"] and now - r["since"] > 10 and app["cams"].get(cam) \
                and app["cams"][cam].frame_time and now - app["cams"][cam].frame_time < 3:
            r["told"] = True                     # the camera works, but its video isn't reaching the relay
            await camera_event(app, "warn", f"Network: the {cam} camera isn't reaching the relay server "
                                            f"({r['error'] or state}). Viewers fall back to the bike")


async def run_mediamtx(app: web.Application):
    """Keep MediaMTX running (it dies with us: same job object) and copy viewer counts into the status."""
    import aiohttp
    if not MEDIAMTX.exists():
        log.error("MediaMTX not found at %s - webrtc mode cannot work (or set video_mode to mjpeg)", MEDIAMTX)
        app["video_state"]["mediamtx"] = f"{MEDIAMTX.name} missing"
        return

    async def poll():
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=2)) as http:
            while True:
                try:
                    async with http.get(f"{MTX_API}/v3/paths/list") as r:
                        items = (await r.json()).get("items", [])
                    app["video_state"]["mediamtx"] = "running"
                    seen = {it["name"]: it for it in items}
                    for name, cam in app["cams"].items():
                        cam.viewers = len(seen.get(name, {}).get("readers") or [])
                    await relay_poll(app, http)
                except Exception:
                    pass
                await asyncio.sleep(2)

    poller = asyncio.create_task(poll())
    proc = None
    try:
        while True:
            app["video_state"]["mediamtx"] = "starting"
            cfg = mediamtx_config()
            if cfg != MEDIAMTX_CFG:
                log.info("MediaMTX also sends the cameras to the relay server %s", relay_host())
            proc = await asyncio.create_subprocess_exec(
                str(MEDIAMTX), str(cfg), cwd=str(BASE), stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, **CHILD)
            log.info("MediaMTX started (pid %d)", proc.pid)
            async for line in proc.stdout:
                text = line.decode(errors="replace").strip()
                if text:
                    log.warning("mediamtx: %s", text)
            await proc.wait()
            app["video_state"]["mediamtx"] = f"exited ({proc.returncode})"
            log.error("MediaMTX exited with code %s - restarting in 3 s (is another MediaMTX using port 8189?)",
                      proc.returncode)
            await asyncio.sleep(3)
    finally:
        poller.cancel()
        if proc is not None and proc.returncode is None:     # switched to mjpeg, or shutting down
            proc.kill()
            await proc.wait()
        app["video_state"]["mediamtx"] = None


def tcp_only(sdp: bytes) -> bytes:
    """Remove the UDP candidates from MediaMTX's answer, so the browser connects over TCP (port 8189).
    TCP re-sends lost packets: no broken pictures on a lossy route (4G + Tailscale relay), a little more delay."""
    lines = sdp.decode("utf-8", "replace").split("\r\n")
    kept = [ln for ln in lines if not (ln.startswith("a=candidate") and " udp " in ln.lower())]
    if not any(ln.startswith("a=candidate") for ln in kept):
        return sdp                      # no TCP candidate offered: keep UDP rather than break the video
    return "\r\n".join(kept).encode()


TAILNET_V6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")


def viewer_on_lan(request) -> bool:
    """True for a viewer on the bike's own network (or the bike itself); Tailscale addresses count as remote."""
    try:
        ip = ipaddress.ip_address((request.remote or "").split("%")[0])
    except ValueError:
        return False
    return (ip.is_private or ip.is_loopback) and ip not in TAILNET_V6


def use_relay(request, name: str) -> bool:
    """?via=bike | relay | auto (default): viewers away from the bike watch from the relay server while it is
    receiving that camera; viewers on the bike's own network keep watching the bike directly."""
    via = request.query.get("via", "auto")
    if not relay_host() or via == "bike":
        return False
    if via == "relay":
        return True
    return bool(request.app["relay"].get(name, {}).get("up")) and not viewer_on_lan(request)


async def whep_offer(request):
    """Forward the browser's WebRTC offer to MediaMTX - the bike's, or the relay server's - so viewers only need
    port 8080 for the handshake. ?tcp=1: the viewer wants the video over TCP."""
    import aiohttp
    name = request.match_info["name"]
    if name not in request.app["cams"]:
        raise web.HTTPNotFound(text="unknown camera")
    relay = use_relay(request, name)
    base = f"http://{url_host(relay_host())}:8889" if relay else MTX_WHEP
    body = await request.read()
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as http:
            async with http.post(f"{base}/{name}/whep", data=body,
                                 headers={"Content-Type": "application/sdp"}) as r:
                answer = await r.read()
                if r.status == 201 and request.query.get("tcp") == "1":
                    answer = tcp_only(answer)
                loc = r.headers.get("Location", "")
                headers = {"Content-Type": r.headers.get("Content-Type", "text/plain"),
                           "X-Video-Via": "relay" if relay else "bike"}
                if loc:
                    headers["Location"] = "/whep-session" + ("/relay" if relay else "") + loc
                return web.Response(status=r.status, body=answer, headers=headers)
    except aiohttp.ClientError as e:
        where = f"relay server {relay_host()}" if relay else "video server"
        return web.Response(status=503, text=f"{where} not reachable: {e}")


async def whep_session(request):
    """PATCH (trickle ICE) and DELETE (viewer closed) for a WebRTC session, passed to MediaMTX."""
    import aiohttp
    tail = request.match_info["tail"]
    if not re.fullmatch(r"(relay/)?(front|rear)/whep/[A-Za-z0-9-]+", tail):
        raise web.HTTPNotFound()
    base = MTX_WHEP
    if tail.startswith("relay/"):
        if not relay_host():
            raise web.HTTPNotFound()
        base, tail = f"http://{url_host(relay_host())}:8889", tail[len("relay/"):]
    body = await request.read()
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as http:
            async with http.request(request.method, f"{base}/{tail}", data=body or None,
                                    headers={"Content-Type": request.headers.get("Content-Type",
                                                                                 "application/trickle-ice-sdpfrag")}) as r:
                return web.Response(status=r.status, body=await r.read())
    except aiohttp.ClientError as e:
        return web.Response(status=503, text=str(e))


# ================================ TELEMETRY: SERIAL ================================
def nmea_valid(line: str) -> bool:
    """$...*hh with a correct checksum."""
    if not line.startswith("$") or len(line) < 9 or line[-3] != "*":
        return False
    c = 0
    for ch in line[1:-3]:
        c ^= ord(ch)
    try:
        return c == int(line[-2:], 16)
    except ValueError:
        return False


def _deg(value: str, hemi: str) -> float | None:
    if not value or "." not in value:
        return None
    dot = value.index(".")
    d = float(value[:dot - 2]) + float(value[dot - 2:]) / 60.0
    return -d if hemi in ("S", "W") else d


def _f(s: str, default=0.0) -> float:
    try:
        return float(s)
    except ValueError:
        return default


class NmeaGps:
    """Turns NMEA sentences from any GPS (GP/GN/GL/GA/BD talkers) into the same 'gps' dict
    the ESP32 sends: fix, lat, lon, speed (km/h), course, alt, sats, hdop.
    One packet per RMC sentence (= once per fix); GGA adds altitude, satellites and HDOP."""

    def __init__(self):
        self.gga = {"alt": 0.0, "sats": 0, "hdop": 0.0, "quality": 0, "lat": None, "lon": None}
        self.course = 0.0
        self.last_rmc = 0.0

    def feed(self, line: str) -> dict | None:
        if not nmea_valid(line):
            return None
        f = line[1:-3].split(",")
        kind = f[0][2:]
        if kind == "GGA" and len(f) >= 10:
            self.gga = {"quality": int(_f(f[6])), "sats": int(_f(f[7])), "hdop": _f(f[8]),
                        "alt": _f(f[9]), "lat": _deg(f[2], f[3]), "lon": _deg(f[4], f[5])}
            # Fallback for a GPS that never sends RMC: position from GGA, speed unknown (None)
            if not self.last_rmc and self.gga["quality"] > 0 and self.gga["lat"] is not None:
                return self._packet(True, self.gga["lat"], self.gga["lon"], None)
        elif kind == "RMC" and len(f) >= 9:
            self.last_rmc = time.monotonic()
            lat, lon = _deg(f[3], f[4]), _deg(f[5], f[6])
            fix = f[2] == "A" and lat is not None and lon is not None
            if f[8]:
                self.course = _f(f[8], self.course)
            return self._packet(fix, lat, lon, _f(f[7]) * 1.852)
        return None

    def _packet(self, fix, lat, lon, speed_kmh) -> dict:
        g = self.gga
        return {"fix": 1 if fix else 0,
                "lat": round(lat, 7) if fix else 0.0, "lon": round(lon, 7) if fix else 0.0,
                "speed": None if speed_kmh is None else round(speed_kmh, 1), "course": round(self.course, 1),
                "alt": round(g["alt"], 1), "sats": g["sats"], "hdop": round(g["hdop"], 1)}


# ================================ TELEMETRY: WITMOTION IMU ================================
# WitMotion HWT901B / WT901 / JY901 ("WIT standard protocol"): 11-byte packets 0x55, type, 4 x int16 LE, sum.
#   0x51 acceleration /32768*16 g   0x52 angular rate /32768*2000 deg/s   0x53 angle /32768*180 deg
# The lean angle is NOT taken from the sensor's own angles: like the ESP32 firmware, it is fused here from
# the gyro and accelerometer, and while riding the accelerometer reference is replaced by the kinematic
# lean atan(speed x yaw rate / g) from the GPS speed. A sensor alone (or any accelerometer reference) reads
# far too little lean in a steady corner, because the cornering force tilts "apparent down" with the bike.
GPS_SPEED = {"ms": 0.0, "t": 0.0}          # latest GPS speed (m/s), written by telemetry_consumer
IMU_LIVE: dict = {}                        # latest IMU state for the status page and "Set level"
BIKE_LIVE: dict = {}                       # bike sensor state the head sensor needs (yaw rate, apparent tilt)
WIT_UNLOCK = bytes.fromhex("FFAA6988B5")
WIT_SAVE = bytes.fromhex("FFAA000000")
WIT_RATE = {10: 0x06, 20: 0x07, 50: 0x08, 100: 0x09, 200: 0x0B}
WIT_BAUD = {9600: 0x02, 19200: 0x03, 38400: 0x04, 57600: 0x05, 115200: 0x06, 230400: 0x07}


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def to_bike(v, axes, level):
    """Sensor-frame vector -> bike frame (X forward, Y left, Z up), then the 'Set level' correction."""
    ex, ey, ez = axes
    x, y, z = (v[0] * ex[i] + v[1] * ey[i] + v[2] * ez[i] for i in range(3))
    r, p = math.radians(level["roll"]), math.radians(level["pitch"])
    y, z = y * math.cos(r) - z * math.sin(r), y * math.sin(r) + z * math.cos(r)
    x, z = x * math.cos(p) + z * math.sin(p), -x * math.sin(p) + z * math.cos(p)
    return x, y, z


def wit_count(data: bytes) -> int:
    """Number of valid WitMotion packets in a burst of bytes."""
    n = i = 0
    while i + 11 <= len(data):
        if data[i] == 0x55 and 0x50 <= data[i + 1] <= 0x5F and (sum(data[i:i + 10]) & 0xFF) == data[i + 10]:
            n, i = n + 1, i + 11
        else:
            i += 1
    return n


class WitImu:
    """Turns a WitMotion byte stream into the same 50 Hz packets the ESP32 sends:
    roll (lean, + = right), pitch (+ = nose up), yaw_rate, ax/ay/az in g (bike frame) with per-packet
    min/max so short bumps are not lost."""
    SEND_HZ = 50
    TAU = 1.0                      # seconds: how fast the reference corrects the gyro (as in the ESP32)
    TAU_TURNING = 8.0              # while turning with no GPS speed

    def __init__(self, port: str):
        self.port = port
        self.buf = bytearray()
        self.acc = None
        self.new_acc = False
        self.roll = self.pitch = 0.0
        self.started = False
        self.last_t = None
        self.last_send = 0.0
        self.rate_n, self.rate_t0, self.rate_hz = 0, time.monotonic(), 0.0
        self.reset_window()

    def reset_window(self):
        self.n = 0
        self.s_ax = self.s_ay = self.s_az = self.s_yaw = 0.0
        self.ax_min = self.az_min = 1e9
        self.ax_max = self.az_max = -1e9

    def feed(self, data: bytes, now: float) -> list[dict]:
        self.buf += data
        out = []
        while len(self.buf) >= 11:
            b = self.buf
            if b[0] != 0x55 or not 0x50 <= b[1] <= 0x5F or (sum(b[:10]) & 0xFF) != b[10]:
                del b[0]
                continue
            kind, v = b[1], struct.unpack_from("<hhh", b, 2)
            del b[:11]
            if kind == 0x51:
                self.acc, self.new_acc = tuple(x / 32768 * 16 for x in v), True
            elif kind == 0x52 and self.new_acc:          # one sample = acceleration + gyro of the same cycle
                self.new_acc = False
                self.sample(self.acc, tuple(x / 32768 * 2000 for x in v), now)
        if self.n and now - self.last_send >= 1.0 / self.SEND_HZ:
            out.append(self.packet(now))
        return out

    def sample(self, acc_s, gyr_s, now: float):
        ex, ez = DIRS[CFG["imu_x"]], DIRS[CFG["imu_z"]]      # how the sensor is mounted (Settings panel)
        axes = (ex, _cross(ez, ex), ez)
        level = CFG["imu_level"]
        ax, ay, az = to_bike(acc_s, axes, level)
        gx, gy, gz = to_bike(gyr_s, axes, level)
        raw = to_bike(acc_s, axes, {"roll": 0.0, "pitch": 0.0})          # for "Set level"
        live = IMU_LIVE
        k = 0.05
        live["acc"] = [raw[i] if "acc" not in live else live["acc"][i] + k * (raw[i] - live["acc"][i])
                       for i in range(3)]
        live["gyro_abs"] = abs(gx) + abs(gy) + abs(gz) if "gyro_abs" not in live else \
            live["gyro_abs"] + k * (abs(gx) + abs(gy) + abs(gz) - live["gyro_abs"])
        live.update(t=now, src="WitMotion", port=self.port, rate_hz=round(self.rate_hz))

        roll_g = math.degrees(math.atan2(ay, az))                       # where gravity says "up" is
        pitch_g = math.degrees(math.atan2(ax, math.hypot(ay, az)))
        if not self.started or live.pop("reinit", False):
            self.roll, self.pitch, self.started, self.last_t = roll_g, pitch_g, True, now
        dt = min(max(now - self.last_t, 0.0), 0.1)
        self.last_t = now
        rr = math.radians(self.roll)
        yaw_rate = gy * math.sin(rr) + gz * math.cos(rr)                # deg/s, counter-clockwise from above
        pitch_rate = -gy * math.cos(rr) + gz * math.sin(rr)
        v = GPS_SPEED["ms"]
        tau = self.TAU
        if now - GPS_SPEED["t"] < 2.0 and v > 2.0:                     # riding: kinematic lean reference
            roll_ref = math.degrees(math.atan2(-v * math.radians(yaw_rate), 9.80665))
        else:
            roll_ref = roll_g
            if abs(yaw_rate) > 5 or abs(gx) > 5:    # turning or leaning over without GPS speed: gravity is
                tau = self.TAU_TURNING              # no reference in a corner, so trust the gyro for longer
                                                    # (the shown lean still fades in a long corner)
        a = tau / (tau + dt) if dt > 0 else 1.0
        self.roll = a * (self.roll + gx * dt) + (1 - a) * roll_ref
        ap = self.TAU / (self.TAU + dt) if dt > 0 else 1.0
        self.pitch = ap * (self.pitch + pitch_rate * dt) + (1 - ap) * pitch_g
        # the same filter with gravity only ("apparent" tilt): the helmet sensor is compared with this,
        # because in a corner or under braking both feel the same forces, which then cancel out
        self.app_roll = ap * (getattr(self, "app_roll", roll_g) + gx * dt) + (1 - ap) * roll_g
        BIKE_LIVE.update(t=now, app_roll=self.app_roll, app_pitch=self.pitch, yaw_rate=yaw_rate, lean=self.roll)

        self.n += 1
        self.s_ax += ax; self.s_ay += ay; self.s_az += az; self.s_yaw += yaw_rate    # noqa: E702
        self.ax_min, self.ax_max = min(self.ax_min, ax), max(self.ax_max, ax)
        self.az_min, self.az_max = min(self.az_min, az), max(self.az_max, az)
        self.rate_n += 1
        if now - self.rate_t0 >= 2.0:
            self.rate_hz, self.rate_n, self.rate_t0 = self.rate_n / (now - self.rate_t0), 0, now

    def packet(self, now: float) -> dict:
        k = 1.0 / self.n
        d = {"t": int(now * 1000), "imu_ok": 1, "src": "witmotion",
             "roll": round(self.roll, 1), "pitch": round(self.pitch, 1), "yaw_rate": round(self.s_yaw * k, 1),
             "ax": round(self.s_ax * k, 3), "ay": round(self.s_ay * k, 3), "az": round(self.s_az * k, 3),
             "ax_min": round(self.ax_min, 3), "ax_max": round(self.ax_max, 3),
             "az_min": round(self.az_min, 3), "az_max": round(self.az_max, 3)}
        self.last_send = now
        self.reset_window()
        return d


def wit_rate(port: str, baud: int, seconds: float = 2.0) -> float:
    """Samples per second (gyro packets) a WitMotion sensor sends at this baud. Read-only."""
    import serial
    with serial.Serial(port, baud, timeout=0.1) as s:
        t_end = time.monotonic() + 0.6
        while time.monotonic() < t_end:                    # drain what the USB adapter had buffered
            s.read(s.in_waiting or 1)
        t0, data = time.monotonic(), b""
        while time.monotonic() - t0 < seconds:
            data += s.read(s.in_waiting or 1)
        seconds = time.monotonic() - t0                    # the real time measured
    n, i = 0, 0
    while i + 11 <= len(data):
        if data[i] == 0x55 and data[i + 1] == 0x52 and (sum(data[i:i + 10]) & 0xFF) == data[i + 10]:
            n, i = n + 1, i + 11
        else:
            i += 1
    return n / seconds


def wit_configure(port: str, rate: int = 100, baud: int = 115200) -> tuple[int | None, float]:
    """Set a WitMotion sensor's baud rate and output rate, and save them in the sensor.
    The baud rate is changed (and checked) first, so a failure can never leave 100 Hz on a 9600 baud line."""
    import serial

    def send(b: int, *cmds: bytes):
        with serial.Serial(port, b, timeout=0.2) as s:
            for c in cmds:
                s.write(c)
                s.flush()
                time.sleep(0.15)

    cur, kind = probe_port(port, bauds=(9600, 115200, 230400, 57600, 38400, 19200, 4800))
    if kind != "wit":
        print(f"  {port}: no WitMotion sensor found")
        return None, 0.0
    print(f"  {port}: WitMotion sensor at {cur} baud, {wit_rate(port, cur):.0f} samples/s")
    if cur != baud:
        print(f"  setting {baud} baud ...")
        send(cur, WIT_UNLOCK, bytes([0xFF, 0xAA, 0x04, WIT_BAUD[baud], 0x00]))
        time.sleep(0.5)
        if wit_rate(port, baud, 1.0) > 0:
            send(baud, WIT_UNLOCK, WIT_SAVE)                    # applied at once: save at the new speed
        else:
            send(cur, WIT_UNLOCK, WIT_SAVE)                     # some firmware applies it after a save
            time.sleep(1.5)
        got, _ = probe_port(port, bauds=(baud, cur))
        if got != baud:
            print(f"  the sensor stayed at {got} baud; output rate left unchanged")
            return got, wit_rate(port, got) if got else 0.0
    print(f"  setting {rate} samples/s ...")
    send(baud, WIT_UNLOCK, bytes([0xFF, 0xAA, 0x03, WIT_RATE[rate], 0x00]), WIT_UNLOCK, WIT_SAVE)
    time.sleep(0.5)
    hz = wit_rate(port, baud)
    print(f"  now: {baud} baud, {hz:.0f} samples/s")
    return baud, hz


# ================================ HEAD SENSOR (WitMotion Bluetooth 5.0 on the helmet) ================================
# Packets: 0x55 0x61 + 9 x int16 LE: acceleration (/32768*16 g), angular rate (/32768*2000 deg/s), angle.
# GATT: service FFE5, notify FFE4, write FFE9 (from WitMotion's SDK). Commands as for the serial sensors.
BLE_SERVICE = "0000ffe5-0000-1000-8000-00805f9a34fb"
BLE_NOTIFY = "0000ffe4-0000-1000-8000-00805f9a34fb"
BLE_WRITE = "0000ffe9-0000-1000-8000-00805f9a34fb"
HEAD_LIVE: dict = {}                      # for "Center head now" and the status page
HEAD_RECENTER_S = 20.0                    # "looking straight ahead" slowly becomes 0 deg (removes gyro drift)


def _wrap180(a: float) -> float:
    return (a + 180.0) % 360.0 - 180.0


class HeadImu:
    """Where the rider looks, relative to the bike: yaw (+ = looking left), nod (+ = up) and tilt (+ = right)
    relative to the bike, plus tilt against the horizon. Worked out from the raw gyro and accelerometer of both
    sensors: the angles a sensor reports itself are thrown off by braking and cornering forces, but the helmet
    and the bike feel the same forces, so comparing the two filters cancels that out."""
    TAU = 1.0

    def __init__(self, on_update):
        self.on_update = on_update
        self.buf = bytearray()
        self.started = False
        self.last_t = None
        self.roll = self.pitch = self.rel_yaw = 0.0
        self.rate_n, self.rate_t0, self.rate_hz = 0, time.monotonic(), 0.0

    def feed(self, data: bytes, now: float):
        self.buf += data
        while len(self.buf) >= 20:
            if self.buf[0] != 0x55 or self.buf[1] not in (0x61, 0x71):
                del self.buf[0]
                continue
            frame = bytes(self.buf[:20])
            del self.buf[:20]
            if frame[1] == 0x61:
                v = struct.unpack_from("<6h", frame, 2)
                self.sample(tuple(x / 32768 * 16 for x in v[:3]), tuple(x / 32768 * 2000 for x in v[3:6]), now)

    def sample(self, acc_s, gyr_s, now: float):
        ex, ez = DIRS[CFG["head_x"]], DIRS[CFG["head_z"]]
        axes = (ex, _cross(ez, ex), ez)
        ax, ay, az = to_bike(acc_s, axes, CFG["head_level"])
        gx, gy, gz = to_bike(gyr_s, axes, CFG["head_level"])
        raw = to_bike(acc_s, axes, {"roll": 0.0, "pitch": 0.0})
        live = HEAD_LIVE
        live["acc"] = [raw[i] if "acc" not in live else live["acc"][i] + 0.1 * (raw[i] - live["acc"][i]) for i in range(3)]
        roll_g = math.degrees(math.atan2(ay, az))
        pitch_g = math.degrees(math.atan2(ax, math.hypot(ay, az)))
        if not self.started or live.pop("reinit", False):
            self.roll, self.pitch, self.rel_yaw, self.started, self.last_t = roll_g, pitch_g, 0.0, True, now
        dt = min(max(now - self.last_t, 0.0), 0.2)
        self.last_t = now
        rr = math.radians(self.roll)
        yaw_rate = gy * math.sin(rr) + gz * math.cos(rr)
        pitch_rate = -gy * math.cos(rr) + gz * math.sin(rr)
        a = self.TAU / (self.TAU + dt) if dt > 0 else 1.0
        self.roll = a * (self.roll + gx * dt) + (1 - a) * roll_g
        self.pitch = a * (self.pitch + pitch_rate * dt) + (1 - a) * pitch_g
        bike = BIKE_LIVE if BIKE_LIVE.get("t") and now - BIKE_LIVE["t"] < 0.5 else {}
        self.rel_yaw = _wrap180(self.rel_yaw + (yaw_rate - bike.get("yaw_rate", 0.0)) * dt)
        self.rel_yaw -= self.rel_yaw * dt / HEAD_RECENTER_S
        tilt = self.roll - bike.get("app_roll", 0.0)
        nod = self.pitch - bike.get("app_pitch", 0.0)
        self.rate_n += 1
        if now - self.rate_t0 >= 2.0:
            self.rate_hz, self.rate_n, self.rate_t0 = self.rate_n / (now - self.rate_t0), 0, now
        live.update(t=now, rate_hz=round(self.rate_hz))
        self.on_update({"yaw": round(self.rel_yaw, 1), "pitch": round(nod, 1), "tilt": round(tilt, 1),
                        "horizon": round(bike.get("lean", 0.0) + tilt, 1), "bike_ref": bool(bike)}, now)


class HeadWatch:
    """Coaching events from the head: shoulder checks, and eyes off the road for too long while riding."""
    CHECK_DEG, AWAY_YAW, AWAY_DOWN, AWAY_S, RIDING_KMH = 60.0, 35.0, -25.0, 2.0, 15.0

    def __init__(self):
        self.check_peak = 0.0
        self.away_since = None
        self.away_logged = False

    def update(self, h: dict, speed_kmh: float | None, now: float) -> list[tuple[str, str, str]]:
        ev = []
        yaw = h["yaw"]
        if abs(yaw) >= self.CHECK_DEG:
            self.check_peak = yaw if abs(yaw) > abs(self.check_peak) else self.check_peak
        elif abs(yaw) < 30 and self.check_peak:
            ev.append(("head_check", "info",
                       f"Shoulder check {'left' if self.check_peak > 0 else 'right'} ({abs(self.check_peak):.0f}°)"))
            self.check_peak = 0.0
        riding = speed_kmh is not None and speed_kmh >= self.RIDING_KMH
        away = abs(yaw) > self.AWAY_YAW or h["pitch"] < self.AWAY_DOWN
        if riding and away and not self.check_peak:
            self.away_since = self.away_since or now
            if not self.away_logged and now - self.away_since >= self.AWAY_S:
                self.away_logged = True
                where = "looking down" if h["pitch"] < self.AWAY_DOWN else f"looking {'left' if yaw > 0 else 'right'}"
                ev.append(("eyes_off", "warn", f"Eyes off the road for {now - self.away_since:.1f} s at "
                                               f"{speed_kmh:.0f} km/h ({where})"))
        else:
            self.away_since, self.away_logged = None, False
        return ev


async def run_head_ble(app: web.Application):
    """Find the helmet sensor over Bluetooth LE, keep it connected, and feed the head state to the GUI."""
    hs = app["head_status"]
    try:
        from bleak import BleakClient, BleakScanner
    except ImportError:
        hs["state"] = "Bluetooth library missing: py -m pip install --user bleak"
        log.warning("head sensor: %s", hs["state"])
        return
    st = app["state"]
    watch = HeadWatch()

    def on_head(h: dict, now: float):
        st["head"], st["head_t"] = h, now
        st["seq"] += 1
        speed = GPS_SPEED["ms"] * 3.6 if now - GPS_SPEED["t"] < 2.0 else None
        found = watch.update(h, speed, now)
        if found:
            gps = st["gps"]
            fresh = bool(gps) and now - st["gps_t"] < 3 and bool(gps.get("fix"))
            asyncio.get_running_loop().create_task(emit_events(app, found, speed or 0.0, gps, fresh))

    def is_wit(d, adv) -> bool:
        name = (adv.local_name or d.name or "").upper()
        return name.startswith(("WT", "BWT")) or BLE_SERVICE in [u.lower() for u in adv.service_uuids]

    while True:
        target = CFG["head_sensor"]
        if target.lower() == "off":
            hs.update(state="switched off in settings", name=None)
            await asyncio.sleep(5)
            continue
        try:
            hs["state"] = "searching (is the helmet sensor switched on?)"
            if target.lower() == "auto":
                dev = await BleakScanner.find_device_by_filter(is_wit, timeout=10.0)
            else:
                dev = await BleakScanner.find_device_by_address(target, timeout=10.0)
            if dev is None:
                await asyncio.sleep(2)
                continue
            gone = asyncio.Event()
            imu = HeadImu(on_head)
            hs.update(state=f"connecting to {dev.name}", name=dev.name, address=dev.address)
            async with BleakClient(dev, timeout=20.0, disconnected_callback=lambda _c: gone.set()) as c:
                await c.start_notify(BLE_NOTIFY, lambda _ch, data: imu.feed(bytes(data), time.monotonic()))
                hs["state"] = "connected"
                log.info("head sensor %s (%s) connected", dev.name, dev.address)
                await asyncio.sleep(3)
                if 0 < imu.rate_hz < 40:                    # factory setting is 10 Hz: too slow for head turns
                    for cmd in (WIT_UNLOCK, bytes([0xFF, 0xAA, 0x03, 0x08, 0x00]), WIT_SAVE):   # 0x08 = 50 Hz
                        await c.write_gatt_char(BLE_WRITE, cmd)
                        await asyncio.sleep(0.2)
                    log.info("head sensor set to 50 samples/s (was %.0f)", imu.rate_hz)
                await gone.wait()
            hs["state"] = "disconnected - searching again"
            log.warning("head sensor disconnected")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            hs["state"] = f"error: {e} - retrying"
            log.warning("head sensor: %s", e)
            await asyncio.sleep(3)


def head_status(app) -> dict:
    hs = dict(app["head_status"])
    fresh = bool(HEAD_LIVE.get("t")) and time.monotonic() - HEAD_LIVE["t"] < 2
    hs.update(connected=fresh, rate_hz=HEAD_LIVE.get("rate_hz") if fresh else None, level=CFG["head_level"])
    return hs


async def api_head_center(request):
    """'Center head now': rider sits upright on the upright bike and looks straight ahead."""
    live = HEAD_LIVE
    if not live.get("t") or time.monotonic() - live["t"] > 2:
        return web.json_response({"ok": False, "error": "no data from the helmet sensor"}, status=409)
    x, y, z = live["acc"]
    g = math.sqrt(x * x + y * y + z * z)
    if not 0.8 < g < 1.2:
        return web.json_response({"ok": False, "error": "the helmet is moving: hold still and try again"}, status=409)
    r = math.atan2(y, z)
    z1 = y * math.sin(r) + z * math.cos(r)
    level = {"roll": round(math.degrees(r), 2), "pitch": round(math.degrees(math.atan2(-x, z1)), 2)}
    CFG["head_level"] = level
    save_settings({"head_level": level})
    live["reinit"] = True
    log.info("head centred: %s", level)
    return web.json_response({"ok": True, "level": level})


KIND_LABEL = {"nmea": "GPS (NMEA)", "json": "ESP32 telemetry (JSON)", "wit": "WitMotion IMU (HWT901B)"}


def classify(data: bytes) -> str | None:
    """What a burst of serial bytes looks like: 'wit', 'nmea', 'json' or None."""
    if wit_count(data) >= 3:
        return "wit"
    text = data.decode("ascii", "replace")
    lines = [ln.strip() for ln in text.splitlines()]
    if any(nmea_valid(ln) for ln in lines):
        return "nmea"
    for ln in lines:
        if ln.startswith("{") and ln.endswith("}"):
            try:
                json.loads(ln)
                return "json"
            except ValueError:
                pass
    return None


def probe_port(port: str, bauds=BAUDS, seconds: float = 1.3, stop: threading.Event | None = None):
    """Find the baud rate at which a COM port sends NMEA or JSON. Read-only: nothing is sent."""
    import serial
    for baud in bauds:
        if stop is not None and stop.is_set():
            return None, None
        try:
            with serial.Serial(port, int(baud), timeout=0.2) as s:
                s.reset_input_buffer()
                t, data = time.monotonic(), b""
                while time.monotonic() - t < seconds:
                    data += s.read(1024)
        except Exception:
            return None, None                                # port missing or in use
        kind = classify(data)
        if kind:
            return int(baud), kind
    return None, None


def serial_ports_to_use() -> list[str]:
    ports = str(CFG["serial_port"]).strip()
    if ports.lower() != "auto":
        return [p.strip() for p in ports.split(",") if p.strip()]
    from serial.tools import list_ports
    ports = [p.device for p in list_ports.comports() if "USB" in (p.hwid or "").upper()]
    if IS_PI and Path("/dev/serial0").exists():          # the Pi's UART: the ESP32 telemetry HAT
        ports.append("/dev/serial0")
    return ports


def baud_for(port: str) -> str:
    """serial_baud is one value for every port, or a map like {"COM3": "4800", "COM5": "115200"}."""
    b = CFG["serial_baud"]
    if isinstance(b, dict):
        b = b.get(port, "auto")
    return str(b).strip().lower()


def wit_loop(ser, port: str, first: bytes, loop, q, st: dict, stop: threading.Event):
    """Read a WitMotion sensor until it stops sending; hand 50 Hz packets to the asyncio loop."""
    st["type"] = KIND_LABEL["wit"]
    imu = WitImu(port)
    imu.feed(first, time.monotonic())
    last_data = time.monotonic()
    while not stop.is_set():
        data = ser.read(ser.in_waiting or 1)         # returns as soon as anything arrived: low delay
        now = time.monotonic()
        if not data:
            if now - last_data > 5:
                raise IOError("no data from the motion sensor for 5 s")
            continue
        last_data = now
        for pkt in imu.feed(data, now):
            st["lines"] += 1
            loop.call_soon_threadsafe(q.put_nowait, pkt)
        st["rate_hz"] = round(imu.rate_hz)


SERIAL_CLAIMS: set = set()               # ports a reader is using (so a moved device is never read twice)
SERIAL_LOCK = threading.Lock()


def usb_serial_ports() -> list[str]:
    """USB serial adapters plugged in now (not the Bluetooth receiver, not built-in COM ports)."""
    from serial.tools import list_ports
    return [p.device for p in list_ports.comports()
            if "USB" in (p.hwid or "").upper() and "VID:PID=1915:" not in (p.hwid or "").upper()]  # 1915 = Nordic


def port_present(port: str) -> bool:
    if not IS_WINDOWS:
        return os.path.exists(port)                     # also true for symlinks like /dev/serial0
    from serial.tools import list_ports
    return any(p.device.upper() == port.upper() for p in list_ports.comports())


def find_moved_port(old: str, stop: threading.Event):
    """A configured port has vanished - usually the same adapter in another USB socket, which Windows gives a
    new COM number (CH340 adapters have no serial number). Look for its data on USB serial ports no reader uses.
    Read-only: nothing is sent."""
    with SERIAL_LOCK:
        claimed = set(SERIAL_CLAIMS)
    want = baud_for(old)
    for port in usb_serial_ports():
        if port in claimed:
            continue
        bauds = ([int(want)] if want != "auto" else []) + [b for b in BAUDS if str(b) != want]
        baud, kind = probe_port(port, bauds=bauds, stop=stop)
        if kind:
            with SERIAL_LOCK:
                if port in SERIAL_CLAIMS:
                    continue
                SERIAL_CLAIMS.add(port)
            return port, baud, kind
    return None


def remember_moved_port(old: str, new: str, baud: int):
    """Save the new port name, so the next start opens it straight away."""
    ports = [new if p.strip().upper() == old.upper() else p.strip() for p in str(CFG["serial_port"]).split(",")
             if p.strip()]
    b = CFG["serial_baud"]
    if isinstance(b, dict):
        b = {k: v for k, v in b.items() if k.upper() != old.upper()}
        b[new] = str(baud)
    CFG["serial_port"], CFG["serial_baud"] = ",".join(ports), b
    save_settings({"serial_port": CFG["serial_port"], "serial_baud": b})


def serial_reader(port: str, loop: asyncio.AbstractEventLoop, q: asyncio.Queue, status: dict,
                  stop: threading.Event):
    """Blocking reader for one COM port in its own thread; hands packets to the asyncio loop.
    If the port disappears (adapter moved to another USB socket), it finds the device on its new port."""
    import serial
    st = status.setdefault(port, {"state": "starting", "type": None, "lines": 0, "bad_lines": 0})
    with SERIAL_LOCK:
        SERIAL_CLAIMS.add(port)
    cur, cfg_baud, missing_since = port, baud_for(port), None
    while not stop.is_set():
        try:
            if not port_present(cur):
                missing_since = missing_since or time.monotonic()
                st["state"] = f"{cur} not connected - looking for the device on other USB ports"
                if time.monotonic() - missing_since > 3:
                    found = find_moved_port(cur, stop)
                    if found:
                        new, nbaud, nkind = found
                        log.warning("serial %s is gone; found its %s on %s - using that from now on",
                                    cur, KIND_LABEL[nkind], new)
                        with SERIAL_LOCK:
                            SERIAL_CLAIMS.discard(cur)
                        remember_moved_port(cur, new, nbaud)
                        cur, cfg_baud, missing_since = new, str(nbaud), None
                        st["port"] = new
                        continue
                time.sleep(3)
                continue
            missing_since = None
            st["port"] = cur
            kind = None
            if cfg_baud == "auto":
                st["state"] = "detecting baud rate"
                baud, kind = probe_port(cur, stop=stop)
                if baud is None:
                    st["state"] = "no GPS, IMU or JSON data (unplugged, in use, or wrong port?)"
                    time.sleep(3)
                    continue
            else:
                baud = int(cfg_baud)
            with serial.Serial(cur, baud, timeout=0.5) as ser:
                st["state"] = f"open @ {baud}"
                log.info("serial %s @ %d open", cur, baud)
                ser.reset_input_buffer()
                first = b""
                if kind is None:                         # fixed baud: look at the data to see what it is
                    t0 = time.monotonic()
                    while time.monotonic() - t0 < 2.5 and not stop.is_set() and not classify(first):
                        first += ser.read(ser.in_waiting or 1)
                    kind = classify(first)
                    if kind is None:                     # nothing recognisable yet (just plugged in?): retry
                        st["state"] = f"open @ {baud}, waiting for data"
                        time.sleep(1)
                        continue
                if kind == "wit":
                    wit_loop(ser, cur, first, loop, q, st, stop)
                    continue
                gps = NmeaGps()
                last_data = time.monotonic()
                while not stop.is_set():
                    raw = ser.readline()
                    if not raw:
                        if cfg_baud == "auto" and time.monotonic() - last_data > 10:
                            raise IOError("no data for 10 s")
                        continue
                    last_data = time.monotonic()
                    line = raw.decode("ascii", "replace").strip()
                    if line.startswith("{"):
                        try:
                            d = json.loads(line)
                        except ValueError:
                            st["bad_lines"] += 1
                            continue
                        st["type"], d["src"] = "ESP32 telemetry (JSON)", "esp32"
                    elif line.startswith("$"):
                        pkt = gps.feed(line)
                        st["lines"] += 1
                        st["type"] = "GPS (NMEA)"
                        if pkt is None:
                            continue
                        d = {"gps": pkt, "src": "nmea"}
                    else:
                        st["bad_lines"] += 1
                        continue
                    st["lines"] += 1
                    loop.call_soon_threadsafe(q.put_nowait, d)
        except Exception as e:
            msg = f"error: {e}"
            if msg != st["state"]:                       # log each new problem once, not every 2 s
                log.warning("serial %s: %s (retrying every 2 s)", cur, e)
            st["state"] = msg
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
            "t": int(t * 1000), "imu_ok": 1, "src": "sim",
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


async def simulate_head(app: web.Application):
    """--sim: a rider who looks ahead, glances at the dash, and does a shoulder check every ~15 s."""
    st, watch, t, side = app["state"], HeadWatch(), 0.0, 1
    app["head_status"].update(state="simulated", name="simulated helmet")
    while True:
        await asyncio.sleep(0.04)
        t += 0.04
        phase = t % 15.0
        yaw = 70 * side * math.sin(math.pi * (phase - 10) / 1.4) if 10 <= phase < 11.4 else 0.0
        if phase >= 11.4 and phase < 11.45:
            side = -side
        pitch = -18.0 if 5 <= phase < 6 else 0.0
        h = {"yaw": round(yaw + random.gauss(0, 1.5), 1), "pitch": round(pitch + random.gauss(0, 1), 1),
             "tilt": round(random.gauss(0, 1.5), 1), "horizon": 0.0, "bike_ref": True}
        now = time.monotonic()
        HEAD_LIVE.update(t=now, rate_hz=25)
        st["head"], st["head_t"] = h, now
        st["seq"] += 1
        found = watch.update(h, 25.0, now)
        if found:
            await emit_events(app, found, 25.0, st["gps"], bool(st["gps"]))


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

        # --- braking -> hard brake -> emergency stop ---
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
                ev.append(("fall", "alarm", f"POSSIBLE FALL - lean {roll:+.0f}°"))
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
        with open(LOG_DIR / f"events-{time.strftime('%Y%m%d')}.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(e) + "\n")
    except OSError as err:
        log.warning("event log: %s", err)


async def emit_events(app, found, speed, gps, gps_fresh):
    for kind, level, msg in found:
        e = {"type": "event", "kind": kind, "level": level, "msg": msg, "ts": time.time(),
             "speed": round(speed, 1),
             "lat": gps.get("lat") if gps_fresh else None,
             "lon": gps.get("lon") if gps_fresh else None}
        app["events"].append(e)
        log.info("EVENT %s: %s", kind, msg)
        log_event(e)
        await broadcast(app, e)


async def telemetry_consumer(app: web.Application):
    q: asyncio.Queue = app["queue"]
    st = app["state"]
    det = EventDetector()
    gps_prev = None                 # (time, speed) of the previous NMEA fix, for GPS-only braking
    while True:
        d = await q.get()
        now = time.monotonic()
        st["packets"] += 1

        g = d.get("gps")
        if g:
            st["gps"] = g
            st["gps_t"] = now
            st["gps_src"] = d.get("src")
            if g.get("fix") and g.get("speed") is not None:      # for the motion sensor's lean fusion
                GPS_SPEED["ms"], GPS_SPEED["t"] = float(g["speed"]) / 3.6, now
            if g.get("fix") and g.get("lat"):
                pt = [g["lat"], g["lon"]]
                if not app["track"] or app["track"][-1] != pt:
                    app["track"].append(pt)

        gps = st["gps"]
        gps_fresh = gps and now - st["gps_t"] < 3 and gps.get("fix")
        speed = float(gps.get("speed") or 0.0) if gps_fresh else 0.0

        if d.get("imu_ok"):
            roll = d.get("roll", 0.0)
            pitch = math.radians(d.get("pitch", 0.0))
            st["imu"] = {
                "roll": roll,
                "pitch": d.get("pitch", 0.0),
                "yaw_rate": d.get("yaw_rate", 0.0),
                "long_g": round(d.get("ax", 0.0) - math.sin(pitch), 3),               # + accel / - brake
                "lat_g": round((speed / 3.6) * math.radians(d.get("yaw_rate", 0.0)) / 9.81, 3),
                "vert_g": round(max(d.get("az_max", 1) - 1, 1 - d.get("az_min", 1)), 3),
            }
            st["imu_t"] = now
            await emit_events(app, det.update(d, speed, now), speed, gps, gps_fresh)
        elif g and d.get("src") == "nmea" and not (st["imu"] and now - st["imu_t"] < 1):
            # GPS only, no IMU: braking estimated from the change in GPS speed between fixes.
            # Coarse at 1 Hz, but it still catches hard braking, emergency stops and stops.
            has_speed = gps_fresh and g.get("speed") is not None
            if has_speed and gps_prev and 0.05 < now - gps_prev[0] < 2.5:
                accel_g = (speed - gps_prev[1]) / 3.6 / (now - gps_prev[0]) / 9.81
                await emit_events(app, det.update({"roll": 0.0, "pitch": 0.0, "ax_min": accel_g}, speed, now),
                                  speed, gps, gps_fresh)
            gps_prev = (now, speed) if has_speed else None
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
            "imu": st["imu"], "gps": st["gps"], "head": st["head"],
            "head_age": round(now - st["head_t"], 2) if st["head"] else None,
            "imu_age": round(now - st["imu_t"], 2) if st["imu"] else None,
            "gps_age": round(now - st["gps_t"], 2) if st["gps"] else None,
        })


async def camera_event(app, level: str, msg: str):
    """An event in the instructor's list (and the log), with the bike's speed and position at the time."""
    st, now = app["state"], time.monotonic()
    gps = st["gps"]
    fresh = bool(gps) and now - st["gps_t"] < 3 and bool(gps.get("fix"))
    speed = float(gps.get("speed") or 0.0) if fresh else 0.0
    kind = "power" if msg.startswith("Raspberry Pi") else "network" if msg.startswith("Network") else "camera"
    await emit_events(app, [(kind, level, msg)], speed, gps, fresh)


def pi_throttled() -> int | None:
    """The Pi's power and heat flags (vcgencmd get_throttled), or None off a Pi."""
    try:
        out = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=3).stdout
        m = re.search(r"0x([0-9a-fA-F]+)", out)
        return int(m.group(1), 16) if m else None
    except (OSError, subprocess.TimeoutExpired):
        return None


async def camera_health_task(app: web.Application):
    """Tell the instructor when a camera loses its picture, why, and when it is back (events in the list,
    so a drop right after a bump or a jolt points at a loose cable). On a Pi, also low voltage and heat."""
    health, aq = app["cam_health"], app["auto_quality"]
    pi_flags, last_pi = 0, 0.0
    while True:
        await asyncio.sleep(1)
        now = time.monotonic()
        for name, cam in list(app["cams"].items()):
            h = health.setdefault(name, {"up": False, "since": now, "told": False, "drops": 0, "ever": False})
            up = bool(cam.frame_time) and now - cam.frame_time < 3
            if up and not h["up"]:
                if h["told"]:
                    await camera_event(app, "info", f"{name.title()} camera: picture back after "
                                                    f"{now - h['since']:.0f} s")
                h.update(up=True, since=now, told=False, ever=True)
            elif not up and h["up"]:
                h.update(up=False, since=cam.frame_time or now, told=False)     # from the last picture
            elif not up and h["ever"] and not h["told"] and now - aq.get("changed", 0) > 15 \
                    and now - h["since"] > 1:
                h["drops"] += 1
                h["told"] = True
                await camera_event(app, "warn", f"{name.title()} camera: no picture ({camera_problem(cam.error)})")
        if IS_PI and now - last_pi > 10:
            last_pi = now
            flags = await asyncio.get_running_loop().run_in_executor(None, pi_throttled)
            if flags is not None:
                if flags & 0x1 and not pi_flags & 0x1:
                    await camera_event(app, "alarm", "Raspberry Pi: supply voltage too low. Cameras and USB "
                                                     "devices drop out like this: use a stronger power supply")
                if flags & 0xC and not pi_flags & 0xC:
                    await camera_event(app, "warn", "Raspberry Pi: too hot, slowing down. Give it air or a fan")
                pi_flags = flags


# ================================ NETWORK: THE 4G LINK ================================
# Every 2 s: the modem's signal (ZTE web page), the internet round trip, and every 15 s how each viewer reaches
# the bike over Tailscale (direct, your own peer relay, or Tailscale's shared relay). Shown as the "4G" pill,
# written to logs/net-YYYYMMDD.csv with the GPS position (a coverage map of your routes), turned into events,
# and used by automatic quality to step down before the picture freezes.
ZTE_FIELDS = ("network_type,signalbar,lte_rsrp,lte_rsrq,lte_snr,lte_rssi,rssi,wan_active_band,"
              "network_provider,ppp_status")


def _num(v):
    try:
        return float(v) if str(v).strip() not in ("", "--") else None
    except (TypeError, ValueError):
        return None


async def read_zte(http, base: str) -> dict | None:
    """Signal from a ZTE USB/Wi-Fi modem's web page (no login needed on most models), or None."""
    params = {"isTest": "false", "cmd": ZTE_FIELDS, "multi_data": "1", "_": str(int(time.time() * 1000))}
    try:
        async with http.get(f"{base}/goform/goform_get_cmd_process", params=params,
                            headers={"Referer": f"{base}/index.html"}) as r:
            d = await r.json(content_type=None)
    except Exception:
        return None
    if not isinstance(d, dict) or not any(d.get(k) for k in ("network_type", "lte_rsrp", "signalbar", "rssi")):
        return None
    return {"type": d.get("network_type") or None, "bars": _num(d.get("signalbar")),
            "rsrp": _num(d.get("lte_rsrp")), "rsrq": _num(d.get("lte_rsrq")), "sinr": _num(d.get("lte_snr")),
            "rssi": _num(d.get("lte_rssi")) or _num(d.get("rssi")), "band": d.get("wan_active_band") or None,
            "operator": d.get("network_provider") or None, "state": d.get("ppp_status") or None}


async def internet_rtt() -> int | None:
    """Round trip to the internet in ms (a TCP connection to two well-known servers), or None if unreachable."""
    for host, port in (("1.1.1.1", 443), ("8.8.8.8", 443)):
        t0 = time.monotonic()
        try:
            _r, w = await asyncio.wait_for(asyncio.open_connection(host, port), 2.0)
            w.close()
            return round((time.monotonic() - t0) * 1000)
        except (OSError, asyncio.TimeoutError):
            continue
    return None


def tailscale_paths() -> list[dict] | None:
    """How each Tailscale device that is exchanging traffic with us right now is connected."""
    exe = shutil.which("tailscale")
    if not exe and IS_WINDOWS and Path(r"C:\Program Files\Tailscale\tailscale.exe").exists():
        exe = r"C:\Program Files\Tailscale\tailscale.exe"
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "status", "--json"], capture_output=True, text=True, errors="replace",
                             timeout=5, **CHILD).stdout
        st = json.loads(out)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    paths = []
    for p in (st.get("Peer") or {}).values():
        if not (p.get("Online") and p.get("Active")):
            continue
        name = p.get("HostName") or (p.get("DNSName") or "?").split(".")[0]
        if p.get("CurAddr"):
            how = "direct"
        elif any(v for k, v in p.items() if "peerrelay" in k.lower()):
            how = "peer relay"
        else:
            how = f"Tailscale relay ({p.get('Relay') or '?'})"
        paths.append({"name": name, "path": how})
    return paths


def link_grade(modem: dict | None, rtt: int | None) -> tuple[str, str]:
    """good / fair / poor / down, and why (RSRP: signal power, SINR: signal over noise, both from the modem)."""
    if rtt is None:
        return "down", "no internet"
    rsrp, sinr = (modem or {}).get("rsrp"), (modem or {}).get("sinr")
    why = ", ".join(x for x in (f"RSRP {rsrp:.0f} dBm" if rsrp is not None else "",
                                f"SINR {sinr:.0f} dB" if sinr is not None else "", f"{rtt} ms") if x)
    if (rsrp is not None and rsrp < -105) or (sinr is not None and sinr < 0) or rtt > 300:
        return "poor", why
    if (rsrp is not None and rsrp < -95) or (sinr is not None and sinr < 10) or rtt > 150:
        return "fair", why
    return "good", why


def log_net(row: list):
    try:
        LOG_DIR.mkdir(exist_ok=True)
        path = LOG_DIR / f"net-{time.strftime('%Y%m%d')}.csv"
        new = not path.exists()
        with open(path, "a", encoding="utf-8") as f:
            if new:
                f.write("time,lat,lon,speed_kmh,type,band,rsrp_dbm,rsrq_db,sinr_db,rtt_ms,grade,viewers\n")
            f.write(",".join("" if v is None else str(v).replace(",", ";") for v in row) + "\n")
    except OSError as err:
        log.warning("net log: %s", err)


async def network_task(app: web.Application):
    import aiohttp
    net = app["net"]
    url = str(CFG.get("modem_url") or "auto")
    bases = [] if url == "off" else ["http://192.168.0.1"] if url == "auto" else [url.rstrip("/")]
    modem_base, modem_retry = None, 0.0
    down_since, last_paths, told_relay = None, 0.0, {}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=1.5)) as http:
        while True:
            now = time.monotonic()
            modem = None
            if modem_base:
                modem = await read_zte(http, modem_base)
                if modem is None:
                    modem_base, modem_retry = None, now + 30
            elif bases and now >= modem_retry:
                for b in bases:
                    modem = await read_zte(http, b)
                    if modem:
                        modem_base = b
                        log.info("4G modem found at %s (%s)", b, modem.get("type"))
                        break
                else:
                    modem_retry = now + 60                 # no ZTE modem answering: look again in a minute
            rtt = await internet_rtt()
            grade, why = link_grade(modem, rtt)
            if now - last_paths > 15:
                last_paths = now
                paths = await asyncio.get_running_loop().run_in_executor(None, tailscale_paths)
                if paths is not None:
                    net["viewers"] = paths
                    for p in paths:
                        if p["path"].startswith("Tailscale relay") and now - told_relay.get(p["name"], -1e9) > 600:
                            told_relay[p["name"]] = now
                            await camera_event(app, "warn", f"Network: {p['name']} gets the video through "
                                               "Tailscale's shared relay, which drops packets on 4G. "
                                               "A peer relay fixes it (docs/CONNECTIVITY.md)")
            net.update(modem=modem, rtt_ms=rtt, grade=grade, why=why, t=time.time())
            if grade == "down":
                if down_since is None:
                    down_since = now
                elif not net.get("told_down") and now - down_since > 5:
                    net["told_down"] = True
                    await camera_event(app, "warn", "Network: the bike has no internet connection")
            else:
                if net.get("told_down"):
                    await camera_event(app, "info", f"Network: internet back after {now - down_since:.0f} s")
                down_since, net["told_down"] = None, False
            net["poor_since"] = (net.get("poor_since") or now) if grade == "poor" else None
            st = app["state"]
            gps = st["gps"] if st["gps"] and now - st["gps_t"] < 3 and st["gps"].get("fix") else {}
            m = modem or {}
            log_net([time.strftime("%H:%M:%S"), gps.get("lat"), gps.get("lon"), gps.get("speed"), m.get("type"),
                     m.get("band"), m.get("rsrp"), m.get("rsrq"), m.get("sinr"), rtt, grade,
                     " ".join(f"{p['name']}={p['path']}" for p in net.get("viewers") or [])])
            await asyncio.sleep(max(0.2, 2 - (time.monotonic() - now)))


# ================================ HTTP HANDLERS ================================
async def index(request):
    return web.FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


async def mjpeg_stream(request):
    cam: Camera | None = request.app["cams"].get(request.match_info["name"])
    if cam is None:
        raise web.HTTPNotFound(text="unknown camera")
    if not isinstance(cam, Camera):
        raise web.HTTPConflict(text='MJPEG is off: video_mode is "webrtc" (set it to "mjpeg" in settings.json)')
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
                                      "track": list(app["track"]), "sim": app["sim"],
                                      "video_mode": CFG["video_mode"]}))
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
                        "frame_age": round(now - c.frame_time, 2) if c.frame_time else None,
                        "frame_kb": round(len(c.frame) / 1024) if c.frame else None,
                        "device": c.device, "error": c.error,
                        "drops": app["cam_health"].get(n, {}).get("drops", 0),
                        "hint": camera_problem(c.error) if not c.frame_time or now - c.frame_time > 3 else ""}
                    for n, c in app["cams"].items()},
        "video": {"mode": CFG["video_mode"], "encoder": CFG["encoder"] if CFG["video_mode"] == "webrtc" else None,
                  "size": vcfg("video_size"), "fps": vcfg("video_fps"), "rotate_180": CFG["rotate_180"],
                  "auto": auto_status(app),
                  "viewers": [{"id": k, "age": round(now - v[0], 1), "visible": v[2], "cams": v[1]}
                              for k, v in app["viewer_reports"].items() if now - v[0] < 15],
                  "mediamtx": app["video_state"]["mediamtx"]},
        "imu": imu_status(), "head": head_status(app),
        "serial": app["serial_status"], "packets": st["packets"], "gps_source": st.get("gps_src"),
        "imu_age": round(now - st["imu_t"], 2) if st["imu"] else None,
        "gps_age": round(now - st["gps_t"], 2) if st["gps"] else None,
        "clients": len(app["clients"]), "sim": app["sim"], "net": app["net"],
        "relay": {"host": relay_host(), "lan": viewer_on_lan(request),
                  **{k: {**{x: v.get(x) for x in ("up", "state", "error", "kbps", "rtt_ms", "loss_pct")},
                         "up_s": round(now - v["since"]) if v.get("up") else 0}
                     for k, v in app["relay"].items()}},
    })


# ================================ VIDEO START / RESTART ================================
def start_video(app: web.Application):
    """Start MediaMTX (webrtc mode) and one ffmpeg per camera, with the current CFG."""
    vs = app["video_state"]
    webrtc = CFG["video_mode"] == "webrtc"
    Kind = Publisher if webrtc else Camera
    if webrtc and "mediamtx" not in vs["tasks"]:
        vs["tasks"]["mediamtx"] = asyncio.create_task(run_mediamtx(app))
    for name in ("front", "rear"):
        dev = vs["devices"].get(name, "")
        if not app["sim"] and not dev:
            log.error("[%s] no camera found. Plug it in, then restart the dashboard.", name)
            cam = Kind(name, [], "")
            cam.error = "camera not found"
            app["cams"][name] = cam
            continue
        if webrtc:
            build = lambda d, n=name: ffmpeg_publish_args(n, d, app["sim"])
        else:
            build = (lambda d: ffmpeg_test_args()) if app["sim"] else ffmpeg_camera_args
        cam = Kind(name, build, dev, app)
        app["cams"][name] = cam
        vs["tasks"][name] = asyncio.create_task(cam.run())


async def stop_video(app: web.Application, with_mediamtx: bool):
    vs = app["video_state"]
    for key in [k for k in vs["tasks"] if with_mediamtx or k != "mediamtx"]:
        task = vs["tasks"].pop(key)
        task.cancel()
        try:
            await task                       # waits until its ffmpeg / MediaMTX has really exited
        except (asyncio.CancelledError, Exception):
            pass


VIDEO_KEYS = ("video_mode", "video_size", "video_fps", "keyframe_s", "quality", "bitrate_kbps", "picture",
              "rotate_180", "rear_light", "relay")
IMU_KEYS = ("imu_x", "imu_z", "head_x", "head_z", "auto_quality")     # applied live, no restart


def imu_status() -> dict:
    live = IMU_LIVE
    fresh = bool(live.get("t")) and time.monotonic() - live["t"] < 2
    return {"connected": fresh, "src": live.get("src"), "port": live.get("port"),
            "rate_hz": live.get("rate_hz") if fresh else None, "level": CFG["imu_level"]}


def settings_payload() -> dict:
    return {
        **{k: CFG[k] for k in VIDEO_KEYS}, **{k: CFG[k] for k in IMU_KEYS}, "imu": imu_status(),
        "encoder": CFG["encoder"], "camera_fps": CFG["camera_fps"],
        "target_fps": {n: cam_fps(n) for n in ("front", "rear")},
        "options": {"video_mode": ["webrtc", "mjpeg"], "video_size": SIZES,
                    "video_fps": [f for f in FPS_CHOICES if f <= CFG["camera_fps"]],
                    "keyframe_s": KEYFRAMES, "quality": list(QUALITY_PRESETS),
                    "bitrate_kbps": BITRATE_RANGE, "picture": PIC_RANGES, "picture_default": PIC_DEFAULT},
    }


def validate_video(body: dict) -> tuple[dict, list[str]]:
    upd, err = {}, []
    if not isinstance(body, dict):
        return {}, ["expected a JSON object"]
    if "video_mode" in body:
        (upd.__setitem__("video_mode", body["video_mode"]) if body["video_mode"] in ("webrtc", "mjpeg")
         else err.append("video_mode must be webrtc or mjpeg"))
    if "video_size" in body:
        (upd.__setitem__("video_size", body["video_size"]) if body["video_size"] in SIZES
         else err.append(f"video_size must be one of {SIZES}"))
    if "video_fps" in body:
        try:
            fps = int(body["video_fps"])
            assert fps in FPS_CHOICES and fps <= CFG["camera_fps"]
            upd["video_fps"] = fps
        except (ValueError, TypeError, AssertionError):
            err.append(f"video_fps must be one of {FPS_CHOICES}")
    if "keyframe_s" in body:
        try:
            k = float(body["keyframe_s"])
            assert k in KEYFRAMES
            upd["keyframe_s"] = k
        except (ValueError, TypeError, AssertionError):
            err.append(f"keyframe_s must be one of {KEYFRAMES}")
    if "quality" in body:
        (upd.__setitem__("quality", body["quality"]) if body["quality"] in QUALITY_PRESETS
         else err.append(f"quality must be one of {list(QUALITY_PRESETS)}"))
    if "bitrate_kbps" in body:
        br, lo, hi = dict(CFG["bitrate_kbps"]), *BITRATE_RANGE
        try:
            for cam, v in dict(body["bitrate_kbps"]).items():
                if cam in ("front", "rear"):
                    br[cam] = int(min(hi, max(lo, int(v))))
            upd["bitrate_kbps"] = br
        except (ValueError, TypeError):
            err.append("bitrate_kbps must look like {\"front\": 3000, \"rear\": 1500}")
    if "picture" in body:
        merged = {cam: {**CFG["picture"][cam], **((body["picture"] or {}).get(cam) or {})} for cam in ("front", "rear")}
        upd["picture"] = clean_picture(merged)
    if "rotate_180" in body:
        rot = body["rotate_180"]
        if isinstance(rot, list) and all(r in ("front", "rear") for r in rot):
            upd["rotate_180"] = sorted(set(rot))
        else:
            err.append('rotate_180 must be a list like ["rear"]')
    if "auto_quality" in body:
        upd["auto_quality"] = bool(body["auto_quality"])
    if "rear_light" in body:
        upd["rear_light"] = bool(body["rear_light"])
    if "relay" in body:
        h = str(body["relay"] or "").strip()
        if h and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.:\-]*", h):
            err.append("relay: the server's Tailscale address (100.x.y.z) or name, or empty for none")
        else:
            upd["relay"] = h
    for pre, what in (("imu", "bike sensor"), ("head", "helmet sensor")):
        if f"{pre}_x" in body or f"{pre}_z" in body:
            x, z = body.get(f"{pre}_x", CFG[f"{pre}_x"]), body.get(f"{pre}_z", CFG[f"{pre}_z"])
            if imu_axes_ok(x, z):
                upd[f"{pre}_x"], upd[f"{pre}_z"] = x, z
            else:
                err.append(f"the {what}'s X and Z arrows must point in different, square directions "
                           "(e.g. X forward, Z up)")
    return upd, err


async def api_imu_level(request):
    """'Set level now': take the current gravity direction as upright (bike upright, standing still)."""
    live = IMU_LIVE
    if not live.get("t") or time.monotonic() - live["t"] > 2:
        return web.json_response({"ok": False, "error": "no data from the motion sensor"}, status=409)
    x, y, z = live["acc"]
    g = math.sqrt(x * x + y * y + z * z)
    if not 0.85 < g < 1.15 or live.get("gyro_abs", 0) > 4:
        return web.json_response({"ok": False, "error": "the sensor is moving: keep the bike still and try again"},
                                 status=409)
    r = math.atan2(y, z)
    z1 = y * math.sin(r) + z * math.cos(r)
    level = {"roll": round(math.degrees(r), 2), "pitch": round(math.degrees(math.atan2(-x, z1)), 2)}
    if abs(level["roll"]) > 30 or abs(level["pitch"]) > 30:
        return web.json_response({"ok": False, "error": f"the sensor is tilted {level} - check the X/Z mounting "
                                  "settings first"}, status=409)
    CFG["imu_level"] = level
    save_settings({"imu_level": level})
    live["reinit"] = True
    log.info("motion sensor level set: %s", level)
    return web.json_response({"ok": True, "level": level})


# ================================ AUTOMATIC QUALITY ================================
# Each viewer's browser reports every few seconds whether its videos play, their frame rate and packet loss.
# When a viewer has trouble twice in a row, the NUC goes one step down (the streams restart for ~2 s);
# after a good stretch it goes one step back up. Step 0 is the quality chosen in Settings.
AUTO_STEPS = [                      # (resolution at most, bitrate x, frame rate at most)
    (None, 1.0, None),
    (None, 0.6, None),
    ("1280x720", 0.4, None),
    ("1280x720", 0.25, 20),
    ("640x480", 0.14, 15),
]
SIZE_ORDER = {"640x480": 0, "800x600": 1, "1280x720": 2, "1920x1080": 3}


def auto_step_values(step: int) -> dict:
    if step <= 0:
        return {}
    cap, factor, fps_cap = AUTO_STEPS[step]
    size = CFG["video_size"]
    if cap and SIZE_ORDER.get(size, 3) > SIZE_ORDER[cap]:
        size = cap
    br = {cam: max(200 if cam == "rear" else 300, int(v * factor) // 50 * 50) for cam, v in CFG["bitrate_kbps"].items()}
    return {"video_size": size, "bitrate_kbps": br,
            "video_fps": min(CFG["video_fps"], fps_cap) if fps_cap else CFG["video_fps"]}


def describe_video() -> str:
    br = vcfg("bitrate_kbps")
    rear = " (rear small)" if rear_light("rear") else ""
    return (f"{vcfg('video_size')}, {vcfg('video_fps')} fps, "
            f"{cam_kbps('front') / 1000:.1f} + {cam_kbps('rear') / 1000:.1f} Mbit/s{rear}")


def auto_status(app) -> dict:
    aq = app["auto_quality"]
    return {"enabled": CFG["auto_quality"], "step": aq["step"], "steps": len(AUTO_STEPS) - 1,
            "reason": aq["reason"], "now": describe_video(), "viewers": aq["viewers"]}


async def apply_auto_step(app, step: int, reason: str):
    aq = app["auto_quality"]
    now = time.monotonic()
    if step > aq["step"] and now - aq.get("last_up", -1e9) < 90:     # going up did not hold: wait longer next time
        aq["up_wait"] = min(600, aq["up_wait"] * 2)
    if step < aq["step"]:
        aq["last_up"] = now
    async with app["video_state"]["lock"]:
        aq.update(step=step, reason=reason, changed=time.monotonic())
        VIDEO_OVERRIDE.clear()
        VIDEO_OVERRIDE.update(auto_step_values(step))
        log.info("automatic quality: step %d of %d (%s) - %s", step, len(AUTO_STEPS) - 1, describe_video(), reason)
        if any(app["video_state"]["devices"].values()) or app["sim"]:
            await stop_video(app, with_mediamtx=False)
            start_video(app)
    await broadcast(app, {"type": "video_restart"})


async def api_viewer_report(request):
    try:
        body = await request.json()
        vid = str(body.get("id", ""))[:40]
        cams = body.get("cams") or {}
        if vid and isinstance(cams, dict):
            request.app["viewer_reports"][vid] = (time.monotonic(), cams, bool(body.get("visible", True)))
    except (ValueError, AttributeError):
        pass
    return web.json_response({"ok": True, "auto": auto_status(request.app)})


async def auto_quality_task(app: web.Application):
    aq, reports = app["auto_quality"], app["viewer_reports"]
    bad_runs, good_since = 0, None
    while True:
        await asyncio.sleep(4)
        now = time.monotonic()
        for k in [k for k, v in reports.items() if now - v[0] > 60]:
            del reports[k]
        fresh = [v for v in reports.values() if now - v[0] < 10 and v[2]]       # recent, from a visible tab
        aq["viewers"] = len([v for v in reports.values() if now - v[0] < 10])
        usable = CFG["auto_quality"] and CFG["video_mode"] == "webrtc" and CFG["encoder"] != "camera"
        if not usable:
            if aq["step"]:
                await apply_auto_step(app, 0, "automatic quality is off")
            bad_runs, good_since = 0, None
            continue
        settled = [v for v in fresh if v[0] >= aq["changed"] + 8]      # ignore the reconnect after a change
        if not settled:
            good_since = None
            continue
        trouble, all_good, hard = set(), True, False
        for _t, cams, _vis in settled:
            for name, r in cams.items():
                cam = app["cams"].get(name)
                if cam is None or not cam.frame_time or now - cam.frame_time > 3 \
                        or now - getattr(cam, "last_start", 0.0) < 20:
                    continue                    # the camera itself is down or just restarted: not the network
                target_fps = cam_fps(name)
                playing, lost, fps = bool(r.get("playing")), float(r.get("lost_pct") or 0), float(r.get("fps") or 0)
                tcp = r.get("transport") == "tcp"
                if not playing:
                    trouble.add(f"{name} video not arriving")
                    hard = True
                elif fps < 0.6 * target_fps:
                    trouble.add(f"{name} only {fps:.0f} fps")
                    hard = True
                elif lost > 5 and not tcp:
                    trouble.add(f"{name} losing {lost:.0f}% of packets")
                if not (playing and (tcp or lost < 1) and fps >= 0.85 * target_fps):
                    all_good = False
        if relay_host() and now - aq["changed"] > 8:      # viewers of the relay: is the bike's upload keeping up?
            lat = int(CFG.get("relay_latency_ms") or 300)
            for name, r in app["relay"].items():
                cam = app["cams"].get(name)
                if not r.get("up") or cam is None or not cam.frame_time or now - cam.frame_time > 3 \
                        or now - getattr(cam, "last_start", 0.0) < 20:
                    continue
                if r.get("new_drops") or (r.get("buf_ms") or 0) > lat:
                    trouble.add(f"{name} upload to the relay too slow")
                    hard, all_good = True, False
                elif (r.get("loss_pct") or 0) > 5:
                    all_good = False
        if trouble:
            bad_runs, good_since = bad_runs + 1, None
            # Packet loss alone (pictures still arriving) is mostly a lossy route, not too little bandwidth:
            # lower quality hardly helps, and that viewer's browser switches to TCP by itself. So it is worth
            # one step at most; video that does not arrive or crawls along steps down further.
            limit = len(AUTO_STEPS) - 1 if hard else 1
            if bad_runs >= 2 and aq["step"] < limit:
                await apply_auto_step(app, aq["step"] + 1, "weak connection: " + ", ".join(sorted(trouble)))
                bad_runs = 0
        else:
            bad_runs = 0
            weak = app["net"].get("grade") in ("poor", "down")
            good_since = (good_since or now) if all_good and not weak else None    # weak 4G: don't go up yet
            if app["net"].get("poor_since") and now - app["net"]["poor_since"] > 8 and aq["step"] < 2:
                await apply_auto_step(app, aq["step"] + 1, "4G signal weak: " + app["net"].get("why", ""))
                app["net"]["poor_since"] = now                                  # at most one step per 8 s
            if good_since and aq["step"] > 0 and now - good_since >= aq["up_wait"]:
                await apply_auto_step(app, aq["step"] - 1, "connection good again")
                good_since = None


async def api_settings_get(request):
    return web.json_response(settings_payload())


async def api_settings_post(request):
    """Change video settings from the GUI: saved to settings.json, cameras restarted only if needed."""
    app = request.app
    try:
        body = await request.json()
    except ValueError:
        return web.json_response({"ok": False, "errors": ["not JSON"]}, status=400)
    upd, err = validate_video(body)
    if err:
        return web.json_response({"ok": False, "errors": err}, status=400)
    lock: asyncio.Lock = app["video_state"]["lock"]
    if lock.locked():
        return web.json_response({"ok": False, "errors": ["another change is being applied"]}, status=409)
    async with lock:
        old = {k: CFG[k] for k in VIDEO_KEYS}
        CFG.update(upd)
        save_settings(upd)
        mode_changed = old["video_mode"] != CFG["video_mode"]
        relay_changed = old["relay"] != CFG["relay"] and CFG["video_mode"] == "webrtc"    # new MediaMTX config
        # mjpeg: only the size needs new ffmpegs (frame rate is applied live, picture in the browser)
        needs = (("video_size",) if CFG["video_mode"] == "mjpeg"
                 else ("video_size", "video_fps", "keyframe_s", "quality", "bitrate_kbps", "picture", "rear_light"))
        restart = mode_changed or relay_changed or any(old[k] != CFG[k] for k in needs)
        if restart:                    # new quality chosen by hand: it is the top step, start there again
            VIDEO_OVERRIDE.clear()
            app["auto_quality"].update(step=0, reason="", changed=time.monotonic(), up_wait=60)
        if restart and (app["sim"] or any(app["video_state"]["devices"].values())):
            log.info("video settings changed (%s): restarting the camera streams",
                     ", ".join(k for k in VIDEO_KEYS if old[k] != CFG[k]))
            await stop_video(app, with_mediamtx=mode_changed or relay_changed)
            start_video(app)
    return web.json_response({"ok": True, "restarted": restart, "reload": mode_changed,
                              "settings": settings_payload()})


# ================================ LIFECYCLE ================================
async def start_background(app: web.Application):
    loop = asyncio.get_running_loop()
    app["queue"] = asyncio.Queue()
    app["tasks"] = []

    if shutil.which(FFMPEG) is None and not Path(FFMPEG).exists():
        log.error("ffmpeg not found - install it with:  %s", INSTALL_HINT)
    else:
        found = [] if app["sim"] else list_cameras()
        app["video_state"]["models"].update({c["id"]: c["name"] for c in found})
        chosen = {"front": CFG["cam_front"], "rear": CFG["cam_rear"]}
        spare = [c["id"] for c in found if c["id"] not in chosen.values() and c["name"] not in chosen.values()]
        present = [c["id"] for c in found] + [c["name"] for c in found]
        for name in ("front", "rear"):
            dev = chosen[name] or (spare.pop(0) if spare else "")
            if not app["sim"] and dev and found and dev not in present:
                if spare:                     # the saved camera is gone but another one is free: use that
                    log.warning("[%s] saved camera %s is not connected; using %s instead "
                                "(run setup, or use the swap button, if front/rear are the wrong way round)",
                                name, dev, spare[0])
                    dev = spare.pop(0)
                else:
                    log.warning("[%s] %s is not connected right now; will keep trying", name, dev)
            app["video_state"]["devices"][name] = dev
        start_video(app)

    if app["sim"]:
        app["serial_status"]["sim"] = {"state": "simulated"}
        app["tasks"].append(asyncio.create_task(simulate_ride(app["queue"])))
    else:
        ports = serial_ports_to_use()
        if not ports:
            log.warning("no serial port to read (set serial_port in settings.json, or plug in the GPS)")
        for port in ports:
            threading.Thread(target=serial_reader, daemon=True, name=f"serial-{port}",
                             args=(port, loop, app["queue"], app["serial_status"], app["stop"])).start()

    app["tasks"].append(asyncio.create_task(telemetry_consumer(app)))
    app["tasks"].append(asyncio.create_task(ui_pusher(app)))
    app["tasks"].append(asyncio.create_task(auto_quality_task(app)))
    app["tasks"].append(asyncio.create_task(camera_health_task(app)))
    app["tasks"].append(asyncio.create_task(network_task(app)))
    if app["sim"]:
        app["tasks"].append(asyncio.create_task(simulate_head(app)))
    else:
        app["tasks"].append(asyncio.create_task(run_head_ble(app)))
    port = app["http_port"]
    log.info("dashboard: http://localhost:%d  " + "  ".join(f"http://{ip}:%d" for ip in lan_addresses()),
             port, *[port] * len(lan_addresses()))


async def stop_background(app: web.Application):
    app["stop"].set()
    await stop_video(app, with_mediamtx=True)
    for t in app["tasks"]:
        t.cancel()
    for ws in list(app["clients"]):
        await ws.close()


def build_app(sim: bool, port: int) -> web.Application:
    app = web.Application()
    app["sim"] = sim
    app["http_port"] = port
    app["cams"] = {}
    app["clients"] = set()
    app["events"] = deque(maxlen=100)
    app["track"] = deque(maxlen=5000)
    app["state"] = {"imu": None, "imu_t": 0.0, "gps": {}, "gps_t": 0.0, "seq": 0, "packets": 0,
                    "head": None, "head_t": 0.0}
    app["serial_status"] = {}
    app["head_status"] = {"state": "starting", "name": None, "address": None}
    app["auto_quality"] = {"step": 0, "reason": "", "changed": 0.0, "up_wait": 60, "viewers": 0, "last_up": -1e9}
    app["viewer_reports"] = {}
    app["video_state"] = {"mediamtx": None, "tasks": {}, "devices": {}, "lock": asyncio.Lock(),
                          "find_lock": asyncio.Lock(), "models": {}, "usb_reset": {}}
    app["cam_health"] = {}
    app["net"] = {"grade": None}
    app["relay"] = {}
    app["stop"] = threading.Event()
    app.router.add_get("/", index)
    app.router.add_get("/stream/{name}", mjpeg_stream)
    app.router.add_get("/snapshot/{name}", snapshot)
    app.router.add_get("/ws", ws_handler)
    app.router.add_get("/api/status", api_status)
    app.router.add_get("/api/settings", api_settings_get)
    app.router.add_post("/api/settings", api_settings_post)
    app.router.add_post("/api/imu/level", api_imu_level)
    app.router.add_post("/api/head/center", api_head_center)
    app.router.add_post("/api/viewer-report", api_viewer_report)
    app.router.add_post("/whep/{name}", whep_offer)
    app.router.add_route("PATCH", "/whep-session/{tail:.+}", whep_session)
    app.router.add_route("DELETE", "/whep-session/{tail:.+}", whep_session)
    app.router.add_static("/static", STATIC)

    async def no_stale_gui(request, response):        # browsers must re-check the GUI files after an update
        if request.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache"
    app.on_response_prepare.append(no_stale_gui)
    app.on_startup.append(start_background)
    app.on_cleanup.append(stop_background)
    return app


# ================================ SETUP / DEVICE LIST ================================
def ask(prompt: str, default: str, interactive: bool) -> str:
    if not interactive:
        print(f"{prompt} [{default}]: {default}")
        return default
    try:
        return input(f"{prompt} [{default}]: ").strip() or default
    except EOFError:
        return default


def find_serial_devices(verbose=True) -> list[tuple[str, str, int | None, str | None]]:
    from serial.tools import list_ports
    out = []
    for p in sorted(list_ports.comports(), key=lambda p: p.device):
        if verbose:
            print(f"  checking {p.device} ({p.description}) ...", flush=True)
        baud, kind = probe_port(p.device)
        out.append((p.device, p.description, baud, kind))
    return out


def list_devices():
    print("Cameras (DirectShow):" if IS_WINDOWS else "Cameras (V4L2, by USB port):")
    cams = list_cameras()
    for i, c in enumerate(cams, 1):
        print(f"  [{i}] {c['name']}\n      id: {c['id']}")
    if not cams:
        print("  none found")
    print("\nSerial ports:")
    for dev, desc, baud, kind in find_serial_devices(verbose=False):
        what = f"{KIND_LABEL[kind]} @ {baud} baud" if kind else "no GPS, IMU or JSON data"
        if kind == "wit":
            what += f", {wit_rate(dev, baud):.0f} samples/s"
        print(f"  {dev:6} {desc}  ->  {what}")


def setup(interactive: bool):
    print("=== Bike dashboard setup (Windows) ===\n")
    if shutil.which(FFMPEG) is None and not Path(FFMPEG).exists():
        print("ffmpeg was not found. Install it with:  " + INSTALL_HINT)
        print("then run setup again.")
        return 1
    s = dict(DEFAULTS)
    if SETTINGS_FILE.exists():
        s.update(json.loads(SETTINGS_FILE.read_text(encoding="utf-8-sig")))

    # ---- cameras
    cams = list_cameras()
    print(f"Cameras found: {len(cams)}")
    snapdir = BASE / "setup"
    snapdir.mkdir(exist_ok=True)
    for i, c in enumerate(cams, 1):
        mark = " (now FRONT)" if c["id"] == s["cam_front"] else " (now REAR)" if c["id"] == s["cam_rear"] else ""
        print(f"  [{i}] {c['name']}{mark}\n      {c['id']}")
        jpg = grab_frame(c["id"])
        if jpg:
            path = snapdir / f"camera-{i}.jpg"
            path.write_bytes(jpg)
            print(f"      picture saved: {path}")
            if interactive and hasattr(os, "startfile"):
                os.startfile(path)                                  # show it so you can tell front from rear
        else:
            print("      could not grab a picture (in use by another program?)")
    if len(cams) >= 1:
        def pick(label, default):
            while True:
                v = ask(f"Number of the {label} camera", str(default), interactive)
                if v.isdigit() and 1 <= int(v) <= len(cams):
                    return cams[int(v) - 1]["id"]
                print("  type one of the numbers above")
        ids = [c["id"] for c in cams]
        df = ids.index(s["cam_front"]) + 1 if s["cam_front"] in ids else 1
        dr = ids.index(s["cam_rear"]) + 1 if s["cam_rear"] in ids else min(2, len(cams))
        s["cam_front"] = pick("FRONT", df)
        s["cam_rear"] = pick("REAR", dr) if len(cams) > 1 else ""
    else:
        print("  No cameras. Plug them in (USB 3 ports, one camera per port) and run setup again.")
    s["video_size"] = ask("Video size (1280x720 halves the bandwidth: use it if the Mac stutters over Wi-Fi)",
                          s["video_size"], interactive)

    # ---- serial / GPS
    print("\nLooking for the GPS / ESP32 on the serial ports (read-only, a few seconds per port):")
    found = [(dev, desc, baud, kind) for dev, desc, baud, kind in find_serial_devices() if kind]
    for dev, desc, baud, kind in found:
        print(f"  {dev}: {desc} -> {KIND_LABEL[kind]} @ {baud} baud")
    for i, (dev, desc, baud, kind) in enumerate(found):
        if kind == "wit" and wit_rate(dev, baud) < 80:
            a = ask(f"The motion sensor on {dev} sends too few samples for lean and bump detection. "
                    "Set it to 100 samples/s at 115200 baud (saved in the sensor)? (y/n)", "y", interactive)
            if a.lower().startswith("y"):
                new_baud, _ = wit_configure(dev)
                if new_baud:
                    found[i] = (dev, desc, new_baud, kind)
    if found:
        s["serial_port"] = ",".join(dev for dev, *_ in found)
        s["serial_baud"] = {dev: str(baud) for dev, _, baud, _ in found}
    else:
        print("  Nothing sends GPS data right now. Keeping serial_port =", s["serial_port"])

    SETTINGS_FILE.write_text(json.dumps(s, indent=2) + "\n", encoding="utf-8")
    print(f"\nSaved {SETTINGS_FILE}")
    print(json.dumps(s, indent=2))
    return 0


# ================================ MAIN ================================
def setup_logging():
    LOG_DIR.mkdir(exist_ok=True)
    handlers: list[logging.Handler] = [logging.handlers.RotatingFileHandler(
        LOG_DIR / "server.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")]
    if sys.stderr is not None:                       # pythonw (autostart) has no console
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=handlers)


def main():
    ap = argparse.ArgumentParser(description="Bike dashboard server (Windows)")
    ap.add_argument("--sim", action="store_true", help="fake cameras and telemetry (no hardware needed)")
    ap.add_argument("--port", type=int, default=CFG["port"])
    ap.add_argument("--setup", action="store_true", help="choose cameras, find the GPS, write settings.json")
    ap.add_argument("--yes", action="store_true", help="with --setup: accept every default, no questions")
    ap.add_argument("--list-devices", action="store_true", help="list cameras and serial ports, then exit")
    ap.add_argument("--imu-setup", metavar="PORT",
                    help="set a WitMotion sensor on PORT (e.g. COM5, /dev/ttyUSB0) to 100 samples/s at 115200 baud")
    args = ap.parse_args()
    if args.setup:
        sys.exit(setup(interactive=not args.yes and sys.stdin is not None and sys.stdin.isatty()))
    if args.imu_setup:
        baud, hz = wit_configure(args.imu_setup)
        sys.exit(0 if baud == 115200 and hz >= 80 else 1)
    if args.list_devices:
        list_devices()
        return
    setup_logging()
    kill_children_with_us()
    log.info("settings: front=%s rear=%s size=%s fps=%s serial=%s baud=%s", CFG["cam_front"] or "(first)",
             CFG["cam_rear"] or "(second)", CFG["video_size"], CFG["video_fps"], CFG["serial_port"],
             CFG["serial_baud"])
    web.run_app(build_app(args.sim, args.port), host="0.0.0.0", port=args.port, access_log=None, print=None)


if __name__ == "__main__":
    main()
