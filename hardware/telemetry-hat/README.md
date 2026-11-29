# Bike telemetry HAT

A small Raspberry Pi HAT that carries the **TDK ICM-20948** 9-axis IMU (lean angle, jolts, braking).
GPS and 4G come from a **Waveshare SIM7600E-H 4G HAT** stacked on top of it, connected to the Pi by USB,
with its GPS set to 10 updates per second (`AT+CGPSNMEARATE=1`).

| File | |
|---|---|
| `out/bike-telemetry-hat-schematic.pdf` | The schematic, 2 sheets: stacking header and power; IMU and level shifter |
| `out/sheet1_power_header.png`, `out/sheet2_imu_levelshifter.png` | The same sheets as pictures |
| `out/bike-telemetry-hat-bom.csv` | Bill of materials (Digi-Key BOM Manager format) |
| `draw_schematic.py` | Draws the sheets above. Its git history also has the first version (tag `hat-v1`), which had a third sheet with a u-blox NEO-M9N GPS |

**Redraw the sheets** after changing the script:

```bash
pip install schemdraw matplotlib
python3 draw_schematic.py     # writes out/
```

## Main design points

- The ICM-20948 runs at **1.8 V** (its I/O supply must be 1.71–1.95 V), from its own AP2112K-1.8 regulator.
  A **TXB0108** level shifter connects it to the Pi's 3.3 V pins.
- **SPI0** (pins 19, 21, 23, 24), with the IMU's INT1 on **GPIO25** (pin 22).
- **J1 is a 2×20 stacking header**, so the SIM7600 HAT plugs in on top. The SIM7600 HAT uses 5 V, GND, the
  UART (pins 8, 10) and, if jumpered, GPIO4 and GPIO6; this HAT shares none of them.
- The IMU's centre pad is **left unsoldered** (datasheet section 4.4).
- Mount the LTE and GPS antennas apart, about 20 cm or more.

The full layout guide is a Claude doc:
[Bike Telemetry HAT — schematic and layout guide](https://claude.ai/artifact/Piz1bNAHKrmwg3JDRJEf18).
It has the netlist, Fusion layout rules, assembly order, bring-up checklist and GPS comparison.
