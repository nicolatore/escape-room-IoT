/*
 * Smart Escape Room - firmware del nodo N1 (Lolin NodeMCU v3, ESP8266)
 *
 * Enigmi: E1 (RFID + servo della scatola), E3 (due GY-521), E7 (bottone A).
 * In più: pulsante di emergenza (FR10), condiviso con N2.
 *
 * Il nodo non conosce le regole del gioco: legge i sensori, manda all'edge solo
 * i cambi di stato (collection != transmission) ed esegue i comandi, con ack.
 *
 * MQTT (prefisso escape/room1/)
 *   pubblica  node/N1/event   {"seq","type":"input"|"action"|"ack"|"emergency", ...}
 *             node/N1/status  {"online":true|false,"battery":null}  retained, anche come LWT
 *   riceve    node/N1/cmd     {"cmd_id","action":"unlock"|"lock"|"reset","target"}
 *             node/N1/config  {"version","sensors":{sensor_id:{parametri}}}  retained
 *
 * Librerie (Library Manager): PubSubClient (Nick O'Leary), ArduinoJson 7.x (Benoit Blanchon),
 *                              MFRC522 (GithubCommunity). Servo e Wire sono nel core ESP8266.
 * Scheda: "NodeMCU 1.0 (ESP-12E Module)". Monitor seriale a 115200 baud.
 *
 * -------- COLLEGAMENTI --------
 *  RC522    SDA->D8  SCK->D5  MOSI->D7  MISO->D6  RST->D0  3.3V->3V3  GND->GND
 *  E3, sensore 1 (mpu_1, 0x68)  SDA->D2  SCL->D1  VCC->3V3  GND->GND  AD0 libero
 *  E3, sensore 2 (mpu_2, 0x69)  SDA->D2  SCL->D1  VCC->3V3  GND->GND  AD0->3V3
 *     Vanno bene sia GY-521 (MPU6050) sia basette MPU9250/6500: su queste anche NCS->3V3
 *  Bottone A      D3 <-> GND           (non tenerlo premuto all'accensione)
 *  Servo          segnale->D4, +5V da alimentatore esterno, GND in comune
 *  Emergenza      RX (GPIO3) <-> pulsante <-> GND, stessa linea letta da N2 su A5
 */

#include <ESP8266WiFi.h>
#include <PubSubClient.h>
#include <ArduinoJson.h>
#include <SPI.h>
#include <MFRC522.h>
#include <Wire.h>
#include <Servo.h>
#include "secrets.h"
#include "tipi.h"     // strutture usate come parametri: l'IDE Arduino le vuole in un header

// ---------------- identità e topic ----------------
#define NODE_ID      "N1"
#define TOPIC_PREFIX "escape/room1/"

const String T_EVENT  = TOPIC_PREFIX "node/" NODE_ID "/event";
const String T_STATUS = TOPIC_PREFIX "node/" NODE_ID "/status";
const String T_CMD    = TOPIC_PREFIX "node/" NODE_ID "/cmd";
const String T_CONFIG = TOPIC_PREFIX "node/" NODE_ID "/config";

// ---------------- pin ----------------
#define PIN_RFID_SS   D8
#define PIN_RFID_RST  D0
#define PIN_BTN_A     D3
#define PIN_SERVO     D4
#define PIN_EMERGENCY 3     // RX: il seriale resta solo in trasmissione

#define MPU1_ADDR 0x68
#define MPU2_ADDR 0x69

// ---------------- servo della scatola (E1) ----------------
#define SERVO_LOCKED_DEG   0    // scatola chiusa
#define SERVO_UNLOCKED_DEG 90   // scatola aperta: regolate gli angoli sul vostro montaggio

// ---------------- parametri (sovrascritti da node/N1/config) ----------------
uint16_t rfidDebounceMs = 300;  // un tag tolto e rimesso entro questo tempo non si rimanda
float    mpuThresholdG  = 0.6;  // |az| oltre la soglia = oggetto dritto o capovolto
uint16_t btnDebounceMs  = 30;

const uint16_t MPU_STABLE_MS     = 300;  // l'orientamento deve restare fermo prima di mandarlo
const uint8_t  RFID_MISSES       = 3;    // letture mancate di fila prima di dire "tag tolto"
const uint16_t RFID_POLL_MS      = 100;
const uint16_t MPU_POLL_MS       = 50;
const uint16_t EMERGENCY_CONFIRM_MS = 20;
const uint32_t QUEUE_MAX_AGE_MS  = 5000; // eventi più vecchi non si rimandano dopo una disconnessione

// ---------------- oggetti ----------------
WiFiClient   wifiClient;
PubSubClient mqtt(wifiClient);
MFRC522      rfid(PIN_RFID_SS, PIN_RFID_RST);
Servo        servo;

uint32_t seq;                 // parte da un valore casuale: l'edge scarta i seq già visti
bool     emergency = false;
volatile bool emergencyIrq = false;
volatile unsigned long emergencyIrqAt = 0;
unsigned long emergencyLowSince = 0;
String   servoState = "lock";

// ---------------- coda per i momenti senza rete ----------------
struct Queued { String json; unsigned long t; };
const uint8_t QUEUE_LEN = 12;
Queued queue[QUEUE_LEN];
uint8_t qHead = 0, qCount = 0;

void enqueue(const String &json) {
  uint8_t idx = (qHead + qCount) % QUEUE_LEN;
  if (qCount == QUEUE_LEN) { qHead = (qHead + 1) % QUEUE_LEN; qCount--; }  // perde il più vecchio
  queue[idx] = {json, millis()};
  qCount++;
}

void flushQueue() {
  while (qCount > 0 && mqtt.connected()) {
    Queued &q = queue[qHead];
    if (millis() - q.t <= QUEUE_MAX_AGE_MS) mqtt.publish(T_EVENT.c_str(), q.json.c_str());
    qHead = (qHead + 1) % QUEUE_LEN;
    qCount--;
  }
}

// ---------------- invio eventi ----------------
// queueIfOffline = false per i bottoni: rimandarli in ritardo falserebbe la simultaneità (E7)
void sendEvent(JsonDocument &doc, bool queueIfOffline) {
  doc["seq"] = ++seq;
  String out;
  serializeJson(doc, out);
  Serial.print(F("-> ")); Serial.println(out);
  if (mqtt.connected() && mqtt.publish(T_EVENT.c_str(), out.c_str())) return;
  if (queueIfOffline) enqueue(out);
}

void sendSensor(const char *type, const char *sensor, const String &value, bool queueIfOffline) {
  JsonDocument doc;
  doc["type"] = type; doc["sensor"] = sensor; doc["value"] = value;
  sendEvent(doc, queueIfOffline);
}

void sendSensor(const char *type, const char *sensor, int value, bool queueIfOffline) {
  JsonDocument doc;
  doc["type"] = type; doc["sensor"] = sensor; doc["value"] = value;
  sendEvent(doc, queueIfOffline);
}

void sendAck(const char *cmdId) {
  JsonDocument doc;
  doc["type"] = "ack"; doc["cmd_id"] = cmdId;
  sendEvent(doc, false);  // se si perde, l'edge ritrasmette il comando
}

// ======================= E1: RFID =======================
String   tagUid = "";           // tag appoggiato adesso ("" = nessuno)
uint8_t  tagMisses = 0;
String   lastSentUid = "";
unsigned long lastSentAt = 0, lastRfidPoll = 0, lastRfidHealth = 0;

String readTag() {
  // WakeupA vede sia i tag nuovi sia quelli già letti e messi in HALT
  byte atqa[2]; byte size = sizeof(atqa);
  MFRC522::StatusCode st = rfid.PICC_WakeupA(atqa, &size);
  if (st != MFRC522::STATUS_OK && st != MFRC522::STATUS_COLLISION) return "";
  if (!rfid.PICC_ReadCardSerial()) return "";
  String uid;
  for (byte i = 0; i < rfid.uid.size; i++) {
    if (rfid.uid.uidByte[i] < 0x10) uid += '0';
    uid += String(rfid.uid.uidByte[i], HEX);
  }
  uid.toUpperCase();
  rfid.PICC_HaltA();
  return uid;
}

void pollRfid() {
  unsigned long now = millis();
  if (now - lastRfidHealth > 5000) {   // il lettore risponde ancora? (FR7)
    lastRfidHealth = now;
    byte v = rfid.PCD_ReadRegister(MFRC522::VersionReg);
    if (v == 0x00 || v == 0xFF) { Serial.println(F("RC522 non risponde: reinizializzo")); rfid.PCD_Init(); }
  }
  if (now - lastRfidPoll < RFID_POLL_MS) return;
  lastRfidPoll = now;

  String uid = readTag();
  if (uid.length() == 0) {
    if (tagUid.length() && ++tagMisses >= RFID_MISSES) {
      Serial.print(F("Tag tolto: ")); Serial.println(tagUid);
      tagUid = "";
    }
    return;
  }
  tagMisses = 0;
  if (uid == tagUid) return;  // stesso tag ancora appoggiato: non si rimanda
  tagUid = uid;
  if (uid == lastSentUid && now - lastSentAt < rfidDebounceMs) return;  // rimbalzo
  lastSentUid = uid; lastSentAt = now;
  sendSensor("input", "rfid_1", uid, true);
}

// ======================= E3: due accelerometri =======================
// GY-521 (MPU6050) e MPU9250/6500 hanno gli stessi registri per l'accelerometro,
// ma dopo l'accensione vanno inizializzati per intero: reset, sveglia, scala e filtro.
Mpu mpus[2] = {{"mpu_1", MPU1_ADDR, false, "", "", 0, 0, 0}, {"mpu_2", MPU2_ADDR, false, "", "", 0, 0, 0}};
unsigned long lastMpuPoll = 0;

bool mpuWrite(uint8_t addr, uint8_t reg, uint8_t val) {
  Wire.beginTransmission(addr);
  Wire.write(reg); Wire.write(val);
  return Wire.endTransmission() == 0;
}

const char *mpuChip(uint8_t who) {
  switch (who) {
    case 0x68: return "MPU6050";
    case 0x70: return "MPU6500";
    case 0x71: return "MPU9250";
    case 0x73: return "MPU9255";
    case 0x72: return "clone compatibile MPU6500";
    default:   return "chip sconosciuto";
  }
}

bool mpuInit(Mpu &m) {
  m.ok = false;
  Wire.beginTransmission(m.addr);              // c'è qualcuno a questo indirizzo?
  if (Wire.endTransmission() != 0) {
    Serial.printf("%s (0x%02X): NON trovato\n", m.id, m.addr);
    return false;
  }
  mpuWrite(m.addr, 0x6B, 0x80);                // PWR_MGMT_1: reset del chip
  delay(100);                                  // capita solo all'avvio o quando il sensore ricompare
  mpuWrite(m.addr, 0x6B, 0x01);                // sveglia, clock dal giroscopio (vale per tutti i chip)
  delay(10);
  m.who = 0xFF;
  Wire.beginTransmission(m.addr);
  Wire.write(0x75);                            // WHO_AM_I
  if (Wire.endTransmission(false) == 0 && Wire.requestFrom((int)m.addr, 1) == 1) m.who = Wire.read();
  if (m.who == 0x00 || m.who == 0xFF) {
    Serial.printf("%s (0x%02X): risponde ma non si legge il WHO_AM_I\n", m.id, m.addr);
    return false;
  }
  // Il WHO_AM_I non dice l'indirizzo: un MPU6050 a 0x69 risponde comunque 0x68.
  mpuWrite(m.addr, 0x1C, 0x00);                // ACCEL_CONFIG: fondo scala ±2 g
  mpuWrite(m.addr, 0x1A, 0x03);                // CONFIG: filtro ~44 Hz (sul 6050 vale anche per l'accelerometro)
  if (m.who != 0x68) mpuWrite(m.addr, 0x1D, 0x03);  // ACCEL_CONFIG2, solo su 6500/9250
  m.ok = true;
  Serial.printf("%s (0x%02X): ok, %s (WHO_AM_I 0x%02X)\n", m.id, m.addr, mpuChip(m.who), m.who);
  return true;
}

bool mpuReadZ(Mpu &m, float &azG) {
  Wire.beginTransmission(m.addr);
  Wire.write(0x3F);                            // ACCEL_ZOUT_H
  if (Wire.endTransmission(false) != 0) return false;
  if (Wire.requestFrom((int)m.addr, 2) != 2) return false;
  int16_t raw = (Wire.read() << 8) | Wire.read();
  azG = raw / 16384.0;                         // fondo scala ±2 g
  return true;
}

void pollMpus() {
  unsigned long now = millis();
  if (now - lastMpuPoll < MPU_POLL_MS) return;
  lastMpuPoll = now;
  for (Mpu &m : mpus) {
    float az;
    if (!m.ok || !mpuReadZ(m, az)) {
      if (m.ok) { Serial.printf("%s non risponde\n", m.id); m.ok = false; }
      if (now - m.lastRetry > 5000) { m.lastRetry = now; mpuInit(m); }
      continue;
    }
    String s = az > mpuThresholdG ? "up" : (az < -mpuThresholdG ? "down" : "");
    if (s.length() == 0) { m.candidate = ""; continue; }   // di taglio: si tiene l'ultimo stato
    if (s != m.candidate) { m.candidate = s; m.candidateSince = now; continue; }
    if (s != m.state && now - m.candidateSince >= MPU_STABLE_MS) {
      m.state = s;
      sendSensor("action", m.id, s, true);
    }
  }
}

// ======================= E7: bottone A =======================
bool btnStable = HIGH, btnLast = HIGH;
unsigned long btnChangedAt = 0;

void pollButton() {
  bool r = digitalRead(PIN_BTN_A);
  unsigned long now = millis();
  if (r != btnLast) { btnLast = r; btnChangedAt = now; }
  if (r != btnStable && now - btnChangedAt >= btnDebounceMs) {
    btnStable = r;
    if (r == LOW) sendSensor("action", "btn_a", 1, false);  // conta solo la pressione
  }
}

// ======================= attuatori =======================
void setServo(const String &state) {
  servoState = state;
  if (!servo.attached()) servo.attach(PIN_SERVO, 500, 2400);
  servo.write(state == "unlock" ? SERVO_UNLOCKED_DEG : SERVO_LOCKED_DEG);
  Serial.print(F("Servo: ")); Serial.println(state);
}

// ======================= emergenza (FR10) =======================
// Funziona anche senza rete: il nodo apre la scatola da solo e poi avvisa l'edge.
// L'interrupt registra la pressione anche se il loop è fermo (es. connessione MQTT in corso)
void IRAM_ATTR onEmergencyIrq() {
  if (!emergencyIrq) { emergencyIrq = true; emergencyIrqAt = millis(); }
}

unsigned long servoDetachAt = 0;

void enterEmergency() {
  emergency = true;
  Serial.println(F("!!! EMERGENZA: apro la scatola e libero il servo"));
  setServo("unlock");
  servoDetachAt = millis() + 600;   // poi il servo si stacca e il coperchio si apre a mano
  JsonDocument doc;
  doc["type"] = "emergency";
  sendEvent(doc, true);
}

void pollEmergency() {
  unsigned long now = millis();
  if (servoDetachAt && now >= servoDetachAt) { servo.detach(); servoDetachAt = 0; }
  bool low = digitalRead(PIN_EMERGENCY) == LOW;
  if (!low) { emergencyLowSince = 0; emergencyIrq = false; return; }
  if (emergencyLowSince == 0) emergencyLowSince = now;
  // premuto da almeno 20 ms (contando dall'interrupt, se è arrivato prima): non è un disturbo
  unsigned long since = emergencyIrq ? min(emergencyLowSince, (unsigned long)emergencyIrqAt) : emergencyLowSince;
  if (!emergency && now - since >= EMERGENCY_CONFIRM_MS) {
    emergencyIrq = false;
    enterEmergency();
  }
}

// ======================= stati da rimandare =======================
// Dopo un "reset" o una riconnessione l'edge ha azzerato gli stati: glieli rimandiamo.
void sendCurrentStates() {
  for (Mpu &m : mpus)
    if (m.state.length()) sendSensor("action", m.id, m.state, true);
}

// ======================= comandi e config =======================
String recentCmds[4]; uint8_t recentIdx = 0;

void handleCommand(JsonDocument &cmd) {
  const char *cmdId = cmd["cmd_id"] | "";
  if (!*cmdId) return;
  String action = cmd["action"] | "";
  String target = cmd["target"] | "";
  Serial.printf("<- cmd %s %s %s\n", cmdId, action.c_str(), target.c_str());

  for (String &c : recentCmds)
    if (c == cmdId) { sendAck(cmdId); return; }   // ritrasmissione: già eseguito, si conferma

  if (action == "reset") {
    if (digitalRead(PIN_EMERGENCY) == LOW) {       // pulsante ancora premuto: si resta in sicurezza
      Serial.println(F("Reset rifiutato: pulsante di emergenza ancora premuto"));
      return;
    }
    emergency = false;
    setServo("lock");
    tagUid = ""; lastSentUid = "";
    sendCurrentStates();
  } else if ((action == "unlock" || action == "lock") && target == "servo_1") {
    if (emergency && action == "lock") {           // in emergenza la scatola resta aperta: niente ack
      Serial.println(F("Lock ignorato: emergenza in corso"));
      return;
    }
    if (!emergency) setServo(action);              // in emergenza è già aperta e il servo è libero
  } else {
    Serial.println(F("Comando sconosciuto: nessun ack"));
    return;
  }
  recentCmds[recentIdx] = cmdId; recentIdx = (recentIdx + 1) % 4;
  sendAck(cmdId);
}

void handleConfig(JsonDocument &cfg) {
  JsonObject s = cfg["sensors"];
  rfidDebounceMs = s["rfid_1"]["debounce_ms"] | rfidDebounceMs;
  mpuThresholdG  = s["mpu_1"]["threshold_g"] | mpuThresholdG;
  btnDebounceMs  = s["btn_a"]["debounce_ms"] | btnDebounceMs;
  Serial.printf("Config v%d: rfid %u ms, mpu %.2f g, bottone %u ms\n",
                (int)(cfg["version"] | 0), rfidDebounceMs, mpuThresholdG, btnDebounceMs);
}

void onMessage(char *topic, byte *payload, unsigned int len) {
  JsonDocument doc;
  if (deserializeJson(doc, payload, len)) { Serial.println(F("Messaggio non JSON")); return; }
  if (T_CMD == topic) handleCommand(doc);
  else if (T_CONFIG == topic) handleConfig(doc);
}

// ======================= rete =======================
unsigned long lastMqttTry = 0;

void maintainNetwork() {
  if (WiFi.status() != WL_CONNECTED) return;     // l'ESP8266 si riconnette da solo
  if (mqtt.connected()) { mqtt.loop(); return; }
  if (millis() - lastMqttTry < 2000) return;
  lastMqttTry = millis();
  Serial.print(F("MQTT: connessione a ")); Serial.print(MQTT_HOST); Serial.print(F("... "));
  const char *will = "{\"online\":false,\"battery\":null}";
  if (!mqtt.connect("node-" NODE_ID, T_STATUS.c_str(), 1, true, will)) {
    Serial.printf("fallita (stato %d)\n", mqtt.state());
    return;
  }
  Serial.println(F("ok"));
  mqtt.publish(T_STATUS.c_str(), "{\"online\":true,\"battery\":null}", true);
  mqtt.subscribe(T_CMD.c_str(), 1);
  mqtt.subscribe(T_CONFIG.c_str(), 1);
  flushQueue();
  sendCurrentStates();
}

// ======================= setup e loop =======================
void setup() {
  Serial.begin(115200, SERIAL_8N1, SERIAL_TX_ONLY);  // RX libero per il pulsante di emergenza
  delay(200);
  Serial.println(F("\n=== Smart Escape Room - nodo N1 ==="));

  pinMode(PIN_BTN_A, INPUT_PULLUP);
  pinMode(PIN_EMERGENCY, INPUT_PULLUP);
  attachInterrupt(digitalPinToInterrupt(PIN_EMERGENCY), onEmergencyIrq, FALLING);

  setServo("lock");
  SPI.begin();
  rfid.PCD_Init();
  Serial.printf("RC522 versione 0x%02X\n", rfid.PCD_ReadRegister(MFRC522::VersionReg));
  Wire.begin(D2, D1);
  Wire.setClock(100000);       // 100 kHz: più tollerante con i cavi lunghi verso gli oggetti
  for (Mpu &m : mpus) mpuInit(m);

  seq = RANDOM_REG32 & 0x3FFFFFFF;

  WiFi.mode(WIFI_STA);
  WiFi.setSleepMode(WIFI_MODEM_SLEEP);   // risparmio leggero: il WiFi resta agganciato
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);

  mqtt.setServer(MQTT_HOST, MQTT_PORT);
  mqtt.setCallback(onMessage);
  mqtt.setBufferSize(768);
  mqtt.setKeepAlive(5);        // il broker si accorge in ~7 s se il nodo cade (FR7)
  mqtt.setSocketTimeout(2);
}

void loop() {
  pollEmergency();             // per primo: non dipende dalla rete
  maintainNetwork();
  pollRfid();
  pollMpus();
  pollButton();
}
