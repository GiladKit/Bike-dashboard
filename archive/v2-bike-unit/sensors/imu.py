"""
IMU driver + orientation fusion (runs on the Pi, no microcontroller needed).

Why this works without real-time Linux: the ICM-42688-P samples on its own clock
and stores samples in its 2 KB FIFO. We read the FIFO in batches every 20 ms, so
a late read never loses samples or changes their spacing.

UNTESTED until the HAT arrives — check register values against the datasheet
(TDK DS-000347) when bringing up the board.

Wiring (SPI0):  MOSI GPIO10 · MISO GPIO9 · SCLK GPIO11 · CS GPIO8 (CE0) · 3V3 · GND
Enable SPI:     dtparam=spi=on in /boot/firmware/config.txt (install.sh does this)
"""
from __future__ import annotations

import logging
import math
import struct
import time

log = logging.getLogger("imu")

G = 9.80665


# ============================================================ ICM-42688-P (SPI)
class ICM42688:
    WHO_AM_I, WHO_AM_I_VALUE = 0x75, 0x47
    DEVICE_CONFIG = 0x11
    FIFO_CONFIG = 0x16
    FIFO_COUNTH = 0x2E
    FIFO_DATA = 0x30
    SIGNAL_PATH_RESET = 0x4B
    PWR_MGMT0 = 0x4E
    GYRO_CONFIG0 = 0x4F
    ACCEL_CONFIG0 = 0x50
    FIFO_CONFIG1 = 0x5F
    REG_BANK_SEL = 0x76
    ODR_CODES = {1000: 0x06, 500: 0x0F, 200: 0x07, 100: 0x08, 50: 0x09}
    ACC_LSB_PER_G = 2048.0      # ±16 g
    GYRO_LSB_PER_DPS = 16.4     # ±2000 °/s
    PACKET = 16                 # FIFO packet 3: header, accel xyz, gyro xyz, temp, timestamp

    def __init__(self, bus: int, cs: int, speed_hz: int, odr_hz: int):
        import spidev  # apt: python3-spidev
        if odr_hz not in self.ODR_CODES:
            raise ValueError(f"odr_hz must be one of {sorted(self.ODR_CODES)}")
        self.odr = odr_hz
        self.spi = spidev.SpiDev()
        self.spi.open(bus, cs)
        self.spi.max_speed_hz = speed_hz
        self.spi.mode = 0

    def _w(self, reg, val):
        self.spi.xfer2([reg & 0x7F, val])

    def _r(self, reg, n=1):
        return self.spi.xfer2([reg | 0x80] + [0] * n)[1:]

    def init(self):
        self._w(self.REG_BANK_SEL, 0)
        self._w(self.DEVICE_CONFIG, 0x01)          # soft reset
        time.sleep(0.01)
        who = self._r(self.WHO_AM_I)[0]
        if who != self.WHO_AM_I_VALUE:
            raise RuntimeError(f"WHO_AM_I = 0x{who:02X}, expected 0x47 — check wiring / SPI enabled")
        code = self.ODR_CODES[self.odr]
        self._w(self.GYRO_CONFIG0, (0b000 << 5) | code)    # ±2000 °/s
        self._w(self.ACCEL_CONFIG0, (0b000 << 5) | code)   # ±16 g
        self._w(self.FIFO_CONFIG1, 0x07)                   # accel + gyro + temp into FIFO
        self._w(self.FIFO_CONFIG, 0x40)                    # stream-to-FIFO mode
        self._w(self.PWR_MGMT0, 0x0F)                      # accel + gyro in low-noise mode
        time.sleep(0.05)                                   # gyro start-up time
        self._w(self.SIGNAL_PATH_RESET, 0x02)              # flush FIFO
        log.info("ICM-42688-P ready at %d Hz", self.odr)

    def read_fifo(self):
        """Returns a list of (ax, ay, az [g], gx, gy, gz [°/s]) in chip axes."""
        hi, lo = self._r(self.FIFO_COUNTH, 2)
        count = (hi << 8) | lo
        count -= count % self.PACKET
        if count <= 0:
            return []
        raw = bytes(self._r(self.FIFO_DATA, min(count, 2048)))
        out = []
        for i in range(0, len(raw) - self.PACKET + 1, self.PACKET):
            header = raw[i]
            if header & 0x80 or (header & 0x60) != 0x60:   # empty / not an accel+gyro packet
                continue
            ax, ay, az, gx, gy, gz = struct.unpack_from(">6h", raw, i + 1)
            if ax == -32768 or gx == -32768:              # invalid sample marker
                continue
            a, g = self.ACC_LSB_PER_G, self.GYRO_LSB_PER_DPS
            out.append((ax / a, ay / a, az / a, gx / g, gy / g, gz / g))
        return out

    def close(self):
        self.spi.close()


DRIVERS = {"icm42688": ICM42688}


# ============================================================ fusion
def parse_axis_map(spec):
    """["x", "-y", "z"] -> [(0, 1), (1, -1), (2, 1)]"""
    out = []
    for s in spec:
        s = s.strip().lower()
        sign = -1 if s.startswith("-") else 1
        out.append(("xyz".index(s.lstrip("+-")), sign))
    return out


class Fusion:
    """Complementary filter for lean (roll) and pitch, in the bike frame:
    X forward, Y left, Z up. roll > 0 = leaning right, pitch > 0 = nose up.

    In a turn the accelerometer reads ~0° lean (gravity + centripetal add up along
    the bike's own vertical axis), so when moving we correct the gyro with the
    kinematic lean atan(v·ω/g) instead of gravity."""

    def __init__(self, odr_hz: int, alpha: float, axis_map):
        self.dt = 1.0 / odr_hz
        self.alpha = alpha
        self.map = parse_axis_map(axis_map)
        self.bias = [0.0, 0.0, 0.0]
        self.roll = self.pitch = 0.0
        self._reset_window()

    def to_bike(self, v3):
        return [v3[i] * s for i, s in self.map]

    def calibrate(self, samples):
        if not samples:
            return
        n = len(samples)
        acc = [sum(self.to_bike(s[:3])[k] for s in samples) / n for k in range(3)]
        self.bias = [sum(self.to_bike(s[3:])[k] for s in samples) / n for k in range(3)]
        self.roll = math.degrees(math.atan2(acc[1], acc[2]))
        self.pitch = math.degrees(math.atan2(acc[0], math.hypot(acc[1], acc[2])))
        log.info("gyro bias %s °/s, start roll %.1f° pitch %.1f°",
                 [round(b, 2) for b in self.bias], self.roll, self.pitch)

    def _reset_window(self):
        self.n = 0
        self.sum = [0.0, 0.0, 0.0, 0.0]          # ax, ay, az, yaw
        self.ax_min = self.az_min = 1e9
        self.ax_max = self.az_max = -1e9

    def update(self, sample, speed_ms: float):
        a = self.to_bike(sample[:3])
        g = [v - b for v, b in zip(self.to_bike(sample[3:]), self.bias)]
        rr = math.radians(self.roll)
        yaw_rate = g[1] * math.sin(rr) + g[2] * math.cos(rr)          # °/s about world vertical
        pitch_rate = -g[1] * math.cos(rr) + g[2] * math.sin(rr)       # °/s nose up
        if speed_ms > 2.0:
            roll_ref = math.degrees(math.atan2(-speed_ms * math.radians(yaw_rate), G))
        else:
            roll_ref = math.degrees(math.atan2(a[1], a[2]))
        pitch_ref = math.degrees(math.atan2(a[0], math.hypot(a[1], a[2])))
        k = self.alpha
        self.roll = k * (self.roll + g[0] * self.dt) + (1 - k) * roll_ref
        self.pitch = k * (self.pitch + pitch_rate * self.dt) + (1 - k) * pitch_ref
        self.n += 1
        for i, v in enumerate((a[0], a[1], a[2], yaw_rate)):
            self.sum[i] += v
        self.ax_min, self.ax_max = min(self.ax_min, a[0]), max(self.ax_max, a[0])
        self.az_min, self.az_max = min(self.az_min, a[2]), max(self.az_max, a[2])

    def packet(self):
        if self.n == 0:
            return None
        k = 1.0 / self.n
        p = {"imu_ok": 1, "roll": round(self.roll, 1), "pitch": round(self.pitch, 1),
             "yaw_rate": round(self.sum[3] * k, 1),
             "ax": round(self.sum[0] * k, 3), "ay": round(self.sum[1] * k, 3),
             "az": round(self.sum[2] * k, 3),
             "ax_min": round(self.ax_min, 3), "ax_max": round(self.ax_max, 3),
             "az_min": round(self.az_min, 3), "az_max": round(self.az_max, 3)}
        self._reset_window()
        return p


# ============================================================ thread
def imu_thread(cfg: dict, push, shared, status: dict, stop):
    """Reads the IMU every 20 ms and pushes one fused packet (50 Hz)."""
    period = 0.02
    while not stop.is_set():
        dev = None
        try:
            dev = DRIVERS[cfg["driver"]](cfg["spi_bus"], cfg["spi_cs"],
                                         cfg["spi_speed_hz"], cfg["odr_hz"])
            dev.init()
            fusion = Fusion(cfg["odr_hz"], cfg["filter_alpha"], cfg["axis_map"])
            status["imu"] = "calibrating (keep the bike still)"
            calib, t_end = [], time.monotonic() + 2.0
            while time.monotonic() < t_end and not stop.is_set():
                calib += dev.read_fifo()
                time.sleep(period)
            fusion.calibrate(calib)
            status["imu"] = "ok"
            nxt = time.monotonic()
            while not stop.is_set():
                now = time.monotonic()
                speed = shared.speed(now)
                for s in dev.read_fifo():
                    fusion.update(s, speed)
                pkt = fusion.packet()
                if pkt:
                    push(pkt)
                nxt += period
                time.sleep(max(0.0, nxt - time.monotonic()))
        except Exception as e:
            status["imu"] = f"error: {e}"
            log.warning("IMU: %s (retrying in 5 s)", e)
            time.sleep(5)
        finally:
            if dev:
                dev.close()
