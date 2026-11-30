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
#include "RRNetMK3.h"

// RR-Net MK3 (Individual Computers) plugged directly into the slot, after wiki.icomp.de/wiki/RR-Net, VICE rrnetmk3.c and
// readme.txt and mk3flasher of https://gitlab.icomp.de/c64-dev/rrnetmk3: 8 KB EEPROM on ROML, a write to $de80 turns it
// on, to $de88 off; on after a reset, off with the flash jumper set (as VICE has it). With the ROM on, a write to ROML
// writes the EEPROM byte (the mk3flasher writes each byte again until it reads back, no command sequence). VICE takes
// the write only with the flash jumper, but a real MK3 (2013, J1 "flash enable - keep open!") took the writes of the
// programmer with J1 open, so the jumper is not needed and does not protect the EEPROM. The
// CS8900A sits in $de02-$de0f: PacketPage pointer $de02/$de03, data $de04/$de05, product ID $630e at PacketPage $0000.
// The end of the EEPROM: IP address ($1ff4-$1ff7, the default of the firmware), MAC 28:CD:4C:FF:<$1ffc>:<$1ffd> and two
// check bytes ($1ffe = hi ^ lo ^ $55, $1fff = (hi + lo + $1ffe) ^ $aa). The readme warns that flashing only works on
// newer C64 boards (ASSY 250469): the timing of the write is critical, not known on the programmer.
static const int kRrNetMacOffset = 0x1ff8;
// Whether the ROM pulled _EXROM or _GAME after the $de80 of RrNetPrepare(). On the MK3 of piper1 on its own a later
// read of the lines (after the ROM was read) gave _EXROM low although they stayed high before, so only this one counts.
static bool sRrNetRomSignals = true;

// A write like the C64: PHI2 rises with the select line, falls while select and data are still there
void RrNetWrite(int address, int value, void (*select)(void), void (*deselect)(void))
{
	DataLatchOut::SetAddress(address);
	DataLatchOut::SetData(value);
	C64Control::ClearPHI2();
	C64Control::SetDataLatchOut();
	C64Control::SetWrite();
	C64Control::UpdateLatch();
	C64Control::SetPHI2();
	select();
	C64Control::UpdateLatch();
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

void RrNetWriteIO1(int reg, int value)
{
	RrNetWrite(0xde00 | reg, value, C64Control::SetIO1, C64Control::ClearIO1);
}

int RrNetReadROML(int offset)
{
	return GetDataROML(0x8000 | (offset & 0x1fff));
}

// The product ID of the CS8900A (PacketPage $0000): $630e
int RrNetChipID(void)
{
	RrNetWriteIO1(0x02, 0x00);
	RrNetWriteIO1(0x03, 0x00);
	EF3SelectProgrammerSlot(theActiveSlot);
	int low = GetDataIO1(0xde04);
	int high = GetDataIO1(0xde05);
	return low | (high << 8);
}

// The ROM is on when it pulls _EXROM (8K, as VICE has it) or _GAME (Ultimax, as the wiki says) low
bool RrNetRomOn(void)
{
	EF3SelectProgrammerSlot(theActiveSlot);
	return digitalRead(25) == 0 || digitalRead(26) == 0;
}

bool RrNetMacValid(const unsigned char* rom, int& hi, int& lo)
{
	hi = rom[0x1ffc];
	lo = rom[0x1ffd];
	int check0 = hi ^ lo ^ 0x55;
	return rom[0x1ff8] == 0x28 && rom[0x1ff9] == 0xcd && rom[0x1ffa] == 0x4c && rom[0x1ffb] == 0xff
		&& rom[0x1ffe] == check0 && rom[0x1fff] == (((hi + lo + check0) & 0xff) ^ 0xaa);
}

void RrNetReset(void)
{
	InterfaceControl::SetReset();
	InterfaceControl::UpdateLatch();
	delay(10);
	InterfaceControl::ClearReset();
	InterfaceControl::UpdateLatch();
	delay(10);
}

// Every write goes to all programmer slots: the others must be empty, or read the same as the active slot
bool RrNetCheckOtherSlots(void)
{
	const int kMaxProgrammerSlots = 5;
	unsigned char active[16];
	EF3SelectProgrammerSlot(theActiveSlot);
	for (int i = 0; i < 16; i++)
	{
		active[i] = (unsigned char) GetDataROML(0x8000 | i);
	}
	bool ok = true;
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		if (programmerSlot == theActiveSlot)
		{
			continue;
		}
		EF3SelectProgrammerSlot(programmerSlot);
		bool empty = digitalRead(26) == 1 && digitalRead(25) == 1;
		bool same = true;
		for (int i = 0; i < 16; i++)
		{
			int value = GetDataROML(0x8000 | i);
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

// Reset, then the card in the slot must be an RR-Net MK3: the CS8900A answers with $630e, or, when it does not (an MK3
// that works on the clock port of a Retro Replay read $030e on its own in a slot, and its ROM pulled neither _EXROM nor
// _GAME), the EEPROM in ROML ends with the MAC 28:CD:4C:FF:xx:xx and both check bytes. $de80 turns the ROM on.
// romOffAtReset: the ROM was off after the reset and $de80 turned it on (the flash jumper, as in VICE). False without
// an RR-Net MK3.
bool RrNetPrepare(bool& romOffAtReset)
{
	if (!RrNetCheckOtherSlots())
	{
		return false;
	}
	RrNetReset();
	EF3SelectProgrammerSlot(theActiveSlot);
	bool onAtReset = RrNetRomOn();
	int id = RrNetChipID();
	RrNetWriteIO1(0x80, 0);
	bool on = RrNetRomOn();
	sRrNetRomSignals = on;
	romOffAtReset = !onAtReset && on;
	if (id != 0x630e)
	{
		std::vector<unsigned char> rom;
		int hi, lo;
		if (!RrNetReadRom(rom) || !RrNetMacValid(rom.data(), hi, lo))
		{
			printf("No RR-Net MK3 in programmer slot %d: the CS8900A does not answer (PacketPage $0000 reads $%04x, not $630e), and ROML does not end with a MAC 28:CD:4C:FF:xx:xx and its check bytes\n", theActiveSlot + 1, id);
			RrNetReset();
			return false;
		}
		printf("The CS8900A of the RR-Net MK3 in programmer slot %d does not answer (PacketPage $0000 reads $%04x, not $630e), but its EEPROM ends with the MAC 28:CD:4C:FF:%02X:%02X: going on with the EEPROM only\n",
			theActiveSlot + 1, id, hi, lo);
	}
	if (!on)
	{
		printf("The RR-Net MK3 pulls neither _EXROM nor _GAME, also not after a write to $de80; ROML is read and written anyway\n");
	}
	return true;
}

bool RrNetReadRom(std::vector<unsigned char>& rom)
{
	std::vector<unsigned char> again(0x2000);
	rom.assign(0x2000, 0);
	EF3SelectProgrammerSlot(theActiveSlot);
	for (int i = 0; i < 0x2000; i++) rom[i] = (unsigned char) RrNetReadROML(i);
	for (int reads = 1; reads < 5; reads++)
	{
		for (int i = 0; i < 0x2000; i++) again[i] = (unsigned char) RrNetReadROML(i);
		if (again == rom)
		{
			return true;
		}
		rom.swap(again);
	}
	return false;
}

std::string RrNetDescribe(const std::vector<unsigned char>& rom)
{
	char text[160];
	int hi, lo;
	std::string firmware = "no CBM80 start";
	if (rom[4] == 0xc3 && rom[5] == 0xc2 && rom[6] == 0xcd && rom[7] == 0x38 && rom[8] == 0x30)
	{
		firmware = "CBM80 start";
	}
	if (RrNetMacValid(rom.data(), hi, lo))
	{
		snprintf(text, sizeof(text), "%s, MAC 28:CD:4C:FF:%02X:%02X (check bytes match), default IP %d.%d.%d.%d", firmware.c_str(), hi, lo,
			rom[0x1ff4], rom[0x1ff5], rom[0x1ff6], rom[0x1ff7]);
	}
	else
	{
		snprintf(text, sizeof(text), "%s, no valid MAC at $9ff8-$9fff", firmware.c_str());
	}
	return text;
}

// --rrnetid: the CS8900A, whether the ROM is on after the reset and $de88 turns it off, the EEPROM (start, MAC, default IP)
bool RrNetID(void)
{
	bool flashJumper;
	if (!RrNetPrepare(flashJumper))
	{
		return false;
	}
	std::vector<unsigned char> rom;
	bool stable = RrNetReadRom(rom);
	bool on = sRrNetRomSignals;
	RrNetWriteIO1(0x88, 0);
	bool off = !RrNetRomOn();
	int id = RrNetChipID();
	RrNetReset();
	printf("RR-Net MK3 in programmer slot %d: CS8900A ID $%04x%s, the ROM %s\n", theActiveSlot + 1, id,
		id == 0x630e ? "" : " (does not answer)",
		!on ? "pulls neither _EXROM nor _GAME" : flashJumper ? "is off after the reset (flash jumper set), $de80 turns it on" : "is on after the reset");
	if (on)
	{
		printf("$de88 turns the ROM %s\n", off ? "off" : "NOT off");
	}
	printf("EEPROM: %s%s\n", RrNetDescribe(rom).c_str(), stable ? "" : " (read other data each time)");
	return stable && (off || !on);
}

// --readrrnet <file>: the 8 KB EEPROM
bool RrNetRead(const char* filename)
{
	bool flashJumper;
	if (!RrNetPrepare(flashJumper))
	{
		return false;
	}
	std::vector<unsigned char> rom;
	bool stable = RrNetReadRom(rom);
	RrNetReset();
	if (!stable)
	{
		printf("Reading the EEPROM gave other data each time, nothing was written to %s\n", filename);
		return false;
	}
	if (!WriteFile(filename, rom.data(), (int) rom.size()))
	{
		return false;
	}
	printf("Read the 8 KB EEPROM of the RR-Net MK3 to %s: %s\n", filename, RrNetDescribe(rom).c_str());
	return true;
}

// A MAC of an RR-Net MK3: 28:CD:4C:FF:xx:xx or only the last two bytes xx:xx (hexadecimal). Says what is wrong.
static bool RrNetParseMac(const char* macText, int& hi, int& lo)
{
	unsigned int m[6];
	if (sscanf(macText, "%x:%x:%x:%x:%x:%x", &m[0], &m[1], &m[2], &m[3], &m[4], &m[5]) == 6)
	{
		if (m[0] != 0x28 || m[1] != 0xcd || m[2] != 0x4c || m[3] != 0xff || m[4] > 0xff || m[5] > 0xff)
		{
			printf("%s: the MAC of an RR-Net MK3 is 28:CD:4C:FF:xx:xx (the check bytes only cover the last two bytes, and only they can be read on a clock port)\n", macText);
			return false;
		}
		hi = m[4];
		lo = m[5];
		return true;
	}
	if (sscanf(macText, "%x:%x", &m[0], &m[1]) == 2 && m[0] <= 0xff && m[1] <= 0xff && !strchr(strchr(macText, ':') + 1, ':'))
	{
		hi = m[0];
		lo = m[1];
		return true;
	}
	printf("%s is not a MAC: give 28:CD:4C:FF:xx:xx or xx:xx (hexadecimal)\n", macText);
	return false;
}

// The MAC 28:CD:4C:FF:<hi>:<lo> and its two check bytes ($1ffe = hi ^ lo ^ $55, $1fff = (hi + lo + $1ffe) ^ $aa) into
// the end of an 8 KB firmware
static void RrNetPutMac(std::vector<unsigned char>& image, int hi, int lo)
{
	const unsigned char prefix[] = { 0x28, 0xcd, 0x4c, 0xff };
	memcpy(&image[kRrNetMacOffset], prefix, sizeof(prefix));
	image[0x1ffc] = (unsigned char) hi;
	image[0x1ffd] = (unsigned char) lo;
	image[0x1ffe] = (unsigned char) (hi ^ lo ^ 0x55);
	image[0x1fff] = (unsigned char) (((hi + lo + image[0x1ffe]) & 0xff) ^ 0xaa);
}

// --writerrnet <file> [filemac]: an 8 KB firmware (.bin, or a CRT file with hardware ID 58) into the EEPROM. The MAC of
// the cartridge ($1ff8-$1fff, when its check bytes match) is kept, unless "filemac" is given. J1 can stay open.
// As the mk3flasher: every byte that differs is written with the ROM on and read back, written again up to 3 times,
// then everything is compared.
bool RrNetWriteRom(const char* filename, bool fileMac, const char* macText)
{
	int macHi = -1, macLo = -1;
	if (macText && !RrNetParseMac(macText, macHi, macLo))
	{
		return false;
	}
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
	std::vector<unsigned char> image;
	if (file.size() >= 0x40 && memcmp(file.data(), "C64 CARTRIDGE   ", 16) == 0)
	{
		int hardwareID = file[0x16] << 8 | file[0x17];
		size_t pos = (size_t) (file[0x10] << 24 | file[0x11] << 16 | file[0x12] << 8 | file[0x13]);
		if (hardwareID != 58 || pos + 16 + 0x2000 > file.size() || memcmp(&file[pos], "CHIP", 4) != 0)
		{
			printf("%s is not a CRT file of an RR-Net MK3 (hardware ID 58 with an 8 KB chip), its ID is %d\n", filename, hardwareID);
			return false;
		}
		image.assign(file.begin() + pos + 16, file.begin() + pos + 16 + 0x2000);
	}
	else if (file.size() == 0x2002 && file[0] == 0x00 && file[1] == 0x80)
	{
		image.assign(file.begin() + 2, file.end());	// a PRG with the load address $8000
	}
	else if (file.size() == 0x2000)
	{
		image = file;
	}
	else
	{
		printf("%s has %zu bytes, the EEPROM of the RR-Net MK3 has 8192\n", filename, file.size());
		return false;
	}
	bool flashJumper;
	if (!RrNetPrepare(flashJumper))
	{
		return false;
	}
	std::vector<unsigned char> rom;
	if (!RrNetReadRom(rom))
	{
		printf("Reading the EEPROM gave other data each time. Nothing was written\n");
		RrNetReset();
		return false;
	}
	int hi, lo, fileHi, fileLo;
	bool cardMac = RrNetMacValid(rom.data(), hi, lo);
	bool imageMac = RrNetMacValid(image.data(), fileHi, fileLo);
	if (macText)
	{
		RrNetPutMac(image, macHi, macLo);
		printf("The MAC 28:CD:4C:FF:%02X:%02X with its check bytes goes into the firmware%s\n", macHi, macLo,
			cardMac && (hi != macHi || lo != macLo) ? " instead of the one of the cartridge" : "");
	}
	else if (!fileMac && cardMac)
	{
		memcpy(&image[kRrNetMacOffset], &rom[kRrNetMacOffset], 8);
		printf("Keeping the MAC of the cartridge 28:CD:4C:FF:%02X:%02X%s\n", hi, lo,
			imageMac && (fileHi != hi || fileLo != lo) ? " instead of the one in the file" : "");
	}
	else if (!fileMac)
	{
		printf("The EEPROM has no valid MAC, the one of the file is written%s\n", imageMac ? "" : " (the file has no valid MAC either)");
	}
	int newHi, newLo;
	if (!RrNetMacValid(image.data(), newHi, newLo))
	{
		// The firmware shows no MAC then, and the network does not work (the R96 built from the source has the
		// placeholder 28:CD:4C:FF:FF:FF without valid check bytes)
		printf("The firmware would have no valid MAC (%02X %02X %02X %02X %02X %02X, check bytes %02X %02X): give the MAC of the cartridge (its label), --writerrnet %s 28:CD:4C:FF:xx:xx. Nothing was written\n",
			image[0x1ff8], image[0x1ff9], image[0x1ffa], image[0x1ffb], image[0x1ffc], image[0x1ffd], image[0x1ffe], image[0x1fff], filename);
		RrNetReset();
		return false;
	}
	std::string what = std::string(filename) + (macText ? " with the MAC given" : !fileMac && cardMac ? " with the MAC of the cartridge" : "");
	return RrNetWriteImage(rom, image, what.c_str());
}

// Writes every byte of the image that differs from rom (the EEPROM as read), then compares everything. The
// ROM is on (RrNetPrepare()). Ends with a reset.
bool RrNetWriteImage(std::vector<unsigned char>& rom, const std::vector<unsigned char>& image, const char* what)
{
	int written = 0;
	for (int i = 0; i < 0x2000; i++)
	{
		bool ok = rom[i] == image[i];
		for (int attempt = 0; attempt < 3 && !ok; attempt++)
		{
			RrNetWrite(0x8000 | i, image[i], C64Control::SetLowROM, C64Control::ClearLowROM);
			// The EEPROM is busy for some ms after a byte write, as long as it reads back other data
			auto start = std::chrono::steady_clock::now();
			EF3SelectProgrammerSlot(theActiveSlot);
			while (!(ok = RrNetReadROML(i) == image[i]) && std::chrono::steady_clock::now() - start < std::chrono::milliseconds(20))
			{
			}
		}
		if (!ok)
		{
			printf("Writing the EEPROM at $%04x failed (reads $%02x, should be $%02x). The RR-Net MK3 can be written again%s\n", 0x8000 + i, RrNetReadROML(i), image[i],
				written == 0 ? "; no byte was taken: maybe its EEPROM only takes writes with J1 in the other position" : "");
			RrNetReset();
			return false;
		}
		written += rom[i] != image[i];
	}
	bool same = RrNetReadRom(rom) && rom == image;
	RrNetReset();
	if (!same)
	{
		printf("The EEPROM differs from %s after writing\n", what);
		return false;
	}
	printf("Wrote %d bytes of the EEPROM, %d were already the same, it reads back as %s\n", written, 0x2000 - written, what);
	return true;
}

// --setrrnetmac <mac> [ip]: writes the MAC of an RR-Net MK3 (28:CD:4C:FF:xx:xx, or only the last two bytes xx:xx) with
// its two check bytes into the end of the EEPROM, and with an IP address the default IP of the firmware ($1ff4-$1ff7).
// Only these bytes change, the firmware stays. (setmac.prg of Devia/Ancients sets the MAC only
// in the CS8900A until the next reset, for the older RR-Net on an MMC64 or Retro Replay.)
bool RrNetSetMac(const char* macText, const char* ipText)
{
	int hi, lo;
	if (!RrNetParseMac(macText, hi, lo))
	{
		return false;
	}
	unsigned int ip[4];
	char rest;
	if (ipText && (sscanf(ipText, "%u.%u.%u.%u%c", &ip[0], &ip[1], &ip[2], &ip[3], &rest) != 4 || ip[0] > 255 || ip[1] > 255 || ip[2] > 255 || ip[3] > 255))
	{
		printf("%s is not an IP address (a.b.c.d)\n", ipText);
		return false;
	}
	bool flashJumper;
	if (!RrNetPrepare(flashJumper))
	{
		return false;
	}
	std::vector<unsigned char> rom;
	if (!RrNetReadRom(rom))
	{
		printf("Reading the EEPROM gave other data each time. Nothing was written\n");
		RrNetReset();
		return false;
	}
	int oldHi, oldLo;
	bool oldValid = RrNetMacValid(rom.data(), oldHi, oldLo);
	std::vector<unsigned char> image = rom;
	RrNetPutMac(image, hi, lo);
	if (ipText)
	{
		for (int i = 0; i < 4; i++)
		{
			image[0x1ff4 + i] = (unsigned char) ip[i];
		}
	}
	if (oldValid)
	{
		printf("MAC 28:CD:4C:FF:%02X:%02X -> 28:CD:4C:FF:%02X:%02X", oldHi, oldLo, hi, lo);
	}
	else
	{
		printf("MAC (no valid one so far) -> 28:CD:4C:FF:%02X:%02X", hi, lo);
	}
	if (ipText)
	{
		printf(", default IP %d.%d.%d.%d -> %u.%u.%u.%u", rom[0x1ff4], rom[0x1ff5], rom[0x1ff6], rom[0x1ff7], ip[0], ip[1], ip[2], ip[3]);
	}
	printf("\n");
	return RrNetWriteImage(rom, image, "the new MAC");
}
