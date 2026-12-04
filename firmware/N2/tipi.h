// Strutture usate come parametri delle funzioni dello sketch.
// Stanno qui e non nel .ino perché l'IDE Arduino genera i prototipi delle funzioni
// in cima allo sketch, prima delle struct: senza questo header la compilazione fallisce.
#pragma once
#include <Arduino.h>

// Sensore con stato binario e attesa di stabilità (fiamma, Hall)
struct Binary {
  const char *id; int state; int candidate; unsigned long since;
};

// Tasto del telecomando IR
struct Key { uint8_t cmd; const char *name; };
