"""Fake ride for testing the dashboard without sensors: a 250 m circle,
random bumps, and an emergency stop every ~45 s."""
from __future__ import annotations

import asyncio
import math
import random


async def simulate_ride(q: asyncio.Queue, lat0=31.7683, lon0=35.2137):
    R, dt, t, theta, v = 250.0, 0.02, 0.0, 0.0, 0.0
    next_bump, next_brake = 4.0, 25.0
    mode, stop_until, gps_timer = "ride", 0.0, 0.0
    while True:
        t += dt
        if mode == "ride":
            a = max(-1.5, min(1.5, (7.5 - v) * 0.6))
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
        omega = v / R
        theta += omega * dt
        roll = math.degrees(math.atan2(-v * omega, 9.81))
        az = 1.0 / math.cos(math.radians(roll))
        n = lambda s: random.gauss(0, s)
        ax = a / 9.81 + n(0.02)
        d = {"imu_ok": 1, "roll": round(roll + n(0.3), 1), "pitch": round(n(0.3), 1),
             "yaw_rate": round(math.degrees(omega), 1),
             "ax": round(ax, 3), "ay": round(n(0.02), 3), "az": round(az + n(0.03), 3),
             "ax_min": round(ax - 0.03, 3), "ax_max": round(ax + 0.03, 3),
             "az_min": round(az - 0.08, 3), "az_max": round(az + 0.08, 3)}
        if t >= next_bump and v > 3:
            spike = random.uniform(0.5, 1.6)
            d["az_max"], d["az_min"] = round(az + spike, 3), round(az - spike * 0.6, 3)
            next_bump = t + random.uniform(6, 14)
        gps_timer += dt
        if gps_timer >= 0.1:
            gps_timer = 0.0
            north, east = R * math.sin(theta), R * (math.cos(theta) - 1)
            course = (math.degrees(math.atan2(-math.sin(theta), math.cos(theta))) + 360) % 360
            d["gps"] = {"fix": 1, "lat": round(lat0 + north / 111320, 7),
                        "lon": round(lon0 + east / (111320 * math.cos(math.radians(lat0))), 7),
                        "speed": round(v * 3.6, 1), "course": round(course, 1),
                        "alt": 760.0, "sats": 11, "hdop": 0.8}
        q.put_nowait(d)
        await asyncio.sleep(dt)
