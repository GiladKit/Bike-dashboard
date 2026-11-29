"""Draws the Bike Telemetry HAT schematic sheets (PNG + one multi-page PDF)."""
import matplotlib
matplotlib.use("Agg")
import schemdraw
import schemdraw.elements as elm
from matplotlib.backends.backend_pdf import PdfPages

schemdraw.use("matplotlib")
import os
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out")
os.makedirs(OUT, exist_ok=True)


def port(at, direction, name, length=1.6, color="#0b5394"):
    """Short wire from a pin ending in an open dot with a net name."""
    ln = elm.Line().at(at).length(length)
    {"left": ln.left, "right": ln.right, "up": ln.up, "down": ln.down}[direction]()
    loc = {"left": "left", "right": "right", "up": "top", "down": "bottom"}[direction]
    elm.Dot(open=True).at(ln.end).label(name, loc=loc, color=color, fontsize=9)
    return ln


def gnd_from(at, direction="down", length=0.6):
    ln = elm.Line().at(at).length(length)
    {"left": ln.left, "right": ln.right, "up": ln.up, "down": ln.down}[direction]()
    elm.Ground().at(ln.end)


def cap_down(at, label):
    elm.Dot().at(at)
    c = elm.Capacitor().at(at).down().length(1.5).label(label, loc="bottom", fontsize=8)
    elm.Ground().at(c.end)


def title(d_xy, text, sub):
    elm.Label().at(d_xy).label(text, fontsize=13, halign="left", valign="top")
    elm.Label().at((d_xy[0], d_xy[1] - 0.8)).label(sub, fontsize=8, halign="left", valign="top", color="#555555")


def finish(d, name, pdf):
    fig = d.draw(show=False)
    fig.fig.set_size_inches(16.5, 11.7)      # A3 landscape
    fig.save(f"{OUT}/{name}.png", dpi=110)
    pdf.savefig(fig.fig)


pdf = PdfPages(f"{OUT}/bike-telemetry-hat-schematic.pdf")

# ================================================================ SHEET 1: header + power
with schemdraw.Drawing(show=False) as d:
    d.config(unit=2, fontsize=9)
    title((-14, 15), "Sheet 1 of 2 - Stacking header and power",
          "Bike Telemetry HAT rev A - IMU only; GPS + 4G come from the SIM7600E-H HAT stacked on top")
    J1 = elm.Ic(pins=[
        elm.IcPin(name="3V3", pin="1", side="right", anchorname="p1"),
        elm.IcPin(name="GPIO10 MOSI", pin="19", side="right", anchorname="p19"),
        elm.IcPin(name="GPIO9 MISO", pin="21", side="right", anchorname="p21"),
        elm.IcPin(name="GPIO25", pin="22", side="right", anchorname="p22"),
        elm.IcPin(name="GPIO11 SCLK", pin="23", side="right", anchorname="p23"),
        elm.IcPin(name="GPIO8 CE0", pin="24", side="right", anchorname="p24"),
        elm.IcPin(name="ID_SD", pin="27", side="right", anchorname="p27"),
        elm.IcPin(name="ID_SC", pin="28", side="right", anchorname="p28"),
        elm.IcPin(name="GND", pin="6,9,14,20,25,30,34,39", side="bottom", anchorname="gnd"),
    ], size=(4.2, 9), pinspacing=0.9, edgepadH=0.6).theta(0).at((-12, 9)).anchor("p1").label(
        "J1  2x20 STACKING header, extra-long pins\nAll 40 pins pass through to the SIM7600 HAT\n(5V, UART 8/10, GPIO4, GPIO6: not used here)",
        loc="top", fontsize=9)
    gnd_from(J1.gnd)
    port(J1.p1, "right", "PI_3V3")
    port(J1.p19, "right", "PI_MOSI")
    port(J1.p21, "right", "PI_MISO")
    port(J1.p22, "right", "PI_INT")
    port(J1.p23, "right", "PI_SCLK")
    port(J1.p24, "right", "PI_CS")
    port(J1.p27, "right", "ID_SD")
    port(J1.p28, "right", "ID_SC")

    # ---- U2 1.8 V LDO from the Pi's 3.3 V
    x1, y1 = 4, 9
    elm.Dot(open=True).at((x1, y1)).label("PI_3V3", loc="left", color="#990000")
    l0 = elm.Line().at((x1, y1)).right().length(1.2)
    cap_down(l0.end, "C1\n10 uF")
    l1 = elm.Line().at(l0.end).right().length(1.8)
    cap_down((l0.end[0] + 1.0, y1), "C4\n1 uF")
    U2 = elm.Ic(pins=[
        elm.IcPin(name="VIN", pin="1", side="left", anchorname="vin"),
        elm.IcPin(name="EN", pin="3", side="left", anchorname="en"),
        elm.IcPin(name="VOUT", pin="5", side="right", anchorname="vout"),
        elm.IcPin(name="NC", pin="4", side="right", anchorname="nc"),
        elm.IcPin(name="GND", pin="2", side="bottom", anchorname="gnd"),
    ], size=(2.6, 2.4), pinspacing=0.9).theta(0).at(l1.end).anchor("vin").label("U2  AP2112K-1.8\nSOT-23-5 (IMU supply)", loc="top", fontsize=8)
    gnd_from(U2.gnd)
    elm.Line().at(U2.en).left().length(0.4)
    elm.Line().toy(y1)
    elm.Dot()
    o = elm.Line().at(U2.vout).right().length(1.2)
    cap_down(o.end, "C5\n1 uF")
    o2 = elm.Line().at(o.end).right().length(1.4)
    elm.Dot(open=True).at(o2.end).label("+1V8", loc="right", color="#990000")

    # ---- power LED
    x3, y3 = 4, 3.5
    elm.Dot(open=True).at((x3, y3)).label("PI_3V3", loc="left", color="#990000")
    r = elm.Resistor().at((x3, y3)).right().length(2.2).label("R1 1k", loc="top", fontsize=8)
    le = elm.LED().at(r.end).right().length(1.8).label("D1 green - POWER", loc="top", fontsize=8)
    gnd_from(le.end, "down", 0.6)

    # ---- optional HAT ID EEPROM
    x2, y2 = 4, -5.0
    U6 = elm.Ic(pins=[
        elm.IcPin(name="A0", pin="1", side="left", anchorname="a0"),
        elm.IcPin(name="A1", pin="2", side="left", anchorname="a1"),
        elm.IcPin(name="A2", pin="3", side="left", anchorname="a2"),
        elm.IcPin(name="VSS", pin="4", side="left", anchorname="vss"),
        elm.IcPin(name="VCC", pin="8", side="right", anchorname="vcc"),
        elm.IcPin(name="WP", pin="7", side="right", anchorname="wp"),
        elm.IcPin(name="SCL", pin="6", side="right", anchorname="scl"),
        elm.IcPin(name="SDA", pin="5", side="right", anchorname="sda"),
    ], size=(2.6, 3.4), pinspacing=0.8).theta(0).at((x2 + 2.5, y2)).anchor("a0").label(
        "U6  CAT24C32WI-GT3 (SOIC-8)\nOPTIONAL HAT ID EEPROM - leave unpopulated while the SIM7600 HAT is stacked", loc="top", fontsize=8)
    for a in ("a0", "a1", "a2", "vss"):
        elm.Line().at(getattr(U6, a)).left().length(0.6)
    elm.Line().at((U6.a0[0] - 0.6, U6.a0[1])).toy(U6.vss)
    gnd_from((U6.a0[0] - 0.6, U6.a0[1]), "down", 0.4)
    port(U6.vcc, "right", "PI_3V3 (C6 100 nF to GND)", length=2.6)
    port(U6.wp, "right", "PI_3V3 via R4 10k (write-protect; TP to GND to program)", length=2.6)
    port(U6.scl, "right", "ID_SC (R3 3.9k pull-up to PI_3V3)", length=2.6)
    port(U6.sda, "right", "ID_SD (R2 3.9k pull-up to PI_3V3)", length=2.6)
    finish(d, "sheet1_power_header", pdf)

# ================================================================ SHEET 2: IMU + level shifter
with schemdraw.Drawing(show=False) as d:
    d.config(unit=2, fontsize=9)
    title((-16, 15), "Sheet 2 of 2 - IMU (ICM-20948) at 1.8 V and level shifter to the Pi (3.3 V)",
          "ICM-20948 VDDIO must be 1.71-1.95 V and inputs <= VDDIO + 0.5 V: never connect IMU pins straight to the Pi")

    U4 = elm.Ic(pins=[
        elm.IcPin(name="A1", pin="1", side="left", anchorname="a1"),
        elm.IcPin(name="A2", pin="3", side="left", anchorname="a2"),
        elm.IcPin(name="A3", pin="4", side="left", anchorname="a3"),
        elm.IcPin(name="A4", pin="5", side="left", anchorname="a4"),
        elm.IcPin(name="A5", pin="6", side="left", anchorname="a5"),
        elm.IcPin(name="A6", pin="7", side="left", anchorname="a6"),
        elm.IcPin(name="A7", pin="8", side="left", anchorname="a7"),
        elm.IcPin(name="A8", pin="9", side="left", anchorname="a8"),
        elm.IcPin(name="B1", pin="20", side="right", anchorname="b1"),
        elm.IcPin(name="B2", pin="18", side="right", anchorname="b2"),
        elm.IcPin(name="B3", pin="17", side="right", anchorname="b3"),
        elm.IcPin(name="B4", pin="16", side="right", anchorname="b4"),
        elm.IcPin(name="B5", pin="15", side="right", anchorname="b5"),
        elm.IcPin(name="B6", pin="14", side="right", anchorname="b6"),
        elm.IcPin(name="B7", pin="13", side="right", anchorname="b7"),
        elm.IcPin(name="B8", pin="12", side="right", anchorname="b8"),
        elm.IcPin(name="VCCA", pin="2", side="top", anchorname="vcca", slot="1/3"),
        elm.IcPin(name="VCCB", pin="19", side="top", anchorname="vccb", slot="3/3"),
        elm.IcPin(name="OE", pin="10", side="bottom", anchorname="oe", slot="1/3"),
        elm.IcPin(name="GND", pin="11", side="bottom", anchorname="gnd", slot="3/3"),
    ], size=(5.0, 8.4), pinspacing=1.0).theta(0).at((6, 6)).anchor("a1").label(
        "U4  TXB0108PWR (TSSOP-20)\nA side = 1.8 V    B side = 3.3 V", loc="top", fontsize=8, ofst=(0, 1.2))
    for b, net in (("b1", "PI_SCLK"), ("b2", "PI_MOSI"), ("b3", "PI_MISO"), ("b4", "PI_CS"), ("b5", "PI_INT")):
        port(getattr(U4, b), "right", net, length=2.0)
    for b in ("b6", "b7", "b8"):
        gnd_from(getattr(U4, b), "right", 0.6)
    for a in ("a6", "a7", "a8"):
        gnd_from(getattr(U4, a), "left", 0.6)
    v = elm.Line().at(U4.vcca).up().length(0.8)
    elm.Dot(open=True).at(v.end).label("+1V8", loc="top", color="#990000")
    v = elm.Line().at(U4.vccb).up().length(0.8)
    elm.Dot(open=True).at(v.end).label("PI_3V3", loc="top", color="#990000")
    oe = elm.Line().at(U4.oe).down().length(1.0)
    oe2 = elm.Line().at(oe.end).left().length(1.2)
    elm.Dot(open=True).at(oe2.end).label("+1V8 (OE tied to VCCA)", loc="left", color="#990000")
    gnd_from(U4.gnd, "down", 0.8)
    elm.Label().at((4, -6.2)).label("U4: C7 100 nF VCCA-GND and C8 100 nF VCCB-GND, right next to the chip.  Unused channels A6-A8 / B6-B8 tied to GND.", fontsize=8, halign="left", color="#555555")

    # ICM-20948
    U3 = elm.Ic(pins=[
        elm.IcPin(name="VDD", pin="13", side="top", anchorname="vdd", slot="1/5"),
        elm.IcPin(name="VDDIO", pin="8", side="top", anchorname="vddio", slot="3/5"),
        elm.IcPin(name="REGOUT", pin="10", side="top", anchorname="regout", slot="5/5"),
        elm.IcPin(name="SCL/SCLK", pin="23", side="right", anchorname="sclk"),
        elm.IcPin(name="SDA/SDI", pin="24", side="right", anchorname="sdi"),
        elm.IcPin(name="AD0/SDO", pin="9", side="right", anchorname="sdo"),
        elm.IcPin(name="nCS", pin="22", side="right", anchorname="cs"),
        elm.IcPin(name="INT1", pin="12", side="right", anchorname="int1"),
        elm.IcPin(name="FSYNC", pin="11", side="left", anchorname="fsync"),
        elm.IcPin(name="AUX_CL", pin="7", side="left", anchorname="auxcl"),
        elm.IcPin(name="AUX_DA", pin="21", side="left", anchorname="auxda"),
        elm.IcPin(name="RESV", pin="19", side="left", anchorname="resv19"),
        elm.IcPin(name="RESV", pin="20", side="bottom", anchorname="resv20", slot="1/3"),
        elm.IcPin(name="GND", pin="18", side="bottom", anchorname="gnd", slot="3/3"),
    ], size=(7.0, 6.0), pinspacing=1.0).theta(0).at((-6, 6)).anchor("sclk").label(
        "U3  TDK InvenSense ICM-20948\nQFN-24 3x3 mm, 0.4 mm pitch\nDO NOT solder the exposed centre pad\nNC pins 1-6, 14-17: unconnected",
        loc="bottom", fontsize=8, ofst=(0, -1.8))
    # SPI: IMU -> shifter A side
    for ic_a, sh_a, net in (("sclk", "a1", "IMU_SCLK"), ("sdi", "a2", "IMU_SDI"), ("sdo", "a3", "IMU_SDO"),
                            ("cs", "a4", "IMU_nCS"), ("int1", "a5", "IMU_INT1")):
        s, e = getattr(U3, ic_a), getattr(U4, sh_a)
        mid = (s[0] + e[0]) / 2
        elm.Line().at(s).tox(mid)
        elm.Line().toy(e)
        elm.Line().tox(e).label(net, loc="top", fontsize=7, color="#0b5394")
    # nCS pull-up
    csx = U3.cs[0] + 0.9
    elm.Dot().at((csx, U3.cs[1]))
    r = elm.Resistor().at((csx, U3.cs[1])).up().length(1.6).label("R5\n100k", loc="bottom", fontsize=7)
    elm.Dot(open=True).at(r.end).label("+1V8", loc="top", color="#990000")
    # supplies
    for pin, lab in (("vdd", "C9 100 nF"), ("vddio", "C10 100 nF")):
        p = getattr(U3, pin)
        ln = elm.Line().at(p).up().length(1.0)
        elm.Dot(open=True).at(ln.end).label("+1V8", loc="top", color="#990000")
    elm.Label().at((-16, -6.2)).label("U3: C9 100 nF at VDD (pin 13), C10 100 nF at VDDIO (pin 8), C11 1 uF bulk on +1V8 - all within 2 mm of the pins.",
                                       fontsize=8, halign="left", color="#555555")
    rg = elm.Line().at(U3.regout).up().length(0.6)
    c = elm.Capacitor().at(rg.end).right().length(1.6).label("C12 100 nF", loc="top", fontsize=7)
    gnd_from(c.end, "down", 0.4)
    gnd_from(U3.fsync, "left", 0.8)
    elm.Line().at(U3.auxcl).left().length(0.6).label("NC", loc="left", fontsize=7)
    elm.Line().at(U3.auxda).left().length(0.6).label("NC", loc="left", fontsize=7)
    elm.Line().at(U3.resv19).left().length(0.6).label("NC", loc="left", fontsize=7)
    gnd_from(U3.resv20, "down", 0.6)
    gnd_from(U3.gnd, "down", 0.6)
    finish(d, "sheet2_imu_levelshifter", pdf)

pdf.close()
print("done")
