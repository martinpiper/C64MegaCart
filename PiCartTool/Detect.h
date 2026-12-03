#pragma once

static const int kDetectBytes = 64;
static const int kDetectMaxProgrammerSlots = 5;

// --detect: names the cartridge type in each programmer slot, with the rules found with --probe.
// Every write goes to all programmer slots, and the select lines too, so a read in one slot is also a read in all others.
// Each test is sent again for every slot, and a reset at the start and at the end puts every cartridge into its state
// after power on. The tests were developed with the programmer simulator of the cartridge repository (sim/).
struct DetectID
{
	const char* type;
	const char* chip;
	ProbeMethod method;
	int first;
	int second;
	int manufacturer;
	int deviceOffset;
	int device;
};

extern std::string sDetected[kDetectMaxProgrammerSlots];

void DetectReadROML(int programmerSlot, int count, unsigned char* data);
void DetectReadBoth(int programmerSlot, unsigned char data[2][kDetectBytes]);
void DetectSetIO1(int address, int value);
void DetectReset(void);
void DetectWriteIO2(int address, int value);
int DetectReadIO2(int address);
bool TeensyUdevRuleInstalled(void);
void Detect(void);
