// Strutture usate come parametri delle funzioni dello sketch.
// Stanno qui e non nel .ino perché l'IDE Arduino genera i prototipi delle funzioni
// in cima allo sketch, prima delle struct: senza questo header la compilazione fallisce.
#pragma once
#include <Arduino.h>

// Un tilt switch (E3 e coperchio della scatola)
struct Tilt {
  const char *id; uint8_t pin;
  int state;          // stato stabile: LOW (dritto), HIGH (inclinato), -1 non ancora letto
  int candidate;      // ultima lettura, in attesa di restare uguale
  unsigned long since;
};
