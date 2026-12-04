// Strutture usate come parametri delle funzioni dello sketch.
// Stanno qui e non nel .ino perché l'IDE Arduino genera i prototipi delle funzioni
// in cima allo sketch, prima delle struct: senza questo header la compilazione fallisce.
#pragma once
#include <Arduino.h>

// Un GY-521 (E3)
struct Mpu {
  const char *id; uint8_t addr; bool ok;
  String state;       // stato mandato all'edge: "up", "down" o "" se non ancora noto
  String candidate;   // stato letto, in attesa di essere stabile
  unsigned long candidateSince;
  unsigned long lastRetry;
};
