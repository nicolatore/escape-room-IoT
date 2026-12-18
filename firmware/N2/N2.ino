/*
 * Smart Escape Room - firmware del nodo N2 (Arduino Uno R4 WiFi)
 *
 * Enigmi: E2 (sensore di fiamma + LED RGB), E4 (ricevitore IR), E5 (due sensori Hall),
 *         E6 (joystick), E7 (bottone B).
 * Effetti della stanza: luce (room_led) e buzzer, comandati da fx/cmd.
 * In più: pulsante di emergenza (FR10), condiviso con N1.
 *
 * Il nodo non conosce le regole del gioco: legge i sensori, manda all'edge solo
 * i cambi di stato (collection != transmission) ed esegue i comandi, con ack.
 *
 * MQTT (prefisso escape/room1/)
 *   pubblica  node/N2/event   {"seq","type":"input"|"action"|"ack"|"emergency", ...}
 *             node/N2/status  {"online":true|false,"battery":null}  retained, anche come LWT
 *   riceve    node/N2/cmd     {"cmd_id","action":"set"|"reset","target","value"}
 *             node/N2/config  {"version","sensors":{sensor_id:{parametri}}}  retained
 *             fx/cmd          {"effect":"victory"|"defeat"|"disturb","duration_ms"}
 *
 * Librerie (Library Manager): PubSubClient (Nick O'Leary), ArduinoJson 7.x (Benoit Blanchon),
 *                              IRremote 4.x (Armin Joachimsmeyer). WiFiS3 è nel core Renesas.
 * Scheda: "Arduino UNO R4 WiFi". Monitor seriale a 115200 baud.
 *
 * -------- COLLEGAMENTI --------
 *  Sensore di fiamma   AO->A0   VCC->5V  GND->GND
 *  Ricevitore IR       OUT->D2  VCC->5V  GND->GND
 *  Hall #1 (hall_1)    AO->A1   VCC->5V  GND->GND
 *  Hall #2 (hall_2)    AO->A2   VCC->5V  GND->GND
 *  Joystick            VRx->A3  VRy->A4  +5V->5V  GND->GND  (SW non usato)
 *  Bottone B           D4 <-> GND
 *  LED RGB (E2)        blu->D10  rosso->D11  (con resistenza da 220 ohm), comune->GND
 *  Luce della stanza   D5 (PWM) -> resistenza -> LED -> GND
 *  Buzzer              D8 -> buzzer -> GND
 *  Emergenza           A5 <-> linea del pulsante (vedi README): pull-up da 10 kohm verso il 3.3V
 *                      di QUESTA scheda, mai verso il 5V, perché la stessa linea va anche a N1.
 */

#include <WiFiS3.h>
#include <PubSubClient.h>
#include <ArduinoJson.h>
#define DECODE_NEC          // solo il protocollo del telecomando dei kit: sketch più piccolo
#include <IRremote.hpp>
#include "secrets.h"
#include "tipi.h"     // strutture usate come parametri: l'IDE Arduino le vuole in un header

// ---------------- identità e topic ----------------
#define NODE_ID      "N2"
#define TOPIC_PREFIX "escape/room1/"

const String T_EVENT  = TOPIC_PREFIX "node/" NODE_ID "/event";
const String T_STATUS = TOPIC_PREFIX "node/" NODE_ID "/status";
const String T_CMD    = TOPIC_PREFIX "node/" NODE_ID "/cmd";
const String T_CONFIG = TOPIC_PREFIX "node/" NODE_ID "/config";
const String T_FX     = TOPIC_PREFIX "fx/cmd";

// ---------------- pin ----------------
#define PIN_FLAME     A0
#define PIN_HALL1     A1
#define PIN_HALL2     A2
#define PIN_JOY_X     A3
#define PIN_JOY_Y     A4
#define PIN_EMERGENCY A5
#define PIN_IR        2
#define PIN_BTN_B     4
#define PIN_ROOM_LED  5
#define PIN_BUZZER    8
#define PIN_RGB_BLUE  10
#define PIN_RGB_RED   11

// ---------------- adattamenti all'hardware ----------------
#define LED_COMMON_ANODE false  // true se il comune del LED RGB va al +5V
#define BUZZER_ACTIVE    false  // true per un buzzer attivo (suona da solo con HIGH)
#define HALL_INVERT      false  // true se la calamita, dal verso giusto, ABBASSA il valore
#define JOY_INVERT_X     false  // provate il joystick: se destra/sinistra sono scambiate, true
#define JOY_INVERT_Y     false  // se su/giù sono scambiati, true
#define ROOM_LIGHT       180    // luminosità normale della stanza (0-255)
#define EMERGENCY_WIRED  true   // false solo per provare la scheda senza il pulsante collegato:
                                // con A5 scollegato il pin "galleggia" e scatterebbe l'emergenza

// ---------------- parametri (sovrascritti da node/N2/config) ----------------
int      flameThreshold   = 500;  // valore analogico SOTTO la soglia = fiamma
uint16_t flameDebounceMs  = 200;
int      hallThreshold[2] = {600, 600};
int      joyThreshold     = 300;  // spostamento dal centro per contare una mossa
int      joyRepeatMs      = 160;  // levetta tenuta inclinata: una mossa ogni joyRepeatMs (0 = una sola mossa)
uint16_t btnDebounceMs    = 30;

const uint16_t ANALOG_POLL_MS = 20;
const uint16_t HALL_STABLE_MS = 50;
const int      HALL_HYST      = 20;
const int      EMERGENCY_LOW  = 300;   // A5 sotto questo valore = pulsante premuto
const uint16_t EMERGENCY_CONFIRM_MS = 20;
const uint32_t QUEUE_MAX_AGE_MS = 5000;

// ---------------- oggetti ----------------
WiFiClient   wifiClient;
PubSubClient mqtt(wifiClient);

uint32_t seq;
bool     emergency = false;
unsigned long emergencyLowSince = 0;
String   rgbState = "blue";

// ---------------- coda per i momenti senza rete ----------------
struct Queued { String json; unsigned long t; };
const uint8_t QUEUE_LEN = 12;
Queued queue[QUEUE_LEN];
uint8_t qHead = 0, qCount = 0;

void enqueue(const String &json) {
  uint8_t idx = (qHead + qCount) % QUEUE_LEN;
  if (qCount == QUEUE_LEN) { qHead = (qHead + 1) % QUEUE_LEN; qCount--; }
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
  sendEvent(doc, false);
}

// ======================= E2 fiamma, E5 Hall =======================
// Stato binario con attesa di stabilità: si manda solo quando cambia.
Binary flame = {"flame_1", -1, -1, 0};
Binary halls[2] = {{"hall_1", -1, -1, 0}, {"hall_2", -1, -1, 0}};

void updateBinary(Binary &b, int reading, uint16_t stableMs) {
  unsigned long now = millis();
  if (reading != b.candidate) { b.candidate = reading; b.since = now; return; }
  if (reading != b.state && now - b.since >= stableMs) {
    b.state = reading;
    sendSensor("action", b.id, reading, true);
  }
}

// ======================= E6 joystick =======================
// Il centro si misura all'accensione e poi si corregge da solo quando la levetta
// è ferma: se all'accensione viene letto male (levetta toccata, prime letture
// dell'ADC sballate), su e sinistra non si perdono.
// La soglia è per lato: non supera il 55% della corsa che quel lato ha davvero,
// così con un centro spostato tutte e quattro le direzioni restano raggiungibili.
int joyCx = 512, joyCy = 512;
bool joyArmed = true;   // levetta al centro: la prossima inclinazione è una mossa nuova
const char *joyHeld = nullptr;        // direzione in cui la levetta è tenuta
unsigned long joyNext = 0;            // quando ripetere la mossa
#define JOY_REPEAT_DELAY_MS 350       // prima ripetizione: lascia il tempo di fare una mossa sola
#define JOY_DEBUG false               // true: stampa sul Serial le letture del joystick

void calibrateJoystick() {
  for (int i = 0; i < 8; i++) { analogRead(PIN_JOY_X); analogRead(PIN_JOY_Y); delay(2); }  // prime letture scartate
  long sx = 0, sy = 0;
  for (int i = 0; i < 32; i++) { sx += analogRead(PIN_JOY_X); sy += analogRead(PIN_JOY_Y); delay(3); }
  joyCx = sx / 32; joyCy = sy / 32;
  Serial.print(F("Joystick, centro: ")); Serial.print(joyCx); Serial.print(','); Serial.print(joyCy);
  Serial.println(F("  (atteso circa 512,512)"));
}

// soglia del lato verso cui va la lettura (dev > 0: verso 1023, dev < 0: verso 0)
int joySideThr(int center, int dev) {
  int room = dev > 0 ? 1023 - center : center;
  int thr = room * 55 / 100;
  return thr < joyThreshold ? thr : joyThreshold;
}

// levetta ferma per 1,5 s vicino al centro: il centro diventa quella posizione
int jwMinX, jwMaxX, jwMinY, jwMaxY;
unsigned long jwStart = 0;
void joyRecenter(int rx, int ry, unsigned long t) {
  if (t - jwStart < 1500) {
    if (rx < jwMinX) jwMinX = rx; if (rx > jwMaxX) jwMaxX = rx;
    if (ry < jwMinY) jwMinY = ry; if (ry > jwMaxY) jwMaxY = ry;
    return;
  }
  bool still = jwMaxX - jwMinX < 16 && jwMaxY - jwMinY < 16;
  int cx = (jwMinX + jwMaxX) / 2, cy = (jwMinY + jwMaxY) / 2;
  // solo se quella posizione non conta come mossa: una levetta tenuta inclinata non è il centro
  int ex = cx - joyCx, ey = cy - joyCy;
  bool noMove = abs(ex) <= joySideThr(joyCx, ex) && abs(ey) <= joySideThr(joyCy, ey);
  if (still && noMove && (abs(ex) > 12 || abs(ey) > 12)) {
    joyCx = cx; joyCy = cy;
    joyArmed = true; joyHeld = nullptr;
    Serial.print(F("Joystick, centro corretto: ")); Serial.print(joyCx); Serial.print(','); Serial.println(joyCy);
  }
  jwMinX = jwMaxX = rx; jwMinY = jwMaxY = ry; jwStart = t;
}

void updateJoystick() {
  int rx = analogRead(PIN_JOY_X), ry = analogRead(PIN_JOY_Y);
  unsigned long t = millis();
  joyRecenter(rx, ry, t);
  int dx = rx - joyCx, dy = ry - joyCy;
  int thrX = joySideThr(joyCx, dx), thrY = joySideThr(joyCy, dy);
  if (JOY_DEBUG) {
    static unsigned long lastDbg = 0;
    if (t - lastDbg > 250) {
      lastDbg = t;
      Serial.print(F("joy x=")); Serial.print(rx); Serial.print(F(" y=")); Serial.print(ry);
      Serial.print(F(" dx=")); Serial.print(dx); Serial.print('/'); Serial.print(thrX);
      Serial.print(F(" dy=")); Serial.print(dy); Serial.print('/'); Serial.println(thrY);
    }
  }
  if (abs(dx) < thrX / 2 && abs(dy) < thrY / 2) { joyArmed = true; joyHeld = nullptr; return; }
  if (JOY_INVERT_X) dx = -dx;
  if (JOY_INVERT_Y) dy = -dy;
  // asse più inclinato, in proporzione alla sua soglia
  long px = (long)abs(dx) * 1000 / thrX, py = (long)abs(dy) * 1000 / thrY;
  const char *move = nullptr;
  if (px >= py && px > 1000) move = dx > 0 ? "right" : "left";
  else if (py > 1000)        move = dy < 0 ? "up" : "down";
  if (!move) return;
  // Una mossa appena la levetta esce dal centro o cambia direzione (si può girare
  // un angolo senza tornare al centro); tenuta ferma, la mossa si ripete.
  bool fresh = joyArmed || !joyHeld || strcmp(move, joyHeld) != 0;
  bool repeat = !fresh && joyRepeatMs > 0 && (long)(t - joyNext) >= 0;
  if (!fresh && !repeat) return;
  joyArmed = false;
  joyHeld = move;
  joyNext = t + (fresh ? JOY_REPEAT_DELAY_MS : joyRepeatMs);
  if (JOY_DEBUG) { Serial.print(F("joy mossa ")); Serial.println(move); }
  sendSensor("action", "joystick", String(move), true);
}

unsigned long lastAnalog = 0;

void pollAnalog() {
  unsigned long now = millis();
  if (now - lastAnalog < ANALOG_POLL_MS) return;
  lastAnalog = now;
  updateBinary(flame, analogRead(PIN_FLAME) < flameThreshold ? 1 : 0, flameDebounceMs);
  const uint8_t hallPins[2] = {PIN_HALL1, PIN_HALL2};
  for (int i = 0; i < 2; i++) {
    int v = analogRead(hallPins[i]);
    if (HALL_INVERT) v = 1023 - v;
    // isteresi: per cambiare stato bisogna superare la soglia di HALL_HYST
    int thr = halls[i].state == 1 ? hallThreshold[i] - HALL_HYST : hallThreshold[i] + HALL_HYST;
    updateBinary(halls[i], v > thr ? 1 : 0, HALL_STABLE_MS);
  }
  updateJoystick();
}

// ======================= E4 telecomando IR =======================
// Comandi NEC del telecomando a 21 tasti dei kit (già verificati nel test).
// Il tasto PLAY/PAUSE fa da conferma: viene mandato come "OK", come vuole il config dell'edge.
const Key KEYS[] = {
  {0x16, "0"}, {0x0C, "1"}, {0x18, "2"}, {0x5E, "3"}, {0x08, "4"}, {0x1C, "5"},
  {0x5A, "6"}, {0x42, "7"}, {0x52, "8"}, {0x4A, "9"}, {0x43, "OK"},
  {0x45, "CH-"}, {0x46, "CH"}, {0x47, "CH+"}, {0x44, "PREV"}, {0x40, "NEXT"},
  {0x07, "VOL-"}, {0x15, "VOL+"}, {0x09, "EQ"}, {0x19, "100+"}, {0x0D, "200+"},
};

void pollIr() {
  if (!IrReceiver.decode()) return;
  IRData &d = IrReceiver.decodedIRData;
  bool repeat = d.flags & IRDATA_FLAGS_IS_REPEAT;   // tasto tenuto premuto: non è una nuova cifra
  if (!repeat && d.protocol == NEC) {
    const char *name = nullptr;
    for (const Key &k : KEYS) if (k.cmd == d.command) name = k.name;
    if (name) sendSensor("input", "ir_1", String(name), true);
    else { Serial.print(F("Tasto IR sconosciuto: 0x")); Serial.println(d.command, HEX); }
  }
  IrReceiver.resume();
}

// ======================= E7 bottone B =======================
bool btnStable = HIGH, btnLast = HIGH;
unsigned long btnChangedAt = 0;

void pollButton() {
  bool r = digitalRead(PIN_BTN_B);
  unsigned long now = millis();
  if (r != btnLast) { btnLast = r; btnChangedAt = now; }
  if (r != btnStable && now - btnChangedAt >= btnDebounceMs) {
    btnStable = r;
    if (r == LOW) sendSensor("action", "btn_b", 1, false);  // in ritardo falserebbe la simultaneità
  }
}

// ======================= attuatori =======================
void setRgb(const String &color) {
  rgbState = color;
  bool blue = color == "blue", red = color == "red";
  digitalWrite(PIN_RGB_BLUE, blue != LED_COMMON_ANODE ? HIGH : LOW);
  digitalWrite(PIN_RGB_RED,  red  != LED_COMMON_ANODE ? HIGH : LOW);
  Serial.print(F("LED RGB: ")); Serial.println(color);
}

void buzz(int freq) {
  if (BUZZER_ACTIVE) { digitalWrite(PIN_BUZZER, freq > 0 ? HIGH : LOW); return; }
  if (freq > 0) tone(PIN_BUZZER, freq); else noTone(PIN_BUZZER);
}

// ---------------- effetti (fx/cmd), senza delay ----------------
String fxEffect = "";
unsigned long fxStart = 0, fxDuration = 0;
long fxLastStep = -1;

void fxStop() {
  fxEffect = "";
  buzz(0);
  analogWrite(PIN_ROOM_LED, emergency ? 255 : ROOM_LIGHT);
}

void fxStart_(const String &effect, unsigned long durationMs) {
  fxEffect = effect; fxStart = millis(); fxDuration = durationMs; fxLastStep = -1;
  Serial.print(F("Effetto: ")); Serial.println(effect);
}

void updateFx() {
  if (fxEffect.length() == 0) return;
  unsigned long el = millis() - fxStart;
  if (el >= fxDuration) { fxStop(); return; }
  if (fxEffect == "victory") {               // luce che lampeggia e arpeggio
    long step = el / 150;
    if (step == fxLastStep) return;
    fxLastStep = step;
    const int notes[] = {523, 659, 784, 1047};
    analogWrite(PIN_ROOM_LED, step % 2 ? 255 : 0);
    buzz(notes[step % 4]);
  } else if (fxEffect == "defeat") {         // buio e tre note che scendono
    long step = el / 600;
    if (step == fxLastStep) return;
    fxLastStep = step;
    analogWrite(PIN_ROOM_LED, 0);
    const int notes[] = {392, 311, 233};
    buzz(step < 3 ? notes[step] : 0);
  } else if (fxEffect == "disturb") {        // intervento di uno spettatore: luce che sfarfalla
    long step = el / 80;
    if (step == fxLastStep) return;
    fxLastStep = step;
    analogWrite(PIN_ROOM_LED, random(0, 2) ? ROOM_LIGHT : random(0, 40));
    buzz(random(0, 3) == 0 ? random(1500, 3000) : 0);
  } else {                                   // effetto sconosciuto: un bip
    buzz(el < 200 ? 1000 : 0);
  }
}

// ======================= emergenza (FR10) =======================
// Funziona anche senza rete: il nodo mette in sicurezza i suoi attuatori e poi avvisa l'edge.
void enterEmergency() {
  emergency = true;
  Serial.println(F("!!! EMERGENZA: effetti spenti, luce al massimo"));
  fxStop();                       // buzzer spento, luce della stanza al massimo
  setRgb("off");
  JsonDocument doc;
  doc["type"] = "emergency";
  sendEvent(doc, true);
}

bool emergencyPressed() { return EMERGENCY_WIRED && analogRead(PIN_EMERGENCY) < EMERGENCY_LOW; }

void pollEmergency() {
  unsigned long now = millis();
  if (!emergencyPressed()) { emergencyLowSince = 0; return; }
  if (emergencyLowSince == 0) emergencyLowSince = now;
  if (!emergency && now - emergencyLowSince >= EMERGENCY_CONFIRM_MS) enterEmergency();
}

// ======================= stati da rimandare =======================
void sendCurrentStates() {
  if (flame.state >= 0) sendSensor("action", flame.id, flame.state, true);
  for (Binary &h : halls)
    if (h.state >= 0) sendSensor("action", h.id, h.state, true);
}

// ======================= comandi, config, effetti =======================
String recentCmds[4]; uint8_t recentIdx = 0;

void handleCommand(JsonDocument &cmd) {
  const char *cmdId = cmd["cmd_id"] | "";
  if (!*cmdId) return;
  String action = cmd["action"] | "";
  String target = cmd["target"] | "";
  String value  = cmd["value"] | "";
  Serial.print(F("<- cmd ")); Serial.print(cmdId); Serial.print(' ');
  Serial.print(action); Serial.print(' '); Serial.print(target); Serial.print(' '); Serial.println(value);

  for (String &c : recentCmds)
    if (c == cmdId) { sendAck(cmdId); return; }   // ritrasmissione: già eseguito

  if (action == "reset") {
    if (emergencyPressed()) { Serial.println(F("Reset rifiutato: emergenza ancora premuta")); return; }
    emergency = false;
    fxStop();
    setRgb("blue");
    joyArmed = true;
    joyHeld = nullptr;
    sendCurrentStates();
  } else if (action == "set" && target == "led_rgb") {
    if (emergency) { Serial.println(F("Comando ignorato: emergenza in corso")); return; }
    setRgb(value);
  } else {
    Serial.println(F("Comando sconosciuto: nessun ack"));
    return;
  }
  recentCmds[recentIdx] = cmdId; recentIdx = (recentIdx + 1) % 4;
  sendAck(cmdId);
}

void handleConfig(JsonDocument &cfg) {
  JsonObject s = cfg["sensors"];
  flameThreshold   = s["flame_1"]["threshold"] | flameThreshold;
  flameDebounceMs  = s["flame_1"]["debounce_ms"] | flameDebounceMs;
  hallThreshold[0] = s["hall_1"]["threshold"] | hallThreshold[0];
  hallThreshold[1] = s["hall_2"]["threshold"] | hallThreshold[1];
  joyThreshold     = s["joystick"]["threshold"] | joyThreshold;
  joyRepeatMs      = s["joystick"]["repeat_ms"] | joyRepeatMs;
  btnDebounceMs    = s["btn_b"]["debounce_ms"] | btnDebounceMs;
  Serial.print(F("Config v")); Serial.print((int)(cfg["version"] | 0));
  Serial.print(F(": fiamma ")); Serial.print(flameThreshold);
  Serial.print(F(", hall ")); Serial.print(hallThreshold[0]); Serial.print('/'); Serial.print(hallThreshold[1]);
  Serial.print(F(", joystick ")); Serial.print(joyThreshold);
  Serial.print(F(" ripeti ")); Serial.println(joyRepeatMs);
}

void handleFx(JsonDocument &fx) {
  if (emergency) return;
  fxStart_(fx["effect"] | "", fx["duration_ms"] | 5000);
}

void onMessage(char *topic, byte *payload, unsigned int len) {
  JsonDocument doc;
  if (deserializeJson(doc, payload, len)) { Serial.println(F("Messaggio non JSON")); return; }
  if (T_CMD == topic) handleCommand(doc);
  else if (T_CONFIG == topic) handleConfig(doc);
  else if (T_FX == topic) handleFx(doc);
}

// ======================= rete =======================
unsigned long lastWifiTry = 0, lastMqttTry = 0;

void maintainNetwork() {
  if (WiFi.status() != WL_CONNECTED) {
    // WiFi.begin sull'R4 blocca qualche secondo: lo si riprova solo ogni 10 s
    if (lastWifiTry == 0 || millis() - lastWifiTry > 10000) {
      lastWifiTry = millis();
      Serial.print(F("WiFi: connessione a ")); Serial.println(WIFI_SSID);
      WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
    }
    return;
  }
  if (mqtt.connected()) { mqtt.loop(); return; }
  if (millis() - lastMqttTry < 2000) return;
  lastMqttTry = millis();
  Serial.print(F("MQTT: connessione a ")); Serial.print(MQTT_HOST); Serial.print(F("... "));
  const char *will = "{\"online\":false,\"battery\":null}";
  if (!mqtt.connect("node-" NODE_ID, T_STATUS.c_str(), 1, true, will)) {
    Serial.print(F("fallita (stato ")); Serial.print(mqtt.state()); Serial.println(')');
    return;
  }
  Serial.println(F("ok"));
  mqtt.publish(T_STATUS.c_str(), "{\"online\":true,\"battery\":null}", true);
  mqtt.subscribe(T_CMD.c_str(), 1);
  mqtt.subscribe(T_CONFIG.c_str(), 1);
  mqtt.subscribe(T_FX.c_str(), 1);
  flushQueue();
  sendCurrentStates();
}

// ======================= setup e loop =======================
void setup() {
  Serial.begin(115200);
  delay(1000);
  Serial.println(F("\n=== Smart Escape Room - nodo N2 ==="));

  pinMode(PIN_BTN_B, INPUT_PULLUP);
  pinMode(PIN_EMERGENCY, INPUT);      // il pull-up è la resistenza esterna verso 3.3V
  pinMode(PIN_RGB_BLUE, OUTPUT);
  pinMode(PIN_RGB_RED, OUTPUT);
  pinMode(PIN_ROOM_LED, OUTPUT);
  pinMode(PIN_BUZZER, OUTPUT);
  setRgb("blue");
  fxStop();

  calibrateJoystick();                // non toccate la levetta all'accensione
  IrReceiver.begin(PIN_IR, DISABLE_LED_FEEDBACK);

  randomSeed(analogRead(PIN_FLAME) * 31 + analogRead(PIN_HALL1) + micros());
  seq = random(1, 1000000000L);

  if (WiFi.status() == WL_NO_MODULE) Serial.println(F("Modulo WiFi non trovato!"));
  mqtt.setServer(MQTT_HOST, MQTT_PORT);
  mqtt.setCallback(onMessage);
  mqtt.setBufferSize(768);
  mqtt.setKeepAlive(5);
  mqtt.setSocketTimeout(2);
}

void loop() {
  pollEmergency();                    // per primo: non dipende dalla rete
  maintainNetwork();
  pollIr();
  pollAnalog();
  pollButton();
  updateFx();
}
