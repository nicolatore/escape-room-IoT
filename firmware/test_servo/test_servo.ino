/*
 * Smart Escape Room - prova del servo della scatola (E1) su N1 (NodeMCU)
 *
 *  Servo   segnale (arancio/giallo) -> D4
 *          + (rosso)                -> +5 V dell'alimentatore esterno
 *          - (marrone/nero)         -> GND dell'alimentatore E GND della NodeMCU
 *
 * Stessi pin, stessi impulsi (500-2400 us) e stessi angoli del firmware di N1.
 * All'avvio alterna da solo chiuso/aperto ogni 2 secondi.
 * Dal monitor seriale (115200 baud, "Nessun fine riga" o "A capo"):
 *   a = apri (90°)   c = chiudi (0°)   un numero 0-180 = vai a quell'angolo
 *   s = alterna di nuovo da solo       d = stacca il servo (si gira a mano)
 * Un comando ferma l'alternanza automatica.
 */

#include <Servo.h>

#define PIN_SERVO          D4
#define SERVO_LOCKED_DEG   0     // come in N1.ino
#define SERVO_UNLOCKED_DEG 90

Servo servo;
bool autoMode = true, open_ = false;
unsigned long lastToggle = 0;

void moveTo(int deg, const char *why) {
  if (!servo.attached()) servo.attach(PIN_SERVO, 500, 2400);
  servo.write(deg);
  Serial.print(F("Servo -> ")); Serial.print(deg); Serial.print(F(" gradi  (")); Serial.print(why); Serial.println(')');
}

void setup() {
  Serial.begin(115200);
  delay(300);
  Serial.println(F("\n=== Prova servo su D4 ==="));
  Serial.println(F("Se la NodeMCU non parte o non si carica con il servo collegato,"));
  Serial.println(F("staccate il filo del segnale da D4 durante l'accensione e ricollegatelo dopo."));
  moveTo(SERVO_LOCKED_DEG, "chiuso all'avvio");
  lastToggle = millis();
}

void loop() {
  if (Serial.available()) {
    String in = Serial.readStringUntil('\n');
    in.trim();
    if (in == "a")      { autoMode = false; moveTo(SERVO_UNLOCKED_DEG, "apri"); }
    else if (in == "c") { autoMode = false; moveTo(SERVO_LOCKED_DEG, "chiudi"); }
    else if (in == "s") { autoMode = true; Serial.println(F("Alternanza automatica")); }
    else if (in == "d") { autoMode = false; servo.detach(); Serial.println(F("Servo staccato: ora si gira a mano")); }
    else if (in.length() && isDigit(in[0])) {
      int deg = constrain(in.toInt(), 0, 180);
      autoMode = false; moveTo(deg, "angolo scelto");
    }
  }
  if (autoMode && millis() - lastToggle > 2000) {
    lastToggle = millis();
    open_ = !open_;
    moveTo(open_ ? SERVO_UNLOCKED_DEG : SERVO_LOCKED_DEG, open_ ? "auto: aperto" : "auto: chiuso");
  }
}
