// Replacement for wiringPi.h when PiCartTool is built for the programmer simulator (sim/Sim.cpp).
// Only the parts of the wiringPi API that PiCartTool uses.
#pragma once

#define INPUT 0
#define OUTPUT 1
#define LOW 0
#define HIGH 1
#define PUD_OFF 0
#define PUD_DOWN 1
#define PUD_UP 2

int wiringPiSetupGpio(void);
void pinMode(int pin, int mode);
void pullUpDnControl(int pin, int pud);
void digitalWrite(int pin, int value);
int digitalRead(int pin);
void delay(unsigned int milliseconds);
void delayMicroseconds(unsigned int microseconds);
// The register maps of wiringPi: the simulator has none, so --gpiofast uses digitalRead()/digitalWrite()
extern volatile unsigned int* _wiringPiGpio;
