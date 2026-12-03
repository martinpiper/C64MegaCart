#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wiringPi.h>
#include <atomic>
#include <algorithm>
#include <chrono>
#include <time.h>
#include <string>
#include "Hardware.h"
#include "CartridgePort.h"
#include "CartridgeHardware.h"
#include "ProgrammerHardware.h"
#include <sys/stat.h>
#include <sys/wait.h>
#include <dirent.h>
#include <unistd.h>
#include <signal.h>
#include <functional>
#include <vector>
#include "EF3.h"
#include "Probe.h"

void ProbeSend(const ProbeMethod& method, int address, int data)
{
	if (method.phi2Edge)
	{
		if (method.high)
		{
			SetDataROMHWithPHI2Edge(address, data);
		}
		else
		{
			SetDataROMLWithPHI2Edge(address, data);
		}
		return;
	}
	flashWriteCommandIsHiROM = method.high;
	flashWriteToggleDotClockIterations = method.dotClockIterations;
	RegisterDelayMicroSeconds = method.registerDelay;
	flashWriteCommandExtraClocking = method.extraClocking;
	SendChipCommand(address, data);
}

std::string ProbeReadBytes(int programmerSlot, int count)
{
	EF3SelectProgrammerSlot(programmerSlot);
	std::string text;
	char hex[8];
	for (int high = 0; high < 2; high++)
	{
		text += high ? " ROMH" : "ROML";
		for (int address = 0; address < count; address++)
		{
			snprintf(hex, sizeof(hex), " %02x", high ? GetDataROMH(address) : GetDataROML(address));
			text += hex;
		}
	}
	return text;
}

void Probe(void)
{
	const int kMaxProgrammerSlots = 5;
	// The settings of the existing write options for Megabyter and Gmod2 from ReadMe.md. The C64MegaCart default settings
	// are left out: they select ROMH while R/W stays read, so any other cartridge drives the data bus at the same time.
	const ProbeMethod methods[] = {
		{ "PHI2 edge, ROML", true, false, 0, 0, false },
		{ "PHI2 edge, ROMH", true, true, 0, 0, false },
		{ "Megabyter settings", false, false, 4, 1, true },
		{ "Gmod2 settings", false, true, 0, 0, true },
	};
	struct Addresses { const char* name; int first; int second; };
	const Addresses addressSets[] = { { "$aaa/$555", 0xaaa, 0x555 },{ "$555/$2aa", 0x555, 0x2aa } };

	// Keep the settings of the command line
	bool savedHigh = flashWriteCommandIsHiROM;
	int savedDotClock = flashWriteToggleDotClockIterations;
	int savedDelay = RegisterDelayMicroSeconds;
	bool savedExtra = flashWriteCommandExtraClocking;
	bool savedReversed = flashCommandsReversed;
	flashCommandsReversed = false;

	printf("Probing programmer slots 1 to %d, only the flash ID is read, nothing is erased or written\n", kMaxProgrammerSlots);
	std::string before[kMaxProgrammerSlots];
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		SelectProgrammerSlotForLines(programmerSlot);
		int game = digitalRead(26);
		int exrom = digitalRead(25);
		before[programmerSlot] = ProbeReadBytes(programmerSlot, 16);
		EF3SelectProgrammerSlot(programmerSlot);
		int io1Bank = GetDataIO1(0);
		int io1Slot = GetDataIO1(1);
		printf("Programmer slot %d: _GAME=%d _EXROM=%d, $de00 reads $%02x, $de01 reads $%02x\n", programmerSlot + 1, game, exrom, io1Bank, io1Slot);
		printf("  data      %s\n", before[programmerSlot].c_str());
	}

	for (const Addresses& addresses : addressSets)
	{
		for (const ProbeMethod& method : methods)
		{
			printf("Flash ID with %s, %s:\n", addresses.name, method.name);
			for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
			{
				// Autoselect again for every programmer slot: reading one slot can end it in all of them
				// (on a Gmod2 the ROMH read after the first slot did)
				ProbeSend(method, addresses.first, 0xaa);
				ProbeSend(method, addresses.second, 0x55);
				ProbeSend(method, addresses.first, 0x90);
				printf("  slot %d   %s\n", programmerSlot + 1, ProbeReadBytes(programmerSlot, 4).c_str());
				// Back to read mode with the same method, and with both select lines
				ProbeSend(method, 0, 0xf0);
				SetDataROMLWithPHI2Edge(0, 0xf0);
				SetDataROMHWithPHI2Edge(0, 0xf0);
			}
		}
	}

	// The GMod2 only writes to its flash with $de00 bit 7 (write enable) and bit 6 set, the commands go over ROMH
	// (gmod2.c of VICE). The register is written with all write methods and set back to 0 the same way afterwards:
	// on a Megabyter $c0 selects another bank, and on a Magic Desk bit 7 turns the cartridge off until then.
	auto setIO1 = [&](int value)
		{
			SetDataIO1WithPHI2Edge(0, value);
			flashWriteToggleDotClockIterations = 0;
			SetDataIO1(0, value);
			flashWriteToggleDotClockIterations = 4;
			SetDataIO1(0, value);
		};
	const ProbeMethod gmod2Methods[] = {
		{ "Gmod2 settings", false, true, 0, 0, true },
		{ "PHI2 edge, ROMH", true, true, 0, 0, false },
	};
	for (const ProbeMethod& method : gmod2Methods)
	{
		printf("Flash ID with $de00 = $c0, $555/$2aa, %s:\n", method.name);
		for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
		{
			setIO1(0xc0);
			ProbeSend(method, 0x555, 0xaa);
			ProbeSend(method, 0x2aa, 0x55);
			ProbeSend(method, 0x555, 0x90);
			printf("  slot %d   %s\n", programmerSlot + 1, ProbeReadBytes(programmerSlot, 4).c_str());
			ProbeSend(method, 0, 0xf0);
			SetDataROMLWithPHI2Edge(0, 0xf0);
			SetDataROMHWithPHI2Edge(0, 0xf0);
			setIO1(0x00);
		}
	}

	flashWriteCommandIsHiROM = savedHigh;
	flashWriteToggleDotClockIterations = savedDotClock;
	RegisterDelayMicroSeconds = savedDelay;
	flashWriteCommandExtraClocking = savedExtra;
	flashCommandsReversed = savedReversed;

	// The cartridges must be back in read mode
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		std::string after = ProbeReadBytes(programmerSlot, 16);
		printf("Programmer slot %d: data afterwards %s\n", programmerSlot + 1, after == before[programmerSlot] ? "the same as before" : ("DIFFERENT: " + after).c_str());
	}
	EF3SelectProgrammerSlot(theActiveSlot);
}

// --probeio1: tries several ways to write $de00 and shows whether a Magic Desk takes the value. $80 turns a Magic
// Desk off (_EXROM=1), bank 1 shows other data, $00 turns it on again. Two of the ways keep IO1 active while PHI2 is
// low, then an EasyFlash 3 drives the data bus too, so this is only for a Magic Desk alone in the programmer.
void ProbeIO1WriteC64Cycle(int address, int data, bool phi2FallsDuringIO1, bool withPHI2)
{
	DataLatchOut::SetAddress(address);
	DataLatchOut::SetData(data);
	C64Control::ClearPHI2();
	C64Control::SetDataLatchOut();
	C64Control::SetWrite();
	C64Control::UpdateLatch();
	if (withPHI2)
	{
		C64Control::SetPHI2();
	}
	C64Control::SetIO1();
	C64Control::UpdateLatch();
	delayMicroseconds(2);
	if (phi2FallsDuringIO1)
	{
		// Like the C64: PHI2 falls first, IO1 and the data stay a little longer
		C64Control::ClearPHI2();
		C64Control::UpdateLatch();
		delayMicroseconds(2);
	}
	C64Control::ClearIO1();
	C64Control::UpdateLatch();
	delayMicroseconds(2);
	C64Control::SetRead();
	C64Control::ClearDataLatchOut();
	C64Control::UpdateLatch();
}

void ProbeIO1(void)
{
	struct Method { const char* name; int kind; };
	const Method methods[] = {
		{ "SetDataIO1, dot clock 0", 0 },
		{ "SetDataIO1, dot clock 4", 1 },
		{ "PHI2 edge", 2 },
		{ "PHI2 high, PHI2 falls during IO1", 3 },
		{ "PHI2 low during IO1", 4 },
	};
	auto write = [](int kind, int value)
		{
			int savedDotClock = flashWriteToggleDotClockIterations;
			switch (kind)
			{
			case 0: flashWriteToggleDotClockIterations = 0; SetDataIO1(0, value); break;
			case 1: flashWriteToggleDotClockIterations = 4; SetDataIO1(0, value); break;
			case 2: SetDataIO1WithPHI2Edge(0, value); break;
			case 3: ProbeIO1WriteC64Cycle(0, value, true, true); break;
			case 4: ProbeIO1WriteC64Cycle(0, value, false, false); break;
			}
			flashWriteToggleDotClockIterations = savedDotClock;
		};
	auto state = [](void)
		{
			SelectProgrammerSlotForLines(theActiveSlot);
			char text[64];
			snprintf(text, sizeof(text), "_EXROM=%d ROML %02x %02x %02x %02x", digitalRead(25), GetDataROML(0), GetDataROML(1), GetDataROML(2), GetDataROML(3));
			return std::string(text);
		};

	printf("Writing $de00 in programmer slot %d, only for a Magic Desk alone in the programmer\n", theActiveSlot + 1);
	printf("Before:  %s\n", state().c_str());
	for (const Method& method : methods)
	{
		printf("%s:\n", method.name);
		write(method.kind, 0x80);
		printf("  $80 -> %s\n", state().c_str());
		write(method.kind, 0x00);
		printf("  $00 -> %s\n", state().c_str());
		write(method.kind, 0x01);
		printf("  $01 -> %s\n", state().c_str());
		write(method.kind, 0x00);
		printf("  $00 -> %s\n", state().c_str());
	}
}
