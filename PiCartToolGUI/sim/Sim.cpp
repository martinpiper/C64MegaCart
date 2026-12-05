// Simulator of the PiCartTool programmer hardware with cartridges in its slots.
//
// It replaces wiringPi: Hardware.cpp, CartridgePort.cpp and main.cpp of PiCartTool are compiled unchanged.
// The GPIO pins drive the latches of the programmer like on the real board:
//   GPIO 0-7    data bus input (from the selected programmer slot)
//   GPIO 8-15   output byte for the latches
//   GPIO 16-20  latch strobes, the output byte is taken on the rising edge
//               0 data out, 1 address low, 2 address high, 3 C64 control, 4 interface (reset, slot, LEDs)
//   GPIO 24     button (never pressed), 25 _EXROM, 26 _GAME, 27 RY/BY (always ready)
// Every latch update is a bus step that all cartridges see: writes go to all slots, reads come from the selected slot.
//
// The cartridge models follow the behaviour seen on the real hardware where it is known (see the comments), otherwise
// VICE (src/c64/cart) and the data sheets. Timing is not simulated, only the order of the signal changes.
//
// Configuration with environment variables:
//   PICARTSIM_SLOTS    comma separated list for programmer slots 1 to 5, each "type[:option...][=file.crt]"
//                      types: empty, normal, normal16k, ultimax (option "eeprom": the ROM takes writes, as an EEPROM), magicdesk, ocean, oceanb, unicart, unicartocean, comal80, c64gs,
//                      simonsbasic, simonsbasic8k, westermann, zaxxon, supergames, dinamic, funplay,
//                      actionreplay, retroreplay (options "flash": flash jumper set, "bank": bank jumper set,
//                      "dotclock": writes need 3 dot clock edges, "rrnet": an RR-Net MK3 on the clock port, "rrnetnomac": one
//                      whose check byte 1 does not match, "rrnetbad": both check bytes wrong; a raw image of
//                      128 KB is the whole flash, the upper half
//                      first as in VICE), fc1, fc3, ss5, rgcd, hucky, kungfuflash (no data,
//                      _GAME low),
//                      ide64 (options "pgm": PGM jumper set at the reset, "pgmheld": the jumper is still set until the
//                      first button press, "at29c010", "sst39sf010", "am29f010"),
//                      rrnetmk3 (options "flash": flash jumper set, "mute": as an MK3 on its own in a slot of
//                      piper1, the CS8900A reads $030e and the ROM pulls no _EXROM; the image is the 8 KB EEPROM),
//                      gmod2 (option "reversed": the DIY Gmod2 with the reversed flash data bus; with its serial EEPROM,
//                      empty at the start), gmod3, megabyter, ef3 (option "cpld<hex>": the value of the CPLD version
//                      register $de08, default 51 = 1.2.1; "cpldnone": the register does not answer),
//                      easyflash1 (options "sst": SST39SF040, "m29f040": M29F040, "disable": boot switch off,
//                      "nobank": $de00 takes no writes), c64megacart, crt
//                      easyflash1 and ef3 have 256 bytes of RAM at $df00 with the options "ramstuck<b>", "ramaddr<b>",
//                      "ramfade" and "ramlose<n>" for defects (see EFRamModel)
//                      (crt takes the type from the hardware ID of the file; a file without CRT header
//                      (.bin, .faf) is a raw image for the given type, see RawImage())
//                      options: a number of banks for generated data, "blank" for an erased flash,
//                      "keep" or "ff" for the race policy (see below)
//   PICARTSIM_ONESLOT  1: a programmer with one slot, every slot reads the cartridge of slot 1
//   PICARTSIM_VERBOSE  1: print register writes and flash commands
//   PICARTSIM_FLOATING <mask>: the data pins D0-D7 the programmer does not drive (0xff: no programmer at the GPIO pins)
//   PICARTSIM_BUTTON   1: the button of the programmer is pressed whenever PiCartTool waits for it
//   PICARTSIM_FLASHLOG <file>: every write to a flash chip (slot, flash address, value)
//   PICARTSIM_ERASEMS <ms>: a chip erase of a flash takes that long in simulated time: until then it reads its status
//                      and ignores writes (the Megabyter and Gmod2 count them)
//   PICARTSIM_FLASHFAIL <n>: every n-th page write or byte program of a flash is lost (tests the retries)
//   PICARTSIM_IDE64DROP <n>: on about one of n reads an IDE64 stops driving the data bus for 1 to 512 reads, as a real
//                      IDE64 V4.1 does in the programmer without a pull-up on BA
//   PICARTSIM_IDE64SETUP <file>: the 31 bytes of RAM of the DS1302 of an IDE64 (default: 30 setup bytes and the check byte of 0.90)
//   PICARTSIM_EF1OUT <file>: at the end the 1MB flash of an EasyFlash 1, each bank 8KB ROML followed by 8KB ROMH (%d in
//                      the name: the programmer slot)
//   PICARTSIM_IDE64SETUPOUT <file>: at the end the 31 bytes of RAM and the write protect register of the DS1302
//   PICARTSIM_IDE64ATA <4 devices>: the ATA devices of an IDE64 (primary master, primary slave, secondary master,
//                      secondary slave), comma separated: "-" none, "cf", "disk" (LBA48), "cdrom" (ATAPI). Default: none
//   PICARTSIM_IDE64ATABUSY <n>: the ATA devices read busy for the first n reads of a register after the start
//   PICARTSIM_IDE64CLOCKPORT uart: a 16C550 UART (Silversurfer) in the clock port of an IDE64
//   PICARTSIM_RRNETOUT <file>: at the end the 8 KB EEPROM of an RR-Net MK3
//   PICARTSIM_RRNETBUSY <n>: the EEPROM of an RR-Net MK3 is busy for n ROML reads after each byte write, as a 28C64
//                      in its write cycle: it reads bit 7 inverted (data polling) and bit 6 toggling, writes are ignored
//   PICARTSIM_STATE <file>: the power, the reset and the programmer slot, written again whenever one of them changes
//   EF3CPLD_FAKE <file>: the CPLD firmware of every EasyFlash 3, as the simulated CPLD of PiCartToolGUI/ef3cpld keeps it
//                      ("ef3-cpld-1.2.2.svf" or "1.2.2": $de08 reads $52; "blank": no answer). Read at each reset, so
//                      --detect after a write over USB-JTAG shows the new version; it wins over the option cpld<hex>
//                      ("power 1 reset 0 slot 0"), so a command of --run can check them
//   PICARTSIM_GPIO <byte>: the levels of the output byte GPIO 8-15 at the start (bit 0 is GPIO 8). The GPIO outputs keep
//                      the levels of the last run, e.g. $03 after a run that ended with programmer slot 2 active (bit 0
//                      _RESET and bits 1-3 the slot of the interface latch), default 0
//
// Race: when a write ends in the same latch update that takes the data off the bus (SetDataIO1(), the SendChipCommand()
// without extra clocking), the result depends on the hardware. "ff" takes the open bus ($ff), as seen on the Magic Desk.
// "keep" takes the old data. Every race is counted and shown at the end, a result that depends on a race is not reliable.

#include <stdio.h>
#include <stdarg.h>
#include <algorithm>
#include <stdlib.h>
#include <string.h>
#include <string>
#include <vector>
#include <memory>
#include <functional>
#include "wiringPi.h"

namespace
{
const int kNumSlots = 5;
bool sVerbose = false;
bool sOneSlot = false;
bool sStateWritten = false;	// With PICARTSIM_STATE: the file was written once
int sButtonPresses = 0;		// With PICARTSIM_BUTTON: how often the button was pressed

// ---------------------------------------------------------------------------------------------------------------------
// The bus as all cartridges see it after a latch update

struct Bus
{
	int address = 0;
	int data = 0xff;		// The data latch, only on the bus when piDrives
	bool piDrives = false;
	bool flashWrite = false;	// The flash write enable bit, also the dot clock
	bool io1 = false, io2 = false, roml = false, romh = false;	// Active (the lines are active low)
	bool phi2 = true;
	bool write = false;		// R/W low
	bool reset = false;		// Active
	bool power = false;		// Relay 1 switches the power of the cartridges
	int slot = 0;
};

void Log(int slot, const char* format, ...) __attribute__((format(printf, 2, 3)));
void Log(int slot, const char* format, ...)
{
	if (!sVerbose)
	{
		return;
	}
	va_list args;
	va_start(args, format);
	fprintf(stderr, "SIM slot %d: ", slot + 1);
	vfprintf(stderr, format, args);
	fprintf(stderr, "\n");
	va_end(args);
}

enum class RacePolicy { OpenBus, Keep };

// ---------------------------------------------------------------------------------------------------------------------
// CRT files

struct CrtImage
{
	int hardwareID = -1;
	int exrom = 0, game = 1;
	int revision = 0;
	std::string name;
	// A file without CRT header (.bin, .faf), see RawImage()
	std::vector<unsigned char> raw;
	// Per bank 8 KB, empty when the bank has no data on this line
	std::vector<std::vector<unsigned char>> roml, romh;
};

static unsigned Get32(const unsigned char* p) { return (p[0] << 24) | (p[1] << 16) | (p[2] << 8) | p[3]; }
static unsigned Get16(const unsigned char* p) { return (p[0] << 8) | p[1]; }

bool LoadCrt(const std::string& path, CrtImage& image)
{
	FILE* fp = fopen(path.c_str(), "rb");
	if (!fp)
	{
		fprintf(stderr, "SIM: can not open %s\n", path.c_str());
		return false;
	}
	std::vector<unsigned char> d;
	unsigned char buffer[65536];
	size_t got;
	while ((got = fread(buffer, 1, sizeof(buffer), fp)) > 0)
	{
		d.insert(d.end(), buffer, buffer + got);
	}
	fclose(fp);
	if (d.size() < 0x40 || memcmp(d.data(), "C64 CARTRIDGE   ", 16) != 0)
	{
		image.raw = d;
		return true;
	}
	unsigned pos = Get32(&d[0x10]);
	image.hardwareID = Get16(&d[0x16]);
	image.exrom = d[0x18];
	image.game = d[0x19];
	image.revision = d[0x1a];
	image.name = std::string((const char*) &d[0x20], strnlen((const char*) &d[0x20], 32));
	while (pos + 16 <= d.size() && memcmp(&d[pos], "CHIP", 4) == 0)
	{
		unsigned length = Get32(&d[pos + 4]);
		unsigned bank = Get16(&d[pos + 10]);
		unsigned start = Get16(&d[pos + 12]);
		unsigned size = Get16(&d[pos + 14]);
		if (length < 16 || pos + 16 + size > d.size())
		{
			break;
		}
		// A 16 KB chip at $8000 holds ROML and ROMH
		for (unsigned offset = 0; offset < size; offset += 0x2000)
		{
			unsigned address = start + offset;
			auto& line = (address >= 0xa000) ? image.romh : image.roml;
			if (line.size() <= bank)
			{
				line.resize(bank + 1);
			}
			line[bank].assign(0x2000, 0xff);
			unsigned chunk = std::min(0x2000u, size - offset);
			memcpy(line[bank].data(), &d[pos + 16 + offset], chunk);
		}
		pos += length;
	}
	return true;
}

// A raw image (.bin, .faf) for the type: an 8 KB or 16 KB cartridge is one bank (ROML, ROMH), Ultimax with 8 KB is only
// ROMH, types with 16 KB banks get ROML and ROMH from each 16 KB, all others get 8 KB banks on ROML. Two extra bytes
// are a PRG load address only when the image does not start with the cartridge start ("CBM80" at offset 4): some
// .faf files (cartridges/megabyter/steel_ranger2/sr2.faf, cartridges/megabyter/mwultra/mwu.faf) have them at the end, and --write writes
// such a file from its first byte.
static bool Cbm80At(const std::vector<unsigned char>& d, size_t offset)
{
	static const unsigned char cbm80[] = { 0xc3, 0xc2, 0xcd, 0x38, 0x30 };
	return d.size() >= offset + sizeof(cbm80) && memcmp(&d[offset], cbm80, sizeof(cbm80)) == 0;
}

void RawImage(const std::string& type, CrtImage& image)
{
	std::vector<unsigned char> d = image.raw;
	if (d.size() % 0x2000 == 2 && !Cbm80At(d, 4))
	{
		d.erase(d.begin(), d.begin() + 2);
	}
	auto chunk = [&](size_t offset)
	{
		std::vector<unsigned char> bank(0x2000, 0xff);
		if (offset < d.size())
		{
			memcpy(bank.data(), &d[offset], std::min<size_t>(0x2000, d.size() - offset));
		}
		return bank;
	};
	bool single = type == "normal" || type == "normal8k" || type == "normal16k" || type == "fc1" || type == "simonsbasic" || type == "westermann";
	// An EF3 image of --readef3 (8 MB): every 16 KB bank 8 KB ROML, then 8 KB ROMH, slot by slot
	bool sixteenKBanks = type == "fc3" || type == "ss5" || type == "comal80" || type == "supergames" || type == "ef3";
	if (type == "ultimax")
	{
		image.exrom = 1;
		image.game = 0;
		if (d.size() > 0x2000)
		{
			image.roml.push_back(chunk(0));
		}
		image.romh.push_back(chunk(d.size() > 0x2000 ? 0x2000 : 0));
	}
	else if (single)
	{
		image.exrom = 0;
		image.game = d.size() > 0x2000 ? 0 : 1;
		image.roml.push_back(chunk(0));
		if (d.size() > 0x2000)
		{
			image.romh.push_back(chunk(0x2000));
		}
	}
	else if (sixteenKBanks)
	{
		for (size_t offset = 0; offset < d.size(); offset += 0x4000)
		{
			image.roml.push_back(chunk(offset));
			image.romh.push_back(chunk(offset + 0x2000));
		}
	}
	else
	{
		for (size_t offset = 0; offset < d.size(); offset += 0x2000)
		{
			image.roml.push_back(chunk(offset));
		}
	}
}

// Data for a bank without file: different in every bank, with "CBM80" only in bank 0
std::vector<unsigned char> GeneratedBank(int bank, bool high)
{
	std::vector<unsigned char> data(0x2000);
	for (int i = 0; i < 0x2000; i++)
	{
		data[i] = (unsigned char) ((i * 7 + bank * 13 + (high ? 0x55 : 0)) ^ (i >> 8));
	}
	if (bank == 0 && !high)
	{
		const unsigned char header[] = { 0x09, 0x80, 0x09, 0x80, 0xc3, 0xc2, 0xcd, 0x38, 0x30 };
		memcpy(data.data(), header, sizeof(header));
	}
	data[0x10] = (unsigned char) bank;
	return data;
}

// ---------------------------------------------------------------------------------------------------------------------
// AMD style flash command state machine (Am29F040, MX29F800, M29F160, MX29LV640 in byte mode)

// The simulated time in us (sSimMicros below)
static unsigned long long SimMicros(void);

class Flash
{
public:
	// X8: commands at $555/$2aa (11 address bits), X8Long: at $5555/$2aaa (15 bits, Atmel, SST, Winbond)
	enum class Bus8 { X8, X8Long, X16ByteMode };

	Flash(const char* name, int size, Bus8 width, int manufacturer, int device, int sectorSize)
		: mName(name), mData(size, 0xff), mWidth(width), mManufacturer(manufacturer), mDevice(device), mSectorSize(sectorSize)
	{
	}

	std::vector<unsigned char>& Data() { return mData; }
	bool InReadMode() const { return mState == State::Read; }
	// Atmel AT29C and the like: no erase, $a0 loads a page of 128 bytes (the bytes that are not loaded become $ff),
	// the page is written when the loading stops (here at the next read). The product ID comes with $80 ... $60, not $90.
	void SetPageWrite(bool pageWrite) { mPageWrite = pageWrite; }
	// Bottom boot block (MX29LV640EB): the first 64 KB are 8 sectors of 8 KB
	void SetBottomBootSectors(bool bottomBoot) { mBottomBoot = bottomBoot; }
	// Unlock bypass ($20 after the unlock cycles): then every byte only needs $a0 at any address and the byte, $90 $00
	// ends it. Only for the chips where it was tried on the real hardware (the MX29F800 of the Megabyter)
	void SetUnlockBypass(bool unlockBypass) { mUnlockBypass = unlockBypass; }

	void Reset() { mState = State::Read; }

	int Read(int address)
	{
		address %= (int) mData.size();
		if (Erasing())
		{
			mToggle = !mToggle;
			return 0x08 | (mToggle ? 0x40 : 0);
		}
		if (mState == State::PageLoad)
		{
			mState = State::Read;
		}
		if (mState != State::Autoselect)
		{
			return mData[address];
		}
		if (mWidth != Bus8::X16ByteMode)
		{
			switch (address & 3)
			{
			case 0: return mManufacturer;
			case 1: return mDevice;
			default: return 0x00;	// Sector protection
			}
		}
		// Byte mode of a 16 bit flash: A-1 is the lowest address bit, word 0 is the manufacturer, word 1 the device
		int word = (address >> 1) & 3;
		bool highByte = address & 1;
		switch (word)
		{
		case 0: return highByte ? 0x00 : mManufacturer;
		case 1: return highByte ? 0x22 : mDevice;
		default: return 0x00;
		}
	}

	void Write(int slot, int address, int value)
	{
		address %= (int) mData.size();
		// PICARTSIM_FLASHLOG=<file>: every write to a flash, to compare the sequence with another programmer
		static FILE* flashLog = getenv("PICARTSIM_FLASHLOG") ? fopen(getenv("PICARTSIM_FLASHLOG"), "w") : nullptr;
		if (flashLog)
		{
			fprintf(flashLog, "W %d %06x %02x\n", slot + 1, address, value);
		}
		if (Erasing())
		{
			mIgnoredWrites++;
			Log(slot, "%s write $%06x = $%02x ignored, the flash erases", mName, address, value);
			return;
		}
		bool first = mWidth == Bus8::X8 ? (address & 0x7ff) == 0x555 : mWidth == Bus8::X8Long ? (address & 0x7fff) == 0x5555 : (address & 0xfff) == 0xaaa;
		bool second = mWidth == Bus8::X8 ? (address & 0x7ff) == 0x2aa : mWidth == Bus8::X8Long ? (address & 0x7fff) == 0x2aaa : (address & 0xfff) == 0x555;
		if (mState == State::PageLoad)
		{
			if (address / 128 == mPage)
			{
				if (!mPageLost)
				{
					mData[address] = value;
				}
				return;
			}
			mState = State::Read;	// another page: the loading ended before
		}
		State before = mState;
		// $f0 resets the flash, except as the data byte of a program command
		if (value == 0xf0 && mState != State::Program && mState != State::BypassProgram)
		{
			mState = State::Read;
		}
		else
		{
			switch (mState)
			{
			case State::Read:
			case State::Autoselect:
				// In autoselect, a write that is no new command ends it. This is what the Gmod2 did on the real
				// hardware: the ROMH read of the next programmer slot ended the autoselect in all slots.
				mState = (first && value == 0xaa) ? State::Unlock1 : State::Read;
				break;
			case State::Unlock1:
				mState = (second && value == 0x55) ? State::Unlock2 : State::Read;
				break;
			case State::Unlock2:
				if (first && value == 0x90) mState = mPageWrite ? State::Read : State::Autoselect;
				else if (first && value == 0xa0) mState = State::Program;
				else if (first && value == 0x80) mState = State::Erase1;
				else if (first && value == 0x20 && mUnlockBypass) mState = State::Bypass;
				else mState = State::Read;
				break;
			case State::Bypass:
				if (value == 0xa0) mState = State::BypassProgram;
				else if (value == 0x90) mState = State::BypassReset;
				break;
			case State::BypassProgram:
				if (Lost())
				{
					Log(slot, "%s program $%06x lost (PICARTSIM_FLASHFAIL)", mName, address);
				}
				else
				{
					mData[address] &= value;
					Log(slot, "%s program $%06x = $%02x (unlock bypass)", mName, address, value);
				}
				mState = State::Bypass;
				break;
			case State::BypassReset:
				mState = value == 0x00 ? State::Read : State::Bypass;
				break;
			case State::Program:
				if (mPageWrite)
				{
					mPage = address / 128;
					mPageLost = Lost();
					if (mPageLost)
					{
						Log(slot, "%s page $%06x lost (PICARTSIM_FLASHFAIL)", mName, mPage * 128);
						mState = State::PageLoad;
						break;
					}
					std::fill(mData.begin() + mPage * 128, mData.begin() + mPage * 128 + 128, 0xff);
					mData[address] = value;
					mState = State::PageLoad;
					Log(slot, "%s page load $%06x", mName, mPage * 128);
					break;
				}
				if (Lost())
				{
					Log(slot, "%s program $%06x lost (PICARTSIM_FLASHFAIL)", mName, address);
					mState = State::Read;
					break;
				}
				mData[address] &= value;
				Log(slot, "%s program $%06x = $%02x", mName, address, value);
				mState = State::Read;
				break;
			case State::PageLoad:	// handled above
				break;
			case State::Erase1:
				mState = (first && value == 0xaa) ? State::Erase2 : State::Read;
				break;
			case State::Erase2:
				mState = (second && value == 0x55) ? State::Erase3 : State::Read;
				break;
			case State::Erase3:
				if (first && value == 0x60)
				{
					mState = State::Autoselect;
					break;
				}
				if (first && value == 0x10)
				{
					std::fill(mData.begin(), mData.end(), 0xff);
					Log(slot, "%s chip erase", mName);
					static int eraseMs = getenv("PICARTSIM_ERASEMS") ? atoi(getenv("PICARTSIM_ERASEMS")) : 0;
					mErasingUntil = SimMicros() + eraseMs * 1000ULL;
				}
				else if (value == 0x30)
				{
					int size = mBottomBoot && address < 0x10000 ? 0x2000 : mSectorSize;
					int start = address / size * size;
					std::fill(mData.begin() + start, mData.begin() + start + size, 0xff);
					Log(slot, "%s sector erase $%06x", mName, start);
				}
				mState = State::Read;
				break;
			}
		}
		if (mState != before)
		{
			Log(slot, "%s write $%06x = $%02x: state %d -> %d", mName, address, value, (int) before, (int) mState);
		}
	}

private:
	enum class State { Read, Unlock1, Unlock2, Autoselect, Program, PageLoad, Erase1, Erase2, Erase3, Bypass, BypassProgram,
		BypassReset };
	const char* mName;
	bool mPageWrite = false;
	bool mUnlockBypass = false;
	bool mBottomBoot = false;
	bool mPageLost = false;
	int mPage = 0;
	// PICARTSIM_FLASHFAIL=<n>: every n-th page write or byte program is lost, to test the retries
	static bool Lost()
	{
		static int every = getenv("PICARTSIM_FLASHFAIL") ? atoi(getenv("PICARTSIM_FLASHFAIL")) : 0;
		static int count = 0;
		return every > 0 && ++count % every == 0;
	}
	// PICARTSIM_ERASEMS=<ms>: a chip erase takes that long in simulated time. Until then the flash reads its status
	// (bit 7 low, bit 6 toggling, bit 3 set) and takes no writes, as a real flash while it erases. A reset does not
	// end it (the Am29F040 of the Gmod2 has no reset pin).
	bool Erasing() const { return SimMicros() < mErasingUntil; }
	unsigned long long mErasingUntil = 0;
	bool mToggle = false;
public:
	int mIgnoredWrites = 0;
private:
	std::vector<unsigned char> mData;
	Bus8 mWidth;
	int mManufacturer, mDevice, mSectorSize;
	State mState = State::Read;
};

// ---------------------------------------------------------------------------------------------------------------------
// Cartridges

// The simulated time: delay() and delayMicroseconds() of PiCartTool add to it (they do not wait in the simulator)
static unsigned long long sSimMicros = 0;
static unsigned long long SimMicros(void) { return sSimMicros; }

// The 256 bytes of RAM of an EasyFlash 1 or 3 at $df00-$dfff, with defects for the RAM test (--testefram), as options
// of the cartridge: "ramstuck<b>" data bit b always reads 0, "ramaddr<b>" address bit b does not get through (the
// cell with the bit clear is used), "ramfade" a cell reads $ff 1 s after its last write, "ramlose<n>" every n-th write
// is lost (as a write of the programmer that does not get through)
struct EFRamModel
{
	std::vector<unsigned char> data = std::vector<unsigned char>(256, 0);
	std::vector<unsigned long long> written = std::vector<unsigned long long>(256, 0);
	int stuckBits = 0, addressMask = 0xff, loseEvery = 0, writes = 0;
	bool fade = false;
	void Parse(const std::vector<std::string>& parts)
	{
		for (const std::string& part : parts)
		{
			if (part.rfind("ramstuck", 0) == 0) stuckBits |= 1 << atoi(part.c_str() + 8);
			else if (part.rfind("ramaddr", 0) == 0) addressMask &= ~(1 << atoi(part.c_str() + 7));
			else if (part == "ramfade") fade = true;
			else if (part.rfind("ramlose", 0) == 0) loseEvery = atoi(part.c_str() + 7);
		}
	}
	void Write(int address, int value)
	{
		if (loseEvery && ++writes % loseEvery == 0)
		{
			return;
		}
		int a = address & addressMask;
		data[a] = (unsigned char) value;
		written[a] = sSimMicros;
	}
	int Read(int address) const
	{
		int a = address & addressMask;
		int value = data[a];
		if (fade && sSimMicros - written[a] > 1000000)
		{
			value = 0xff;
		}
		return value & ~stuckBits;
	}
};

class Cartridge
{
public:
	virtual ~Cartridge() {}
	virtual void Finish() {}	// At the end of PiCartTool
	virtual const char* Name() const = 0;
	virtual void Reset() {}
	// Sees every bus change, also when another programmer slot is selected
	virtual void Step(const Bus& before, const Bus& now) {}
	// Returns true when the cartridge drives the data bus, with the value
	virtual bool Drive(const Bus& bus, int& value) { return false; }
	virtual int Game() const { return 1; }
	virtual int Exrom() const { return 1; }

	int mSlot = 0;
	RacePolicy mRace = RacePolicy::OpenBus;
	int mRaces = 0;
	int mContentions = 0;

protected:
	// The end of a write window: the select was active with R/W low (or without R/W, when ignoreRW) and is not any more.
	// Returns the value the cartridge takes at this moment.
	bool WriteEnds(const Bus& before, const Bus& now, std::function<bool(const Bus&)> select, bool ignoreRW, int& value)
	{
		auto inWindow = [&](const Bus& bus) { return select(bus) && (ignoreRW || bus.write); };
		if (!inWindow(before) || inWindow(now))
		{
			return false;
		}
		if (now.piDrives)
		{
			value = now.data;
		}
		else if (before.piDrives)
		{
			mRaces++;
			value = mRace == RacePolicy::Keep ? before.data : 0xff;
		}
		else
		{
			value = 0xff;
		}
		return true;
	}

	static bool StartsRead(const Bus& before, const Bus& now, std::function<bool(const Bus&)> select)
	{
		return select(now) && !now.write && !(select(before) && !before.write);
	}
};

class EmptyCartridge : public Cartridge
{
public:
	const char* Name() const override { return "empty"; }
};

// ROM cartridges: the ROM drives the bus whenever its select line is active (/OE to ground), like most simple boards
class RomCartridge : public Cartridge
{
public:
	RomCartridge(const CrtImage& image) : mImage(image) {}

	bool Drive(const Bus& bus, int& value) override
	{
		const std::vector<unsigned char>* data = nullptr;
		if (bus.roml && !bus.romh)
		{
			data = RomlBank();
		}
		else if (bus.romh && !bus.roml)
		{
			data = RomhBank();
		}
		if (!data || data->empty())
		{
			return false;
		}
		value = (*data)[bus.address & 0x1fff];
		return true;
	}

protected:
	virtual const std::vector<unsigned char>* RomlBank() const { return Bank(mImage.roml, 0); }
	virtual const std::vector<unsigned char>* RomhBank() const { return Bank(mImage.romh, 0); }
	static const std::vector<unsigned char>* Bank(const std::vector<std::vector<unsigned char>>& line, int bank)
	{
		return bank < (int) line.size() ? &line[bank] : nullptr;
	}
	int NumBanks() const { return (int) std::max(mImage.roml.size(), mImage.romh.size()); }
	// The ROM chip is a power of 2: an image of 80 KB is in a 128 KB chip, banks 10-15 read $ff (the ROM does not
	// drive the bus here, which reads the same) and bank 16 is bank 0 again
	int BankMask() const { int n = 1; while (n < NumBanks()) n <<= 1; return n - 1; }

	CrtImage mImage;
};

class NormalCartridge : public RomCartridge
{
public:
	using RomCartridge::RomCartridge;
	const char* Name() const override { return "normal"; }
	int Game() const override { return mImage.game; }
	int Exrom() const override { return mImage.exrom; }
};

// Option "eeprom" of normal, normal8k, normal16k, ultimax: the ROM is an EEPROM that takes every write to ROML and
// ROMH (as the AT28C64 of an RR-Net MK3 does without its jumper), so the flash commands of --detect change its data
class EepromCartridge : public NormalCartridge
{
public:
	using NormalCartridge::NormalCartridge;
	void Step(const Bus& before, const Bus& now) override
	{
		int value;
		if (WriteEnds(before, now, [](const Bus& b) { return b.roml && !b.romh; }, false, value) && !mImage.roml.empty())
		{
			mImage.roml[0][before.address & 0x1fff] = (unsigned char) value;
		}
		if (WriteEnds(before, now, [](const Bus& b) { return b.romh && !b.roml; }, false, value) && !mImage.romh.empty())
		{
			mImage.romh[0][before.address & 0x1fff] = (unsigned char) value;
		}
	}
};

// Magic Desk (VICE magicdesk.c): 8K, $de00 bits 0-6 bank, bit 7 turns the cartridge off (_EXROM high).
// The register takes the value at the end of the IO1 write: SetDataIO1() gave $ff on the real hardware.
// --detect worked on a real Magic Desk, so its register only takes writes (R/W low).
class MagicDeskCartridge : public RomCartridge
{
public:
	MagicDeskCartridge(const CrtImage& image) : RomCartridge(image) { mRace = RacePolicy::OpenBus; }
	const char* Name() const override { return "magicdesk"; }
	void Reset() override { mRegister = 0; mLocked = false; }
	void Step(const Bus& before, const Bus& now) override
	{
		int value;
		bool ends = mUniCart
			? WriteEnds(before, now, [](const Bus& b) { return b.io1 && b.phi2; }, true, value)
			: WriteEnds(before, now, [](const Bus& b) { return b.io1; }, false, value);
		if (ends && !mLocked)
		{
			mRegister = mOceanMode ? (value & 0x7f) : value;
			mLocked = mUniCart && !mOceanMode && (mRegister & 0x80);
			Log(mSlot, "%s $de00 = $%02x%s", Name(), value, mLocked ? ", locked until reset" : "");
		}
	}
	int Game() const override { return 1; }
	int Exrom() const override { return (mRegister & 0x80) ? 1 : 0; }

	// c64-uni-cart (github.com/msolajic/c64-uni-cart, rev 5): the 74LS273 is clocked by NOR(PHI2 AND IO1, LOCK)
	// and cleared by /RESET. It takes the value at the end of every IO1 access with PHI2 high, also of a read
	// (no R/W). With the MODE jumper on MAGIC DESK and the LOCK jumper set, bit 7 turns it off until a reset.
	// With MODE on OCEAN, bit 7 has no effect.
	bool mUniCart = false;
	bool mOceanMode = false;

protected:
	const std::vector<unsigned char>* RomlBank() const override { return Bank(mImage.roml, (mRegister & 0x7f) & BankMask()); }
	int mRegister = 0;
	bool mLocked = false;
};

// Simons' BASIC (VICE simonsbasic.c): 8 KB ROML + 8 KB ROMH. Reading IO1 turns ROMH off (8K), writing IO1 turns it on
// (16K). VICE starts in 16K, the state after a reset of the real flip-flop is not known: "sim8k" starts in 8K.
class SimonsBasicCartridge : public RomCartridge
{
public:
	SimonsBasicCartridge(const CrtImage& image, bool start8k) : RomCartridge(image), mStart8k(start8k) {}
	const char* Name() const override { return "simonsbasic"; }
	void Reset() override { mSixteenK = !mStart8k; }
	void Step(const Bus& before, const Bus& now) override
	{
		if (StartsRead(before, now, [](const Bus& b) { return b.io1; }))
		{
			mSixteenK = false;
		}
		int value;
		if (WriteEnds(before, now, [](const Bus& b) { return b.io1; }, false, value))
		{
			mSixteenK = true;
		}
	}
	int Game() const override { return mSixteenK ? 0 : 1; }
	int Exrom() const override { return 0; }

private:
	bool mStart8k;
	bool mSixteenK = true;
};

// Westermann (VICE westermann.c): 16 KB, starts in 16K, every read of IO2 switches to 8K until a reset
class WestermannCartridge : public RomCartridge
{
public:
	using RomCartridge::RomCartridge;
	const char* Name() const override { return "westermann"; }
	void Reset() override { mSixteenK = true; }
	void Step(const Bus& before, const Bus& now) override
	{
		if (StartsRead(before, now, [](const Bus& b) { return b.io2; }))
		{
			mSixteenK = false;
		}
	}
	int Game() const override { return mSixteenK ? 0 : 1; }
	int Exrom() const override { return 0; }

private:
	bool mSixteenK = true;
};

// Zaxxon (VICE zaxxon.c): 16K, 4 KB ROML mirrored at $9000, two 8 KB ROMH banks. An access to ROML $8000-$8fff selects
// ROMH bank 0, $9000-$9fff bank 1.
class ZaxxonCartridge : public RomCartridge
{
public:
	using RomCartridge::RomCartridge;
	const char* Name() const override { return "zaxxon"; }
	void Reset() override { mBank = 0; }
	void Step(const Bus& before, const Bus& now) override
	{
		if (now.roml && !before.roml)
		{
			mBank = (now.address & 0x1000) ? 1 : 0;
		}
	}
	bool Drive(const Bus& bus, int& value) override
	{
		if (bus.roml && !bus.romh && !mImage.roml.empty())
		{
			value = mImage.roml[0][bus.address & 0x0fff];
			return true;
		}
		return RomCartridge::Drive(bus, value);
	}
	int Game() const override { return 0; }
	int Exrom() const override { return 0; }

protected:
	const std::vector<unsigned char>* RomhBank() const override { return Bank(mImage.romh, mBank % std::max<int>(1, mImage.romh.size())); }
	int mBank = 0;
};

// Super Games (VICE supergames.c): 4 x 16 KB. Register in IO2 ($df00): bits 0-1 bank, bit 2 cartridge off, bit 3 locks
// the register until a reset. When the register takes the value is not known, here at the end of the write.
class SuperGamesCartridge : public RomCartridge
{
public:
	using RomCartridge::RomCartridge;
	const char* Name() const override { return "supergames"; }
	void Reset() override { mRegister = 0; }
	void Step(const Bus& before, const Bus& now) override
	{
		int value;
		if (WriteEnds(before, now, [](const Bus& b) { return b.io2; }, false, value) && !(mRegister & 8))
		{
			mRegister = value & 0x0f;
			Log(mSlot, "Super Games $df00 = $%02x", value);
		}
	}
	int Game() const override { return (mRegister & 4) ? 1 : 0; }
	int Exrom() const override { return (mRegister & 4) ? 1 : 0; }

protected:
	const std::vector<unsigned char>* RomlBank() const override { return Bank(mImage.roml, (mRegister & 3) & BankMask()); }
	const std::vector<unsigned char>* RomhBank() const override { return Bank(mImage.romh, (mRegister & 3) & BankMask()); }
	int mRegister = 0;
};

// Fun Play / Power Play (VICE funplay.c, marked there as guesswork): 16 banks of 8 KB, 8K. $de00 bits 76543210 are
// xx210xx3: $08 is bank 1, $01 bank 8. $86 turns the ROM off. In a CRT file the bank numbers are the register values.
// When the register takes the value is not known, here at the end of the write.
class FunplayCartridge : public RomCartridge
{
public:
	FunplayCartridge(const CrtImage& image) : RomCartridge(image)
	{
		// The CRT banks are numbered like the register values
		if (mImage.roml.size() > 16)
		{
			std::vector<std::vector<unsigned char>> linear(16);
			for (size_t value = 0; value < mImage.roml.size(); value++)
			{
				if (!mImage.roml[value].empty())
				{
					linear[Linear((int) value)] = mImage.roml[value];
				}
			}
			mImage.roml = linear;
		}
	}
	const char* Name() const override { return "funplay"; }
	void Reset() override { mRegister = 0; }
	void Step(const Bus& before, const Bus& now) override
	{
		int value;
		if (WriteEnds(before, now, [](const Bus& b) { return b.io1; }, false, value))
		{
			mRegister = value;
			Log(mSlot, "Funplay $de00 = $%02x, bank %d", value, Linear(value));
		}
	}
	int Game() const override { return 1; }
	int Exrom() const override { return (mRegister & 0xc6) == 0x86 ? 1 : 0; }

protected:
	static int Linear(int value) { return ((value >> 3) & 7) | ((value & 1) << 3); }
	const std::vector<unsigned char>* RomlBank() const override { return Bank(mImage.roml, Linear(mRegister) & BankMask()); }
	int mRegister = 0;
};

// Dinamic (VICE dinamic.c): 8K, 16 banks. Only a read of $de00-$de0f selects the bank (the low 4 address bits).
class DinamicCartridge : public RomCartridge
{
public:
	using RomCartridge::RomCartridge;
	const char* Name() const override { return "dinamic"; }
	void Reset() override { mBank = 0; }
	void Step(const Bus& before, const Bus& now) override
	{
		if (StartsRead(before, now, [](const Bus& b) { return b.io1; }) && (now.address & 0xff) < 0x10)
		{
			mBank = (now.address & 0x0f) & BankMask();
		}
	}
	int Game() const override { return 1; }
	int Exrom() const override { return 0; }

protected:
	const std::vector<unsigned char>* RomlBank() const override { return Bank(mImage.roml, mBank); }
	int mBank = 0;
};

// C64 Game System / System 3 (VICE gs.c, c64-wiki.com): 512 KB, 8K. A 74HCT174 takes the address bits A0-A5 as the
// bank on every IO1 access, read or write, the data is not used. The address is stable during the whole access, so
// here the bank changes at the start of IO1.
class C64GSCartridge : public RomCartridge
{
public:
	using RomCartridge::RomCartridge;
	const char* Name() const override { return "c64gs"; }
	void Reset() override { mBank = 0; }
	void Step(const Bus& before, const Bus& now) override
	{
		if (now.io1 && !before.io1)
		{
			mBank = (now.address & 0x3f) & BankMask();
			Log(mSlot, "C64GS bank %d", mBank);
		}
	}
	int Game() const override { return 1; }
	int Exrom() const override { return 0; }

protected:
	const std::vector<unsigned char>* RomlBank() const override { return Bank(mImage.roml, mBank); }
	int mBank = 0;
};

// Comal 80 (VICE comal80.c, schematics in detect/comal80): 64 KB, 16 KB banks, ROML the lower and ROMH the upper half.
// The register is a 74LS161 clocked by the inverted PHI2 with /LOAD = IO1 and R/W low: it only takes a value on the
// falling edge of PHI2, as in a C64 cycle. None of the usual write methods of PiCartTool have one during IO1.
// Grey (CRT revision 1): bits 0-1 bank, bit 5 _EXROM, bit 6 _GAME (1: inactive).
// Black (Commodore, revision 0): bits 0-2 bank, bit 6 _GAME and _EXROM. The black schematic is hard to read, the falling
// edge is assumed to be the same.
class Comal80Cartridge : public RomCartridge
{
public:
	Comal80Cartridge(const CrtImage& image) : RomCartridge(image) { mGrey = image.revision == 1; }
	const char* Name() const override { return mGrey ? "comal80 (grey)" : "comal80 (black)"; }
	void Reset() override { mRegister = 0; }
	void Step(const Bus& before, const Bus& now) override
	{
		if (before.phi2 && !now.phi2 && before.io1 && before.write)
		{
			mRegister = before.piDrives ? before.data : 0xff;
			Log(mSlot, "Comal 80 $de00 = $%02x", mRegister);
		}
	}
	int Game() const override { return (mRegister & 0x40) ? 1 : 0; }
	int Exrom() const override { return mGrey ? ((mRegister & 0x20) ? 1 : 0) : ((mRegister & 0x40) ? 1 : 0); }

protected:
	int BankNumber() const { return (mRegister & (mGrey ? 3 : 7)) & BankMask(); }
	const std::vector<unsigned char>* RomlBank() const override { return Bank(mImage.roml, BankNumber()); }
	const std::vector<unsigned char>* RomhBank() const override { return Bank(mImage.romh, BankNumber()); }
	bool mGrey;
	int mRegister = 0;
};

// RGCD (VICE rgcd.c): 8K, up to 64 KB. $de00 bits 0-2 bank, bit 3 turns the cartridge off (_EXROM high) until a reset.
// Like VICE the ROM is off as well. When the RGCD register takes the value is not known, here at the end of the write.
// Hucky 64K card (schematic on huckys-bastelbude.de, "64K Modul"): a 74LS173 clocked by the inverted PHI2, so it loads
// on the falling edge of PHI2, without R/W, while /G2 = IO1 and /G1 = _EXROM are low. Q0-Q2 go inverted to A13-A15
// (bank = value ^ 7, after a reset the last bank), Q3 drives _EXROM: bit 3 turns it off, and then the register does
// not load any more until /RESET clears it. The EPROM (8 to 64 KB) is always on ROML.
class RgcdCartridge : public RomCartridge
{
public:
	RgcdCartridge(const CrtImage& image, bool hucky) : RomCartridge(image), mHucky(hucky) {}
	const char* Name() const override { return mHucky ? "hucky" : "rgcd"; }
	void Reset() override { mRegister = 0; }
	void Step(const Bus& before, const Bus& now) override
	{
		int value;
		bool load;
		if (mHucky)
		{
			load = before.phi2 && !now.phi2 && before.io1 && !Off();
			value = before.piDrives ? before.data : 0xff;
		}
		else
		{
			load = WriteEnds(before, now, [](const Bus& b) { return b.io1; }, false, value) && !Off();
		}
		if (load)
		{
			mRegister = value & 0x0f;
			Log(mSlot, "%s $de00 = $%02x%s", Name(), value, Off() ? ", off until reset" : "");
		}
	}
	bool Drive(const Bus& bus, int& value) override { return (mHucky || !Off()) && RomCartridge::Drive(bus, value); }
	int Game() const override { return 1; }
	int Exrom() const override { return Off() ? 1 : 0; }

protected:
	bool Off() const { return mRegister & 8; }
	const std::vector<unsigned char>* RomlBank() const override { return Bank(mImage.roml, ((mHucky ? mRegister ^ 7 : mRegister) & 7) & BankMask()); }
	bool mHucky;
	int mRegister = 0;
};

// Ocean (VICE ocean.c): $de00 bits 0-5 bank, bit 7 has no effect. Type A (up to 256 KB) is 16K with the same bank on
// ROML and ROMH, type B (512 KB, Terminator 2) is 8K. Like VICE the mode comes from the size, not from the CRT header:
// several CRT files of 128 KB games say 8K. Generated data keeps the type that was asked for. When the register takes
// the value is not known.
class OceanCartridge : public RomCartridge
{
public:
	OceanCartridge(const CrtImage& image, bool fromSize) : RomCartridge(image)
	{
		mSixteenK = fromSize ? NumBanks() != 64 : image.game == 0;
	}
	const char* Name() const override { return mSixteenK ? "ocean (type A)" : "ocean (type B)"; }
	void Reset() override { mBank = 0; }
	void Step(const Bus& before, const Bus& now) override
	{
		int value;
		if (WriteEnds(before, now, [](const Bus& b) { return b.io1; }, false, value))
		{
			mBank = (value & 0x3f) & BankMask();
			Log(mSlot, "Ocean $de00 = $%02x, bank %d", value, mBank);
		}
	}
	int Game() const override { return mSixteenK ? 0 : 1; }
	int Exrom() const override { return 0; }

protected:
	const std::vector<unsigned char>* RomlBank() const override { return Bank(mImage.roml, mBank); }
	const std::vector<unsigned char>* RomhBank() const override { return mSixteenK ? Bank(mImage.roml, mBank) : nullptr; }
	bool mSixteenK;
	int mBank = 0;
};

// Gmod2 (VICE gmod2.c, wiki.icomp.de/wiki/GMod2): 512 KB Am29F040 on ROML, $de00 bits 0-5 bank, bit 6 _EXROM off and
// EEPROM select (bit 6 without bit 7: flash inactive), bits 7+6 flash write mode. The wiki: in this mode the cartridge
// is in Ultimax mode, writes from $e000 go to the flash. So $de00 only makes the C64 assert ROMH for writes, the
// programmer asserts ROMH itself: --detect found the flash ID without $de00 bit 7 on the real hardware, and a ROMH read
// ended the autoselect. So the flash write here only needs ROMH.
// Option "reversed": the DIY Gmod2 of Daniel Mantione (freepascal.org/~daniel/gmod2) with the data bus of the flash
// reversed (D0 to DQ7 ... D7 to DQ0); on piper1 its Am29F040 answered the reversed commands with $80 $25. Here the flash
// holds the reversed bytes, the cartridge shows the image as it is. The slow D0 of the real board is not modelled.
// The serial EEPROM of the Gmod2 (M93C86 in the 16 bit organisation: 1024 words, 10 address bits). Chip select, clock
// and data in are bits 6, 5 and 4 of $de00, data out is bit 7 of a read of $de00. An instruction is a start bit, two
// opcode bits and the address, taken with the rising clock edges while it is selected: read (10: a dummy 0, then the
// words follow each other, the highest bit first), write (01, then 16 data bits), write enable (00 11...), erase all
// (00 10...), write disable (00 00...). A write or erase happens when the chip select goes low, and only after a write
// enable. Here it is done at once (data out reads 1: ready).
class Eeprom93C86
{
public:
	Eeprom93C86() : mData(2048, 0xff) {}
	std::vector<unsigned char>& Data() { return mData; }
	bool Out() const { return !mSelected || mOut; }

	void Set(bool select, bool clock, bool dataIn)
	{
		bool rising = clock && !mClock;
		mClock = clock;
		if (!select)
		{
			if (mSelected)
			{
				Deselected();
			}
			mSelected = false;
			return;
		}
		if (!mSelected)
		{
			mSelected = true;
			mState = State::Start;
			mOut = true;
		}
		if (!rising)
		{
			return;
		}
		switch (mState)
		{
		case State::Start:
			if (dataIn)
			{
				mState = State::Header;
				mShift = 0;
				mCount = 0;
			}
			break;
		case State::Header:
			mShift = (mShift << 1) | (dataIn ? 1 : 0);
			if (++mCount == 12)
			{
				int opcode = mShift >> 10;
				mAddress = mShift & 0x3ff;
				mShift = 0;
				mCount = 0;
				mState = State::Done;
				if (opcode == 2)
				{
					mState = State::Read;
					mOut = false;	// the dummy bit
					mBit = 0;
				}
				else if (opcode == 1)
				{
					mState = State::WriteData;
				}
				else if (opcode == 0 && (mAddress >> 8) == 3)
				{
					mEnabled = true;
				}
				else if (opcode == 0 && (mAddress >> 8) == 0)
				{
					mEnabled = false;
				}
				else if (opcode == 0 && (mAddress >> 8) == 2)
				{
					mState = State::EraseAll;
				}
			}
			break;
		case State::Read:
		{
			int byte = mData[(mAddress * 2 + mBit / 8) % mData.size()];
			mOut = byte & (0x80 >> (mBit % 8));
			mBit++;
			break;
		}
		case State::WriteData:
			mShift = (mShift << 1) | (dataIn ? 1 : 0);
			if (++mCount == 16)
			{
				mState = State::WriteReady;
			}
			break;
		default:
			break;
		}
	}

	int mWrites = 0, mRefused = 0;

private:
	void Deselected()
	{
		if (mState == State::WriteReady || mState == State::EraseAll)
		{
			if (!mEnabled)
			{
				mRefused++;
			}
			else if (mState == State::EraseAll)
			{
				std::fill(mData.begin(), mData.end(), 0xff);
			}
			else
			{
				mData[mAddress * 2] = (unsigned char) (mShift >> 8);
				mData[mAddress * 2 + 1] = (unsigned char) mShift;
				mWrites++;
			}
		}
		mState = State::Start;
	}

	enum class State { Start, Header, Read, WriteData, WriteReady, EraseAll, Done };
	std::vector<unsigned char> mData;
	State mState = State::Start;
	bool mSelected = false, mClock = false, mOut = true, mEnabled = false;
	int mShift = 0, mCount = 0, mAddress = 0, mBit = 0;
};

class Gmod2Cartridge : public Cartridge
{
public:
	Gmod2Cartridge(bool reversed = false) : mFlash("Am29F040", 512 * 1024, Flash::Bus8::X8, 0x01, 0xa4, 64 * 1024), mReversed(reversed) {}
	// The image is loaded as the cartridge shows it, the reversed bus stores it reversed in the flash
	void ReverseFlashData()
	{
		for (unsigned char& c : mFlash.Data())
		{
			c = (unsigned char) DataBus(c);
		}
	}
	const char* Name() const override { return "gmod2"; }
	Flash& GetFlash() { return mFlash; }
	void Reset() override { mRegister = 0; mFlash.Reset(); mEeprom.Set(false, false, false); }
	void Finish() override
	{
		if (mFlash.mIgnoredWrites || mEeprom.mRefused)
		{
			fprintf(stderr, "SIM slot %d (gmod2): %d flash write(s) ignored while it erased, %d EEPROM write(s) without write enable\n",
				mSlot + 1, mFlash.mIgnoredWrites, mEeprom.mRefused);
		}
	}
	void Step(const Bus& before, const Bus& now) override
	{
		int value;
		if (WriteEnds(before, now, [](const Bus& b) { return b.io1; }, false, value))
		{
			mRegister = value;
			mEeprom.Set(value & 0x40, value & 0x20, value & 0x10);
			Log(mSlot, "Gmod2 $de00 = $%02x", value);
		}
		if (WriteEnds(before, now, [](const Bus& b) { return b.romh; }, true, value))
		{
			mFlash.Write(mSlot, (mRegister & 0x3f) * 0x2000 + (before.address & 0x1fff), DataBus(value));
		}
	}
	bool Drive(const Bus& bus, int& value) override
	{
		bool flashInactive = (mRegister & 0xc0) == 0x40;
		if (bus.roml && !bus.write && !flashInactive)
		{
			value = DataBus(mFlash.Read((mRegister & 0x3f) * 0x2000 + (bus.address & 0x1fff)));
			return true;
		}
		// A read of $de00: only bit 7, the data out of the EEPROM, is driven low (the others are open)
		if (bus.io1 && !bus.write && !mEeprom.Out())
		{
			value = 0x7f;
			return true;
		}
		return false;
	}
	int Game() const override { return (mRegister & 0xc0) == 0xc0 ? 0 : 1; }
	int Exrom() const override { return (mRegister & 0x40) ? 1 : 0; }

private:
	// Between the cartridge port and the flash: reversed on the DIY board (the same both ways)
	int DataBus(int value) const
	{
		if (!mReversed)
		{
			return value;
		}
		int reversed = 0;
		for (int bit = 0; bit < 8; bit++)
		{
			if (value & (1 << bit))
			{
				reversed |= 0x80 >> bit;
			}
		}
		return reversed;
	}
	Flash mFlash;
	Eeprom93C86 mEeprom;
	bool mReversed;
	int mRegister = 0;
};

// Serial flash with the JEDEC commands that are needed: $9f read ID, $03 read data
class SpiFlash
{
public:
	SpiFlash(int size, int manufacturer, int type, int capacity) : mData(size, 0xff), mID{ manufacturer, type, capacity } {}
	std::vector<unsigned char>& Data() { return mData; }
	void Reset() { mSelected = false; mClock = false; mOut = 1; }
	int Out() const { return mOut; }
	// Mode 0: the flash takes Din on the rising clock edge and shifts Dout on the falling edge
	void Lines(bool selected, bool clock, int in)
	{
		if (selected && !mSelected)
		{
			mBits = 0; mByte = 0; mCount = 0; mCommand = -1; mAddress = 0; mOutput.clear(); mOut = 1;
		}
		mSelected = selected;
		if (!selected)
		{
			mClock = clock;
			return;
		}
		if (clock && !mClock)
		{
			mByte = (mByte << 1) | (in & 1);
			if (++mBits == 8)
			{
				Byte(mByte & 0xff);
				mBits = 0;
				mByte = 0;
			}
		}
		else if (!clock && mClock && !mOutput.empty())
		{
			mOut = mOutput.front();
			mOutput.erase(mOutput.begin());
		}
		mClock = clock;
	}

private:
	void Queue(int byte) { for (int i = 7; i >= 0; i--) mOutput.push_back((byte >> i) & 1); }
	void Byte(int byte)
	{
		mCount++;
		if (mCommand < 0)
		{
			mCommand = byte;
			if (byte == 0x9f) for (int id : mID) Queue(id);
			return;
		}
		if (mCommand == 0x03)
		{
			if (mCount <= 4)
			{
				mAddress = (mAddress << 8) | byte;
				if (mCount == 4) for (int i = 0; i < 16; i++) Queue(mData[(mAddress + i) % mData.size()]);
			}
		}
	}
	std::vector<unsigned char> mData;
	int mID[3];
	bool mSelected = false, mClock = false;
	int mOut = 1, mBits = 0, mByte = 0, mCount = 0, mCommand = -1, mAddress = 0;
	std::vector<int> mOutput;
};

// GMod3 (wiki.icomp.de/wiki/GMod3): 2 to 16 MB SPI flash, 8K game at reset with bank 0.
// $de00-$de07 write the low 8 bank bits, address bits 0-2 are bank bits 8-10, reading returns the low 8 bank bits.
// $de08-$de0f control (write only): bit 7 BitBang mode, bit 6 _EXROM off, bit 5 IRQ vectors. Reading returns bank bits
// 8-10. In BitBang mode $de00 bit 6 is /CS, bit 5 CLK, bit 4 Din, and reading $de00 gives Dout in bit 7.
// The JEDEC ID is not on the wiki: here a 2 MB Winbond W25Q16 ($ef $40 $15). When the CPLD takes a register write is
// not known, here at the end of the write like the Magic Desk.
class Gmod3Cartridge : public Cartridge
{
public:
	Gmod3Cartridge() : mFlash(2 * 1024 * 1024, 0xef, 0x40, 0x15) {}
	const char* Name() const override { return "gmod3"; }
	SpiFlash& GetFlash() { return mFlash; }
	void Reset() override { mBank = 0; mControl = 0; mFlash.Reset(); }
	void Step(const Bus& before, const Bus& now) override
	{
		int value;
		if (WriteEnds(before, now, [](const Bus& b) { return b.io1; }, false, value))
		{
			int address = before.address & 0xff;
			if (address < 8)
			{
				if (mControl & 0x80)
				{
					mFlash.Lines(!(value & 0x40), value & 0x20, (value >> 4) & 1);
				}
				else
				{
					mBank = ((address & 7) << 8) | value;
				}
			}
			else if (address < 0x10)
			{
				mControl = value & 0xe0;
				mFlash.Lines(false, false, 0);
			}
			Log(mSlot, "GMod3 $de%02x = $%02x", address, value);
		}
	}
	bool Drive(const Bus& bus, int& value) override
	{
		if (bus.write)
		{
			return false;
		}
		int address = bus.address & 0xff;
		if (bus.io1 && address < 8)
		{
			value = (mControl & 0x80) ? ((mFlash.Out() << 7) | 0x7f) : (mBank & 0xff);
			return true;
		}
		if (bus.io1 && address < 0x10)
		{
			value = (mBank >> 8) & 7;
			return true;
		}
		if (bus.roml && !(mControl & 0x80))
		{
			value = mFlash.Data()[(mBank * 0x2000 + (bus.address & 0x1fff)) % mFlash.Data().size()];
			return true;
		}
		return false;
	}
	int Game() const override { return 1; }
	int Exrom() const override { return (mControl & 0x40) ? 1 : 0; }

private:
	SpiFlash mFlash;
	int mBank = 0, mControl = 0;
};

// EasyFlash 1 (EasyFlash-ProgRef.pdf, schematic of the EasyFlash 1CR): two 512 KB 29F040, /CE on ROML and on ROMH,
// 64 banks. TTL logic, no CPLD: a 74x139 makes WE = PHI2 high and R/W low, OE = PHI2 high and R/W high (PHI2 delayed
// by about 300 ns with R4/C1/Q1). From WE, IO1 and A1 it makes the clocks of a 74x174 ($de00, bank bits 0-5) and a
// 74x175 ($de02: bit 7 LED, bit 2 mode, bit 1 _EXROM, bit 0 _GAME), which take the value at the end of the write.
// /RESET clears both. Mode 0 takes _GAME from the boot switch: "Boot" gives Ultimax, the option "disable" hides the
// cartridge. 256 bytes RAM in IO2. Clones use other flash chips: the option "sst" puts an SST39SF040 ($bf $b7, commands
// at $5555/$2aaa, sectors of 4KB) in, "m29f040" an M29F040 ($20 $e2, the same commands as the Am29F040). "nobank": the
// bank register takes no writes, as it could be on the programmer if the logic does not take its writes.
class EasyFlash1Cartridge : public Cartridge
{
public:
	EasyFlash1Cartridge(int manufacturer, int device, bool bootSwitch, bool noBank = false)
		: mBootSwitch(bootSwitch), mNoBank(noBank),
		  mRoml("ROML flash", 512 * 1024, manufacturer == 0xbf ? Flash::Bus8::X8Long : Flash::Bus8::X8, manufacturer, device, manufacturer == 0xbf ? 4096 : 64 * 1024),
		  mRomh("ROMH flash", 512 * 1024, manufacturer == 0xbf ? Flash::Bus8::X8Long : Flash::Bus8::X8, manufacturer, device, manufacturer == 0xbf ? 4096 : 64 * 1024),
		  mRam() {}
	const char* Name() const override { return "easyflash1"; }
	EFRamModel& Ram() { return mRam; }
	Flash& Roml() { return mRoml; }
	Flash& Romh() { return mRomh; }
	void Reset() override { mBank = 0; mControl = 0; mRoml.Reset(); mRomh.Reset(); }
	void Step(const Bus& before, const Bus& now) override
	{
		int value;
		if (WriteEnds(before, now, [](const Bus& b) { return b.io1 && b.phi2; }, false, value))
		{
			if (before.address & 2) mControl = value & 0x87;
			else if (!mNoBank) mBank = value & 0x3f;
			Log(mSlot, "EasyFlash 1 $de%02x = $%02x", before.address & 0xff, value);
		}
		if (WriteEnds(before, now, [](const Bus& b) { return b.io2 && b.phi2; }, false, value))
		{
			mRam.Write(before.address & 0xff, value);
		}
		if (WriteEnds(before, now, [](const Bus& b) { return b.roml && b.phi2; }, false, value))
		{
			mRoml.Write(mSlot, mBank * 0x2000 + (before.address & 0x1fff), value);
		}
		if (WriteEnds(before, now, [](const Bus& b) { return b.romh && b.phi2; }, false, value))
		{
			mRomh.Write(mSlot, mBank * 0x2000 + (before.address & 0x1fff), value);
		}
	}
	bool Drive(const Bus& bus, int& value) override
	{
		if (bus.write || !bus.phi2)
		{
			return false;
		}
		if (bus.roml)
		{
			value = mRoml.Read(mBank * 0x2000 + (bus.address & 0x1fff));
			return true;
		}
		if (bus.romh)
		{
			value = mRomh.Read(mBank * 0x2000 + (bus.address & 0x1fff));
			return true;
		}
		if (bus.io2)
		{
			value = mRam.Read(bus.address & 0xff);
			return true;
		}
		return false;
	}
	int Game() const override { return (mControl & 4) ? ((mControl & 1) ? 0 : 1) : (mBootSwitch ? 0 : 1); }
	int Exrom() const override { return (mControl & 2) ? 0 : 1; }
	void Finish() override
	{
		// PICARTSIM_EF1OUT=<file>: the flash at the end, in the order of an EF3 slot; %d in the name is the programmer slot
		if (const char* pattern = getenv("PICARTSIM_EF1OUT"))
		{
			char file[1024];
			snprintf(file, sizeof(file), pattern, mSlot + 1);
			if (FILE* fp = fopen(file, "wb"))
			{
				for (int bank = 0; bank < 64; bank++)
				{
					fwrite(mRoml.Data().data() + bank * 0x2000, 1, 0x2000, fp);
					fwrite(mRomh.Data().data() + bank * 0x2000, 1, 0x2000, fp);
				}
				fclose(fp);
			}
		}
	}

private:
	bool mBootSwitch, mNoBank;
	Flash mRoml, mRomh;
	EFRamModel mRam;
	int mBank = 0, mControl = 0;
};

// Kung Fu Flash (codeberg.org/KimJorgensen/KungFuFlash): an STM32F4 emulates the cartridges in its PHI2 interrupt.
// The programmer has no PHI2 clock, so it drives no data. On piper1 (2026-11-22) it pulled _GAME low, and _GAME read
// high after the IO1 read of --detect that follows a reset (--detect took it for Simons' BASIC). Here: _GAME low, high
// after the first IO1 read after a reset.
class KungFuFlashCartridge : public Cartridge
{
public:
	const char* Name() const override { return "kungfuflash"; }
	void Reset() override { mGameHigh = false; }
	void Step(const Bus& before, const Bus& now) override
	{
		if (before.io1 && !before.write && !now.io1)
		{
			mGameHigh = true;
		}
	}
	int Game() const override { return mGameHigh ? 1 : 0; }

private:
	bool mGameHigh = false;
};

// Action Replay 4.2/5/6 (VICE actionreplay.c): 32 KB ROM in 4 banks, 8 KB RAM. $de00 (write): bit 0 _GAME low,
// bit 1 _EXROM high, bit 2 turns the cartridge off until a reset, bits 3-4 bank, bit 5 RAM at ROML and IO2. R/W is not
// decoded: a read of IO1 also writes the register, with the open bus ($ff turns it off). IO2 reads the ROM (or RAM) at
// $1f00 of the bank. The ROM is on ROML and on ROMH. Starts in 8K mode, bank 0.
class ActionReplayCartridge : public RomCartridge
{
public:
	ActionReplayCartridge(const CrtImage& image) : RomCartridge(image), mRam(0x2000, 0) {}
	const char* Name() const override { return "actionreplay"; }
	void Reset() override { mRegister = 0; mActive = true; }
	void Step(const Bus& before, const Bus& now) override
	{
		int value;
		if (WriteEnds(before, now, [](const Bus& b) { return b.io1; }, true, value) && mActive)
		{
			mRegister = value;
			mActive = !(value & 4);
			Log(mSlot, "Action Replay $de00 = $%02x%s", value, mActive ? "" : ", off until reset");
		}
		if (WriteEnds(before, now, [](const Bus& b) { return b.io2; }, false, value) && mActive && (mRegister & 0x20))
		{
			mRam[0x1f00 + (before.address & 0xff)] = (unsigned char) value;
		}
	}
	bool Drive(const Bus& bus, int& value) override
	{
		if (!mActive || bus.write)
		{
			return false;
		}
		const std::vector<unsigned char>* rom = Bank(mImage.roml, (mRegister >> 3) & 3);
		if (bus.io2)
		{
			value = (mRegister & 0x20) ? mRam[0x1f00 + (bus.address & 0xff)] : (*rom)[0x1f00 + (bus.address & 0xff)];
			return true;
		}
		if (bus.roml && (mRegister & 0x20))
		{
			value = mRam[bus.address & 0x1fff];
			return true;
		}
		if (bus.roml || bus.romh)
		{
			value = (*rom)[bus.address & 0x1fff];
			return true;
		}
		return false;
	}
	int Game() const override { return mActive && (mRegister & 1) ? 0 : 1; }
	int Exrom() const override { return mActive && !(mRegister & 2) ? 0 : 1; }

private:
	std::vector<unsigned char> mRam;
	int mRegister = 0;
	bool mActive = true;
};

// Retro Replay (VICE retroreplay.c, Inside_Replay.txt and the FlashUtility 3.8y of gitlab.icomp.de/c64-dev/replay):
// 128 KB Am29F010 ($01 $20, commands at $5555/$2aaa with 15 address bits, 16 KB sectors), two halves of 64 KB in 8
// banks of 8 KB. Bank jumper ("bank") open: the upper half ($10000, "bank 1" of the FlashUtility), set: the lower half.
// $de00 write: bit 0 _GAME, bit 1 _EXROM, bit 2 off until reset, bits 3-4 and 7 bank, bit 5 RAM (not simulated).
// $de01 write: bits 3-4 and 7 bank (mirror of $de00); with the flash jumper and the bank jumper set, bit 5 selects
// the half (1 upper, 0 lower, as on the real Retro Replay; VICE has it the other way round). $de00/$de01 read: bit 0 flash jumper, bits 3/4/7 the bank, bit 5 bank address 16 as
// VICE has it (set when the upper half is selected with both jumpers set, otherwise clear).
// Flash jumper ("flash"): starts with $de00 = $02 (cartridge off), $de00 can only select 8K or off, only ROML is
// mapped, ROML writes go to the flash. IO2 reads the ROM at $1f00 in 8K mode and with the cartridge off.
// The MACH logic makes every write cycle three dot clock cycles long (Inside_Replay.txt). Not known whether a write
// without dot clock reaches the registers and the flash. Option "dotclock": a write needs 3 rising dot clock edges
// while the select line, R/W low and PHI2 high are active, it takes the data at the third edge; otherwise the write
// is taken at the end of the select line, as before. The RAM and the freeze logic are not simulated. Option "rrnet":
// an RR-Net MK3 on the clock port (wiki.icomp.de/wiki/RR-Net): $de01 bit 0 turns the clock port on, then $de02/$de03
// are the PacketPage pointer of the CS8900A, $de04/$de05 its data (product ID $630e at $0000, revision F at $0002) and
// $de0c-$de0f read the end of its EEPROM: MAC_LO, MAC_HI and the two check bytes (here the MAC 28:CD:4C:FF:56:78). The
// clock port reads need a dot clock edge while IO1 is selected, as on the real Retro Replay. Option "rrnetnomac": check
// byte 1 does not match (as on the real RR-Net MK3 of piper1), "rrnetbad": both do not match.
class RetroReplayCartridge : public Cartridge
{
public:
	RetroReplayCartridge(bool flashJumper, bool bankJumper, bool needsDotClock, bool rrNet = false)
		: mFlashJumper(flashJumper), mBankJumper(bankJumper), mNeedsDotClock(needsDotClock), mRrNet(rrNet),
		  mFlash("Am29F010", 128 * 1024, Flash::Bus8::X8Long, 0x01, 0x20, 16 * 1024) {}
	const char* Name() const override { return mFlashJumper ? "retroreplay (flash jumper)" : "retroreplay"; }
	Flash& GetFlash() { return mFlash; }
	void SetRrNetNoMac() { mRrNetNoMac = true; }
	void SetRrNetBad() { mRrNetBad = true; }
	void Reset() override { mRegister = mFlashJumper ? 2 : 0; mBank = 0; mLower = mBankJumper; mActive = true; mFlash.Reset(); mEdges = 0; mClockPort = false; mPointer = 0; }
	void Step(const Bus& before, const Bus& now) override
	{
		auto io1 = [](const Bus& b) { return b.io1; };
		auto roml = [](const Bus& b) { return b.roml; };
		int value;
		// A read of the clock port answers only after a dot clock edge while IO1 is selected (as on the real one)
		mClockPortPulsed = now.io1 && !now.write && (mClockPortPulsed || (now.flashWrite && !before.flashWrite));
		if (mNeedsDotClock)
		{
			// The write strobe of the MACH: the third rising dot clock edge in a CPU write cycle
			bool window = now.phi2 && now.write && (now.io1 || now.roml) && before.phi2 && before.write && before.io1 == now.io1 && before.roml == now.roml;
			if (!window)
			{
				mEdges = 0;
				return;
			}
			if (now.flashWrite && !before.flashWrite && ++mEdges == 3)
			{
				value = now.piDrives ? now.data : 0xff;
				if (now.io1) RegisterWrite(now.address, value);
				else FlashWrite(now.address, value);
			}
			return;
		}
		if (WriteEnds(before, now, io1, false, value))
		{
			RegisterWrite(before.address, value);
		}
		if (WriteEnds(before, now, roml, false, value) || (!mFlashJumper && WriteEnds(before, now, [](const Bus& b) { return b.romh; }, false, value)))
		{
			FlashWrite(before.address, value);
		}
	}
	bool Drive(const Bus& bus, int& value) override
	{
		if (!mActive || bus.write)
		{
			return false;
		}
		int address = bus.address & 0xff;
		if (bus.io1 && address < 2)
		{
			value = ((mBank & 3) << 3) | ((mBank & 4) << 5) | (mFlashJumper && mBankJumper && !mLower ? 0x20 : 0) | (mFlashJumper ? 1 : 0);
			return true;
		}
		if (bus.io1 && mRrNet && mClockPort && address >= 0x02 && address < 0x10)
		{
			if (!mClockPortPulsed)
			{
				return false;
			}
			const int lo = 0x56, hi = 0x78, check0 = (lo ^ hi ^ 0x55) ^ (mRrNetBad ? 0x5a : 0), check1 = (((lo + hi + (lo ^ hi ^ 0x55)) & 0xff) ^ 0xaa) ^ (mRrNetNoMac || mRrNetBad ? 0x5a : 0);
			const int registers[16] = { 0, 0, 0, 0, mPointer == 0 ? 0x0e : 0, mPointer == 0 ? 0x63 : mPointer == 2 ? 0x0a : 0, 0, 0, 0, 0, 0, 0,
				lo, hi, check0, check1 };
			value = registers[address];
			return true;
		}
		if (bus.io2 && ((mRegister & 3) == 0 || (mRegister & 3) == 2))
		{
			value = mFlash.Read(Offset(0x1f00 | address));
			return true;
		}
		if (bus.roml || (bus.romh && !mFlashJumper))
		{
			value = mFlash.Read(Offset(bus.address));
			return true;
		}
		return false;
	}
	int Game() const override { return mActive && (mRegister & 1) ? 0 : 1; }
	int Exrom() const override { return mActive && !(mRegister & 2) ? 0 : 1; }

private:
	void RegisterWrite(int address, int value)
	{
		if (!mActive)
		{
			return;
		}
		address &= 0xff;
		if (address == 0)
		{
			if (mFlashJumper && (value & 3) != 2)
			{
				value &= ~3;
			}
			mRegister = value;
			mBank = ((value >> 3) & 3) | ((value >> 5) & 4);
			mActive = !(value & 4);
			Log(mSlot, "Retro Replay $de00 = $%02x", value);
		}
		else if (address == 1)
		{
			mClockPort = value & 1;
			mBank = ((value >> 3) & 3) | ((value >> 5) & 4);
			if (mFlashJumper && mBankJumper)
			{
				mLower = (value & 0x20) == 0;
			}
			Log(mSlot, "Retro Replay $de01 = $%02x", value);
		}
		else if (mClockPort && address == 0x02) mPointer = (mPointer & 0xff00) | value;
		else if (mClockPort && address == 0x03) mPointer = (mPointer & 0x00ff) | (value << 8);
	}
	void FlashWrite(int address, int value)
	{
		// Without the flash jumper the hardware does not write the flash
		if (mFlashJumper)
		{
			mFlash.Write(mSlot, Offset(address), value);
		}
	}
	int Offset(int address) const { return (mLower ? 0 : 0x10000) + mBank * 0x2000 + (address & 0x1fff); }
	bool mFlashJumper, mBankJumper, mNeedsDotClock, mRrNet;
	Flash mFlash;
	int mRegister = 0, mBank = 0, mEdges = 0, mPointer = 0;
	bool mClockPort = false;
	bool mClockPortPulsed = false;
	bool mRrNetNoMac = false;
	bool mRrNetBad = false;
	bool mLower = false, mActive = true;
};

// RR-Net MK3 (Individual Computers; VICE rrnetmk3.c, wiki.icomp.de/wiki/RR-Net, readme.txt and mk3flasher of
// gitlab.icomp.de/c64-dev/rrnetmk3): 8 KB EEPROM on ROML (8K game), a write to $de80 turns it on, to $de88 off. At
// the reset it is on, with the flash jumper ("flash") off. With the ROM on, a write to ROML writes the EEPROM byte (the
// mk3flasher writes each byte again until it reads back); VICE takes it only with the flash jumper, a real MK3 took the
// writes of the programmer with the jumper open. "mute": the CS8900A reads $0e $03 at $de02-$de05 whatever is written
// (ID $030e) and the ROM pulls no _EXROM, though ROML gives its data, as one MK3 on its own in a slot of piper1 (it
// works on the clock port of a Retro Replay). The CS8900A is in $de02-$de0f: only the
// PacketPage pointer ($de02/$de03) and data port ($de04/$de05) are simulated, with the product ID $630e at $0000.
// The end of the EEPROM holds the IP address ($1ff4-$1ff7) and the MAC 28:CD:4C:FF:<$1ffc>:<$1ffd> with two check
// bytes ($1ffe = hi ^ lo ^ $55, $1fff = (hi + lo + $1ffe) ^ $aa). The real EEPROM and when the logic takes a write are
// not known; here the write is taken at the end of the select line. PICARTSIM_FLASHFAIL loses EEPROM writes,
// PICARTSIM_RRNETBUSY makes the EEPROM busy after each write (without it a written byte reads back at once).
class RrNetMk3Cartridge : public Cartridge
{
public:
	RrNetMk3Cartridge(bool flashJumper, bool mute) : mFlashJumper(flashJumper), mMute(mute), mRom(0x2000, 0xff) {}
	const char* Name() const override { return mFlashJumper ? "rrnetmk3 (flash jumper)" : "rrnetmk3"; }
	std::vector<unsigned char>& Rom() { return mRom; }
	void Reset() override { mRomOn = !mFlashJumper; mPointer = 0; }
	void Step(const Bus& before, const Bus& now) override
	{
		int value;
		if (WriteEnds(before, now, [](const Bus& b) { return b.io1; }, false, value))
		{
			int address = before.address & 0xff;
			if (address == 0x80) mRomOn = true;
			else if (address == 0x88) mRomOn = false;
			else if (address == 0x02) mPointer = (mPointer & 0xff00) | value;
			else if (address == 0x03) mPointer = (mPointer & 0x00ff) | (value << 8);
			Log(mSlot, "RR-Net MK3 $de%02x = $%02x", address, value);
		}
		if (WriteEnds(before, now, [](const Bus& b) { return b.roml; }, false, value) && mRomOn)
		{
			static int every = getenv("PICARTSIM_FLASHFAIL") ? atoi(getenv("PICARTSIM_FLASHFAIL")) : 0;
			static int count = 0;
			if (every > 0 && ++count % every == 0)
			{
				mLostWrites++;
				Log(mSlot, "RR-Net MK3 EEPROM $%04x lost (PICARTSIM_FLASHFAIL)", before.address & 0x1fff);
			}
			else if (mBusy > 0)
			{
				mIgnoredWrites++;
				Log(mSlot, "RR-Net MK3 EEPROM $%04x ignored (busy)", before.address & 0x1fff);
			}
			else
			{
				mRom[before.address & 0x1fff] = (unsigned char) value;
				static int busyReads = getenv("PICARTSIM_RRNETBUSY") ? atoi(getenv("PICARTSIM_RRNETBUSY")) : 0;
				mBusy = busyReads;
				mBusyValue = value;
			}
		}
	}
	bool Drive(const Bus& bus, int& value) override
	{
		if (bus.write)
		{
			return false;
		}
		int address = bus.address & 0xff;
		if (mMute && bus.io1 && address >= 0x02 && address <= 0x05)
		{
			value = (address & 1) ? 0x03 : 0x0e;
			return true;
		}
		if (bus.io1 && (address == 0x04 || address == 0x05))
		{
			int word = mPointer == 0 ? 0x630e : 0x0000;
			value = address == 0x04 ? (word & 0xff) : (word >> 8);
			return true;
		}
		if (bus.roml && mRomOn && mBusy > 0)
		{
			// In the write cycle every address reads the status: bit 7 inverted of the written byte, bit 6 toggles
			mBusy--;
			mToggle = !mToggle;
			value = ((mBusyValue ^ 0x80) & 0x80) | (mToggle ? 0x40 : 0) | (mBusyValue & 0x3f);
			return true;
		}
		if (bus.roml && mRomOn)
		{
			value = mRom[bus.address & 0x1fff];
			return true;
		}
		return false;
	}
	int Game() const override { return 1; }
	int Exrom() const override { return mRomOn && !mMute ? 0 : 1; }
	void Finish() override
	{
		// PICARTSIM_RRNETOUT=<file>: the EEPROM at the end
		if (const char* file = getenv("PICARTSIM_RRNETOUT"))
		{
			if (FILE* fp = fopen(file, "wb"))
			{
				fwrite(mRom.data(), 1, mRom.size(), fp);
				fclose(fp);
			}
		}
		if (mLostWrites)
		{
			fprintf(stderr, "SIM slot %d (rrnetmk3): %d EEPROM write(s) lost\n", mSlot + 1, mLostWrites);
		}
		if (mIgnoredWrites)
		{
			fprintf(stderr, "SIM slot %d (rrnetmk3): %d EEPROM write(s) ignored while busy\n", mSlot + 1, mIgnoredWrites);
		}
	}

private:
	bool mFlashJumper, mMute;
	std::vector<unsigned char> mRom;
	bool mRomOn = true, mToggle = false;
	int mPointer = 0, mLostWrites = 0, mIgnoredWrites = 0, mBusy = 0, mBusyValue = 0;
};

// Final Cartridge 1 and 2 (VICE final.c): 16 KB. Every IO1 access (read or write) turns the cartridge off (_GAME and
// _EXROM high), every IO2 access turns it on again (16K). IO1 reads the ROM at $1e00, IO2 at $1f00. Starts in 16K mode.
class FinalCartridge1Cartridge : public RomCartridge
{
public:
	using RomCartridge::RomCartridge;
	const char* Name() const override { return "fc1"; }
	void Reset() override { mOn = true; }
	void Step(const Bus& before, const Bus& now) override
	{
		if (now.io1 && !before.io1) mOn = false;
		if (now.io2 && !before.io2) mOn = true;
	}
	bool Drive(const Bus& bus, int& value) override
	{
		if (!bus.write && (bus.io1 || bus.io2))
		{
			value = mImage.roml[0][(bus.io1 ? 0x1e00 : 0x1f00) + (bus.address & 0xff)];
			return true;
		}
		return RomCartridge::Drive(bus, value);
	}
	int Game() const override { return mOn ? 0 : 1; }
	int Exrom() const override { return mOn ? 0 : 1; }

private:
	bool mOn = true;
};

// Final Cartridge III (VICE final3.c): 4 x 16 KB. IO1 reads the ROM at $1e00, IO2 at $1f00 of the bank. Register $dfff
// (write): bits 0-1 bank, bit 4 _EXROM, bit 5 _GAME (0: active), bit 6 NMI (0: active), bit 7 hides the register until
// a reset. Starts in 16K mode, bank 0.
class FinalCartridge3Cartridge : public RomCartridge
{
public:
	using RomCartridge::RomCartridge;
	const char* Name() const override { return "fc3"; }
	void Reset() override { mRegister = 0; mHidden = false; }
	void Step(const Bus& before, const Bus& now) override
	{
		int value;
		if (WriteEnds(before, now, [](const Bus& b) { return b.io2; }, false, value) && !mHidden && (before.address & 0xff) == 0xff)
		{
			mRegister = value;
			mHidden = value & 0x80;
			Log(mSlot, "FC3 $dfff = $%02x", value);
		}
	}
	bool Drive(const Bus& bus, int& value) override
	{
		if (bus.write)
		{
			return false;
		}
		const std::vector<unsigned char>& rom = mImage.roml[(mRegister & 3) % NumBanks()];
		if (bus.io1 || bus.io2)
		{
			value = rom[(bus.io1 ? 0x1e00 : 0x1f00) + (bus.address & 0xff)];
			return true;
		}
		return RomCartridge::Drive(bus, value);
	}
	int Game() const override { return (mRegister & 0x20) ? 1 : 0; }
	int Exrom() const override { return (mRegister & 0x10) ? 1 : 0; }

protected:
	const std::vector<unsigned char>* RomlBank() const override { return Bank(mImage.roml, (mRegister & 3) & BankMask()); }
	const std::vector<unsigned char>* RomhBank() const override { return Bank(mImage.romh, (mRegister & 3) & BankMask()); }
	int mRegister = 0;
	bool mHidden = false;
};

// Super Snapshot 5 (VICE supersnapshot.c): 4 x 16 KB ROM, 32 KB RAM. $de00 (write): bit 0 _GAME (1: high), bit 1
// _EXROM (0: high) and RAM at ROML (0), bit 2 and 4 bank, bit 3 turns the ROM and the register off until a reset.
// IO1 reads the ROM at $1e00 of the bank. Starts with $00: Ultimax, RAM at ROML, ROM at ROMH.
class SuperSnapshot5Cartridge : public RomCartridge
{
public:
	SuperSnapshot5Cartridge(const CrtImage& image) : RomCartridge(image), mRam(0x8000, 0) {}
	const char* Name() const override { return "ss5"; }
	void Reset() override { mRegister = 0; }
	void Step(const Bus& before, const Bus& now) override
	{
		int value;
		if (WriteEnds(before, now, [](const Bus& b) { return b.io1; }, false, value) && !(mRegister & 8))
		{
			mRegister = value & 0x3f;
			Log(mSlot, "SS5 $de00 = $%02x", value);
		}
		if (WriteEnds(before, now, [](const Bus& b) { return b.roml; }, false, value) && !(mRegister & 2))
		{
			mRam[BankNumber() * 0x2000 + (before.address & 0x1fff)] = (unsigned char) value;
		}
	}
	bool Drive(const Bus& bus, int& value) override
	{
		if (bus.write || (mRegister & 8))
		{
			return false;
		}
		if (bus.io1)
		{
			value = mImage.roml[BankNumber()][0x1e00 + (bus.address & 0xff)];
			return true;
		}
		if (bus.roml && !(mRegister & 2))
		{
			value = mRam[BankNumber() * 0x2000 + (bus.address & 0x1fff)];
			return true;
		}
		return RomCartridge::Drive(bus, value);
	}
	int Game() const override { return (mRegister & 1) ? 1 : 0; }
	int Exrom() const override { return (mRegister & 2) ? 0 : 1; }

protected:
	int BankNumber() const { return (((mRegister >> 2) & 1) | (((mRegister >> 4) & 1) << 1)) & BankMask(); }
	const std::vector<unsigned char>* RomlBank() const override { return Bank(mImage.roml, BankNumber()); }
	const std::vector<unsigned char>* RomhBank() const override { return Bank(mImage.romh, BankNumber()); }
	std::vector<unsigned char> mRam;
	int mRegister = 0;
};

// IDE64 V4.1 (MAME ide64.cpp, VICE ide64.c, the Perom programmer): 128 KB flash in 8 banks of 16 KB. The cartridge
// decodes the address bus itself:
// - IO1 writes: $DE60-$DE67 bank (the address, not the data), $DEFB bit 0 turns the cartridge off, $DEFC-$DEFF the
//   memory configuration (_GAME = A0, _EXROM = A1)
// - IO1 reads: $DE32 status (bit 5 V4.x, bits 2-4 bank, bit 1 _GAME, bit 0 _EXROM), $DE60-$DEFF the flash like ROML
// - ROML and ROMH read the flash at bank * 16 KB + (address & $3fff)
// - every write to $8000-$BFFF with PHI2 high goes to the flash, without ROML/ROMH, when the PGM jumper was set at the
//   reset ("pgm": as if it was set at the reset and removed afterwards). While the jumper is still set ("pgmheld", until
//   the first button press) $DE32 answers, but the flash is not seen.
// - the DS1302 clock: $DEFB bit 1 is CE, every access to $DE5F clocks one bit (bit 0), a write the next command bit, a
//   read the next data bit. The clock (Thu 2026-11-19 12:34:56, write protected, it does not run) and the 31 bytes of RAM. Writes to the
//   RAM and the clock only take effect while the write protect bit (bit 7 of register 7) is off.
// The flash: "at29c010" (default, 128 byte pages), "sst39sf010" or "am29f010" (byte program, sector erase).
// - the ATA interfaces: a write to $DE28/$DE29 selects the primary/secondary interface, $DE20-$DE27 and $DE2E the
//   registers of the selected device, a read of $DE20 gives the low byte of the data and keeps the high byte for $DE31.
//   IDENTIFY DEVICE and IDENTIFY PACKET DEVICE (an ATAPI device aborts the first and shows the signature $14 $EB).
//   Without a device the registers read $7e, as on the real IDE64 V4.1 in the programmer (a missing slave next to a
//   master reads status $00).
// - the clock port $DE00-$DE0F: a 16C550 UART (PICARTSIM_IDE64CLOCKPORT=uart), 8 registers mirrored, only the scratch
//   register ($DE07) keeps a written value
// After a reset: bank 0, 8K mode.
// An ATA device of the IDE64 model: "cf", "disk" or "cdrom"
struct Ide64AtaDevice
{
	std::string type;
	int regs[8] = { 0, 1, 1, 1, 0, 0, 0, 0x50 };	// Error, sector count, LBA 0-7, 8-15, 16-23, device, status
	int busyReads = 0;
	unsigned short identify[256] = {};
	int dataIndex = 256;
	bool Present() const { return !type.empty(); }
	static void Text(unsigned short* words, int first, int count, const char* text)
	{
		std::string padded = text;
		padded.resize(count * 2, ' ');
		for (int i = 0; i < count; i++)
		{
			words[first + i] = (unsigned short) ((unsigned char) padded[i * 2] << 8 | (unsigned char) padded[i * 2 + 1]);
		}
	}
	void Command(int command)
	{
		memset(identify, 0, sizeof(identify));
		bool packet = type == "cdrom";
		if (command != (packet ? 0xa1 : 0xec))
		{
			// Abort: an ATAPI device shows its signature
			regs[1] = 0x04;
			regs[7] = 0x51;
			if (packet)
			{
				regs[2] = 1; regs[3] = 1; regs[4] = 0x14; regs[5] = 0xeb;
			}
			return;
		}
		if (type == "cf")
		{
			identify[0] = 0x848a; identify[1] = 8152; identify[3] = 16; identify[6] = 63; identify[7] = 0x007d; identify[8] = 0x6280;
			Text(identify, 10, 10, "HyFlash 00029968");
			Text(identify, 23, 4, "30/06/03");
			Text(identify, 27, 20, "HYPERSTONE FLASH DISK");
			identify[60] = 0x6280; identify[61] = 0x007d;
		}
		else if (type == "disk")
		{
			identify[0] = 0x0040; identify[1] = 16383; identify[3] = 16; identify[6] = 63;
			Text(identify, 10, 10, "SIM0000000001");
			Text(identify, 23, 4, "1.0");
			Text(identify, 27, 20, "SIM DISK 40GB");
			identify[60] = 0xffff; identify[61] = 0x0fff; identify[83] = 0x4400;
			identify[100] = (unsigned short) (78165360 & 0xffff); identify[101] = (unsigned short) (78165360 >> 16);
		}
		else
		{
			identify[0] = 0x85c0;
			Text(identify, 10, 10, "SIMCD0001");
			Text(identify, 23, 4, "2.0");
			Text(identify, 27, 20, "SIM CD-ROM");
		}
		dataIndex = 0;
		regs[1] = 0;
		regs[7] = 0x58;
	}
	int NextData()
	{
		if (dataIndex >= 256)
		{
			return 0;
		}
		int word = identify[dataIndex++];
		if (dataIndex == 256)
		{
			regs[7] = 0x50;
		}
		return word;
	}
};

class Ide64Cartridge : public Cartridge
{
public:
	Ide64Cartridge(const std::string& chip, bool pgm, bool pgmHeld)
		: mFlash(chip == "sst39sf010" ? "SST39SF010A" : chip == "am29f010" ? "AM29F010" : "AT29C010A", 128 * 1024,
			chip == "am29f010" ? Flash::Bus8::X8 : Flash::Bus8::X8Long,
			chip == "sst39sf010" ? 0xbf : chip == "am29f010" ? 0x01 : 0x1f,
			chip == "sst39sf010" ? 0xb5 : chip == "am29f010" ? 0x20 : 0xd5,
			chip == "sst39sf010" ? 4 * 1024 : 16 * 1024),
		  mPgm(pgm), mPgmHeld(pgmHeld)
	{
		mFlash.SetPageWrite(chip != "sst39sf010" && chip != "am29f010");
		// The default setup: 30 bytes and the check byte of IDEDOS 0.90 (all XORed give "i" in PETSCII, $49)
		int check = 0x49;
		for (int i = 0; i < 30; i++)
		{
			mClockRam[i] = (unsigned char) (i * 37 + 5);
			check ^= mClockRam[i];
		}
		mClockRam[30] = (unsigned char) check;
		if (const char* devices = getenv("PICARTSIM_IDE64ATA"))
		{
			std::string list = devices;
			for (int i = 0; i < 4; i++)
			{
				size_t comma = list.find(',');
				std::string type = list.substr(0, comma);
				mAta[i].type = type == "-" ? "" : type;
				list = comma == std::string::npos ? "" : list.substr(comma + 1);
			}
		}
		int busy = getenv("PICARTSIM_IDE64ATABUSY") ? atoi(getenv("PICARTSIM_IDE64ATABUSY")) : 0;
		for (Ide64AtaDevice& device : mAta)
		{
			device.busyReads = device.Present() ? busy : 0;
		}
		mUart = getenv("PICARTSIM_IDE64CLOCKPORT") && strcmp(getenv("PICARTSIM_IDE64CLOCKPORT"), "uart") == 0;
		if (const char* file = getenv("PICARTSIM_IDE64SETUP"))
		{
			FILE* fp = fopen(file, "rb");
			if (!fp || fread(mClockRam, 1, sizeof(mClockRam), fp) != sizeof(mClockRam))
			{
				fprintf(stderr, "SIM: cannot read 31 bytes from %s\n", file);
				exit(1);
			}
			fclose(fp);
		}
	}
	const char* Name() const override { return "ide64"; }
	Flash& GetFlash() { return mFlash; }
	void Reset() override { mBank = 0; mGame = 1; mExrom = 0; mEnabled = true; mWriteProtected = !mPgm && !JumperSet(); mClockCE = false; mFlash.Reset(); }
	void Step(const Bus& before, const Bus& now) override
	{
		if (!(before.io1 || before.roml || before.romh) && (now.io1 || now.roml || now.romh) && !now.write)
		{
			NextRead();
			if (now.io1 && (now.address & 0xff) == 0x5f)
			{
				ClockOut();
			}
			if (now.io1)
			{
				AtaRead(now.address & 0xff);
			}
		}
		int value;
		if (WriteEnds(before, now, [](const Bus& b) { return b.io1; }, false, value))
		{
			int offset = before.address & 0xff;
			if (offset >= 0x60 && offset < 0x68)
			{
				mBank = offset & 7;
			}
			else if (offset == 0xfb)
			{
				mEnabled = !(value & 1);
				bool ce = (value & 2) != 0;
				if (ce && !mClockCE)
				{
					mClockBits = 0;
					mClockCommand = 0;
				}
				mClockCE = ce;
			}
			else if (offset == 0x5f)
			{
				ClockIn(value & 1);
			}
			else if (offset == 0x28 || offset == 0x29)
			{
				mAtaInterface = offset & 1;
			}
			else if (offset >= 0x20 && offset < 0x28)
			{
				AtaWrite(offset & 7, value);
			}
			else if (offset < 0x10 && mUart && (offset & 7) == 7)
			{
				mUartScratch = value;
			}
			else if (offset >= 0xfc && mEnabled)
			{
				mGame = offset & 1;
				mExrom = (offset >> 1) & 1;
			}
		}
		if (WriteEnds(before, now, [](const Bus& b) { return b.phi2 && (b.address & 0xc000) == 0x8000; }, false, value)
			&& mEnabled && !mWriteProtected)
		{
			mFlash.Write(mSlot, (mBank << 14) | (before.address & 0x3fff), value);
		}
	}
	bool Drive(const Bus& bus, int& value) override
	{
		if (bus.write || !mEnabled || mDropped)
		{
			return false;
		}
		int offset = bus.address & 0xff;
		if (bus.io1 && offset == 0x32)
		{
			value = 0x20 | (mBank << 2) | (mGame << 1) | mExrom;
			return true;
		}
		if (bus.io1 && offset == 0x5f)
		{
			value = 0xfe | mClockOut;
			return true;
		}
		if (bus.io1 && ((offset >= 0x20 && offset < 0x28) || offset == 0x2e || offset == 0x31))
		{
			value = mAtaRead;
			return true;
		}
		if (bus.io1 && offset < 0x10 && mUart)
		{
			static const int kUart[8] = { 0x51, 0x00, 0x01, 0x00, 0x00, 0x60, 0x00, 0x00 };
			value = (offset & 7) == 7 ? mUartScratch : kUart[offset & 7];
			return true;
		}
		if (((bus.io1 && offset >= 0x60) || bus.roml || bus.romh) && !JumperSet())
		{
			value = mFlash.Read((mBank << 14) | (bus.address & 0x3fff));
			return true;
		}
		return false;
	}
	int Game() const override { return mEnabled ? mGame : 1; }
	int Exrom() const override { return mEnabled ? mExrom : 1; }

private:
	// PICARTSIM_IDE64DROP=<n>: the data bus is not driven for 1 to 512 reads, starting on about one of n reads (a fixed
	// pseudo random sequence, so a test gives the same result every time). Decided once when a read starts.
	void NextRead()
	{
		static int every = getenv("PICARTSIM_IDE64DROP") ? atoi(getenv("PICARTSIM_IDE64DROP")) : 0;
		mDropped = false;
		if (every <= 0)
		{
			return;
		}
		if (mDropReads > 0)
		{
			mDropReads--;
			mDropped = true;
			return;
		}
		mRandom = mRandom * 1103515245 + 12345;
		if ((mRandom >> 8) % every == 0)
		{
			mDropReads = (mRandom >> 4) % 512;
			mDropped = true;
		}
	}
	bool JumperSet() const { return mPgmHeld && sButtonPresses == 0; }
	Ide64AtaDevice& AtaSelected() { return mAta[mAtaInterface * 2 + mAtaSlave[mAtaInterface]]; }
	// Decided when a read starts: the value of an ATA register, the data register takes the next word
	void AtaRead(int offset)
	{
		if (offset == 0x31)
		{
			mAtaRead = mAtaHigh;
			return;
		}
		if (!((offset >= 0x20 && offset < 0x28) || offset == 0x2e))
		{
			return;
		}
		int reg = offset == 0x2e ? 7 : offset & 7;
		Ide64AtaDevice& device = AtaSelected();
		if (!device.Present())
		{
			bool masterThere = mAtaSlave[mAtaInterface] && mAta[mAtaInterface * 2].Present();
			mAtaRead = masterThere && reg == 7 ? 0x00 : 0x7e;
			return;
		}
		if (device.busyReads > 0)
		{
			device.busyReads--;
			mAtaRead = 0x80;
			return;
		}
		if (reg == 0)
		{
			int word = device.NextData();
			mAtaRead = word & 0xff;
			mAtaHigh = word >> 8;
			return;
		}
		mAtaRead = device.regs[reg];
	}
	void AtaWrite(int reg, int value)
	{
		if (reg == 6)
		{
			mAtaSlave[mAtaInterface] = (value >> 4) & 1;
		}
		for (int i = 0; i < 2; i++)
		{
			Ide64AtaDevice& device = mAta[mAtaInterface * 2 + i];
			if (!device.Present() || device.busyReads > 0)
			{
				continue;
			}
			if (reg == 7)
			{
				if (i == mAtaSlave[mAtaInterface])
				{
					device.Command(value);
				}
			}
			else if (reg > 0)
			{
				device.regs[reg] = value;
			}
		}
	}
	// DS1302: the command comes in with SCLK rising, least significant bit first. Bit 0 read, bit 6 RAM, bits 1-5 the
	// address (31: burst). After a read command every SCLK falling edge puts the next data bit out.
	void ClockIn(int bit)
	{
		if (!mClockCE)
		{
			return;
		}
		if (mClockBits < 8)
		{
			mClockCommand |= bit << mClockBits;
			if (++mClockBits == 8)
			{
				int address = (mClockCommand >> 1) & 31;
				mClockAddress = address == 31 ? 0 : address;
				mClockOutBit = 0;
				mClockInBit = 0;
				mClockInByte = 0;
				Log(mSlot, "DS1302 command $%02x", mClockCommand);
			}
		}
		else if (!(mClockCommand & 1))
		{
			// Write command: the data comes in with SCLK rising, least significant bit first
			mClockInByte |= bit << mClockInBit;
			if (++mClockInBit == 8)
			{
				bool protect = (mClock[7] & 0x80) != 0;
				bool ram = (mClockCommand & 0x40) != 0;
				if (!ram && mClockAddress == 7)
				{
					mClock[7] = (unsigned char) mClockInByte;
				}
				else if (protect)
				{
					Log(mSlot, "DS1302 write $%02x to %s %d ignored, write protected", mClockInByte, ram ? "RAM" : "clock", mClockAddress);
					mClockProtectedWrites++;
				}
				else if (ram && mClockAddress < 31)
				{
					mClockRam[mClockAddress] = (unsigned char) mClockInByte;
				}
				else if (!ram && mClockAddress < 7)
				{
					mClock[mClockAddress] = (unsigned char) mClockInByte;
				}
				mClockAddress++;
				mClockInBit = 0;
				mClockInByte = 0;
			}
		}
	}
	void ClockOut()
	{
		if (!mClockCE || mClockBits < 8 || !(mClockCommand & 1))
		{
			return;
		}
		int data = 0xff;
		if (mClockCommand & 0x40)
		{
			data = mClockAddress < 31 ? mClockRam[mClockAddress] : 0xff;
		}
		else
		{
			data = mClockAddress < 8 ? mClock[mClockAddress] : 0xff;
		}
		mClockOut = (data >> mClockOutBit) & 1;
		if (++mClockOutBit == 8)
		{
			mClockOutBit = 0;
			mClockAddress++;
		}
	}
	Flash mFlash;
	bool mPgm, mPgmHeld;
	int mBank = 0, mGame = 1, mExrom = 0;
	bool mEnabled = true, mWriteProtected = true;
	bool mDropped = false;
	int mDropReads = 0;
	unsigned mRandom = 1;
	unsigned char mClockRam[31];
	unsigned char mClock[8] = { 0x56, 0x34, 0x12, 0x19, 0x11, 0x05, 0x26, 0x80 };
	bool mClockCE = false;
	int mClockBits = 0, mClockCommand = 0, mClockAddress = 0, mClockOutBit = 0, mClockOut = 1;
	int mClockInBit = 0, mClockInByte = 0;
	Ide64AtaDevice mAta[4];
	int mAtaInterface = 0, mAtaSlave[2] = { 0, 0 }, mAtaRead = 0x7e, mAtaHigh = 0;
	bool mUart = false;
	int mUartScratch = 0;
public:
	int mClockProtectedWrites = 0;	// Writes ignored because of the write protect bit
	// The state at the end, for the tests: PICARTSIM_IDE64SETUPOUT=<file> gets the RAM and the write protect bit
	void Finish() override
	{
		if (const char* file = getenv("PICARTSIM_IDE64SETUPOUT"))
		{
			if (FILE* fp = fopen(file, "wb"))
			{
				fwrite(mClockRam, 1, sizeof(mClockRam), fp);
				fputc(mClock[7], fp);
				fclose(fp);
			}
		}
	}
};

// Megabyter (VICE megabyter.c): 1 MB MX29F800 in byte mode on ROML, $de00 bank (bits 0-6), $de02 mode (only A1 decoded).
// The flash takes writes with ROML and R/W low, as with the Megabyter options --cfwcl --cfwec.
class MegabyterCartridge : public Cartridge
{
public:
	MegabyterCartridge() : mFlash("MX29F800", 1024 * 1024, Flash::Bus8::X16ByteMode, 0xc2, 0x58, 64 * 1024) {}
	const char* Name() const override { return "megabyter"; }
	Flash& GetFlash() { return mFlash; }
	void Reset() override { mBank = 0; mMode = 0; mFlash.Reset(); }
	void Finish() override
	{
		if (mFlash.mIgnoredWrites)
		{
			fprintf(stderr, "SIM slot %d (megabyter): %d flash write(s) ignored while it erased\n", mSlot + 1, mFlash.mIgnoredWrites);
		}
	}
	void Step(const Bus& before, const Bus& now) override
	{
		int value;
		if (WriteEnds(before, now, [](const Bus& b) { return b.io1; }, false, value))
		{
			if (before.address & 2)
			{
				mMode = value & 0x83;
			}
			else
			{
				mBank = value & 0x7f;
			}
			Log(mSlot, "Megabyter $de%02x = $%02x", before.address & 0xff, value);
		}
		if (WriteEnds(before, now, [](const Bus& b) { return b.roml; }, false, value))
		{
			mFlash.Write(mSlot, mBank * 0x2000 + (before.address & 0x1fff), value);
		}
	}
	bool Drive(const Bus& bus, int& value) override
	{
		if (bus.roml && !bus.write)
		{
			value = mFlash.Read(mBank * 0x2000 + (bus.address & 0x1fff));
			return true;
		}
		return false;
	}
	// $de02 bit 1 _EXROM (0: low), bit 0 _GAME (0: high)
	int Game() const override { return (mMode & 1) ? 0 : 1; }
	int Exrom() const override { return (mMode & 2) ? 1 : 0; }

private:
	Flash mFlash;
	int mBank = 0, mMode = 0;
};

// EasyFlash 3, as described in README_EasyFlash3.md: the CPLD only takes register and flash writes on a rising PHI2
// edge with the select line active. After a read of $de01 it keeps the slot number on the bus until the next PHI2 edge.
// $de08 reads the version of the CPLD firmware (cart_usb.vhdl of github.com/KimJorgensen/easyflash, in EF mode after
// the reset): bits 7-6, 5-3 and 2-0 are the three numbers since 1.0.0, $51 is 1.2.1; 0.9.0-0.9.2 read $a1. The CPLD
// keeps it on the bus like the slot number.
// It also drives the data bus while PHI2 is low and a select line is active.
// 8 MB MX29LV640EB (bottom boot block: 8 sectors of 8 KB in slot 0, banks 0-7 ROML, the KERNALs): A22-A20 slot ($de01),
// A19 ROMH, A18-A13 bank ($de00), so a 64 KB sector is 8 banks of ROML or of ROMH (as the EF3 code of PiCartTool and
// EF3BootImage/Makefile have it).
// After a reset it starts in Ultimax mode (boot jumper), this is not checked on the real hardware.
class EF3Cartridge : public Cartridge
{
public:
	EF3Cartridge() : mFlash("MX29LV640EB", 8 * 1024 * 1024, Flash::Bus8::X16ByteMode, 0xc2, 0xcb, 64 * 1024) { mFlash.SetBottomBootSectors(true); }
	// Bank n of the image (8 slots of 64 banks, as --readef3 writes it) into the flash
	void Fill(const CrtImage* image, bool blank)
	{
		auto& data = mFlash.Data();
		for (int bank = 0; bank < 8 * 64; bank++)
		{
			for (int high = 0; high < 2; high++)
			{
				std::vector<unsigned char> bankData;
				if (image)
				{
					auto& line = high ? image->romh : image->roml;
					if (bank < (int) line.size()) bankData = line[bank];
				}
				else if (!blank)
				{
					bankData = GeneratedBank(bank, high);
				}
				if (!bankData.empty())
				{
					memcpy(&data[((bank / 64) << 20) | (high << 19) | ((bank % 64) << 13)], bankData.data(), 0x2000);
				}
			}
		}
	}
	const char* Name() const override { return "ef3"; }
	Flash& GetFlash() { return mFlash; }
	EFRamModel& Ram() { return mRam; }
	void Parse(const std::vector<std::string>& parts)
	{
		mRam.Parse(parts);
		for (const std::string& part : parts)
		{
			if (part == "cpldnone") mVersion = -1;
			else if (part.rfind("cpld", 0) == 0) mVersion = (int) strtol(part.c_str() + 4, nullptr, 16);
		}
	}
	void Reset() override
	{
		mBank = 0; mSlot3 = 0; mControl = 0; mDataOutValid = false; mOutRegister = 1; mFlash.Reset();
		ReadFakeCpld();
	}
	// EF3CPLD_FAKE: the firmware the simulated CPLD of ef3cpld.py holds, a.b.c as the value of $de08 (aa bbb ccc)
	void ReadFakeCpld()
	{
		const char* path = getenv("EF3CPLD_FAKE");
		FILE* f = path ? fopen(path, "r") : nullptr;
		if (!f)
		{
			return;
		}
		char line[256] = "";
		if (fgets(line, sizeof(line), f))
		{
			const char* text = strncmp(line, "ef3-cpld-", 9) == 0 ? line + 9 : line;
			int a, b, c;
			if (strncmp(text, "blank", 5) == 0)
			{
				mVersion = -1;
			}
			else if (sscanf(text, "%d.%d.%d", &a, &b, &c) == 3)
			{
				mVersion = (a & 3) << 6 | (b & 7) << 3 | (c & 7);
			}
		}
		fclose(f);
	}
	void Step(const Bus& before, const Bus& now) override
	{
		bool rising = now.phi2 && !before.phi2;
		if (rising)
		{
			mDataOutValid = false;
		}
		if (rising && now.write && now.piDrives)
		{
			if (now.io1)
			{
				switch (now.address & 0xff)
				{
				case 0: mBank = now.data & 0x3f; break;
				case 1: mSlot3 = now.data & 0x07; break;
				case 2: mControl = now.data; break;
				}
				Log(mSlot, "EF3 $de%02x = $%02x", now.address & 0xff, now.data);
			}
			else if (now.io2)
			{
				mRam.Write(now.address & 0xff, now.data);
			}
			else if (now.roml || now.romh)
			{
				mFlash.Write(mSlot, FlashAddress(now), now.data);
			}
		}
		int reg = now.address & 0xff;
		if (StartsRead(before, now, [](const Bus& b) { return b.io1; }) && (reg == 1 || (reg == 8 && mVersion >= 0)))
		{
			mDataOutValid = true;
			mOutRegister = reg;
		}
	}
	bool Drive(const Bus& bus, int& value) override
	{
		// The 256 bytes of RAM at $df00-$dfff
		if (bus.io2 && !bus.write)
		{
			value = mRam.Read(bus.address & 0xff);
			return true;
		}
		// While PHI2 is low the CPLD drives the bus for every select line (a VIC read), otherwise only for $de01
		int reg = bus.address & 0xff;
		bool selected = bus.roml || bus.romh || (bus.io1 && (reg == 1 || (reg == 8 && mVersion >= 0) || !bus.phi2));
		if (!selected || (bus.write && bus.phi2))
		{
			return false;
		}
		if (bus.io1 && bus.phi2)
		{
			value = reg == 8 ? mVersion : mSlot3;
		}
		else if (mDataOutValid || bus.io1)
		{
			value = mOutRegister == 8 ? mVersion : mSlot3;
		}
		else
		{
			value = mFlash.Read(FlashAddress(bus));
		}
		return true;
	}
	// $de02: bit 2 mode (0: _GAME from the boot jumper, here low), bit 1 _EXROM, bit 0 _GAME
	int Game() const override { return (mControl & 4) ? ((mControl & 1) ? 0 : 1) : 0; }
	int Exrom() const override { return (mControl & 2) ? 0 : 1; }

private:
	int FlashAddress(const Bus& bus) const { return (mSlot3 << 20) | (bus.romh ? 0x80000 : 0) | (mBank << 13) | (bus.address & 0x1fff); }
	EFRamModel mRam;
	Flash mFlash;
	int mBank = 0, mSlot3 = 0, mControl = 0;
	// The value of $de08, -1: no version register; the register whose value stays on the bus after its read
	int mVersion = 0x51, mOutRegister = 1;
	bool mDataOutValid = false;
};

// C64MegaCart V2: 2 MB M29F160FT in byte mode, ROML and ROMH, $de00 bank of 16 KB. NOT checked against the schematic:
// the flash takes writes over ROMH without R/W, because the default options (--cfwch --cfwnec) never set R/W low,
// and the end of the write takes the data, because those options take the data off in the same latch update.
class C64MegaCartCartridge : public Cartridge
{
public:
	C64MegaCartCartridge() : mFlash("M29F160FT", 2 * 1024 * 1024, Flash::Bus8::X16ByteMode, 0x01, 0xd2, 64 * 1024) { mRace = RacePolicy::Keep; }
	const char* Name() const override { return "c64megacart"; }
	Flash& GetFlash() { return mFlash; }
	void Reset() override { mBank = 0; mFlash.Reset(); }
	void Step(const Bus& before, const Bus& now) override
	{
		int value;
		if (WriteEnds(before, now, [](const Bus& b) { return b.io1; }, false, value))
		{
			mBank = value & 0x7f;
			Log(mSlot, "C64MegaCart $de00 = $%02x", value);
		}
		if (WriteEnds(before, now, [](const Bus& b) { return b.romh; }, true, value))
		{
			mFlash.Write(mSlot, mBank * 0x4000 + 0x2000 + (before.address & 0x1fff), value);
		}
	}
	bool Drive(const Bus& bus, int& value) override
	{
		if ((bus.roml || bus.romh) && !bus.write && !bus.flashWrite)
		{
			value = mFlash.Read(mBank * 0x4000 + (bus.romh ? 0x2000 : 0) + (bus.address & 0x1fff));
			return true;
		}
		return false;
	}
	int Game() const override { return 0; }
	int Exrom() const override { return 0; }

private:
	Flash mFlash;
	int mBank = 0;
};

// ---------------------------------------------------------------------------------------------------------------------
// Configuration

void FillFlash(Flash& flash, const CrtImage* image, bool blank, int bankSize, int romhOffset)
{
	auto& data = flash.Data();
	int banks = (int) data.size() / bankSize;
	for (int bank = 0; bank < banks; bank++)
	{
		for (int high = 0; high < (romhOffset ? 2 : 1); high++)
		{
			std::vector<unsigned char> bankData;
			if (image)
			{
				auto& line = high ? image->romh : image->roml;
				if (bank < (int) line.size())
				{
					bankData = line[bank];
				}
			}
			else if (!blank)
			{
				bankData = GeneratedBank(bank, high);
			}
			if (!bankData.empty())
			{
				memcpy(&data[bank * bankSize + high * romhOffset], bankData.data(), 0x2000);
			}
		}
	}
}

CrtImage GeneratedImage(int banks, bool romh, int exrom, int game)
{
	CrtImage image;
	image.exrom = exrom;
	image.game = game;
	for (int bank = 0; bank < banks; bank++)
	{
		image.roml.push_back(GeneratedBank(bank, false));
		if (romh)
		{
			image.romh.push_back(GeneratedBank(bank, true));
		}
	}
	return image;
}

std::unique_ptr<Cartridge> MakeCartridge(const std::string& spec)
{
	std::string text = spec, file;
	size_t equals = text.find('=');
	if (equals != std::string::npos)
	{
		file = text.substr(equals + 1);
		text = text.substr(0, equals);
	}
	std::vector<std::string> parts;
	size_t start = 0;
	while (true)
	{
		size_t colon = text.find(':', start);
		parts.push_back(text.substr(start, colon - start));
		if (colon == std::string::npos) break;
		start = colon + 1;
	}
	std::string type = parts[0];
	int banks = 0;
	bool blank = false;
	int race = -1;
	for (size_t i = 1; i < parts.size(); i++)
	{
		if (parts[i] == "blank") blank = true;
		else if (parts[i] == "keep") race = (int) RacePolicy::Keep;
		else if (parts[i] == "ff") race = (int) RacePolicy::OpenBus;
		else if (parts[i] == "sst" || parts[i] == "reversed" || parts[i] == "m29f040" || parts[i] == "nobank" || parts[i] == "disable" || parts[i] == "flash" || parts[i] == "pgm"
			|| parts[i] == "sst39sf010" || parts[i] == "am29f010" || parts[i] == "at29c010" || parts[i].rfind("ram", 0) == 0
			|| parts[i] == "bank" || parts[i] == "dotclock" || parts[i] == "rrnet" || parts[i] == "rrnetnomac" || parts[i] == "rrnetbad" || parts[i] == "eeprom") continue;
		else banks = atoi(parts[i].c_str());
	}

	CrtImage image;
	bool haveImage = !file.empty();
	if (haveImage && !LoadCrt(file, image))
	{
		exit(1);
	}
	if (haveImage && !image.raw.empty() && type != "ide64" && type != "rrnetmk3")
	{
		if (type == "crt")
		{
			fprintf(stderr, "SIM: %s has no CRT header, give the type\n", file.c_str());
			exit(1);
		}
		RawImage(type, image);
	}
	if (type == "crt")
	{
		switch (image.hardwareID)
		{
		case 0: type = "normal"; break;
		case 1: type = "actionreplay"; break;
		case 9: type = "actionreplay"; break;	// Atomic Power, Nordic Power: Action Replay compatible
		case 3: type = "fc3"; break;
		case 13: type = "fc1"; break;
		case 4: type = "simonsbasic"; break;
		case 20: type = "ss5"; break;
		case 36: type = "retroreplay"; break;
		case 5: type = "ocean"; break;
		case 32: type = "easyflash1"; break;
		case 7: type = "funplay"; break;
		case 8: type = "supergames"; break;
		case 11: type = "westermann"; break;
		case 17: type = "dinamic"; break;
		case 18: type = "zaxxon"; break;
		case 15: type = "c64gs"; break;
		case 21: type = "comal80"; break;
		case 19: type = "magicdesk"; break;
		case 57: type = image.revision ? "hucky" : "rgcd"; break;
		case 60: type = "gmod2"; break;
		case 62: type = "gmod3"; break;
		case 58: type = "rrnetmk3"; break;
		case 86: type = "megabyter"; break;
		default:
			fprintf(stderr, "SIM: hardware ID %d of %s is not simulated\n", image.hardwareID, file.c_str());
			exit(1);
		}
	}

	std::unique_ptr<Cartridge> cart;
	if (type == "empty" || type.empty())
	{
		cart.reset(new EmptyCartridge());
	}
	else if (type == "normal" || type == "normal8k" || type == "normal16k" || type == "ultimax")
	{
		if (!haveImage)
		{
			bool sixteen = type == "normal16k";
			bool ultimax = type == "ultimax";
			image = GeneratedImage(1, sixteen || ultimax, ultimax ? 1 : 0, (sixteen || ultimax) ? 0 : 1);
			if (ultimax) image.roml.clear();
		}
		if (std::find(parts.begin(), parts.end(), "eeprom") != parts.end()) cart.reset(new EepromCartridge(image));
		else cart.reset(new NormalCartridge(image));
	}
	else if (type == "magicdesk" || type == "unicart" || type == "unicartocean")
	{
		auto* md = new MagicDeskCartridge(haveImage ? image : GeneratedImage(banks ? banks : 8, false, 0, 1));
		md->mUniCart = type != "magicdesk";
		md->mOceanMode = type == "unicartocean";
		cart.reset(md);
	}
	else if (type == "simonsbasic" || type == "simonsbasic8k")
	{
		cart.reset(new SimonsBasicCartridge(haveImage ? image : GeneratedImage(1, true, 0, 0), type == "simonsbasic8k"));
	}
	else if (type == "westermann")
	{
		cart.reset(new WestermannCartridge(haveImage ? image : GeneratedImage(1, true, 0, 0)));
	}
	else if (type == "zaxxon")
	{
		if (!haveImage)
		{
			image = GeneratedImage(2, true, 0, 0);
			image.roml.resize(1);
		}
		cart.reset(new ZaxxonCartridge(image));
	}
	else if (type == "supergames")
	{
		cart.reset(new SuperGamesCartridge(haveImage ? image : GeneratedImage(4, true, 0, 0)));
	}
	else if (type == "actionreplay")
	{
		cart.reset(new ActionReplayCartridge(haveImage ? image : GeneratedImage(4, false, 0, 1)));
	}
	else if (type == "fc1")
	{
		cart.reset(new FinalCartridge1Cartridge(haveImage ? image : GeneratedImage(1, true, 0, 0)));
	}
	else if (type == "fc3")
	{
		cart.reset(new FinalCartridge3Cartridge(haveImage ? image : GeneratedImage(4, true, 0, 0)));
	}
	else if (type == "ss5")
	{
		cart.reset(new SuperSnapshot5Cartridge(haveImage ? image : GeneratedImage(4, true, 1, 0)));
	}
	else if (type == "retroreplay")
	{
		auto has = [&](const char* option) { return std::find(parts.begin(), parts.end(), option) != parts.end(); };
		auto* rr = new RetroReplayCartridge(has("flash"), has("bank"), has("dotclock"), has("rrnet") || has("rrnetnomac") || has("rrnetbad"));
		if (has("rrnetnomac")) rr->SetRrNetNoMac();
		if (has("rrnetbad")) rr->SetRrNetBad();
		auto& data = rr->GetFlash().Data();
		// The image goes to the half that starts: the upper one (as VICE does), the lower one with the bank jumper. A
		// raw image of 128 KB is the whole flash in the order of VICE: the upper half first. Without an image the other
		// half gets other generated data.
		int start = has("bank") ? 0 : 0x10000;
		if (haveImage && image.raw.size() == 0x20000)
		{
			memcpy(&data[0x10000], image.raw.data(), 0x10000);
			memcpy(data.data(), &image.raw[0x10000], 0x10000);
		}
		else
		{
			for (int bank = 0; bank < 8; bank++)
			{
				std::vector<unsigned char> bankData;
				if (haveImage && bank < (int) image.roml.size()) bankData = image.roml[bank];
				else if (!haveImage && !blank) bankData = GeneratedBank(bank, false);
				if (!bankData.empty()) memcpy(&data[start + bank * 0x2000], bankData.data(), 0x2000);
				if (!haveImage && !blank)
				{
					std::vector<unsigned char> other = GeneratedBank(bank + 8, false);
					memcpy(&data[(start ^ 0x10000) + bank * 0x2000], other.data(), 0x2000);
				}
			}
		}
		cart.reset(rr);
	}
	else if (type == "kungfuflash")
	{
		cart.reset(new KungFuFlashCartridge());
	}
	else if (type == "rgcd" || type == "hucky")
	{
		cart.reset(new RgcdCartridge(haveImage ? image : GeneratedImage(banks ? banks : 8, false, 0, 1), type == "hucky"));
	}
	else if (type == "funplay")
	{
		cart.reset(new FunplayCartridge(haveImage ? image : GeneratedImage(16, false, 0, 1)));
	}
	else if (type == "dinamic")
	{
		cart.reset(new DinamicCartridge(haveImage ? image : GeneratedImage(banks ? banks : 16, false, 0, 1)));
	}
	else if (type == "c64gs")
	{
		cart.reset(new C64GSCartridge(haveImage ? image : GeneratedImage(banks ? banks : 64, false, 0, 1)));
	}
	else if (type == "comal80")
	{
		if (!haveImage)
		{
			image = GeneratedImage(4, true, 0, 0);
			image.revision = 1;
		}
		cart.reset(new Comal80Cartridge(image));
	}
	else if (type == "ocean" || type == "oceana" || type == "oceanb")
	{
		bool typeA = type != "oceanb";
		cart.reset(new OceanCartridge(haveImage ? image : GeneratedImage(banks ? banks : (typeA ? 16 : 64), false, 0, typeA ? 0 : 1), haveImage));
	}
	else if (type == "gmod2")
	{
		bool reversed = std::find(parts.begin(), parts.end(), "reversed") != parts.end();
		auto* gmod2 = new Gmod2Cartridge(reversed);
		FillFlash(gmod2->GetFlash(), haveImage ? &image : nullptr, blank, 0x2000, 0);
		if (reversed)
		{
			gmod2->ReverseFlashData();
		}
		cart.reset(gmod2);
	}
	else if (type == "gmod3")
	{
		auto* gmod3 = new Gmod3Cartridge();
		auto& data = gmod3->GetFlash().Data();
		for (int bank = 0; bank * 0x2000 < (int) data.size(); bank++)
		{
			std::vector<unsigned char> bankData;
			if (haveImage && bank < (int) image.roml.size()) bankData = image.roml[bank];
			else if (!haveImage && !blank) bankData = GeneratedBank(bank, false);
			if (!bankData.empty()) memcpy(&data[bank * 0x2000], bankData.data(), 0x2000);
		}
		cart.reset(gmod3);
	}
	else if (type == "rrnetmk3")
	{
		bool flash = std::find(parts.begin(), parts.end(), "flash") != parts.end();
		bool mute = std::find(parts.begin(), parts.end(), "mute") != parts.end();
		auto* mk3 = new RrNetMk3Cartridge(flash, mute);
		auto& rom = mk3->Rom();
		if (haveImage && !image.raw.empty())
		{
			memcpy(rom.data(), image.raw.data(), std::min(rom.size(), image.raw.size()));
		}
		else if (haveImage && !image.roml.empty())
		{
			memcpy(rom.data(), image.roml[0].data(), 0x2000);
		}
		else if (!blank)
		{
			std::vector<unsigned char> bank = GeneratedBank(0, false);
			memcpy(rom.data(), bank.data(), 0x2000);
			// The MAC 28:CD:4C:FF:12:34 with its check bytes
			const unsigned char mac[] = { 0xc0, 0xa8, 0x00, 0x40, 0x28, 0xcd, 0x4c, 0xff, 0x12, 0x34, 0x12 ^ 0x34 ^ 0x55,
				(unsigned char) (((0x12 + 0x34 + (0x12 ^ 0x34 ^ 0x55)) & 0xff) ^ 0xaa) };
			memcpy(&rom[0x1ff4], mac, sizeof(mac));
		}
		cart.reset(mk3);
	}
	else if (type == "easyflash1")
	{
		bool sst = std::find(parts.begin(), parts.end(), "sst") != parts.end();
		bool m29f040 = std::find(parts.begin(), parts.end(), "m29f040") != parts.end();
		bool disable = std::find(parts.begin(), parts.end(), "disable") != parts.end();
		bool noBank = std::find(parts.begin(), parts.end(), "nobank") != parts.end();
		auto* ef1 = new EasyFlash1Cartridge(sst ? 0xbf : m29f040 ? 0x20 : 0x01, sst ? 0xb7 : m29f040 ? 0xe2 : 0xa4, !disable, noBank);
		ef1->Ram().Parse(parts);
		CrtImage romlOnly, romhOnly;
		for (int bank = 0; bank < 64; bank++)
		{
			if (haveImage)
			{
				romlOnly.roml.push_back(bank < (int) image.roml.size() ? image.roml[bank] : std::vector<unsigned char>());
				romhOnly.roml.push_back(bank < (int) image.romh.size() ? image.romh[bank] : std::vector<unsigned char>());
			}
			else if (!blank)
			{
				romlOnly.roml.push_back(GeneratedBank(bank, false));
				romhOnly.roml.push_back(GeneratedBank(bank, true));
			}
		}
		FillFlash(ef1->Roml(), &romlOnly, blank, 0x2000, 0);
		FillFlash(ef1->Romh(), &romhOnly, blank, 0x2000, 0);
		cart.reset(ef1);
	}
	else if (type == "ide64")
	{
		std::string chip = "at29c010";
		bool pgm = false, pgmHeld = false;
		for (size_t i = 1; i < parts.size(); i++)
		{
			if (parts[i] == "pgm") pgm = true;
			else if (parts[i] == "pgmheld") pgmHeld = true;
			else if (parts[i] == "sst39sf010" || parts[i] == "am29f010" || parts[i] == "at29c010") chip = parts[i];
		}
		auto* ide64 = new Ide64Cartridge(chip, pgm, pgmHeld);
		auto& data = ide64->GetFlash().Data();
		if (haveImage)
		{
			memcpy(data.data(), image.raw.data(), std::min(data.size(), image.raw.size()));
		}
		else if (!blank)
		{
			for (int bank = 0; bank < 16; bank++)
			{
				std::vector<unsigned char> bankData = GeneratedBank(bank, false);
				memcpy(&data[bank * 0x2000], bankData.data(), 0x2000);
			}
		}
		cart.reset(ide64);
	}
	else if (type == "megabyter")
	{
		auto* megabyter = new MegabyterCartridge();
		megabyter->GetFlash().SetUnlockBypass(true);
		FillFlash(megabyter->GetFlash(), haveImage ? &image : nullptr, blank, 0x2000, 0);
		cart.reset(megabyter);
	}
	else if (type == "ef3")
	{
		auto* ef3 = new EF3Cartridge();
		ef3->Fill(haveImage ? &image : nullptr, blank);
		ef3->Parse(parts);
		cart.reset(ef3);
	}
	else if (type == "c64megacart")
	{
		auto* mega = new C64MegaCartCartridge();
		FillFlash(mega->GetFlash(), haveImage ? &image : nullptr, blank, 0x4000, 0x2000);
		cart.reset(mega);
	}
	else
	{
		fprintf(stderr, "SIM: unknown cartridge type \"%s\"\n", type.c_str());
		exit(1);
	}
	if (race >= 0)
	{
		cart->mRace = (RacePolicy) race;
	}
	return cart;
}

// ---------------------------------------------------------------------------------------------------------------------
// The programmer

struct Programmer
{
	int pins[28] = {};
	int latches[5] = { 0xff, 0xff, 0xff, 0xfc, 0x01 };	// Nothing selected, read, PHI2 high, not in reset
	Bus bus;
	std::unique_ptr<Cartridge> carts[kNumSlots];

	Bus Decode() const
	{
		Bus b;
		int control = latches[3];
		b.data = latches[0];
		b.address = latches[1] | (latches[2] << 8);
		b.piDrives = control & 0x01;
		b.flashWrite = control & 0x02;
		b.io1 = !(control & 0x04);
		b.io2 = !(control & 0x08);
		b.phi2 = control & 0x10;
		b.write = !(control & 0x20);
		b.roml = !(control & 0x40);
		b.romh = !(control & 0x80);
		b.reset = !(latches[4] & 0x01);
		b.power = latches[4] & 0x80;
		b.slot = (latches[4] >> 1) & 0x07;
		return b;
	}

	void Update()
	{
		Bus now = Decode();
		for (auto& cart : carts)
		{
			// Without power every register and the flash command state are lost
			if (now.reset || !now.power)
			{
				cart->Reset();
			}
			if (!now.power)
			{
				continue;
			}
			cart->Step(bus, now);
			int value;
			if (now.piDrives && cart->Drive(now, value))
			{
				cart->mContentions++;
			}
		}
		// PICARTSIM_STATE=<file>: the power, the reset and the slot, for the commands of --run
		static const char* stateFile = getenv("PICARTSIM_STATE");
		if (stateFile && (now.power != bus.power || now.reset != bus.reset || now.slot != bus.slot || !sStateWritten))
		{
			if (FILE* fp = fopen(stateFile, "w"))
			{
				fprintf(fp, "power %d reset %d slot %d\n", now.power ? 1 : 0, now.reset ? 1 : 0, now.slot);
				fclose(fp);
			}
			sStateWritten = true;
		}
		bus = now;
	}

	Cartridge& Selected()
	{
		int slot = sOneSlot ? 0 : bus.slot;
		static EmptyCartridge none;
		return slot < kNumSlots ? *carts[slot] : none;
	}

	int ReadData()
	{
		int value = 0xff;
		Cartridge& cart = Selected();
		int cartValue;
		bool cartDrives = bus.power && cart.Drive(bus, cartValue);
		if (bus.piDrives)
		{
			value = bus.data;
		}
		else if (cartDrives)
		{
			value = cartValue;
		}
		return value;
	}
};

Programmer* sProgrammer = nullptr;

void PrintSummary(void)
{
	if (!sProgrammer)
	{
		return;
	}
	for (int slot = 0; slot < kNumSlots; slot++)
	{
		Cartridge& cart = *sProgrammer->carts[slot];
		cart.Finish();
		if (cart.mRaces || cart.mContentions)
		{
			fprintf(stderr, "SIM slot %d (%s): %d write(s) where the data left the bus with the end of the write (race, taken as %s), %d bus contention(s)\n",
				slot + 1, cart.Name(), cart.mRaces, cart.mRace == RacePolicy::Keep ? "the old data" : "$ff", cart.mContentions);
		}
	}
}

void Setup(void)
{
	// main.cpp calls HardwareInit() again before every command
	if (sProgrammer)
	{
		return;
	}
	sVerbose = getenv("PICARTSIM_VERBOSE") && atoi(getenv("PICARTSIM_VERBOSE"));
	sOneSlot = getenv("PICARTSIM_ONESLOT") && atoi(getenv("PICARTSIM_ONESLOT"));
	sProgrammer = new Programmer();
	std::vector<std::string> specs;
	const char* env = getenv("PICARTSIM_SLOTS");
	std::string text = env ? env : "";
	size_t start = 0;
	while (start <= text.size() && !text.empty())
	{
		size_t comma = text.find(',', start);
		specs.push_back(text.substr(start, comma - start));
		if (comma == std::string::npos) break;
		start = comma + 1;
	}
	fprintf(stderr, "SIM: programmer%s with", sOneSlot ? " with one slot" : "");
	for (int slot = 0; slot < kNumSlots; slot++)
	{
		sProgrammer->carts[slot] = MakeCartridge(slot < (int) specs.size() ? specs[slot] : "empty");
		sProgrammer->carts[slot]->mSlot = slot;
		sProgrammer->carts[slot]->Reset();
		fprintf(stderr, " %d:%s", slot + 1, sProgrammer->carts[slot]->Name());
	}
	fprintf(stderr, "\n");
	sProgrammer->bus = sProgrammer->Decode();
	sProgrammer->pins[24] = HIGH;
	for (int i = 16; i < 21; i++)
	{
		sProgrammer->pins[i] = HIGH;
	}
	int levels = getenv("PICARTSIM_GPIO") ? strtol(getenv("PICARTSIM_GPIO"), nullptr, 0) : 0;
	for (int i = 0; i < 8; i++)
	{
		sProgrammer->pins[8 + i] = (levels >> i) & 1 ? HIGH : LOW;
	}
	atexit(PrintSummary);
}
}

// ---------------------------------------------------------------------------------------------------------------------
// wiringPi

volatile unsigned int* _wiringPiGpio = nullptr;
volatile unsigned int* _wiringPiRio = nullptr;

int wiringPiSetupGpio(void)
{
	Setup();
	return 0;
}

void pinMode(int pin, int mode) {}
// The pull of each pin set by PiCartTool. PICARTSIM_FLOATING <mask>: the data pins D0-D7 (bit 0 is D0) that the
// programmer does not drive (0xff: no programmer at the GPIO pins), they read the pull of the Pi
static int sPull[28];

static int FloatingMask(void)
{
	static int mask = getenv("PICARTSIM_FLOATING") ? (int) strtol(getenv("PICARTSIM_FLOATING"), nullptr, 0) & 0xff : 0;
	return mask;
}

void pullUpDnControl(int pin, int pud)
{
	if (pin >= 0 && pin < 28)
	{
		sPull[pin] = pud;
	}
}

void digitalWrite(int pin, int value)
{
	if (pin < 0 || pin >= 28)
	{
		return;
	}
	int old = sProgrammer->pins[pin];
	sProgrammer->pins[pin] = value ? HIGH : LOW;
	if (pin >= 16 && pin < 21 && old == LOW && value)
	{
		int byte = 0;
		for (int i = 0; i < 8; i++)
		{
			byte |= sProgrammer->pins[8 + i] << i;
		}
		sProgrammer->latches[pin - 16] = byte;
		sProgrammer->Update();
	}
}

int digitalRead(int pin)
{
	if (pin >= 0 && pin < 8)
	{
		if (FloatingMask() & (1 << pin))
		{
			return sPull[pin] == PUD_DOWN ? LOW : HIGH;
		}
		return (sProgrammer->ReadData() >> pin) & 1;
	}
	switch (pin)
	{
	case 24:
		// PICARTSIM_BUTTON=1: the button is pressed and released again and again, so a wait for the button ends
		if (getenv("PICARTSIM_BUTTON") && atoi(getenv("PICARTSIM_BUTTON")))
		{
			static int presses = 0;
			sButtonPresses = (presses + 1) / 2;
			return (presses++ & 1) ? LOW : HIGH;
		}
		return HIGH;
	case 25: return sProgrammer->bus.power ? sProgrammer->Selected().Exrom() : HIGH;
	case 26: return sProgrammer->bus.power ? sProgrammer->Selected().Game() : HIGH;
	case 27: return HIGH;
	}
	return sProgrammer->pins[pin];
}

void delay(unsigned int milliseconds) { sSimMicros += milliseconds * 1000ULL; }
void delayMicroseconds(unsigned int microseconds) { sSimMicros += microseconds; }
