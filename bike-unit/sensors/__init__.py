"""
Sensors on the HAT (not installed yet — all disabled in config.yaml).

Every sensor source pushes plain dicts into one asyncio queue:
  IMU packet (50 Hz):  {"imu_ok":1, "roll", "pitch", "yaw_rate", "ax","ay","az",
                        "ax_min","ax_max","az_min","az_max"}       (g, deg, deg/s)
  GPS packet (1-10 Hz): {"gps": {"fix","lat","lon","speed"(km/h),"course","alt","sats","hdop"}}

The rest of the system (event detection, dashboard) only sees this format, so a
different IMU or GPS chip only needs a new driver here.
"""
from __future__ import annotations

import asyncio
import logging
import threading

log = logging.getLogger("sensors")


class SharedState:
    """Small thread-safe box so the IMU thread can read the latest GPS speed."""

    def __init__(self):
        self._lock = threading.Lock()
        self._speed_ms = 0.0
        self._speed_t = 0.0

    def set_speed(self, speed_ms: float, t: float):
        with self._lock:
            self._speed_ms, self._speed_t = speed_ms, t

    def speed(self, now: float) -> float:
        with self._lock:
            return self._speed_ms if now - self._speed_t < 2.0 else 0.0


def start_sensors(cfg: dict, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue,
                  status: dict, stop: threading.Event, force_sim: bool = False) -> list:
    """Start whatever is enabled. Returns asyncio tasks (simulator) to cancel on shutdown."""
    s = cfg["sensors"]
    shared = SharedState()
    push = lambda d: loop.call_soon_threadsafe(queue.put_nowait, d)
    tasks = []

    if force_sim or s.get("simulate"):
        from .sim import simulate_ride
        status["imu"] = status["gps"] = "simulated"
        tasks.append(asyncio.ensure_future(simulate_ride(queue)))
        return tasks

    if s["imu"].get("enabled"):
        from .imu import imu_thread
        status["imu"] = "starting"
        threading.Thread(target=imu_thread, args=(s["imu"], push, shared, status, stop),
                         name="imu", daemon=True).start()
    else:
        status["imu"] = "disabled"

    if s["gps"].get("enabled"):
        from .gps import gps_thread
        status["gps"] = "starting"
        threading.Thread(target=gps_thread, args=(s["gps"], push, shared, status, stop),
                         name="gps", daemon=True).start()
    else:
        status["gps"] = "disabled"
    return tasks
