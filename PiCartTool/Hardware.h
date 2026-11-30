#pragma once

void HardwareInit();
int GetInputByte(void);
void SetOutputByte(int value);
void WriteLatch(int latch);

void safeDelayMicroseconds(int delay);

// --gpiofast: reads and writes the 8 data pins with one register access each
extern bool gpioFast;
extern bool gpioFastRequested;
// --latchpulse <writes>: the latch clock with --gpiofast as that many writes of the clear register (default 16; 0: digitalWrite(), as before)
extern int latchPulseWrites;
// --gpiotest <iterations>: measures the GPIO accesses with and without --gpiofast and compares the levels
void GpioTest(int iterations);
// The data pins D0-D7 that follow the pull-up and the pull-down of the Pi (0xff: no programmer at the GPIO pins)
int FloatingDataPins(void);
