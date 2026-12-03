"""
GPS over UART (NMEA). Works with any GPS module; u-blox modules can be switched
to 10 Hz at start-up.

Wiring:  GPS TX -> Pi GPIO15 (RXD, pin 10) · GPS RX -> Pi GPIO14 (TXD, pin 8)
         PPS -> GPIO18 (pin 12), for precise time later (chrony; see README)
UART:    install.sh enables /dev/serial0 and disables Bluetooth + the serial console.
"""
from __future__ import annotations

import logging
import time

log = logging.getLogger("gps")


# ============================================================ NMEA parsing
def nmea_ok(line: str) -> bool:
    if not line.startswith("$") or "*" not in line:
        return False
    body, _, cks = line[1:].partition("*")
    c = 0
    for ch in body:
        c ^= ord(ch)
    try:
        return c == int(cks[:2], 16)
    except ValueError:
        return False


def _coord(value: str, hemi: str) -> float | None:
    if not value:
        return None
    dot = value.index(".")
    deg = float(value[:dot - 2])
    minutes = float(value[dot - 2:])
    v = deg + minutes / 60.0
    return -v if hemi in ("S", "W") else v


class NmeaState:
    """Combines RMC (position, speed, course) and GGA (fix, sats, hdop, altitude)."""

    def __init__(self):
        self.d = {"fix": 0, "lat": 0.0, "lon": 0.0, "speed": 0.0, "course": 0.0,
                  "alt": 0.0, "sats": 0, "hdop": 99.0}

    def feed(self, line: str):
        """Returns a gps dict when an RMC sentence completes an update, else None."""
        if not nmea_ok(line):
            return None
        f = line[1:].split("*")[0].split(",")
        kind = f[0][2:]                                   # GPRMC, GNRMC... -> RMC
        try:
            if kind == "GGA" and len(f) > 9:
                self.d["sats"] = int(f[7] or 0)
                self.d["hdop"] = float(f[8] or 99)
                self.d["alt"] = float(f[9] or 0)
                if int(f[6] or 0) == 0:
                    self.d["fix"] = 0
            elif kind == "RMC" and len(f) > 8:
                valid = f[2] == "A"
                self.d["fix"] = 1 if valid else 0
                if valid:
                    self.d["lat"] = round(_coord(f[3], f[4]), 7)
                    self.d["lon"] = round(_coord(f[5], f[6]), 7)
                    self.d["speed"] = round(float(f[7] or 0) * 1.852, 1)   # knots -> km/h
                    if f[8]:
                        self.d["course"] = float(f[8])
                return dict(self.d)
        except (ValueError, IndexError):
            return None
        return None


# ============================================================ u-blox setup
def _ubx(cls: int, msg_id: int, payload: bytes) -> bytes:
    body = bytes([cls, msg_id, len(payload) & 0xFF, len(payload) >> 8]) + payload
    a = b = 0
    for byte in body:
        a = (a + byte) & 0xFF
        b = (b + a) & 0xFF
    return b"\xb5\x62" + body + bytes([a, b])


def ublox_fast(ser_factory, baud: int):
    """Switch a u-blox M6/M7/M8/M9 to 115200 baud and 10 Hz. Returns the new baud."""
    prt = bytes([0x01, 0x00, 0x00, 0x00, 0xD0, 0x08, 0x00, 0x00,   # UART1, 8N1
                 0x00, 0xC2, 0x01, 0x00,                            # 115200
                 0x03, 0x00, 0x02, 0x00, 0x00, 0x00, 0x00, 0x00])   # in UBX+NMEA, out NMEA
    rate = bytes([0x64, 0x00, 0x01, 0x00, 0x01, 0x00])               # 100 ms, GPS time
    for b in {baud, 115200}:              # the module may already run at 115200
        with ser_factory(b) as s:
            s.write(_ubx(0x06, 0x00, prt))
            s.flush()
            time.sleep(0.2)
    with ser_factory(115200) as s:
        s.write(_ubx(0x06, 0x08, rate))
        s.flush()
    return 115200


# ============================================================ thread
def gps_thread(cfg: dict, push, shared, status: dict, stop):
    import serial  # apt: python3-serial
    factory = lambda b: serial.Serial(cfg["port"], b, timeout=1)
    baud = cfg["baud"]
    while not stop.is_set():
        try:
            if cfg.get("ublox_setup"):
                baud = ublox_fast(factory, cfg["baud"])
            nmea = NmeaState()
            with factory(baud) as ser:
                status["gps"] = f"open {cfg['port']} @ {baud}"
                last_any = time.monotonic()
                while not stop.is_set():
                    raw = ser.readline()
                    if not raw:
                        if time.monotonic() - last_any > 5:
                            status["gps"] = "no data from GPS (check wiring / baud)"
                        continue
                    last_any = time.monotonic()
                    d = nmea.feed(raw.decode("ascii", "replace").strip())
                    if d:
                        status["gps"] = f"ok, fix={d['fix']}, sats={d['sats']}"
                        if d["fix"]:
                            shared.set_speed(d["speed"] / 3.6, time.monotonic())
                        push({"gps": d})
        except Exception as e:
            status["gps"] = f"error: {e}"
            log.warning("GPS: %s (retrying in 5 s)", e)
            time.sleep(5)
