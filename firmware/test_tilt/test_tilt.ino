/*
 * Smart Escape Room - prova dei due tilt switch di N1 (NodeMCU)
 *
 *  Tilt switch E3        D1 <-> GND   dentro l'oggetto
 *  Tilt switch coperchio D2 <-> GND   sotto il coperchio
 *
 * Stampa lo stato di tutti e due a ogni cambio, con lo stesso filtro del firmware
 * (300 ms per E3, 200 ms per il coperchio). Monitor seriale a 115200 baud.
 * Serve a decidere come montarli: E3 deve dire "dritto" con l'oggetto dritto,
 * il coperchio "chiuso" con il coperchio chiuso.
 */

#define PIN_E3  D1
#define PIN_LID D2

int stE3 = -1, stLid = -1, candE3 = -1, candLid = -1;
unsigned long sinceE3 = 0, sinceLid = 0;

bool update(int pin, int &st, int &cand, unsigned long &since, unsigned long stableMs) {
  int r = digitalRead(pin);
  unsigned long now = millis();
  if (r != cand) { cand = r; since = now; return false; }
  if (r == st || now - since < stableMs) return false;
  st = r;
  return true;
}

void setup() {
  Serial.begin(115200);
  delay(300);
  Serial.println(F("\n=== Prova tilt switch: E3 su D1, coperchio su D2 ==="));
  pinMode(PIN_E3, INPUT_PULLUP);
  pinMode(PIN_LID, INPUT_PULLUP);
}

void loop() {
  bool changed = update(PIN_E3, stE3, candE3, sinceE3, 300);
  changed |= update(PIN_LID, stLid, candLid, sinceLid, 200);
  if (changed) {
    Serial.print(F("E3: "));
    Serial.print(stE3 == LOW ? F("dritto  (up)  ") : F("capovolto (down)"));
    Serial.print(F("   coperchio: "));
    Serial.println(stLid == LOW ? F("chiuso") : F("APERTO -> con la scatola chiusa sarebbe forzatura"));
  }
}
