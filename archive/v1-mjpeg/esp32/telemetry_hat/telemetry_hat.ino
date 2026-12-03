/*
 * telemetry_hat.ino — ESP32 firmware for the bike telemetry HAT
 *
 * Job: the timing-critical part.
 *   - Samples the IMU at 200 Hz with a fixed clock (MPU-6050 / MPU-6500 / MPU-9250 register set)
 *   - Fuses gyro + accel (+ GPS speed) into lean (roll) and pitch angles
 *   - Tracks min/max acceleration between packets so no bump is missed
 *   - Parses GPS NMEA (any module; optional u-blox 10 Hz setup)
 *   - Sends one JSON line to the Raspberry Pi every 20 ms (50 Hz) over UART
 *
 * Library needed: TinyGPSPlus (Arduino Library Manager → "TinyGPSPlus" by Mikal Hart)
 *
 * Bike frame used everywhere:  X = forward, Y = left, Z = up
 *   roll  > 0  = leaning RIGHT        pitch > 0 = nose UP
 *   ax    < 0  = braking              az ≈ +1 g at rest
 */

#include <Arduino.h>
#include <Wire.h>
#include <TinyGPSPlus.h>

// ===================== PINS — edit to match your PCB =====================
#define GPS_RX_PIN   16      // ESP32 RX  <- GPS TX
#define GPS_TX_PIN   17      // ESP32 TX  -> GPS RX
#define GPS_BAUD     9600    // factory baud of most GPS modules
#define UBLOX_SETUP  1       // 1 = switch a u-blox M6/M7/M8 to 115200 baud + 10 Hz at boot

#define PI_RX_PIN    26      // ESP32 RX  <- Pi TXD (GPIO14, header pin 8)
#define PI_TX_PIN    27      // ESP32 TX  -> Pi RXD (GPIO15, header pin 10)
#define PI_BAUD      460800

#define IMU_SDA      21
#define IMU_SCL      22
#define IMU_ADDR     0x68    // 0x69 if AD0 is pulled high

// ===================== TUNING =====================
#define SAMPLE_HZ    200
#define SEND_HZ      50
#define ALPHA        0.995f  // complementary filter: weight of the gyro (time constant ≈ 1 s)
#define LEAN_SPEED_MS 2.0f   // above this speed, lean reference comes from speed × yaw rate

// If the IMU chip is rotated on your PCB (or the Pi is mounted sideways on the bike),
// remap the axes here so that: at rest az ≈ +1 g, accelerating forward gives ax > 0,
// leaning right gives ay > 0.   Example for a chip rotated 90°:  o[0] = r[1]; o[1] = -r[0];
static inline void toBikeFrame(const float r[3], float o[3]) {
  o[0] = r[0];
  o[1] = r[1];
  o[2] = r[2];
}

// =========================================================================

HardwareSerial gpsSerial(2);
HardwareSerial piSerial(1);
TinyGPSPlus gps;

static const float ACC_LSB  = 4096.0f;   // ±8 g range (big potholes exceed 4 g on the frame)
static const float GYRO_LSB = 65.5f;     // ±500 °/s range
static const float G = 9.80665f;

float gyroBias[3] = {0, 0, 0};
float roll = 0, pitch = 0;               // degrees
float lastYawRate = 0;                   // °/s, world vertical axis, CCW positive
float gpsSpeedMs = 0;
uint32_t gpsSpeedAt = 0;

// per-packet accumulators
uint16_t nSamples = 0;
float sumAx, sumAy, sumAz, sumYaw;
float axMin, axMax, azMin, azMax;
uint32_t lastGpsSent = 0;
bool imuOk = false;

// ----------------------------- IMU -----------------------------
void imuWrite(uint8_t reg, uint8_t val) {
  Wire.beginTransmission(IMU_ADDR);
  Wire.write(reg);
  Wire.write(val);
  Wire.endTransmission();
}

bool imuRead(float acc[3], float gyr[3]) {
  Wire.beginTransmission(IMU_ADDR);
  Wire.write(0x3B);
  if (Wire.endTransmission(false) != 0) return false;
  if (Wire.requestFrom((uint8_t)IMU_ADDR, (uint8_t)14) != 14) return false;
  uint8_t b[14];
  for (int i = 0; i < 14; i++) b[i] = Wire.read();   // read bytes one by one (order matters)
  int16_t v[7];
  for (int i = 0; i < 7; i++) v[i] = (int16_t)((b[2 * i] << 8) | b[2 * i + 1]);
  float ra[3] = { v[0] / ACC_LSB, v[1] / ACC_LSB, v[2] / ACC_LSB };
  float rg[3] = { v[4] / GYRO_LSB, v[5] / GYRO_LSB, v[6] / GYRO_LSB };   // v[3] = temperature
  toBikeFrame(ra, acc);
  toBikeFrame(rg, gyr);
  return true;
}

bool imuInit() {
  Wire.begin(IMU_SDA, IMU_SCL, 400000);
  imuWrite(0x6B, 0x80);  delay(100);   // reset
  imuWrite(0x6B, 0x01);  delay(50);    // wake up, clock = gyro PLL
  imuWrite(0x1A, 0x03);                // DLPF ≈ 44 Hz (removes engine/road buzz)
  imuWrite(0x19, 0x04);                // sample rate 1 kHz / (1+4) = 200 Hz
  imuWrite(0x1B, 0x08);                // gyro  ±500 °/s
  imuWrite(0x1C, 0x10);                // accel ±8 g
  float a[3], g[3];
  return imuRead(a, g);
}

// Keep the bike still for ~2 s after power-up
void calibrateGyro() {
  const int N = 400;
  float s[3] = {0, 0, 0}, a[3], g[3], sa[3] = {0, 0, 0};
  int ok = 0;
  for (int i = 0; i < N; i++) {
    if (imuRead(a, g)) {
      for (int k = 0; k < 3; k++) { s[k] += g[k]; sa[k] += a[k]; }
      ok++;
    }
    delay(5);
  }
  if (!ok) return;
  for (int k = 0; k < 3; k++) { gyroBias[k] = s[k] / ok; sa[k] /= ok; }
  roll  = atan2f(sa[1], sa[2]) * RAD_TO_DEG;
  pitch = atan2f(sa[0], sqrtf(sa[1] * sa[1] + sa[2] * sa[2])) * RAD_TO_DEG;
}

void resetWindow() {
  nSamples = 0;
  sumAx = sumAy = sumAz = sumYaw = 0;
  axMin = azMin = 1e9f;
  axMax = azMax = -1e9f;
}

void sampleImu(float dt) {
  float a[3], g[3];
  if (!imuRead(a, g)) { imuOk = false; return; }
  imuOk = true;
  for (int k = 0; k < 3; k++) g[k] -= gyroBias[k];

  float rr = roll * DEG_TO_RAD;
  // Rotation rates about the world axes (approximation, ignores pitch)
  float yawRate   = g[1] * sinf(rr) + g[2] * cosf(rr);        // °/s, CCW from above
  float pitchRate = -g[1] * cosf(rr) + g[2] * sinf(rr);       // °/s, nose up

  // Lean reference. In a turn the accelerometer "sees" ~0° lean (centripetal and gravity
  // add up along the bike's own vertical axis), so when moving use the kinematic lean
  // atan(v·ω / g) instead; when stopped/slow use gravity.
  float rollRef;
  bool gpsFresh = (millis() - gpsSpeedAt) < 2000;
  if (gpsFresh && gpsSpeedMs > LEAN_SPEED_MS)
    rollRef = atan2f(-gpsSpeedMs * yawRate * DEG_TO_RAD, G) * RAD_TO_DEG;
  else
    rollRef = atan2f(a[1], a[2]) * RAD_TO_DEG;
  float pitchRef = atan2f(a[0], sqrtf(a[1] * a[1] + a[2] * a[2])) * RAD_TO_DEG;

  roll  = ALPHA * (roll  + g[0] * dt)      + (1.0f - ALPHA) * rollRef;
  pitch = ALPHA * (pitch + pitchRate * dt) + (1.0f - ALPHA) * pitchRef;

  sumAx += a[0]; sumAy += a[1]; sumAz += a[2]; sumYaw += yawRate;
  axMin = min(axMin, a[0]); axMax = max(axMax, a[0]);
  azMin = min(azMin, a[2]); azMax = max(azMax, a[2]);
  nSamples++;
}

// ----------------------------- GPS -----------------------------
void ubxSend(uint8_t cls, uint8_t id, const uint8_t *p, uint16_t len) {
  uint8_t ckA = 0, ckB = 0;
  uint8_t hdr[4] = { cls, id, (uint8_t)(len & 0xFF), (uint8_t)(len >> 8) };
  gpsSerial.write(0xB5); gpsSerial.write(0x62);
  for (int i = 0; i < 4; i++)   { gpsSerial.write(hdr[i]); ckA += hdr[i]; ckB += ckA; }
  for (int i = 0; i < len; i++) { gpsSerial.write(p[i]);   ckA += p[i];   ckB += ckA; }
  gpsSerial.write(ckA); gpsSerial.write(ckB);
  gpsSerial.flush();
}

void ubloxSetup() {
  // CFG-PRT: UART1, 8N1, 115200, in = UBX+NMEA, out = NMEA
  const uint8_t prt[20] = { 0x01, 0x00, 0x00, 0x00, 0xD0, 0x08, 0x00, 0x00,
                            0x00, 0xC2, 0x01, 0x00, 0x03, 0x00, 0x02, 0x00,
                            0x00, 0x00, 0x00, 0x00 };
  // CFG-RATE: 100 ms measurement period (10 Hz), navRate 1, GPS time
  const uint8_t rate[6] = { 0x64, 0x00, 0x01, 0x00, 0x01, 0x00 };

  // The module may still be at 9600 (cold) or already at 115200 (kept by backup battery)
  gpsSerial.updateBaudRate(GPS_BAUD); delay(50);
  ubxSend(0x06, 0x00, prt, sizeof prt); delay(150);
  gpsSerial.updateBaudRate(115200);    delay(50);
  ubxSend(0x06, 0x00, prt, sizeof prt); delay(150);
  ubxSend(0x06, 0x08, rate, sizeof rate); delay(50);
}

// ----------------------------- PACKET -----------------------------
void sendPacket() {
  char buf[420];
  int n;
  if (nSamples == 0) {
    n = snprintf(buf, sizeof buf, "{\"t\":%lu,\"imu_ok\":0", (unsigned long)millis());
  } else {
    float k = 1.0f / nSamples;
    n = snprintf(buf, sizeof buf,
      "{\"t\":%lu,\"imu_ok\":1,\"roll\":%.1f,\"pitch\":%.1f,\"yaw_rate\":%.1f,"
      "\"ax\":%.3f,\"ay\":%.3f,\"az\":%.3f,"
      "\"ax_min\":%.3f,\"ax_max\":%.3f,\"az_min\":%.3f,\"az_max\":%.3f",
      (unsigned long)millis(), roll, pitch, sumYaw * k,
      sumAx * k, sumAy * k, sumAz * k, axMin, axMax, azMin, azMax);
  }

  bool newFix = gps.location.isUpdated() || gps.speed.isUpdated();
  if (newFix || millis() - lastGpsSent > 1000) {
    bool fix = gps.location.isValid() && gps.location.age() < 2000;
    n += snprintf(buf + n, sizeof buf - n,
      ",\"gps\":{\"fix\":%d,\"lat\":%.7f,\"lon\":%.7f,\"speed\":%.1f,\"course\":%.1f,"
      "\"alt\":%.1f,\"sats\":%lu,\"hdop\":%.1f}",
      fix ? 1 : 0,
      fix ? gps.location.lat() : 0.0, fix ? gps.location.lng() : 0.0,
      gps.speed.kmph(), gps.course.deg(), gps.altitude.meters(),
      (unsigned long)gps.satellites.value(), gps.hdop.hdop());
    lastGpsSent = millis();
  }
  n += snprintf(buf + n, sizeof buf - n, "}\n");
  piSerial.write((const uint8_t *)buf, n);
  resetWindow();
}

// ----------------------------- MAIN -----------------------------
void setup() {
  Serial.begin(115200);                                          // USB debug
  piSerial.begin(PI_BAUD, SERIAL_8N1, PI_RX_PIN, PI_TX_PIN);
  gpsSerial.begin(GPS_BAUD, SERIAL_8N1, GPS_RX_PIN, GPS_TX_PIN);
  gpsSerial.setRxBufferSize(1024);
#if UBLOX_SETUP
  ubloxSetup();
#endif
  if (imuInit()) {
    Serial.println("IMU ok, calibrating gyro — keep the bike still");
    calibrateGyro();
  } else {
    Serial.println("IMU NOT FOUND — check wiring / IMU_ADDR");
  }
  resetWindow();
}

void loop() {
  static uint32_t nextSample = micros();
  static uint32_t lastSample = micros();
  static uint8_t sinceSend = 0;

  uint32_t now = micros();
  if ((int32_t)(now - nextSample) >= 0) {
    nextSample += 1000000UL / SAMPLE_HZ;
    if ((int32_t)(now - nextSample) > 50000) nextSample = now;    // fell far behind: resync
    float dt = (now - lastSample) * 1e-6f;
    lastSample = now;
    if (dt > 0.05f) dt = 1.0f / SAMPLE_HZ;
    sampleImu(dt);
    if (++sinceSend >= SAMPLE_HZ / SEND_HZ) { sinceSend = 0; sendPacket(); }
  }

  while (gpsSerial.available()) gps.encode(gpsSerial.read());
  if (gps.speed.isValid() && gps.speed.age() < 2000) {
    gpsSpeedMs = gps.speed.mps();
    gpsSpeedAt = millis() - gps.speed.age();
  }
}
