/*
 * Smart Escape Room - prova dei due sensori Hall di E5 su N2 (Uno R4 WiFi)
 *
 *  Hall n. 1   AO (o S) -> A1   VCC -> 5V   GND -> GND
 *  Hall n. 2   AO (o S) -> A2   VCC -> 5V   GND -> GND
 *
 * Stampa ogni 200 ms il valore grezzo (0-1023) di ciascun sensore e lo stato che
 * ne ricaverebbe il firmware di N2 con la soglia del config (600) e HALL_INVERT.
 * Serve a capire tre cose:
 *  - se il valore SALE (firmware ok) o SCENDE (HALL_INVERT true) con la calamita;
 *  - quale faccia della calamita va verso il sensore;
 *  - se la soglia 600 va bene con lo spessore della mappa.
 * Monitor seriale a 115200 baud (o il Plotter seriale, per vedere le curve).
 */

#define PIN_HALL1   A1
#define PIN_HALL2   A2
#define THRESHOLD   600     // hall_1 / hall_2 "threshold" in sensor_params
#define HALL_INVERT false   // come in cima a N2.ino

int minV[2] = {1023, 1023}, maxV[2] = {0, 0};

void setup() {
  Serial.begin(115200);
  while (!Serial && millis() < 3000) {}
  Serial.println(F("\n=== Prova sensori Hall: A1 e A2 ==="));
  Serial.println(F("Senza calamite per 2 secondi, poi avvicinate una calamita alla volta."));
}

void loop() {
  const uint8_t pins[2] = {PIN_HALL1, PIN_HALL2};
  for (int i = 0; i < 2; i++) {
    int raw = analogRead(pins[i]);
    minV[i] = min(minV[i], raw);
    maxV[i] = max(maxV[i], raw);
    int v = HALL_INVERT ? 1023 - raw : raw;
    Serial.print(F("hall_")); Serial.print(i + 1);
    Serial.print(F("=")); Serial.print(raw);
    Serial.print(F(" (min ")); Serial.print(minV[i]);
    Serial.print(F(" max ")); Serial.print(maxV[i]); Serial.print(F(") -> "));
    Serial.print(v > THRESHOLD ? F("1 OK   ") : F("0      "));
    Serial.print(F("   "));
  }
  Serial.println();
  delay(200);
}
