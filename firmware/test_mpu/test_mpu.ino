/*
 * Smart Escape Room - test dei due sensori di E3 sulla NodeMCU di N1
 *
 * Serve a capire perché un modulo non risponde, in particolare la basetta
 * MPU9250/6500 (GY-9250/GY-6500) accanto al GY-521 (MPU6050).
 * Usa gli stessi pin e la stessa velocità I2C del firmware di N1.
 *
 * -------- COLLEGAMENTI (NodeMCU) --------
 *  tutti e due   SDA->D2  SCL->D1  GND->GND
 *  GY-521        VCC->3V3  AD0 libero          -> 0x68
 *  MPU9250/6500  VCC->3V3  AD0->3V3            -> 0x69
 *                NCS->3V3  (se la basetta ha il pin NCS: a GND o scollegato
 *                           il chip può passare in SPI e sparire dal bus I2C)
 *                EDA, ECL, INT, FSYNC non collegati
 *
 * Si può provare anche un modulo alla volta. Lo sketch rifà la scansione ogni
 * 3 secondi, quindi si possono spostare i fili senza ricaricarlo.
 *
 * Monitor seriale a 115200 baud.
 */

#include <Wire.h>

#define PIN_SDA D2
#define PIN_SCL D1

#define REG_CONFIG        0x1A
#define REG_ACCEL_CONFIG  0x1C
#define REG_ACCEL_CONFIG2 0x1D
#define REG_ACCEL_ZOUT_H  0x3F
#define REG_ACCEL_XOUT_H  0x3B
#define REG_PWR_MGMT_1    0x6B
#define REG_WHO_AM_I      0x75

const float THRESHOLD_G = 0.6;   // come mpu threshold_g nel config dell'edge

struct Sensor { uint8_t addr; bool present; bool ready; uint8_t who; };
Sensor sensors[2] = {{0x68, false, false, 0}, {0x69, false, false, 0}};

// ---------- I2C ----------
bool ping(uint8_t addr) {
  Wire.beginTransmission(addr);
  return Wire.endTransmission() == 0;
}

bool writeReg(uint8_t addr, uint8_t reg, uint8_t val) {
  Wire.beginTransmission(addr);
  Wire.write(reg); Wire.write(val);
  return Wire.endTransmission() == 0;
}

bool readRegs(uint8_t addr, uint8_t reg, uint8_t *buf, uint8_t n) {
  Wire.beginTransmission(addr);
  Wire.write(reg);
  if (Wire.endTransmission(false) != 0) return false;
  if (Wire.requestFrom((int)addr, (int)n) != n) return false;
  for (uint8_t i = 0; i < n; i++) buf[i] = Wire.read();
  return true;
}

const char *chipName(uint8_t who) {
  switch (who) {
    case 0x68: return "MPU6050 (GY-521)";
    case 0x70: return "MPU6500";
    case 0x71: return "MPU9250";
    case 0x73: return "MPU9255";
    case 0x72: return "clone compatibile MPU6500 (basette GY-9250/6500)";
    case 0x00: case 0xFF: return "nessuna risposta al WHO_AM_I";
    default:   return "chip sconosciuto";
  }
}

// ---------- 1. linee del bus prima di Wire.begin ----------
void checkLines() {
  pinMode(PIN_SDA, INPUT);   // senza pull-up interno: si vede solo quello dei moduli
  pinMode(PIN_SCL, INPUT);
  delay(5);
  int sda = digitalRead(PIN_SDA), scl = digitalRead(PIN_SCL);
  Serial.printf("Linee a riposo: SDA=%s  SCL=%s\n", sda ? "alta" : "BASSA", scl ? "alta" : "BASSA");
  if (!sda || !scl) {
    Serial.println(F("  -> una linea è bassa: manca il pull-up (nessun modulo alimentato?)"));
    Serial.println(F("     oppure SDA/SCL sono in corto con GND o un modulo tiene bloccato il bus."));
    // sblocco del bus: 9 impulsi di clock liberano un dispositivo rimasto a metà byte
    pinMode(PIN_SCL, OUTPUT);
    for (int i = 0; i < 9; i++) { digitalWrite(PIN_SCL, LOW); delayMicroseconds(5); digitalWrite(PIN_SCL, HIGH); delayMicroseconds(5); }
    pinMode(PIN_SCL, INPUT);
  }
}

// ---------- 2. scansione ----------
void scan() {
  Serial.print(F("Scansione I2C:"));
  int found = 0;
  for (uint8_t a = 1; a < 127; a++) {
    if (ping(a)) { Serial.printf(" 0x%02X", a); found++; }
  }
  if (!found) Serial.print(F(" nessun dispositivo"));
  Serial.println();
}

// ---------- 3. identità e inizializzazione (come nel firmware) ----------
// riceve l'indice e non la struct: l'IDE Arduino mette i prototipi prima delle struct
void initSensor(int i) {
  Sensor &s = sensors[i];
  s.present = ping(s.addr);
  s.ready = false;
  if (!s.present) return;
  writeReg(s.addr, REG_PWR_MGMT_1, 0x80);   // reset del chip
  delay(100);
  writeReg(s.addr, REG_PWR_MGMT_1, 0x01);   // sveglia, clock dal giroscopio (vale per tutti e tre i chip)
  delay(10);
  uint8_t who = 0xFF;
  readRegs(s.addr, REG_WHO_AM_I, &who, 1);
  s.who = who;
  Serial.printf("0x%02X: WHO_AM_I = 0x%02X -> %s\n", s.addr, who, chipName(who));
  if (who == 0x00 || who == 0xFF) return;
  writeReg(s.addr, REG_ACCEL_CONFIG, 0x00); // ±2 g
  writeReg(s.addr, REG_CONFIG, 0x03);       // filtro ~44 Hz (sul 6050 vale anche per l'accelerometro)
  if (who != 0x68) writeReg(s.addr, REG_ACCEL_CONFIG2, 0x03);  // filtro dell'accelerometro su 6500/9250
  s.ready = true;
}

void explainMissing() {
  bool p68 = sensors[0].present, p69 = sensors[1].present;
  if (p68 && p69) return;
  if (!p68 && !p69) {
    Serial.println(F("Nessun sensore: controllate SDA->D2, SCL->D1, VCC->3V3 e GND."));
  } else if (p68 && !p69) {
    Serial.println(F("Manca 0x69. Se sono collegati tutti e due, AD0 del secondo non arriva a 3,3 V"));
    Serial.println(F("(misuratelo col tester sul pin del modulo) oppure il secondo non è alimentato."));
    Serial.println(F("Sulla basetta MPU9250/6500 collegate anche NCS al 3V3."));
  } else {
    Serial.println(F("Manca 0x68: il modulo con AD0 libero non risponde."));
  }
}

// ---------- setup e loop ----------
unsigned long lastScan = 0, lastPrint = 0;

void fullCheck() {
  Serial.println(F("\n----------------------------------------"));
  checkLines();
  Wire.begin(PIN_SDA, PIN_SCL);
  Wire.setClock(100000);                    // come il firmware: più tollerante con i cavi lunghi
  scan();
  for (int i = 0; i < 2; i++) initSensor(i);
  explainMissing();
}

void setup() {
  Serial.begin(115200);
  delay(300);
  Serial.println(F("\n=== Test sensori E3 (GY-521 + MPU9250/6500) ==="));
  fullCheck();
  lastScan = millis();
}

void loop() {
  unsigned long now = millis();
  bool allReady = sensors[0].ready && sensors[1].ready;

  if (!allReady && now - lastScan > 3000) {  // qualcosa manca: si ricontrolla tutto
    lastScan = now;
    fullCheck();
  }

  if (now - lastPrint < 300) return;
  lastPrint = now;
  for (Sensor &s : sensors) {
    if (!s.ready) { Serial.printf("[0x%02X] --              ", s.addr); continue; }
    uint8_t b[6];
    if (!readRegs(s.addr, REG_ACCEL_XOUT_H, b, 6)) {
      Serial.printf("[0x%02X] lettura FALLITA   ", s.addr);
      s.ready = false;
      continue;
    }
    float ax = (int16_t)((b[0] << 8) | b[1]) / 16384.0;
    float ay = (int16_t)((b[2] << 8) | b[3]) / 16384.0;
    float az = (int16_t)((b[4] << 8) | b[5]) / 16384.0;
    float norm = sqrt(ax * ax + ay * ay + az * az);
    const char *st = az > THRESHOLD_G ? "up  " : (az < -THRESHOLD_G ? "down" : "--  ");
    Serial.printf("[0x%02X] z=%+.2f g |a|=%.2f %s   ", s.addr, az, norm, st);
  }
  Serial.println();
}
