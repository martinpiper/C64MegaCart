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
#include <functional>
#include <vector>
#include "EF3.h"
#include "IDE64.h"
#include "RetroReplay.h"

// Retro Replay (Individual Computers), after Inside_Replay.txt (wiki.icomp.de), VICE retroreplay.c and the
// FlashUtility 3.8y of https://gitlab.icomp.de/c64-dev/replay (Flasher.src).
// 128 KB AMD 29F010 in two halves of 64 KB (8 banks of 8 KB each). The bank jumper selects the half that starts: open
// the upper half ("bank 1" of the FlashUtility), set the lower half ("bank 2"). The flash can only be written with the
// flash jumper set; then the cartridge starts with $de00 = $02 (off), $de00 bits 0-1 only map ROML, and with the bank
// jumper set as well, $de01 bit 5 selects the half (1 upper, 0 lower; checked on a real Retro Replay on piper1: VICE has
// it the other way round). $de00/$de01 read: bit 0 flash jumper, bits 3/4/7
// the bank. Flash commands as in the FlashUtility: $aa to $9555 in bank 2 ($5555 of the chip), $55 to $8aaa in bank 1
// ($2aaa), the command to $9555 in bank 2; the bank is set with $de01 between the writes. Sectors of 16 KB.
// The MACH logic makes every write cycle three dot clock cycles long. The programmer has no dot clock, so every write
// pulses the dot clock line (the flash write bit of the C64 control latch) during a C64 like write cycle: --rrdotclock
// sets how often (default 8, as many as one C64 cycle has; 0: none).
// The MACH logic counts the dot clock: a write was lost (an erase or a byte program command that never started) when
// the pulses since the last write were not a multiple of 8, and every read gives 2. Found on piper2 (2026-11-26): without
// this, 2 of 4 writes of a backup waited 60 s for a sector erase that had not started, and after the erases every
// second byte program was lost; with the pulses filled up to a multiple of 8 before each write, none in 16 writes.
int sRrDotClocks = 8;
static int sRrDotPhase = 0;	// dot clock pulses since the last write, modulo 8

static void RrDotClockPulse(void)
{
	C64Control::SetFlashWrite();
	C64Control::UpdateLatch();
	C64Control::ClearFlashWrite();
	C64Control::UpdateLatch();
	sRrDotPhase = (sRrDotPhase + 1) & 7;
}

void RrWrite(int address, int value, void (*select)(void), void (*deselect)(void))
{
	// Fill the pulses of the reads since the last write up to a multiple of 8 (no select line active)
	while (sRrDotClocks > 0 && sRrDotPhase != 0)
	{
		RrDotClockPulse();
	}
	DataLatchOut::SetAddress(address);
	DataLatchOut::SetData(value);
	C64Control::ClearPHI2();
	C64Control::SetDataLatchOut();
	C64Control::SetWrite();
	C64Control::UpdateLatch();
	C64Control::SetPHI2();
	select();
	C64Control::UpdateLatch();
	for (int i = 0; i < sRrDotClocks; i++)
	{
		RrDotClockPulse();
	}
	delayMicroseconds(1);
	C64Control::ClearPHI2();
	C64Control::UpdateLatch();
	deselect();
	C64Control::UpdateLatch();
	C64Control::SetRead();
	C64Control::ClearDataLatchOut();
	C64Control::SetPHI2();
	C64Control::UpdateLatch();
}

void RrWriteIO1(int reg, int value)
{
	RrWrite(0xde00 | reg, value, C64Control::SetIO1, C64Control::ClearIO1);
}

void RrWriteROML(int address, int value)
{
	RrWrite(0x8000 | (address & 0x1fff), value, C64Control::SetLowROM, C64Control::ClearLowROM);
}

int RrStatus(void)
{
	return GetDataIO1(0xde01);
}

// The flash only answers a read after the MACH logic saw the dot clock: without any pulse ROML read $ff, with 1, 8 or
// 16 pulses while ROML is selected the ROM ("CYBERPUNX RETRO REPLAY 64KB - 3.8B", piper1, 2026-11-25). The register
// reads ($de00/$de01) need none.
static const int kRrReadDotClocks = 2;
static const int kRrReadsAfterBank = 4;

// A read with the dot clock pulses while the select line is active
static int RrReadPulsed(int address, void (*select)(void), void (*deselect)(void))
{
	DataLatchOut::SetAddress(address);
	C64Control::SetRead();
	C64Control::SetPHI2();
	select();
	C64Control::UpdateLatch();
	for (int i = 0; i < kRrReadDotClocks; i++)
	{
		RrDotClockPulse();
	}
	delayMicroseconds(1);
	int value = GetInputByte();
	deselect();
	C64Control::UpdateLatch();
	return value;
}

int RrReadROML(int address)
{
	return RrReadPulsed(0x8000 | (address & 0x1fff), C64Control::SetLowROM, C64Control::ClearLowROM);
}

// The clock port ($de02-$de0f) needs the dot clock pulses too: without them it reads $ff, with 1 or more the CS8900A
// of an RR-Net (piper1, 2026-11-25)
static int RrReadIO1(int address)
{
	return RrReadPulsed(0xde00 | (address & 0xff), C64Control::SetIO1, C64Control::ClearIO1);
}

// A read right after a write (bank register, flash command): the first one or two reads give $ff, so some reads are
// left out, then the byte is read until two reads in a row are the same
// The first reads after a write, then until two in a row are the same
static int RrReadSettled(int (*read)(int), int address)
{
	for (int i = 0; i < kRrReadsAfterBank; i++)
	{
		read(address);
	}
	int previous = read(address), now = read(address);
	for (int tries = 0; now != previous && tries < 10; tries++)
	{
		previous = now;
		now = read(address);
	}
	return now;
}

int RrReadROMLSettled(int address)
{
	return RrReadSettled(RrReadROML, address);
}

// The 8 KB of the bank that is selected, right after the bank write: the first reads give $ff (piper1, 2026-11-25; two
// in a row in some runs, so two equal reads do not find it), so 4 reads are left out, then every byte is read until
// two reads in a row are the same, as --read does
void RrReadBank(unsigned char* out)
{
	for (int i = 0; i < kRrReadsAfterBank; i++)
	{
		RrReadROML(0);
	}
	for (int offset = 0; offset < 0x2000; offset++)
	{
		int previous = RrReadROML(offset), now = RrReadROML(offset);
		for (int tries = 0; now != previous && tries < 10; tries++)
		{
			previous = now;
			now = RrReadROML(offset);
		}
		out[offset] = (unsigned char) now;
	}
}

void RrReset(void)
{
	InterfaceControl::SetReset();
	InterfaceControl::UpdateLatch();
	delay(10);
	InterfaceControl::ClearReset();
	InterfaceControl::UpdateLatch();
	delay(10);
}

// The $de01 value of a bank (0-7) in a half, as bank1tab/bank2tab of the FlashUtility (bit 0 is set there as well)
int RrBankValue(int bank, bool lower)
{
	return 0x01 | ((bank & 3) << 3) | ((bank & 4) << 5) | (lower ? 0 : 0x20);
}

void RrCommand(int command)
{
	RrWriteIO1(1, 0x11);
	RrWriteROML(0x1555, 0xaa);
	RrWriteIO1(1, 0x09);
	RrWriteROML(0x0aaa, 0x55);
	RrWriteIO1(1, 0x11);
	RrWriteROML(0x1555, command);
}

void RrReadReset(void)
{
	RrCommand(0xf0);
	delay(1);
}

// Every write goes to all programmer slots: the others must be empty, or read the same as the active slot
bool RrCheckOtherSlots(void)
{
	const int kMaxProgrammerSlots = 5;
	unsigned char active[16];
	EF3SelectProgrammerSlot(theActiveSlot);
	int activeStatus = RrStatus();
	for (int i = 0; i < 16; i++)
	{
		active[i] = (unsigned char) RrReadROML(i);
	}
	bool ok = true;
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		if (programmerSlot == theActiveSlot)
		{
			continue;
		}
		EF3SelectProgrammerSlot(programmerSlot);
		bool empty = digitalRead(26) == 1 && digitalRead(25) == 1 && RrStatus() == 0xff;
		bool same = RrStatus() == activeStatus;
		for (int i = 0; i < 16; i++)
		{
			int value = RrReadROML(i);
			empty = empty && value == 0xff;
			same = same && value == active[i];
		}
		if (!empty && !same)
		{
			printf("Programmer slot %d is not empty, it would get the same writes. Take the cartridge out\n", programmerSlot + 1);
			ok = false;
		}
	}
	EF3SelectProgrammerSlot(theActiveSlot);
	return ok;
}

// Writes the bank bits to $de01 and $de00 and checks them in the status register (bits 3/4/7, bit 0 is the flash
// jumper). True when the Retro Replay took both writes.
bool RrRegistersAnswer(int& status)
{
	bool ok = true;
	for (int bank : { 3, 4, 0 })
	{
		int bits = ((bank & 3) << 3) | ((bank & 4) << 5);
		RrWriteIO1(1, bits);
		status = RrStatus();
		ok = ok && (status & 0x98) == bits;
		RrWriteIO1(0, bits);
		status = RrStatus();
		ok = ok && (status & 0x98) == bits;
	}
	return ok;
}

// --proberr: which way of writing the registers the Retro Replay takes. Only the bank bits of $de00/$de01 are written
// and read back, the flash is not touched. Ends with a reset.
bool RrProbe(void)
{
	if (!RrCheckOtherSlots())
	{
		return false;
	}
	struct Method { const char* name; int dotClocks; };
	const Method methods[] = { { "C64 cycle without dot clock", 0 }, { "C64 cycle with 3 dot clock pulses", 3 },
		{ "C64 cycle with 8 dot clock pulses", 8 }, { "C64 cycle with 16 dot clock pulses", 16 } };
	int saved = sRrDotClocks;
	bool any = false;
	for (const Method& method : methods)
	{
		RrReset();
		EF3SelectProgrammerSlot(theActiveSlot);
		int before = RrStatus();
		sRrDotClocks = method.dotClocks;
		int status;
		bool ok = RrRegistersAnswer(status);
		printf("%-36s status before $%02x, after $%02x: %s\n", method.name, before, status, ok ? "the bank bits read back" : "no");
		any = any || ok;
	}
	sRrDotClocks = saved;
	RrReset();
	if (!any)
	{
		printf("No way of writing reached the Retro Replay registers (or there is no Retro Replay in programmer slot %d)\n", theActiveSlot + 1);
	}
	return any;
}

// Reset, check the registers, with the flash jumper: $de00 = $03 (8K, ROML), the read/reset command
// The halves as the FlashUtility of the Retro Replay names them: bank 1 the upper, bank 2 the lower half
static const char* RrHalfName(bool lower)
{
	return lower ? "lower half (bank 2 of the FlashUtility)" : "upper half (bank 1 of the FlashUtility)";
}

// What is needed on the C64 after the flash was written
static const char* kRrAfterFlash = "For the C64 remove the flash jumper: with the bank jumper open the upper half (bank 1) starts, with it set the lower half (bank 2)";

bool RrPrepare(bool needFlashJumper, int& status)
{
	if (!RrCheckOtherSlots())
	{
		return false;
	}
	RrReset();
	EF3SelectProgrammerSlot(theActiveSlot);
	// Now and then the status read $ff right after the reset (2 of about 25 runs on piper1, 2026-11-25): up to 3 tries,
	// each after a reset
	bool answer = RrRegistersAnswer(status);
	for (int tries = 1; !answer && tries < 3; tries++)
	{
		RrReset();
		EF3SelectProgrammerSlot(theActiveSlot);
		answer = RrRegistersAnswer(status);
		if (answer)
		{
			printf("The Retro Replay answered at try %d\n", tries + 1);
		}
	}
	if (!answer)
	{
		printf("No Retro Replay in programmer slot %d: the bank bits of $de00/$de01 do not read back (status $%02x). --proberr shows which way of writing works, --rrdotclock sets it\n", theActiveSlot + 1, status);
		RrReset();
		return false;
	}
	bool flashJumper = status & 1;
	if (needFlashJumper && !flashJumper)
	{
		// The jumpers may be changed with the power on (Individual Computers: "All jumpers of the Retro Replay are
		// hot-pluggable"), so it waits for them as the IDE64 options wait for the PGM jumper
		Ide64WaitForButton("The flash jumper of the Retro Replay is not set. Set the flash jumper and the bank jumper now (the power may stay on), then press the button. Nothing was written so far");
		RrReset();
		EF3SelectProgrammerSlot(theActiveSlot);
		RrRegistersAnswer(status);
		flashJumper = status & 1;
		if (!flashJumper)
		{
			printf("The flash jumper of the Retro Replay is still not set (status $%02x). Nothing was written\n", status);
			RrReset();
			return false;
		}
		printf("The flash jumper is set now\n");
	}
	if (flashJumper)
	{
		RrWriteIO1(0, 0x03);
		RrReadReset();
	}
	return true;
}

void RrLeave(bool flashJumper)
{
	if (flashJumper)
	{
		RrReadReset();
		RrWriteIO1(1, 0x01);
	}
	RrReset();
}

// One half (64 KB) through ROML. With the flash jumper the half is selected with $de01 bit 5 (needs the bank jumper),
// without it the half that starts is read with the bank bits of $de00.
void RrReadHalf(bool flashJumper, bool lower, unsigned char* data)
{
	for (int bank = 0; bank < 8; bank++)
	{
		if (flashJumper)
		{
			RrWriteIO1(1, RrBankValue(bank, lower));
		}
		else
		{
			RrWriteIO1(0, ((bank & 3) << 3) | ((bank & 4) << 5));
		}
		EF3SelectProgrammerSlot(theActiveSlot);
		RrReadBank(data + bank * 0x2000);
	}
}

// Reads a half until two reads in a row are the same (at most 5 reads)
bool RrReadHalfStable(bool flashJumper, bool lower, std::vector<unsigned char>& data)
{
	std::vector<unsigned char> again(0x10000);
	data.resize(0x10000);
	RrReadHalf(flashJumper, lower, data.data());
	for (int reads = 1; reads < 5; reads++)
	{
		RrReadHalf(flashJumper, lower, again.data());
		if (again == data)
		{
			return true;
		}
		data.swap(again);
	}
	return false;
}

// The name of the ROM in a half: the longest printable text around a known name (for example "CYBERPUNX RETRO REPLAY
// 64KB - 3.8B"), or empty/unknown content
std::string RrRomName(const std::vector<unsigned char>& half)
{
	if (std::all_of(half.begin(), half.end(), [](unsigned char b) { return b == 0xff; }))
	{
		return "empty";
	}
	auto printable = [](unsigned char c) { return c >= 0x20 && c <= 0x5f; };
	const char* names[] = { "RETRO REPLAY", "ACTION REPLAY", "NORDIC REPLAY", "NORDIC POWER", "ATOMIC POWER", "SUPER SNAPSHOT" };
	std::string best;
	for (const char* name : names)
	{
		std::string pattern = name;
		for (auto it = half.begin(); (it = std::search(it, half.end(), pattern.begin(), pattern.end())) != half.end(); ++it)
		{
			auto first = it, last = it + pattern.size();
			while (first != half.begin() && printable(*(first - 1)) && it - first < 40) --first;
			while (last != half.end() && printable(*last) && last - it < 60) ++last;
			std::string text(first, last);
			text.erase(0, text.find_first_not_of(' '));
			text.erase(text.find_last_not_of(' ') + 1);
			if (text.size() > best.size())
			{
				best = text;
			}
		}
	}
	return best.empty() ? "unknown content" : "\"" + best + "\"";
}

// An RR-Net on the clock port of the Retro Replay (wiki.icomp.de/wiki/RR-Net): $de01 bit 0 turns the clock port on,
// then the CS8900A is in $de02-$de0f: PacketPage pointer $de02/$de03, data $de04/$de05 (product ID $630e at PacketPage
// $0000, the revision at $0002). On an RR-Net MK3, $de0c-$de0f read the end of its EEPROM: MAC_LO, MAC_HI, check byte 0
// (lo ^ hi ^ $55) and 1 ((check0 + lo + hi) ^ $aa), as the tool of the rrnetmk3 repository of Individual Computers
// checks them. The reads need the dot clock pulses, and the first ones after a write give $ff (as the flash).
static int RrClockPortRead(int pointer)
{
	RrWriteIO1(0x02, pointer & 0xff);
	RrWriteIO1(0x03, pointer >> 8);
	EF3SelectProgrammerSlot(theActiveSlot);
	return RrReadSettled(RrReadIO1, 0x04) | (RrReadSettled(RrReadIO1, 0x05) << 8);
}

// Reads the RR-Net on the clock port: the product ID and revision of the CS8900A and the 4 bytes $de0c-$de0f. False
// without a CS8900A.
bool RrReadClockPort(int de01, int& id, int& revision, unsigned char mac[4], bool& valid)
{
	RrWriteIO1(1, de01 | 0x01);
	id = RrClockPortRead(0x0000);
	revision = RrClockPortRead(0x0002);
	EF3SelectProgrammerSlot(theActiveSlot);
	for (int i = 0; i < 4; i++)
	{
		mac[i] = (unsigned char) RrReadSettled(RrReadIO1, 0x0c + i);
	}
	valid = mac[2] == (mac[0] ^ mac[1] ^ 0x55) && mac[3] == (((mac[0] + mac[1] + mac[2]) & 0xff) ^ 0xaa);
	RrWriteIO1(1, de01 & ~0x01);
	return id == 0x630e;
}

// The revision of the CS8900A from the bits 8-12 of PacketPage $0002 (data sheet: B $07, C $08, D $09, F $0a)
static const char* RrCs8900Revision(int revision)
{
	switch ((revision >> 8) & 0x1f)
	{
		case 0x07: return "B";
		case 0x08: return "C";
		case 0x09: return "D";
		case 0x0a: return "F";
	}
	return "?";
}

void RrShowClockPort(int de01)
{
	int id, revision;
	unsigned char mac[4];
	bool valid;
	if (!RrReadClockPort(de01, id, revision, mac, valid))
	{
		printf("Clock port: no RR-Net (no CS8900A, PacketPage $0000 reads $%04x)\n", id);
	}
	else if (valid)
	{
		printf("Clock port: RR-Net MK3 (CS8900A revision %s), MAC 28:CD:4C:FF:%02X:%02X (check bytes match)\n",
			RrCs8900Revision(revision), mac[0], mac[1]);
	}
	else if (mac[2] == (mac[0] ^ mac[1] ^ 0x55))
	{
		// An RR-Net MK3 with the MAC 28:CD:4C:FF:FA:13 on its label read fa 13 bc 0f (piper1, 2026-11-25): check byte 0
		// matches, check byte 1 not ($63 by the formula of the tool)
		printf("Clock port: RR-Net MK3 (CS8900A revision %s), MAC 28:CD:4C:FF:%02X:%02X (check byte 0 matches, check byte 1 is $%02x, expected $%02x)\n",
			RrCs8900Revision(revision), mac[0], mac[1], mac[3], ((mac[0] + mac[1] + mac[2]) & 0xff) ^ 0xaa);
	}
	else
	{
		printf("Clock port: RR-Net (CS8900A revision %s), $de0c-$de0f read %02x %02x %02x %02x: the check bytes of an RR-Net MK3 do not match, so no MAC is known\n",
			RrCs8900Revision(revision), mac[0], mac[1], mac[2], mac[3]);
	}
}

// --rrid: the jumpers, the flash ID (with the flash jumper) and what is in the halves
bool RrID(void)
{
	int status;
	if (!RrPrepare(false, status))
	{
		return false;
	}
	bool flashJumper = status & 1;
	printf("Retro Replay in programmer slot %d, status $%02x, flash jumper %s\n", theActiveSlot + 1, status, flashJumper ? "set" : "not set");
	std::vector<unsigned char> upper, lower;
	if (!flashJumper)
	{
		RrReadHalfStable(false, false, upper);
		printf("The half that starts: %s (without the flash jumper it is not known which half that is: with the bank jumper open the upper half, bank 1, with it set the lower half, bank 2)\n", RrRomName(upper).c_str());
		RrShowClockPort(0x00);
		RrLeave(false);
		return true;
	}
	int normal0 = RrReadROMLSettled(0), normal1 = RrReadROMLSettled(1);
	RrCommand(0x90);
	delay(1);
	RrWriteIO1(1, RrBankValue(0, false));
	EF3SelectProgrammerSlot(theActiveSlot);
	int manufacturer = RrReadROMLSettled(0), device = RrReadROMLSettled(1);
	RrReadReset();
	bool idOk = manufacturer == 0x01 && device == 0x20 && !(normal0 == manufacturer && normal1 == device);
	printf("Flash ID $%02x $%02x%s\n", manufacturer, device, idOk ? " (AMD 29F010)" : manufacturer == normal0 && device == normal1 ? ": the flash did not answer the autoselect command" : ", not an AMD 29F010");
	RrReadHalfStable(true, false, upper);
	RrReadHalfStable(true, true, lower);
	printf("Upper half (bank 1 of the FlashUtility, starts with the bank jumper open): %s\n", RrRomName(upper).c_str());
	if (upper == lower)
	{
		printf("Lower half (bank 2): reads the same as the upper half. The bank jumper is probably not set (without it only the upper half, bank 1, can be reached), or both halves hold the same ROM\n");
	}
	else
	{
		printf("Lower half (bank 2 of the FlashUtility, starts with the bank jumper set): %s, the bank jumper is set\n", RrRomName(lower).c_str());
	}
	RrShowClockPort(RrBankValue(0, false));
	RrLeave(true);
	printf("%s\n", kRrAfterFlash);
	return idOk;
}

// --readrr <file>: with both jumpers the whole flash (128 KB, the upper half first as in VICE), without the flash
// jumper the half that starts (64 KB)
bool RrRead(const char* filename)
{
	int status;
	if (!RrPrepare(false, status))
	{
		return false;
	}
	bool flashJumper = status & 1;
	std::vector<unsigned char> upper, lower, data;
	bool ok = RrReadHalfStable(flashJumper, false, upper);
	data = upper;
	if (flashJumper)
	{
		ok = ok && RrReadHalfStable(true, true, lower);
		data.insert(data.end(), lower.begin(), lower.end());
	}
	RrLeave(flashJumper);
	if (!ok)
	{
		printf("Reading the Retro Replay gave other data each time, nothing was written to %s\n", filename);
		return false;
	}
	if (!WriteFile(filename, data.data(), (int) data.size()))
	{
		return false;
	}
	if (flashJumper)
	{
		printf("Read 128 KB of the Retro Replay to %s: the upper half, bank 1 (%s), and the lower half, bank 2 (%s)%s\n", filename, RrRomName(upper).c_str(),
			RrRomName(lower).c_str(), upper == lower ? ". Both read the same: is the bank jumper set?" : "");
		printf("%s\n", kRrAfterFlash);
	}
	else
	{
		printf("Read the 64 KB that start to %s (%s). For both halves (bank 1 and bank 2) set the flash jumper and the bank jumper\n", filename, RrRomName(upper).c_str());
	}
	return true;
}

bool RrLoadImage(const char* filename, std::vector<unsigned char>& image)
{
	FILE* fp = fopen(filename, "rb");
	if (!fp)
	{
		printf("Cannot open %s\n", filename);
		return false;
	}
	std::vector<unsigned char> file;
	unsigned char buffer[65536];
	size_t got;
	while ((got = fread(buffer, 1, sizeof(buffer), fp)) > 0)
	{
		file.insert(file.end(), buffer, buffer + got);
	}
	fclose(fp);
	image.clear();
	if (file.size() >= 0x40 && memcmp(file.data(), "C64 CARTRIDGE   ", 16) == 0)
	{
		int hardwareID = file[0x16] << 8 | file[0x17];
		if (hardwareID != 36)
		{
			printf("%s is a CRT file with hardware ID %d, not a Retro Replay (36)\n", filename, hardwareID);
			return false;
		}
		size_t pos = (size_t) (file[0x10] << 24 | file[0x11] << 16 | file[0x12] << 8 | file[0x13]);
		while (pos + 16 <= file.size() && memcmp(&file[pos], "CHIP", 4) == 0)
		{
			size_t length = (size_t) (file[pos + 4] << 24 | file[pos + 5] << 16 | file[pos + 6] << 8 | file[pos + 7]);
			int bank = file[pos + 10] << 8 | file[pos + 11];
			int size = file[pos + 14] << 8 | file[pos + 15];
			if (length < 16 || pos + 16 + size > file.size() || bank > 15 || size > 0x2000)
			{
				printf("%s: CHIP packet at $%zx is not an 8 KB bank 0-15\n", filename, pos);
				return false;
			}
			if (image.size() < (size_t) (bank + 1) * 0x2000)
			{
				image.resize((bank + 1) * 0x2000, 0xff);
			}
			memcpy(&image[bank * 0x2000], &file[pos + 16], size);
			pos += length;
		}
	}
	else
	{
		image = file;
	}
	if (image.empty() || image.size() % 0x2000 != 0 || image.size() > 0x20000)
	{
		printf("%s has %zu bytes: a Retro Replay image has 8, 16, 32 or 64 KB (one half) or 128 KB (both halves)\n", filename, image.size());
		return false;
	}
	return true;
}

// Waits until a byte of the flash reads the expected value (data polling), false after the timeout
bool RrWaitFor(int offset, int value, int timeoutMilliseconds)
{
	auto start = std::chrono::steady_clock::now();
	EF3SelectProgrammerSlot(theActiveSlot);
	// The first reads after a write give $ff: after an erase that would look done at once
	for (int i = 0; i < kRrReadsAfterBank; i++)
	{
		RrReadROML(offset);
	}
	while (RrReadROML(offset) != value || RrReadROML(offset) != value)
	{
		if (std::chrono::steady_clock::now() - start > std::chrono::milliseconds(timeoutMilliseconds))
		{
			return false;
		}
	}
	return true;
}

// Right after the erase command: whether the erase runs (bit 6 toggles between two reads) or is already done ($ff).
// 64 pairs of reads, a fraction of a millisecond; a running erase toggles from the second read on (piper2).
static bool RrEraseStarted(int offset)
{
	EF3SelectProgrammerSlot(theActiveSlot);
	// The first reads after a write give $ff
	for (int i = 0; i < kRrReadsAfterBank; i++)
	{
		RrReadROML(offset);
	}
	int previous = RrReadROML(offset);
	for (int i = 0; i < 128; i++)
	{
		int now = RrReadROML(offset);
		if (((now ^ previous) & 0x40) != 0 || (now == 0xff && previous == 0xff))
		{
			return true;
		}
		previous = now;
	}
	return false;
}

// Writes one sector (16 KB, banks 2n and 2n+1) of a half, as the FlashUtility does: erase only when a bit must go from
// 0 to 1 (sector erase, $30 to $8000 of the sector), byte program with data polling, the sector compared 3 times, up
// to 5 attempts. The sector is left out when it is already the same.
bool RrWriteSector(bool lower, int sector, const unsigned char* data, bool& written)
{
	written = false;
	auto readSector = [&](std::vector<unsigned char>& out)
	{
		out.resize(0x4000);
		for (int b = 0; b < 2; b++)
		{
			RrWriteIO1(1, RrBankValue(sector * 2 + b, lower));
			EF3SelectProgrammerSlot(theActiveSlot);
			RrReadBank(out.data() + b * 0x2000);
		}
	};
	std::vector<unsigned char> flash;
	for (int attempt = 0; attempt < 5; attempt++)
	{
		readSector(flash);
		if (memcmp(flash.data(), data, 0x4000) == 0)
		{
			return true;
		}
		bool erase = false;
		for (int i = 0; i < 0x4000; i++)
		{
			erase = erase || ((flash[i] ^ data[i]) & data[i]) != 0;
		}
		written = true;
		if (erase)
		{
			RrCommand(0x80);
			RrWriteIO1(1, 0x11);
			RrWriteROML(0x1555, 0xaa);
			RrWriteIO1(1, 0x09);
			RrWriteROML(0x0aaa, 0x55);
			RrWriteIO1(1, RrBankValue(sector * 2, lower));
			RrWriteROML(0, 0x30);
			// A running erase toggles bit 6 with every read (from the second read on). Reads that stay the same and
			// are not $ff: the command did not start the erase, so the next attempt sends it again at once instead of
			// waiting for the timeout below.
			if (!RrEraseStarted(0))
			{
				printf("Erasing sector %d did not start (the flash reads $%02x), sending the command again\n", sector, RrReadROML(0));
				RrReadReset();
				continue;
			}
			// The wiki suggests 60 s as the timeout of a sector erase
			if (!RrWaitFor(0, 0xff, 60000))
			{
				printf("Erasing sector %d takes too long\n", sector);
				RrReadReset();
				continue;
			}
			std::fill(flash.begin(), flash.end(), 0xff);
		}
		// A byte that does not arrive is programmed again in the next attempt. 8 in a row: the flash does not take the
		// writes, this attempt stops (otherwise a flash that takes nothing would wait 10 ms for every byte).
		int missedInARow = 0;
		for (int i = 0; i < 0x4000 && missedInARow < 8; i++)
		{
			if (flash[i] == data[i] || (flash[i] & data[i]) != data[i])
			{
				continue;
			}
			RrCommand(0xa0);
			RrWriteIO1(1, RrBankValue(sector * 2 + i / 0x2000, lower));
			RrWriteROML(i & 0x1fff, data[i]);
			if (RrWaitFor(i & 0x1fff, data[i], 10))
			{
				missedInARow = 0;
			}
			else
			{
				missedInARow++;
				RrReadReset();
			}
		}
		bool same = true;
		for (int pass = 0; pass < 3 && same; pass++)
		{
			readSector(flash);
			same = memcmp(flash.data(), data, 0x4000) == 0;
		}
		if (same)
		{
			return true;
		}
	}
	return false;
}

// --writerr <file> [upper|lower]: an image of one half (8-64 KB, from bank 0 on) into the given half (default: the
// upper half, which starts with the bank jumper open), or 128 KB into both halves (the upper half first in the file, as
// --readrr writes it). Needs the flash jumper and the bank jumper.
bool RrWriteImage(const char* filename, const char* which)
{
	std::vector<unsigned char> image;
	if (!RrLoadImage(filename, image))
	{
		return false;
	}
	bool both = image.size() == 0x20000;
	bool lower = which && strcasecmp(which, "lower") == 0;
	if (which && !both && strcasecmp(which, "lower") != 0 && strcasecmp(which, "upper") != 0)
	{
		printf("--writerr: the half is \"upper\" or \"lower\", not \"%s\"\n", which);
		return false;
	}
	int status;
	if (!RrPrepare(true, status))
	{
		return false;
	}
	bool macFromClockPort = false;
	// An RR-Net firmware (8 KB, its last 12 bytes are the IP, 28:CD:4C:FF, MAC_HI, MAC_LO and two check bytes): on the
	// Retro Replay the firmware takes the MAC from its own ROM, so the MAC of the RR-Net on the clock port goes into the
	// image, as the rrnet-tool of Individual Computers does it
	if (!both)
	{
		const unsigned char prefix[] = { 0x28, 0xcd, 0x4c, 0xff };
		int id, revision;
		unsigned char mac[4];
		bool valid;
		if (memcmp(&image[0x1ff8], prefix, 4) == 0 && RrReadClockPort(RrBankValue(0, false), id, revision, mac, valid))
		{
			if (valid)
			{
				memcpy(&image[0x1ffc], mac, 4);
				macFromClockPort = true;
				printf("RR-Net firmware: the MAC of the RR-Net on the clock port, 28:CD:4C:FF:%02X:%02X, goes into the image\n", mac[0], mac[1]);
			}
			else
			{
				printf("RR-Net firmware: the RR-Net on the clock port has no valid MAC, the image keeps 28:CD:4C:FF:%02X:%02X\n", image[0x1ffc], image[0x1ffd]);
			}
		}
	}
	// With the bank jumper open both halves read the same (only the upper one can be reached): then the lower half
	// can not be written, and writing the upper half would show the change in both
	std::vector<unsigned char> upperNow, lowerNow;
	RrReadHalfStable(true, false, upperNow);
	RrReadHalfStable(true, true, lowerNow);
	if (upperNow == lowerNow && (both || lower))
	{
		Ide64WaitForButton("Both halves read the same: the bank jumper is probably not set (without it only the upper half, bank 1, can be reached). Set the bank jumper now (the power may stay on), then press the button. Nothing was written so far");
		RrReadHalfStable(true, false, upperNow);
		RrReadHalfStable(true, true, lowerNow);
	}
	if (upperNow == lowerNow && (both || lower))
	{
		printf("Both halves still read the same: the bank jumper is not set, or both halves hold the same ROM. Then write one half alone first (for example the upper half of the file with \"upper\"). Nothing was written\n");
		RrLeave(true);
		return false;
	}
	struct Part { bool lower; const unsigned char* data; size_t size; };
	std::vector<Part> parts;
	if (both)
	{
		parts.push_back({ false, image.data(), 0x10000 });
		parts.push_back({ true, image.data() + 0x10000, 0x10000 });
	}
	else
	{
		parts.push_back({ lower, image.data(), image.size() });
	}
	int written = 0, same = 0;
	for (const Part& part : parts)
	{
		printf("Writing %zu KB to the %s\n", part.size / 1024, RrHalfName(part.lower));
		fflush(stdout);
		for (size_t sector = 0; sector * 0x4000 < part.size; sector++)
		{
			// A sector the image only fills partly (an 8 KB image) keeps the rest of the flash
			std::vector<unsigned char> target(part.lower ? lowerNow.begin() + sector * 0x4000 : upperNow.begin() + sector * 0x4000,
				(part.lower ? lowerNow.begin() : upperNow.begin()) + sector * 0x4000 + 0x4000);
			size_t size = std::min<size_t>(0x4000, part.size - sector * 0x4000);
			memcpy(target.data(), part.data + sector * 0x4000, size);
			bool changed;
			if (!RrWriteSector(part.lower, (int) sector, target.data(), changed))
			{
				printf("Writing sector %zu of the %s failed. The Retro Replay can be written again\n", sector, RrHalfName(part.lower));
				RrLeave(true);
				return false;
			}
			changed ? written++ : same++;
		}
	}
	// The whole result once more
	std::vector<unsigned char> check;
	for (const Part& part : parts)
	{
		RrReadHalfStable(true, part.lower, check);
		if (memcmp(check.data(), part.data, part.size) != 0)
		{
			printf("The %s differs from %s after writing\n", RrHalfName(part.lower), filename);
			RrLeave(true);
			return false;
		}
	}
	RrLeave(true);
	printf("%d sectors of 16 KB written, %d already the same, the flash is the same as %s%s. %s\n",
		written, same, filename, macFromClockPort ? " with the MAC of the RR-Net" : "", kRrAfterFlash);
	return true;
}
