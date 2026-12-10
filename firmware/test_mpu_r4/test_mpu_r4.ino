/*
 * Smart Escape Room - test della basetta MPU9250/6500 da sola su Arduino Uno R4 WiFi
 *
 * Serve a provare la basetta fuori da N1: trova l'indirizzo, legge il WHO_AM_I,
 * dice se c'è il magnetometro e stampa l'accelerometro con lo stesso "up"/"down"
 * usato dal gioco. Ogni 3 secondi, se il sensore non c'è, rifà la scansione:
 * si possono spostare i fili (per esempio AD0) senza ricaricare lo sketch.
 *
 * -------- COLLEGAMENTI (Uno R4 WiFi) --------
 *  VCC   -> 3.3V          (non al 5V)
 *  GND   -> GND
 *  SCL   -> SCL (pin in alto a sinistra, vicino ad AREF)
 *  SDA   -> SDA
 *  NCS   -> 3.3V          (tiene il chip in modalità I2C)
 *  AD0   -> libero = 0x68, a 3.3V = 0x69   (serve anche a provare che AD0 funziona)
 *  EDA, ECL, INT, FSYNC non collegati
 *
 * Se non trova nulla, provate il connettore Qwiic dell'R4 (lavora a 3,3 V):
 * mettete USE_QWIIC a true e collegate la basetta al connettore Qwiic.
 *
 * Monitor seriale a 115200 baud. Inviate 'r' per rifare la scansione.
 */

#include <Wire.h>

#define USE_QWIIC false
#if USE_QWIIC
  #define BUS Wire1
#else
  #define BUS Wire
#endif

#define REG_CONFIG        0x1A
#define REG_ACCEL_CONFIG  0x1C
#define REG_ACCEL_CONFIG2 0x1D
#define REG_INT_PIN_CFG   0x37
#define REG_ACCEL_XOUT_H  0x3B
#define REG_USER_CTRL     0x6A
#define REG_PWR_MGMT_1    0x6B
#define REG_WHO_AM_I      0x75
#define AK_ADDR           0x0C   // magnetometro AK8963 (solo sugli MPU9250 veri)

const float THRESHOLD_G = 0.6;   // come threshold_g nel config dell'edge

uint8_t addr = 0;     // indirizzo trovato (0 = nessuno)
uint8_t who  = 0;
bool    ready = false;
unsigned long lastScan = 0, lastPrint = 0;

// ---------- I2C ----------
bool ping(uint8_t a) {
  BUS.beginTransmission(a);
  return BUS.endTransmission() == 0;
}

bool writeReg(uint8_t a, uint8_t reg, uint8_t val) {
  BUS.beginTransmission(a);
  BUS.write(reg); BUS.write(val);
  return BUS.endTransmission() == 0;
}

bool readRegs(uint8_t a, uint8_t reg, uint8_t *buf, uint8_t n) {
  BUS.beginTransmission(a);
  BUS.write(reg);
  if (BUS.endTransmission(false) != 0) return false;
  if (BUS.requestFrom(a, n) != n) return false;
  for (uint8_t i = 0; i < n; i++) buf[i] = BUS.read();
  return true;
}

const char *chipName(uint8_t w) {
  switch (w) {
    case 0x68: return "MPU6050 (GY-521)";
    case 0x70: return "MPU6500";
    case 0x71: return "MPU9250";
    case 0x72: return "clone compatibile MPU6500";
    case 0x73: return "MPU9255";
    case 0x00: case 0xFF: return "nessuna risposta";
    default:   return "chip sconosciuto";
  }
}

// ---------- ricerca e inizializzazione ----------
void scanAndInit() {
  Serial.println(F("\n----------------------------------------"));
  Serial.print(F("Scansione I2C:"));
  int found = 0;
  addr = 0;
  for (uint8_t a = 1; a < 127; a++) {
    if (ping(a)) {
      Serial.print(F(" 0x")); if (a < 16) Serial.print('0'); Serial.print(a, HEX);
      found++;
      if ((a == 0x68 || a == 0x69) && addr == 0) addr = a;
    }
  }
  if (!found) Serial.print(F(" nessun dispositivo"));
  Serial.println();
  if (found > 3) Serial.println(F("Troppi indirizzi: bus disturbato (SDA/SCL invertiti, GND, fili)."));

  ready = false;
  if (!addr) {
    Serial.println(F("Sensore non trovato a 0x68/0x69: controllate VCC->3.3V, GND, SDA, SCL e NCS->3.3V."));
    return;
  }
  Serial.print(F("Sensore a 0x")); Serial.print(addr, HEX);
  Serial.println(addr == 0x69 ? F(" -> AD0 è a 3,3 V") : F(" -> AD0 è basso o scollegato"));

  writeReg(addr, REG_PWR_MGMT_1, 0x80);   // reset
  delay(100);
  writeReg(addr, REG_PWR_MGMT_1, 0x01);   // sveglia, clock dal giroscopio
  delay(10);
  who = 0xFF;
  readRegs(addr, REG_WHO_AM_I, &who, 1);
  Serial.print(F("WHO_AM_I = 0x")); Serial.print(who, HEX);
  Serial.print(F(" -> ")); Serial.println(chipName(who));
  if (who == 0x00 || who == 0xFF) return;

  writeReg(addr, REG_ACCEL_CONFIG, 0x00);  // ±2 g
  writeReg(addr, REG_CONFIG, 0x03);        // filtro ~44 Hz
  if (who != 0x68) writeReg(addr, REG_ACCEL_CONFIG2, 0x03);

  // magnetometro: si rende visibile sul bus e si chiede la sua identità
  writeReg(addr, REG_USER_CTRL, 0x00);
  writeReg(addr, REG_INT_PIN_CFG, 0x02);   // bypass
  delay(10);
  uint8_t wia = 0;
  bool mag = readRegs(AK_ADDR, 0x00, &wia, 1) && wia == 0x48;
  Serial.println(mag ? F("Magnetometro AK8963: presente")
                     : F("Magnetometro: assente (normale sui cloni; per E3 non serve)"));
  ready = true;
  Serial.println(F("Girate la basetta: chip verso l'alto = up, capovolta = down."));
}

// ---------- setup e loop ----------
void setup() {
  Serial.begin(115200);
  while (!Serial && millis() < 3000) {}
  Serial.println(F("\n=== Test MPU9250/6500 su Uno R4 WiFi ==="));
  Serial.println(USE_QWIIC ? F("Bus: connettore Qwiic (Wire1)") : F("Bus: pin SDA/SCL (Wire)"));
  BUS.begin();
  BUS.setClock(100000);
  scanAndInit();
  lastScan = millis();
}

void loop() {
  unsigned long now = millis();

  if (Serial.available()) {
    char c = Serial.read();
    if (c == 'r' || c == 'R') { scanAndInit(); lastScan = now; }
  }
  if (!ready && now - lastScan > 3000) { lastScan = now; scanAndInit(); }
  if (!ready || now - lastPrint < 300) return;
  lastPrint = now;

  uint8_t b[6];
  if (!readRegs(addr, REG_ACCEL_XOUT_H, b, 6)) {
    Serial.println(F("Lettura FALLITA: il sensore non risponde più"));
    ready = false;
    return;
  }
  float ax = (int16_t)((b[0] << 8) | b[1]) / 16384.0;
  float ay = (int16_t)((b[2] << 8) | b[3]) / 16384.0;
  float az = (int16_t)((b[4] << 8) | b[5]) / 16384.0;
  float norm = sqrt(ax * ax + ay * ay + az * az);
  const char *st = az > THRESHOLD_G ? "up" : (az < -THRESHOLD_G ? "down" : "--");

  Serial.print(F("[0x")); Serial.print(addr, HEX); Serial.print(F("] "));
  Serial.print(F("x=")); Serial.print(ax, 2);
  Serial.print(F(" y=")); Serial.print(ay, 2);
  Serial.print(F(" z=")); Serial.print(az, 2);
  Serial.print(F(" |a|=")); Serial.print(norm, 2);
  Serial.print(F("  ")); Serial.println(st);
}
