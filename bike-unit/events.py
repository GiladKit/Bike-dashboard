"""Turns 50 Hz IMU packets + GPS speed into rider-meaningful events.
Thresholds come from the `events:` section of config.yaml."""
from __future__ import annotations

import math


class EventDetector:
    def __init__(self, t: dict):
        self.t = t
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
        """d = IMU packet, speed = km/h (0 if no GPS). Returns [(kind, level, message)]."""
        t, ev = self.t, []
        roll = d.get("roll", 0.0)
        pitch = math.radians(d.get("pitch", 0.0))

        # bumps / jolts: vertical spike beyond what the current lean explains
        az_expected = 1.0 / max(math.cos(math.radians(roll)), 0.3)
        peak = max(d.get("az_max", az_expected) - az_expected,
                   az_expected - d.get("az_min", az_expected))
        if peak >= t["jolt_g"] and self._ready("vertical", now, 0.6):
            ev.append(("jolt", "warn", f"Jolt {peak:.2f} g"))
        elif t["bump_g"] <= peak < t["jolt_g"] and self._ready("vertical", now, 0.6):
            ev.append(("bump", "info", f"Bump {peak:.2f} g"))

        # hard brake -> emergency stop
        decel = -(d.get("ax_min", 0.0) - math.sin(pitch))      # remove gravity on slopes
        if decel >= t["brake_g"] and (speed > 5 or self.brake_t0 is not None):
            if self.brake_t0 is None:
                self.brake_t0, self.brake_v0 = now, speed
                self.brake_peak, self.brake_logged, self.emerg_logged = 0.0, False, False
            self.brake_last = now
            self.brake_peak = max(self.brake_peak, decel)
            if not self.brake_logged and now - self.brake_t0 >= t["brake_min_s"]:
                self.brake_logged = True
                ev.append(("hard_brake", "warn",
                           f"Hard braking {decel:.2f} g at {self.brake_v0:.0f} km/h"))
        if self.brake_t0 is not None:
            if (self.brake_logged and not self.emerg_logged and speed <= t["stop_kmh"]
                    and now - self.brake_t0 <= t["emergency_window_s"]):
                self.emerg_logged = True
                self.last_emergency = now
                ev.append(("emergency_stop", "alarm",
                           f"EMERGENCY STOP from {self.brake_v0:.0f} km/h "
                           f"(peak {self.brake_peak:.2f} g)"))
            if ((now - self.brake_last > 1.5 and speed > t["stop_kmh"])
                    or now - self.brake_t0 > t["emergency_window_s"] + 1):
                self.brake_t0 = None

        # normal stops
        if speed >= t["moving_kmh"]:
            self.moving, self.slow_since = True, None
        elif speed <= t["stop_kmh"] and self.moving:
            self.slow_since = self.slow_since or now
            if now - self.slow_since >= t["stop_hold_s"]:
                self.moving = False
                if now - self.last_emergency > 6:
                    ev.append(("stop", "info", "Stopped"))

        # fall / bike on its side
        if abs(roll) >= t["fall_deg"]:
            self.fall_since = self.fall_since or now
            if now - self.fall_since >= t["fall_hold_s"] and self._ready("fall", now, 10):
                ev.append(("fall", "alarm", f"POSSIBLE FALL — lean {roll:+.0f}°"))
        else:
            self.fall_since = None
        return ev
