#pragma once

// --probe: shows how the cartridge in each programmer slot answers, to find out how cartridge types can be detected.
// It only sends the autoselect command (flash ID) in several variants and resets the flash with $f0 after each one.
// Nothing is erased or programmed.
struct ProbeMethod
{
	const char* name;
	bool phi2Edge;		// The write with a PHI2 edge of the EF3 code, otherwise SendChipCommand() with the settings below
	bool high;			// ROMH instead of ROML
	int dotClockIterations;
	int registerDelay;
	bool extraClocking;
};

void ProbeSend(const ProbeMethod& method, int address, int data);
std::string ProbeReadBytes(int programmerSlot, int count);
void Probe(void);
void ProbeIO1WriteC64Cycle(int address, int data, bool phi2FallsDuringIO1, bool withPHI2);
void ProbeIO1(void);
