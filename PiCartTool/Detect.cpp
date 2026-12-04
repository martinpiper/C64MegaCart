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
#include "IDE64.h"
#include "EasyFlash1.h"
#include "EFRam.h"
#include "RetroReplay.h"
#include "RRNetMK3.h"
#include "Probe.h"
#include "Detect.h"



// The result of the last Detect() for --detectset, for each programmer slot: "" for an empty slot, the cartridge type
// --detectset knows ("Megabyter", "Gmod2", "Gmod2 DIY", "C64MegaCart" with flash options; "EasyFlash 3", "EasyFlash 1",
// "Retro Replay", "IDE64", "RR-Net MK3" with options of their own), or "other" (any other cartridge, one the detection
// wrote into that is not an RR-Net MK3, or no result)
std::string sDetected[kDetectMaxProgrammerSlots];

void DetectReadROML(int programmerSlot, int count, unsigned char* data)
{
	EF3SelectProgrammerSlot(programmerSlot);
	for (int address = 0; address < count; address++)
	{
		data[address] = (unsigned char)GetDataROML(address);
	}
}

void DetectReadBoth(int programmerSlot, unsigned char data[2][kDetectBytes])
{
	EF3SelectProgrammerSlot(programmerSlot);
	for (int address = 0; address < kDetectBytes; address++)
	{
		data[0][address] = (unsigned char)GetDataROML(address);
		data[1][address] = (unsigned char)GetDataROMH(address);
	}
}

// Writes $de00 (or another IO1 address) only with a PHI2 edge. This write keeps the data on the bus until IO1 ends, so
// a latch that takes the value at the start and one that takes it at the end of IO1 both get it, and the EF3 CPLD too.
// SetDataIO1() takes the data off the bus before IO1 ends: a Magic Desk got $ff from it (turned off), and the
// c64-uni-cart Magic Desk clone then even locks itself until a reset.
void DetectSetIO1(int address, int value)
{
	SetDataIO1WithPHI2Edge(address, value);
}

// A reset puts every cartridge into its state after power on: bank 0, read mode, Magic Desk turned on.
// The IO clear of ResetCartridge() before --detect can leave $ff in the registers (see DetectSetIO1()).
void DetectReset(void)
{
	InterfaceControl::SetReset();
	InterfaceControl::UpdateLatch();
	delay(10);
	InterfaceControl::ClearReset();
	InterfaceControl::UpdateLatch();
	delay(10);
}

// Writes IO2 like SetDataIO1WithPHI2Edge(): the data stays on the bus until IO2 ends. SetDataIO2() takes it off before,
// a Super Games could then get $ff, which turns it off and locks its register until a reset.
void DetectWriteIO2(int address, int value)
{
	DataLatchOut::SetAddress(address);
	DataLatchOut::SetData(value);
	C64Control::ClearPHI2();
	C64Control::SetDataLatchOut();
	C64Control::SetWrite();
	C64Control::UpdateLatch();
	C64Control::SetPHI2();
	C64Control::SetIO2();
	C64Control::UpdateLatch();
	delayMicroseconds(1);
	C64Control::ClearIO2();
	C64Control::UpdateLatch();
	C64Control::SetRead();
	C64Control::ClearDataLatchOut();
	C64Control::UpdateLatch();
}

int DetectReadIO2(int address)
{
	DataLatchOut::SetAddress(address);
	C64Control::SetIO2();
	C64Control::UpdateLatch();
	delayMicroseconds(1);
	int value = GetInputByte();
	C64Control::ClearIO2();
	C64Control::UpdateLatch();
	return value;
}

// A cartridge that needs a PHI2 clock may be a TeensyROM, which is updated over USB from the Pi. For that the Pi needs
// the udev rule of PJRC (https://www.pjrc.com/teensy/00-teensy.rules): without it ModemManager and the echo of
// /dev/ttyACM0 send the output of the TeensyROM back to it as commands, a single "e" resets its settings. And it needs
// teensy_loader_cli, 2.3 or newer (2.2 stops on a Teensy 4.1 with "error writing to Teensy", the erase takes longer
// than its timeout).
static bool FileHasBoth(const char* path, const char* a, const char* b)
{
	FILE* fp = fopen(path, "r");
	if (!fp)
	{
		return false;
	}
	char line[1024];
	bool found = false;
	while (!found && fgets(line, sizeof(line), fp))
	{
		found = strstr(line, a) && strstr(line, b);
	}
	fclose(fp);
	return found;
}

bool TeensyUdevRuleInstalled(void)
{
	const char* folders[] = { "/etc/udev/rules.d", "/lib/udev/rules.d", "/usr/lib/udev/rules.d" };
	for (const char* folder : folders)
	{
		DIR* dir = opendir(folder);
		if (!dir)
		{
			continue;
		}
		bool found = false;
		struct dirent* entry;
		while (!found && (entry = readdir(dir)) != NULL)
		{
			std::string name = entry->d_name;
			if (name.size() > 6 && name.compare(name.size() - 6, 6, ".rules") == 0)
			{
				found = FileHasBoth((std::string(folder) + "/" + name).c_str(), "16c0", "ID_MM_DEVICE_IGNORE");
			}
		}
		closedir(dir);
		if (found)
		{
			return true;
		}
	}
	return false;
}

static bool ProgramInPath(const char* program)
{
	const char* path = getenv("PATH");
	std::string folders = path ? path : "/usr/local/bin:/usr/bin:/bin";
	folders += ":/usr/local/bin:/usr/bin";
	size_t start = 0;
	while (start <= folders.size())
	{
		size_t end = folders.find(':', start);
		if (end == std::string::npos)
		{
			end = folders.size();
		}
		std::string file = folders.substr(start, end - start) + "/" + program;
		if (end > start && access(file.c_str(), X_OK) == 0)
		{
			return true;
		}
		start = end + 1;
	}
	return false;
}

static void DetectTeensyNotes(void)
{
	bool rule = TeensyUdevRuleInstalled();
	bool loader = ProgramInPath("teensy_loader_cli");
	printf("For a TeensyROM over USB (--run): udev rule of PJRC %s, teensy_loader_cli %s\n", rule ? "installed" : "missing",
		loader ? "installed" : "missing");
	// Seen on piper1: a Megabyter next to a TeensyROM read no flash ID and other data on every read
	printf("  A TeensyROM disturbs the other programmer slots (no flash ID, wrong data): with one in, the other slots are not detected right. Use it alone\n");
	if (!rule)
	{
		printf("  Install https://www.pjrc.com/teensy/00-teensy.rules as /etc/udev/rules.d/00-teensy.rules, then udevadm control --reload-rules. Without it\n");
		printf("  ModemManager and the echo of /dev/ttyACM0 send the output of the TeensyROM back to it as commands (\"e\" resets its settings)\n");
	}
	if (!loader)
	{
		printf("  Install teensy_loader_cli 2.3 or newer (https://github.com/PaulStoffregen/teensy_loader_cli), 2.2 fails on the Teensy 4.1\n");
	}
}

// A 16K cartridge whose ROMH shows the same 8KB as ROML: an 8K ROM that is also selected by ROMH (seen with an Aztec
// module on piper1). Reads all of ROML and ROMH of the slot.
static const char* kMirrorNote = "; ROMH shows the same 8K as ROML: an 8K ROM seen at both";
static bool DetectRomhMirrorsRoml(int programmerSlot)
{
	SelectProgrammerSlotForLines(programmerSlot);
	for (int address = 0; address < 0x2000; address++)
	{
		if (GetDataROML(address) != GetDataROMH(address))
		{
			return false;
		}
	}
	return true;
}

// --detect writes flash commands ($aa, $55, $90, $f0 ...) to ROML and ROMH of all slots at once. A flash takes them as
// commands, but an EEPROM (the AT28C64 of an RR-Net MK3) stores them as data: on piper1 (2026-11-25) they overwrote 7
// bytes of an RR-Net MK3, among them its start vector at $8000, so the C64 did not start its firmware. So the 8 KB of
// ROML and ROMH of each slot are read before and after the detection, and bytes that changed are written back.
static const int kDetectKeep = 0x2000;
// More changed bytes than this are no stored commands (RAM, or a cartridge that is not the same after the reset)
static const int kDetectRestoreMax = 64;

static void DetectReadKeep(int programmerSlot, std::vector<unsigned char> data[2])
{
	EF3SelectProgrammerSlot(programmerSlot);
	for (int high = 0; high < 2; high++)
	{
		data[high].resize(kDetectKeep);
		for (int address = 0; address < kDetectKeep; address++)
		{
			data[high][address] = (unsigned char)(high ? GetDataROMH(address) : GetDataROML(address));
		}
	}
}

// Writes one byte back as a C64 write (the same write that changed it) and waits until it reads back: an EEPROM is busy
// for some ms after a write. True when it reads back.
static bool DetectWriteBack(int programmerSlot, bool high, int address, int value)
{
	if (high)
	{
		SetDataROMHWithPHI2Edge(address, value);
	}
	else
	{
		SetDataROMLWithPHI2Edge(address, value);
	}
	EF3SelectProgrammerSlot(programmerSlot);
	auto start = std::chrono::steady_clock::now();
	do
	{
		if ((high ? GetDataROMH(address) : GetDataROML(address)) == value)
		{
			return true;
		}
	} while (std::chrono::steady_clock::now() - start < std::chrono::milliseconds(20));
	return false;
}

void Detect(void)
{
	for (std::string& detected : sDetected)
	{
		detected = "other";
	}
	// Before anything else: without the programmer every slot would read as empty
	const int floating = FloatingDataPins();
	if (floating == 0xff)
	{
		printf("No programmer at the GPIO pins: D0-D7 (GPIO 0-7) follow the pull-up and the pull-down of the Pi, nothing drives them. Is the programmer connected to the Pi?\n");
		sExitCode = 1;
		return;
	}
	if (floating)
	{
		std::string pins;
		for (int i = 0; i < 8; i++)
		{
			if (floating & (1 << i))
			{
				pins += (pins.empty() ? "" : ", ") + std::string("D") + std::to_string(i);
			}
		}
		printf("Warning: the programmer does not drive %s (GPIO 0-7 are D0-D7): these pins follow the pull-up and the pull-down of the Pi. A loose cable or a broken pull-up?\n", pins.c_str());
		sExitCode = 1;
	}
	const int kMaxProgrammerSlots = kDetectMaxProgrammerSlots;
	const DetectID ids[] = {
		{ "EasyFlash 3", "MX29LV640EB",{ "PHI2 edge, ROML", true, false, 0, 0, false }, 0xaaa, 0x555, 0xc2, 2, 0xcb },
		{ "C64MegaCart (top)", "M29F160FT",{ "C64MegaCart settings", false, true, 0, 0, true }, 0xaaa, 0x555, 0x01, 2, 0xd2 },
		{ "C64MegaCart (bottom)", "M29F160FB",{ "C64MegaCart settings", false, true, 0, 0, true }, 0xaaa, 0x555, 0x01, 2, 0xd8 },
		{ "Megabyter", "MX29F800",{ "Megabyter settings", false, false, 4, 1, true }, 0xaaa, 0x555, 0xc2, 2, 0x58 },
		{ "Gmod2", "Am29F040",{ "Gmod2 settings", false, true, 0, 0, true }, 0x555, 0x2aa, 0x01, 1, 0xa4 },
	};

	bool savedHigh = flashWriteCommandIsHiROM;
	int savedDotClock = flashWriteToggleDotClockIterations;
	// A slot that pulls _GAME or _EXROM but drives no data: maybe a TeensyROM, see DetectTeensyNotes()
	bool needsPHI2 = false;
	int savedDelay = RegisterDelayMicroSeconds;
	bool savedExtra = flashWriteCommandExtraClocking;
	bool savedReversed = flashCommandsReversed;
	flashCommandsReversed = false;

	printf("Detecting the cartridges in programmer slots 1 to %d, nothing is erased (a cartridge that stores the flash commands as data is written back)\n", kMaxProgrammerSlots);
	// No IO1 read before the bank tests: the c64-uni-cart takes the value of the open bus with every IO1 access
	DetectReset();
	unsigned char before[kMaxProgrammerSlots][2][kDetectBytes];
	int game[kMaxProgrammerSlots], exrom[kMaxProgrammerSlots];
	// An Ultimax cartridge has its vectors at the end of ROMH ($fffa-$ffff), its first bytes can all be $ff
	bool vectorsEmpty[kMaxProgrammerSlots];
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		SelectProgrammerSlotForLines(programmerSlot);
		game[programmerSlot] = digitalRead(26);
		exrom[programmerSlot] = digitalRead(25);
		DetectReadBoth(programmerSlot, before[programmerSlot]);
		vectorsEmpty[programmerSlot] = true;
		for (int address = 0x1ffa; address < 0x2000; address++)
		{
			vectorsEmpty[programmerSlot] = vectorsEmpty[programmerSlot] && GetDataROMH(address) == 0xff;
		}
	}
	std::vector<unsigned char> keep[kMaxProgrammerSlots][2];
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		DetectReadKeep(programmerSlot, keep[programmerSlot]);
	}

	const DetectID* found[kMaxProgrammerSlots] = {};
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		for (const DetectID& id : ids)
		{
			ProbeSend(id.method, id.first, 0xaa);
			ProbeSend(id.method, id.second, 0x55);
			ProbeSend(id.method, id.first, 0x90);
			unsigned char data[4];
			DetectReadROML(programmerSlot, 4, data);
			ProbeSend(id.method, 0, 0xf0);
			SetDataROMLWithPHI2Edge(0, 0xf0);
			SetDataROMHWithPHI2Edge(0, 0xf0);
			// The ID must not be the normal data at these addresses
			const unsigned char* normal = before[programmerSlot][0];
			if (data[0] == id.manufacturer && data[id.deviceOffset] == id.device && (normal[0] != data[0] || normal[id.deviceOffset] != data[id.deviceOffset]))
			{
				found[programmerSlot] = &id;
				break;
			}
		}
	}

	// The DIY Gmod2 of Daniel Mantione (https://www.freepascal.org/~daniel/gmod2/): one board revision has the data bus
	// of the flash reversed (D0 to DQ7 ... D7 to DQ0, flasher-c64-rev.prg), so the Gmod2 commands above give no ID. The
	// reversed commands do, the ID reads reversed at ROML ($80 $25 for an Am29F040). The chips of flasher.c; the
	// SST39SF040, SST39VF040 and W39L040 need their commands at $5555/$2aaa, which --cfct 1 does not send.
	struct ReversedGmod2Chip { int manufacturer, device; const char* name; bool shortCommands; };
	const ReversedGmod2Chip reversedGmod2Chips[] = {
		{ 0x01, 0xa4, "Am29F040", true },{ 0x37, 0x86, "A29040B", true },{ 0x1c, 0x04, "EN29F040", true },
		{ 0xad, 0x40, "HY29F040", true },{ 0x20, 0xe2, "M29F040", true },{ 0x04, 0xa4, "MBM29F040", true },
		{ 0xc2, 0xa4, "MX29F040", true },{ 0xbf, 0xb7, "SST39SF040", false },{ 0xbf, 0xd7, "SST39VF040", false },
		{ 0xda, 0xd6, "W39L040", false },
	};
	const ReversedGmod2Chip* reversedGmod2[kMaxProgrammerSlots] = {};
	const ProbeMethod gmod2Settings = { "Gmod2 settings", false, true, 0, 0, true };
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		if (found[programmerSlot])
		{
			continue;
		}
		ProbeSend(gmod2Settings, 0x555, ReverseBits(0xaa));
		ProbeSend(gmod2Settings, 0x2aa, ReverseBits(0x55));
		ProbeSend(gmod2Settings, 0x555, ReverseBits(0x90));
		unsigned char data[4];
		DetectReadROML(programmerSlot, 4, data);
		ProbeSend(gmod2Settings, 0, ReverseBits(0xf0));
		const unsigned char* normal = before[programmerSlot][0];
		for (const ReversedGmod2Chip& chip : reversedGmod2Chips)
		{
			if (ReverseBits(data[0]) == chip.manufacturer && ReverseBits(data[1]) == chip.device && (normal[0] != data[0] || normal[1] != data[1]))
			{
				reversedGmod2[programmerSlot] = &chip;
			}
		}
	}

	// EasyFlash 1 and its clones: two 8 bit flash chips, one on ROML and one on ROMH. The autoselect goes to $5555/$2aaa
	// of the chip (bank 2 $1555, bank 1 $0aaa, as eapi-sst39sf040.s): an SST39SF040 needs it, the Am29F040, M29F040B and
	// MX29F040 only look at $555/$2aa. Both must give the same ID that is not the normal data. A Gmod2 (found above) has
	// no flash on ROMH, an EasyFlash 3 needs $aaa/$555. Clones use other flash chips, so any ID is taken. The writes use
	// a PHI2 edge: the data stays on the bus until the select line ends, R/W stays low and PHI2 high during the write.
	int ef1ID[kMaxProgrammerSlots][2][2] = {};
	bool ef1[kMaxProgrammerSlots] = {};
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		if (found[programmerSlot])
		{
			continue;
		}
		for (int high = 0; high < 2; high++)
		{
			auto send = high ? SetDataROMHWithPHI2Edge : SetDataROMLWithPHI2Edge;
			SetDataIO1WithPHI2Edge(0, 2);
			send(0x1555, 0xaa);
			SetDataIO1WithPHI2Edge(0, 1);
			send(0x0aaa, 0x55);
			SetDataIO1WithPHI2Edge(0, 2);
			send(0x1555, 0x90);
			SetDataIO1WithPHI2Edge(0, 0);
			SelectProgrammerSlotForLines(programmerSlot);
			ef1ID[programmerSlot][high][0] = high ? GetDataROMH(0) : GetDataROML(0);
			ef1ID[programmerSlot][high][1] = high ? GetDataROMH(1) : GetDataROML(1);
			SetDataROMLWithPHI2Edge(0, 0xf0);
			SetDataROMHWithPHI2Edge(0, 0xf0);
		}
		const int* l = ef1ID[programmerSlot][0];
		const int* h = ef1ID[programmerSlot][1];
		ef1[programmerSlot] = l[0] == h[0] && l[1] == h[1] && !(l[0] == 0xff && l[1] == 0xff)
			&& (l[0] != before[programmerSlot][0][0] || l[1] != before[programmerSlot][0][1])
			&& (h[0] != before[programmerSlot][1][0] || h[1] != before[programmerSlot][1][1]);
	}
	auto flashChip = [](int manufacturer, int device)
		{
			struct Chip { int manufacturer, device; const char* name; };
			const Chip chips[] = { { 0x01, 0xa4, "Am29F040" },{ 0x20, 0xe2, "M29F040B" },{ 0xc2, 0xa4, "MX29F040" },{ 0xbf, 0xb7, "SST39SF040" } };
			for (const Chip& chip : chips)
			{
				if (chip.manufacturer == manufacturer && chip.device == device)
				{
					return chip.name;
				}
			}
			return "unknown chip";
		};

	flashWriteCommandIsHiROM = savedHigh;
	flashWriteToggleDotClockIterations = savedDotClock;
	RegisterDelayMicroSeconds = savedDelay;
	flashWriteCommandExtraClocking = savedExtra;
	flashCommandsReversed = savedReversed;

	// Bank switching in $de00 (Magic Desk, Ocean, GMod3): bank 1 must show other data than bank 0. Only bits 0-5 are
	// used, bit 6 and 7 stay clear: bit 7 turns a Magic Desk off, bits 6+7 switch a Gmod2 into flash write mode.
	auto differs = [&](int programmerSlot, unsigned char data[2][kDetectBytes], bool high)
		{
			return memcmp(data[high ? 1 : 0], before[programmerSlot][high ? 1 : 0], kDetectBytes) != 0;
		};
	bool bankChanges[kMaxProgrammerSlots] = {};
	bool romhChanges[kMaxProgrammerSlots] = {};
	bool sameHalves[kMaxProgrammerSlots] = {};
	int banks[kMaxProgrammerSlots] = {};
	DetectSetIO1(0, 1);
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		unsigned char data[2][kDetectBytes];
		DetectReadBoth(programmerSlot, data);
		bankChanges[programmerSlot] = differs(programmerSlot, data, false);
		romhChanges[programmerSlot] = differs(programmerSlot, data, true);
		// An Ocean type A shows the same 8 KB bank in ROML and ROMH, a Comal 80 the two halves of a 16 KB bank
		sameHalves[programmerSlot] = memcmp(data[0], data[1], kDetectBytes) == 0;
	}
	// The number of banks: the first bank 2, 4 ... 32 that reads like bank 0 is a mirror, the upper bank bits are not
	// connected. Without a mirror there are 64 banks or more.
	for (int bank = 2; bank <= 64; bank *= 2)
	{
		if (bank < 64)
		{
			DetectSetIO1(0, bank);
		}
		for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
		{
			if (!bankChanges[programmerSlot] || banks[programmerSlot])
			{
				continue;
			}
			unsigned char data[2][kDetectBytes];
			DetectReadBoth(programmerSlot, data);
			if (bank == 64 || !differs(programmerSlot, data, false))
			{
				banks[programmerSlot] = bank;
			}
		}
	}
	// Fun Play / Power Play: the bank bits in $de00 are xx210xx3, $08 is bank 1 and $01 bank 8. So $02 selects bank 0
	// and looks like a mirror after 2 banks, but $10 (bank 2) and $08 (bank 1) show other data than bank 0. On a Magic
	// Desk or an Ocean with 2 banks, $10 and $08 both select bank 0.
	bool funplay[kMaxProgrammerSlots] = {};
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		funplay[programmerSlot] = bankChanges[programmerSlot] && banks[programmerSlot] == 2;
	}
	for (int value : { 0x10, 0x08 })
	{
		DetectSetIO1(0, value);
		for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
		{
			if (!funplay[programmerSlot])
			{
				continue;
			}
			unsigned char data[2][kDetectBytes];
			DetectReadBoth(programmerSlot, data);
			funplay[programmerSlot] = differs(programmerSlot, data, false);
		}
	}
	// Bit 7 turns a Magic Desk off (_EXROM goes high), an Ocean ignores it. A c64-uni-cart in Magic Desk mode
	// locks itself with bit 7 until the reset at the end.
	DetectSetIO1(0, 0x80);
	bool turnsOff[kMaxProgrammerSlots] = {};
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		SelectProgrammerSlotForLines(programmerSlot);
		turnsOff[programmerSlot] = exrom[programmerSlot] == 0 && digitalRead(25) == 1;
	}
	DetectReset();

	// The bank register of a Comal 80 is a 74LS161 clocked by the inverted PHI2: it only takes a value on the falling
	// edge of PHI2 while IO1 and R/W are low, as in a C64 cycle. The writes above have no falling PHI2 edge during IO1.
	// The C64 cycle keeps IO1 active while PHI2 is low, then an EasyFlash 3 drives the data bus too. So it is only
	// written when no programmer slot holds an EasyFlash 3. $01 selects bank 1 and keeps a Magic Desk turned on.
	bool anyEF3 = false;
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		anyEF3 = anyEF3 || (found[programmerSlot] && strcmp(found[programmerSlot]->type, "EasyFlash 3") == 0);
	}
	// The Hucky 64K card has the same kind of register (74LS173, inverted PHI2, without R/W): bits 0-2 select the bank,
	// $02 and $04 find the size of the EPROM, bit 3 turns it off (_EXROM high) until the reset.
	bool fallingEdgeChanges[kMaxProgrammerSlots] = {};
	bool fallingEdgeSameHalves[kMaxProgrammerSlots] = {};
	int fallingEdgeBanks[kMaxProgrammerSlots] = {};
	bool fallingEdgeOff[kMaxProgrammerSlots] = {};
	if (!anyEF3)
	{
		ProbeIO1WriteC64Cycle(0, 0x01, true, true);
		C64Control::SetPHI2();
		C64Control::UpdateLatch();
		for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
		{
			unsigned char data[2][kDetectBytes];
			DetectReadBoth(programmerSlot, data);
			fallingEdgeChanges[programmerSlot] = !bankChanges[programmerSlot] && differs(programmerSlot, data, false);
			fallingEdgeSameHalves[programmerSlot] = memcmp(data[0], data[1], kDetectBytes) == 0;
		}
		for (int bank : { 2, 4 })
		{
			ProbeIO1WriteC64Cycle(0, bank, true, true);
			C64Control::SetPHI2();
			C64Control::UpdateLatch();
			for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
			{
				if (!fallingEdgeChanges[programmerSlot] || fallingEdgeBanks[programmerSlot])
				{
					continue;
				}
				unsigned char data[2][kDetectBytes];
				DetectReadBoth(programmerSlot, data);
				if (!differs(programmerSlot, data, false))
				{
					fallingEdgeBanks[programmerSlot] = bank;
				}
			}
		}
		ProbeIO1WriteC64Cycle(0, 0x08, true, true);
		C64Control::SetPHI2();
		C64Control::UpdateLatch();
		for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
		{
			SelectProgrammerSlotForLines(programmerSlot);
			fallingEdgeOff[programmerSlot] = exrom[programmerSlot] == 0 && digitalRead(25) == 1;
		}
		DetectReset();
	}

	// A C64 Game System takes the address bits A0-A5 of every IO1 access as the bank, read or write, the data is not
	// used. $00 written to $de01 selects bank 1 there, while a Magic Desk, an Ocean, a Gmod2 and a Megabyter stay in
	// bank 0 and the EF3 in its slot 0. The addresses $de02 ... $de20 then find the first mirror of bank 0, like above.
	bool addressChanges[kMaxProgrammerSlots] = {};
	int addressBanks[kMaxProgrammerSlots] = {};
	DetectSetIO1(1, 0);
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		unsigned char data[2][kDetectBytes];
		DetectReadBoth(programmerSlot, data);
		addressChanges[programmerSlot] = !bankChanges[programmerSlot] && differs(programmerSlot, data, false);
	}
	for (int bank = 2; bank <= 64; bank *= 2)
	{
		if (bank < 64)
		{
			DetectSetIO1(bank, 0);
		}
		for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
		{
			if (!addressChanges[programmerSlot] || addressBanks[programmerSlot])
			{
				continue;
			}
			unsigned char data[2][kDetectBytes];
			DetectReadBoth(programmerSlot, data);
			if (bank == 64 || !differs(programmerSlot, data, false))
			{
				addressBanks[programmerSlot] = bank;
			}
		}
	}
	DetectReset();

	// Tests with reads and IO2:
	// - Simons' BASIC: writing IO1 switches it to 16K, reading IO1 to 8K (_GAME)
	// - Dinamic: reading $de01 selects bank 1, a write does not (so a C64 Game System is already found above)
	// - Westermann: reading IO2 switches it from 16K to 8K
	// - Zaxxon: reading ROML $9000 selects the other ROMH bank
	// - Super Games: the bank register is in $df00, $01 selects bank 1. It also goes into the RAM of an EasyFlash 3,
	//   which keeps nothing without power anyway.
	// Reading IO1 changes a c64-uni-cart, the reset at the end sets every cartridge back. Simons' BASIC and Westermann
	// must show their ROM at ROML: a Kung Fu Flash on the programmer drives no data, but changed _GAME in this test.
	bool readChanges[kMaxProgrammerSlots] = {};
	bool simons[kMaxProgrammerSlots] = {};
	bool westermann[kMaxProgrammerSlots] = {};
	bool zaxxon[kMaxProgrammerSlots] = {};
	bool superGames[kMaxProgrammerSlots] = {};
	int gameAfterWrite[kMaxProgrammerSlots];
	DetectSetIO1(0, 0);
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		SelectProgrammerSlotForLines(programmerSlot);
		gameAfterWrite[programmerSlot] = digitalRead(26);
	}
	GetDataIO1(1);
	int gameBeforeIO2[kMaxProgrammerSlots];
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		SelectProgrammerSlotForLines(programmerSlot);
		gameBeforeIO2[programmerSlot] = digitalRead(26);
		simons[programmerSlot] = gameAfterWrite[programmerSlot] == 0 && gameBeforeIO2[programmerSlot] == 1 && !IsEmpty(before[programmerSlot][0], kDetectBytes);
		unsigned char data[2][kDetectBytes];
		DetectReadBoth(programmerSlot, data);
		readChanges[programmerSlot] = !bankChanges[programmerSlot] && !addressChanges[programmerSlot] && differs(programmerSlot, data, false);
	}
	DetectReadIO2(0);
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		SelectProgrammerSlotForLines(programmerSlot);
		westermann[programmerSlot] = !simons[programmerSlot] && gameBeforeIO2[programmerSlot] == 0 && digitalRead(26) == 1 && !IsEmpty(before[programmerSlot][0], kDetectBytes);
	}
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		// Only ROMH after the ROML read, a ROML read from $8000 would select ROMH bank 0 again
		SelectProgrammerSlotForLines(programmerSlot);
		GetDataROML(0x1000);
		unsigned char romh[kDetectBytes];
		for (int address = 0; address < kDetectBytes; address++)
		{
			romh[address] = (unsigned char)GetDataROMH(address);
		}
		GetDataROML(0);
		zaxxon[programmerSlot] = memcmp(romh, before[programmerSlot][1], kDetectBytes) != 0;
	}
	DetectWriteIO2(0, 1);
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		unsigned char data[2][kDetectBytes];
		DetectReadBoth(programmerSlot, data);
		superGames[programmerSlot] = !bankChanges[programmerSlot] && differs(programmerSlot, data, false) && differs(programmerSlot, data, true);
	}
	DetectReset();

	// Freezers show a part of their ROM in the IO area:
	// - Action Replay 4.2/5/6: IO2 reads the ROM at $1f00 of the bank, $08 in $de00 selects bank 1. R/W is not decoded,
	//   so the $de01 read below writes the open bus ($ff) into the register and turns it off until the reset.
	// - Retro Replay: like the Action Replay, but $de00/$de01 read back the bank bits (bit 3 after $08) and the flash
	//   jumper (bit 0).
	// - Final Cartridge III: IO1 reads the ROM at $1e00, IO2 at $1f00. $41 in $dfff selects bank 1 (16K, no NMI).
	// - Super Snapshot 5: IO1 reads the ROM at $1e00. After a reset RAM is at ROML, $02 in $de00 maps the ROM (bank 0),
	//   $06 selects bank 1.
	// A mirror only counts when the ROM data there is varied, not one byte repeated.
	auto readBlock = [&](int programmerSlot, int (*read)(int), int start, unsigned char* data)
		{
			SelectProgrammerSlotForLines(programmerSlot);
			for (int i = 0; i < kDetectBytes; i++)
			{
				data[i] = (unsigned char)read(start + i);
			}
		};
	auto varied = [](const unsigned char* data)
		{
			bool seen[256] = {};
			int distinct = 0;
			for (int i = 0; i < kDetectBytes; i++)
			{
				distinct += seen[data[i]] ? 0 : 1;
				seen[data[i]] = true;
			}
			return distinct >= 4;
		};
	bool io2Mirror[kMaxProgrammerSlots] = {};
	bool io1Mirror[kMaxProgrammerSlots] = {};
	bool arBank[kMaxProgrammerSlots] = {};
	bool fc3Bank[kMaxProgrammerSlots] = {};
	bool ss5Bank[kMaxProgrammerSlots] = {};
	int rrStatus[kMaxProgrammerSlots];
	bool ide64[kMaxProgrammerSlots] = {};
	int ide64Status[kMaxProgrammerSlots] = {};
	static unsigned char pre[kMaxProgrammerSlots][kDetectBytes];
	static unsigned char rom[kMaxProgrammerSlots][kDetectBytes];
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		unsigned char io2[kDetectBytes];
		readBlock(programmerSlot, GetDataROML, 0x1f00, rom[programmerSlot]);
		readBlock(programmerSlot, DetectReadIO2, 0, io2);
		io2Mirror[programmerSlot] = memcmp(io2, rom[programmerSlot], kDetectBytes) == 0 && varied(io2);
	}
	// $08 also turns an RGCD cartridge off (_EXROM high, until the reset), a Magic Desk selects bank 8 and stays on
	DetectSetIO1(0, 0x08);
	bool off08[kMaxProgrammerSlots] = {};
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		readBlock(programmerSlot, GetDataROML, 0, pre[programmerSlot]);
		arBank[programmerSlot] = memcmp(pre[programmerSlot], before[programmerSlot][0], kDetectBytes) != 0;
		SelectProgrammerSlotForLines(programmerSlot);
		off08[programmerSlot] = exrom[programmerSlot] == 0 && digitalRead(25) == 1;
	}
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		SelectProgrammerSlotForLines(programmerSlot);
		rrStatus[programmerSlot] = GetDataIO1(1);
	}
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		readBlock(programmerSlot, GetDataROML, 0, pre[programmerSlot]);
	}
	DetectWriteIO2(0xff, 0x41);
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		unsigned char data[kDetectBytes];
		readBlock(programmerSlot, GetDataROML, 0, data);
		fc3Bank[programmerSlot] = memcmp(data, pre[programmerSlot], kDetectBytes) != 0;
	}
	DetectReset();
	DetectSetIO1(0, 0x02);
	// All ROML reads first: an IO1 read changes the bank of a C64 Game System or a Dinamic in every slot
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		readBlock(programmerSlot, GetDataROML, 0x1e00, rom[programmerSlot]);
		readBlock(programmerSlot, GetDataROML, 0, pre[programmerSlot]);
	}
	// IDE64 V4.x: $DE32 reads its status (bit 5 V4.x, bank 0 after the reset), $DE60-$DEFF show the ROM of $9E60-$9EFF.
	// Read with the 5 us of Ide64ReadBus(), with 1 us a real IDE64 V4.1 was taken for an EasyFlash 1 now and then.
	static unsigned char romIde64[kMaxProgrammerSlots][kDetectBytes];
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		readBlock(programmerSlot, Ide64ReadROML, 0x1e60, romIde64[programmerSlot]);
	}
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		unsigned char io1Data[kDetectBytes];
		readBlock(programmerSlot, GetDataIO1, 0, io1Data);
		io1Mirror[programmerSlot] = memcmp(io1Data, rom[programmerSlot], kDetectBytes) == 0 && varied(io1Data);
		SelectProgrammerSlotForLines(programmerSlot);
		// The IDE64 decodes the whole address: $DE60 is flash $1E60 in the bank, $0060 would be flash $0060
		ide64Status[programmerSlot] = Ide64ReadIO1(0x32);
		readBlock(programmerSlot, Ide64ReadIO1, 0x60, io1Data);
		ide64[programmerSlot] = (ide64Status[programmerSlot] & 0xfc) == 0x20 && memcmp(io1Data, romIde64[programmerSlot], kDetectBytes) == 0 && varied(io1Data);
	}
	// Final Cartridge 1 and 2: the IO1 reads turned it off (_GAME and _EXROM high), an IO2 read turns it on (16K)
	bool fc1[kMaxProgrammerSlots] = {};
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		SelectProgrammerSlotForLines(programmerSlot);
		fc1[programmerSlot] = digitalRead(26) == 1 && digitalRead(25) == 1;
	}
	DetectReadIO2(0);
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		SelectProgrammerSlotForLines(programmerSlot);
		fc1[programmerSlot] = fc1[programmerSlot] && digitalRead(26) == 0 && digitalRead(25) == 0;
	}
	DetectSetIO1(0, 0x06);
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		unsigned char data[kDetectBytes];
		readBlock(programmerSlot, GetDataROML, 0, data);
		ss5Bank[programmerSlot] = memcmp(data, pre[programmerSlot], kDetectBytes) != 0;
	}
	DetectReset();

	// A GMod3 returns the low 8 bank bits when $de00-$de07 is read, and bank bits 8-10 (the address bits of the write)
	// when $de08 is read. The other cartridges here have no register to read back: the open bus reads $ff.
	// Only addresses with A1 clear are written: A1 selects the mode register of a Megabyter. $de04 also goes to the
	// bank register of a Magic Desk, an Ocean, a Gmod2 and the EF3, with bits 6 and 7 clear.
	int io1[kMaxProgrammerSlots][4];
	const int pattern[2][2] = { { 0x04, 0x15 },{ 0x00, 0x2a } };
	for (int step = 0; step < 2; step++)
	{
		DetectSetIO1(pattern[step][0], pattern[step][1]);
		for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
		{
			SelectProgrammerSlotForLines(programmerSlot);
			io1[programmerSlot][step * 2] = GetDataIO1(0);
			SelectProgrammerSlotForLines(programmerSlot);
			io1[programmerSlot][step * 2 + 1] = GetDataIO1(8);
		}
	}
	// The IO1 reads changed the bank of a c64-uni-cart, the reset sets every cartridge back
	DetectReset();
	// Retro Replay whose MACH logic only takes writes with dot clock pulses (it makes its write cycles from the dot
	// clock): the writes above did not reach it. $de01 is written with the bank bits while the dot clock line pulses
	// 8 times, PHI2 stays high (no falling edge while IO1 is active, so an EasyFlash 3 does not drive the data bus),
	// then the status in $de01 must give them back. Only used for slots no other rule names.
	bool rrDotClock[kMaxProgrammerSlots] = {};
	{
		auto writeDotClock = [](int value)
			{
				DataLatchOut::SetAddress(0xde01);
				DataLatchOut::SetData(value);
				C64Control::ClearPHI2();
				C64Control::SetDataLatchOut();
				C64Control::SetWrite();
				C64Control::UpdateLatch();
				C64Control::SetPHI2();
				C64Control::SetIO1();
				C64Control::UpdateLatch();
				for (int i = 0; i < 8; i++)
				{
					C64Control::SetFlashWrite();
					C64Control::UpdateLatch();
					C64Control::ClearFlashWrite();
					C64Control::UpdateLatch();
				}
				C64Control::ClearIO1();
				C64Control::UpdateLatch();
				C64Control::SetRead();
				C64Control::ClearDataLatchOut();
				C64Control::UpdateLatch();
			};
		int status0[kMaxProgrammerSlots];
		for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
		{
			EF3SelectProgrammerSlot(programmerSlot);
			status0[programmerSlot] = GetDataIO1(0xde01);
			rrDotClock[programmerSlot] = (status0[programmerSlot] & 0x98) == 0 && status0[programmerSlot] != 0xff;
		}
		for (int bits : { 0x18, 0x80, 0x08 })
		{
			writeDotClock(bits);
			for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
			{
				EF3SelectProgrammerSlot(programmerSlot);
				rrDotClock[programmerSlot] = rrDotClock[programmerSlot] && (GetDataIO1(0xde01) & 0x98) == bits;
			}
		}
		DetectReset();
	}
	// RR-Net MK3 in the slot (and other cards with a CS8900A at $de00): PacketPage $0000 reads the product ID $630e.
	// $de02 also goes to the mode register of a Megabyter and the control register of an EasyFlash 1/3, with $00; the
	// reset after it sets them back.
	// An RR-Net MK3 whose CS8900A does not answer on its own in a slot (seen with one that works on the clock port of a
	// Retro Replay, it reads $030e) is still found by the end of its EEPROM in ROML: the MAC with both check bytes.
	bool cs8900[kMaxProgrammerSlots] = {};
	int cs8900ID[kMaxProgrammerSlots] = {};
	DetectSetIO1(2, 0);
	DetectSetIO1(3, 0);
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		EF3SelectProgrammerSlot(programmerSlot);
		int low = GetDataIO1(0xde04);
		EF3SelectProgrammerSlot(programmerSlot);
		cs8900ID[programmerSlot] = low | GetDataIO1(0xde05) << 8;
		cs8900[programmerSlot] = cs8900ID[programmerSlot] == 0x630e;
	}
	DetectReset();
	// The CPLD firmware version of an EasyFlash 3: $de08 in EF mode, as after the reset. It is read twice, one wrong
	// read of $de01 was seen once on the hardware.
	int ef3Version[kMaxProgrammerSlots][2] = {};
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		if (found[programmerSlot] && strcmp(found[programmerSlot]->type, "EasyFlash 3") == 0)
		{
			for (int i = 0; i < 2; i++)
			{
				EF3SelectProgrammerSlot(programmerSlot);
				ef3Version[programmerSlot][i] = GetDataIO1(8);
			}
			anyEF3 = true;
		}
	}
	if (anyEF3)
	{
		// The CPLD keeps the value on the bus until the next PHI2 edge
		DetectReset();
	}
	auto rrNetMac = [&](int programmerSlot, int& hi, int& lo)
		{
			return keep[programmerSlot][0].size() == 0x2000 && RrNetMacValid(keep[programmerSlot][0].data(), hi, lo);
		};
	auto isGmod3 = [&](int programmerSlot)
		{
			const int* r = io1[programmerSlot];
			return r[0] == pattern[0][1] && (r[1] & 7) == pattern[0][0] && r[2] == pattern[1][1] && (r[3] & 7) == pattern[1][0];
		};

	bool ss5[kMaxProgrammerSlots] = {};
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		bool allEmpty = true;
		bool io1Open = true;
		for (int i = 0; i < kDetectBytes; i++)
		{
			allEmpty = allEmpty && before[programmerSlot][0][i] == 0xff && before[programmerSlot][1][i] == 0xff;
		}
		allEmpty = allEmpty && vectorsEmpty[programmerSlot];
		for (int i = 0; i < 4; i++)
		{
			io1Open = io1Open && io1[programmerSlot][i] == 0xff;
		}
		int g = game[programmerSlot], e = exrom[programmerSlot];
		char size[48] = "";
		int macHi, macLo;
		int numBanks = banks[programmerSlot] ? banks[programmerSlot] : addressBanks[programmerSlot];
		if (numBanks > 0)
		{
			snprintf(size, sizeof(size), ", %s%d banks", numBanks == 64 ? "at least " : "", numBanks);
		}
		printf("Programmer slot %d: ", programmerSlot + 1);
		if (found[programmerSlot])
		{
			printf("%s (flash ID $%02x $%02x, %s)", found[programmerSlot]->type, found[programmerSlot]->manufacturer, found[programmerSlot]->device, found[programmerSlot]->chip);
			if (strcmp(found[programmerSlot]->type, "EasyFlash 3") == 0)
			{
				const int* v = ef3Version[programmerSlot];
				if (v[0] == v[1])
				{
					printf(", CPLD firmware %s ($de08 reads $%02x)", EF3CPLDVersion(v[0]).c_str(), v[0]);
				}
				else
				{
					printf(", CPLD firmware unknown ($de08 reads $%02x, then $%02x)", v[0], v[1]);
				}
			}
			printf("\n");
			sDetected[programmerSlot] = strncmp(found[programmerSlot]->type, "C64MegaCart", 11) == 0 ? "C64MegaCart" : found[programmerSlot]->type;
		}
		else if (reversedGmod2[programmerSlot])
		{
			const ReversedGmod2Chip& chip = *reversedGmod2[programmerSlot];
			if (chip.shortCommands)
			{
				sDetected[programmerSlot] = "Gmod2 DIY";
			}
			printf("Gmod2 (DIY by Daniel Mantione, the data bus of the flash reversed: flash ID $%02x $%02x reversed, %s), %s\n", chip.manufacturer, chip.device, chip.name,
				chip.shortCommands ? "write it with --cfwec --cfct 1 --cfrev --cfrdd 2" : "its flash needs the commands at $5555/$2aaa, which --cfct 1 does not send");
		}
		else if (ef1[programmerSlot])
		{
			const int* id = ef1ID[programmerSlot][0];
			// An EasyFlash never has a 128 KB chip, the Am29F010 is the flash of a Retro Replay
			if (id[0] == 0x01 && id[1] == 0x20)
			{
				printf("Retro Replay with the flash jumper set (flash ID $01 $20 in ROML and ROMH, Am29F010)\n");
				sDetected[programmerSlot] = "Retro Replay";
			}
			else
			{
				printf("EasyFlash 1 or compatible (flash ID $%02x $%02x in ROML and ROMH, %s)\n", id[0], id[1], flashChip(id[0], id[1]));
				sDetected[programmerSlot] = "EasyFlash 1";
			}
		}
		else if (cs8900[programmerSlot])
		{
			printf("RR-Net MK3 or another card with a CS8900A at $de00 (product ID $630e at PacketPage $0000%s, --rrnetid shows more)\n",
				g == 1 && e == 1 ? ", the ROM is off: flash jumper set?" : "");
			sDetected[programmerSlot] = "RR-Net MK3";
		}
		else if (rrNetMac(programmerSlot, macHi, macLo))
		{
			printf("RR-Net MK3 (ROML ends with the MAC 28:CD:4C:FF:%02X:%02X and its check bytes), but its CS8900A does not answer (PacketPage $0000 reads $%04x, not $630e), --rrnetid shows more\n",
				macHi, macLo, cs8900ID[programmerSlot]);
			sDetected[programmerSlot] = "RR-Net MK3";
		}
		else if (ide64[programmerSlot])
		{
			printf("IDE64 V4.x ($DE32 reads $%02x, $DE60-$DEFF show the ROM, --ide64id shows more)\n", ide64Status[programmerSlot]);
			sDetected[programmerSlot] = "IDE64";
		}
		else if (isGmod3(programmerSlot))
		{
			printf("GMod3 (the bank register in $de00 and $de08 reads back)\n");
		}
		else if (arBank[programmerSlot] && (rrStatus[programmerSlot] & 0xb8) == 0x08)
		{
			printf("Retro Replay or Nordic Replay (Action Replay compatible, $de01 reads back the bank%s)\n", (rrStatus[programmerSlot] & 1) ? ", flash jumper set" : "");
		}
		else if (rrDotClock[programmerSlot])
		{
			printf("Retro Replay or Nordic Replay ($de01 reads back the bank, but only after writes with dot clock pulses%s; use --rrdotclock with the Retro Replay options)\n",
				(rrStatus[programmerSlot] & 1) ? ", flash jumper set" : "");
		}
		else if (io2Mirror[programmerSlot] && arBank[programmerSlot] && rrStatus[programmerSlot] == 0xff)
		{
			printf("Action Replay 4.2, 5 or 6 or compatible (IO2 shows the ROM, the bank is in $de00)\n");
		}
		else if (fc3Bank[programmerSlot] && io1Mirror[programmerSlot] && io2Mirror[programmerSlot])
		{
			printf("Final Cartridge III (IO1 and IO2 show the ROM, the bank is in $dfff)\n");
		}
		else if (fc1[programmerSlot] && io1Mirror[programmerSlot] && io2Mirror[programmerSlot] && !fc3Bank[programmerSlot])
		{
			printf("Final Cartridge 1 or 2 (IO1 and IO2 show the ROM, IO1 turns it off, IO2 on)\n");
		}
		else if (ss5Bank[programmerSlot] && io1Mirror[programmerSlot] && !io2Mirror[programmerSlot])
		{
			ss5[programmerSlot] = true;
			printf("Super Snapshot 5 (IO1 shows the ROM, the bank is in $de00)\n");
		}
		else if (addressChanges[programmerSlot] && g == 1 && e == 0)
		{
			printf("C64 Game System (8K, no flash ID, the address of the IO1 access selects the bank%s)\n", size);
		}
		else if (readChanges[programmerSlot] && g == 1 && e == 0)
		{
			printf("Dinamic (8K, no flash ID, reading $de0n selects bank n, writing does not)\n");
		}
		else if (simons[programmerSlot])
		{
			printf("Simons' BASIC (reading $de00 switches it to 8K, writing $de00 to 16K)\n");
		}
		else if (westermann[programmerSlot])
		{
			printf("Westermann (16K, reading $df00 switches it to 8K)\n");
		}
		else if (zaxxon[programmerSlot] && g == 0 && e == 0)
		{
			printf("Zaxxon (16K, reading ROML $9000 selects the other ROMH bank)\n");
		}
		else if (superGames[programmerSlot] && g == 0 && e == 0)
		{
			printf("Super Games (16K, no flash ID, the bank is in $df00)\n");
		}
		else if (readChanges[programmerSlot])
		{
			printf("unknown cartridge whose bank changes when $de01 is read (_GAME=%d _EXROM=%d), --probe shows more\n", g, e);
		}
		else if (addressChanges[programmerSlot])
		{
			printf("unknown cartridge whose bank is the address of the IO1 access (_GAME=%d _EXROM=%d%s), --probe shows more\n", g, e, size);
		}
		else if (bankChanges[programmerSlot] && g == 1 && e == 0 && off08[programmerSlot])
		{
			// Bank 8 of the bank count test turned it off, only the mirrors at 2 and 4 count
			int rgcdBanks = (banks[programmerSlot] == 2 || banks[programmerSlot] == 4) ? banks[programmerSlot] : 8;
			printf("RGCD or compatible (8K, no flash ID, $de00 bits 0-2 select the bank, bit 3 turns it off until a reset, %d banks)\n", rgcdBanks);
		}
		else if (funplay[programmerSlot] && g == 1 && e == 0)
		{
			printf("Fun Play or Power Play (8K, no flash ID, the bank bits in $de00 are xx210xx3, $08 selects bank 1)\n");
		}
		else if (bankChanges[programmerSlot] && g == 1 && e == 0 && turnsOff[programmerSlot])
		{
			printf("Magic Desk (no flash ID, the data changes with the bank in $de00, bit 7 turns it off%s)\n", size);
		}
		else if (bankChanges[programmerSlot] && g == 1 && e == 0)
		{
			printf("Ocean type B (8K, no flash ID, the data changes with the bank in $de00, bit 7 does not turn it off%s)\n", size);
		}
		else if (bankChanges[programmerSlot] && g == 0 && e == 0 && romhChanges[programmerSlot] && sameHalves[programmerSlot])
		{
			printf("Ocean type A (16K, no flash ID, the data changes with the bank in $de00, ROML and ROMH show the same bank%s)\n", size);
		}
		else if (fallingEdgeChanges[programmerSlot] && g == 0 && e == 0 && !fallingEdgeSameHalves[programmerSlot])
		{
			printf("Comal 80 (16K, no flash ID, the bank in $de00 only changes on a falling PHI2 edge as in a C64 cycle)\n");
		}
		else if (fallingEdgeChanges[programmerSlot] && g == 1 && e == 0 && fallingEdgeOff[programmerSlot])
		{
			int huckyBanks = fallingEdgeBanks[programmerSlot] ? fallingEdgeBanks[programmerSlot] : 8;
			printf("Hucky 64K card or compatible (8K, no flash ID, the bank in $de00 only changes on a falling PHI2 edge as in a C64 cycle, bit 3 turns it off until a reset, %d banks)\n", huckyBanks);
		}
		else if (fallingEdgeChanges[programmerSlot])
		{
			printf("unknown cartridge with banks in $de00 that only change on a falling PHI2 edge (_GAME=%d _EXROM=%d), --probe shows more\n", g, e);
		}
		else if (bankChanges[programmerSlot])
		{
			printf("unknown cartridge with banks in $de00 (_GAME=%d _EXROM=%d%s), --probe shows more\n", g, e, size);
		}
		else if (!allEmpty && g == 1 && e == 0 && anyEF3)
		{
			printf("8K ROM cartridge (normal 8K, or a Magic Desk or Ocean whose bank in $de00 does not change the data, or a Hucky 64K card: with an EasyFlash 3 in the programmer its bank can not be switched)\n");
		}
		else if (!allEmpty && g == 1 && e == 0)
		{
			printf("8K ROM cartridge (normal 8K, or a Magic Desk or Ocean whose bank in $de00 does not change the data)\n");
		}
		else if (!allEmpty && g == 0 && e == 0 && anyEF3)
		{
			printf("16K ROM cartridge (normal 16K, or a Comal 80: with an EasyFlash 3 in the programmer its bank can not be switched%s)\n",
				DetectRomhMirrorsRoml(programmerSlot) ? kMirrorNote : "");
		}
		else if (!allEmpty && g == 0 && e == 0)
		{
			printf("16K ROM cartridge (normal 16K, the bank in $de00 does not change the data%s)\n",
				DetectRomhMirrorsRoml(programmerSlot) ? kMirrorNote : "");
		}
		else if (!allEmpty && g == 0 && e == 1)
		{
			printf("Ultimax cartridge (the bank in $de00 does not change the data)\n");
		}
		else if (allEmpty && io1Open && g == 1 && e == 1)
		{
			printf("empty\n");
			sDetected[programmerSlot] = "";
		}
		else if (allEmpty && io1Open)
		{
			// A cartridge with a microcontroller (Kung Fu Flash, TeensyROM) or the GMod4 needs a PHI2 clock of about
			// 1 MHz to answer, the programmer has none: it may pull _GAME/_EXROM, but drives no data
			printf("empty or no data (_GAME=%d _EXROM=%d)%s\n", g, e,
				g == 0 || e == 0 ? ": pulls _GAME or _EXROM, but drives no data, maybe a cartridge that needs a PHI2 clock (Kung Fu Flash, TeensyROM, GMod4)" : "");
			needsPHI2 = needsPHI2 || g == 0 || e == 0;
		}
		else
		{
			printf("unknown (_GAME=%d _EXROM=%d, $de00 reads $%02x, ROML %02x %02x %02x %02x), --probe shows more\n", g, e, io1[programmerSlot][2], before[programmerSlot][0][0], before[programmerSlot][0][1], before[programmerSlot][0][2], before[programmerSlot][0][3]);
		}
	}

	// Bytes the detection wrote into a cartridge (an EEPROM): written back when only a few bytes changed. The writes go
	// to all slots at once, so with more than one changed slot only when all of them had the same bytes there before
	// (a programmer with one slot, where every slot reads the same cartridge, or the same cartridges); else it warns.
	DetectReset();
	std::vector<int> changed[kMaxProgrammerSlots][2];
	int changedSlots = 0;
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		if (ss5[programmerSlot])
		{
			continue;
		}
		std::vector<unsigned char> now[2];
		DetectReadKeep(programmerSlot, now);
		for (int high = 0; high < 2; high++)
		{
			for (int address = 0; address < kDetectKeep; address++)
			{
				if (now[high][address] != keep[programmerSlot][high][address])
				{
					changed[programmerSlot][high].push_back(address);
				}
			}
		}
		changedSlots += !changed[programmerSlot][0].empty() || !changed[programmerSlot][1].empty();
	}
	bool sameChanges = true;
	int firstChanged = -1;
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		if (changed[programmerSlot][0].empty() && changed[programmerSlot][1].empty())
		{
			continue;
		}
		if (firstChanged < 0)
		{
			firstChanged = programmerSlot;
			continue;
		}
		for (int high = 0; high < 2; high++)
		{
			sameChanges = sameChanges && changed[programmerSlot][high] == changed[firstChanged][high];
			for (int address : changed[programmerSlot][high])
			{
				sameChanges = sameChanges && keep[programmerSlot][high][address] == keep[firstChanged][high][address];
			}
		}
	}
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		int count = (int)(changed[programmerSlot][0].size() + changed[programmerSlot][1].size());
		if (count == 0)
		{
			continue;
		}
		if (sDetected[programmerSlot] != "RR-Net MK3")   // an EEPROM or RAM, not the flash its type says
		{
			sDetected[programmerSlot] = "other";
		}
		std::string where;
		for (int high = 0; high < 2; high++)
		{
			for (size_t i = 0; i < changed[programmerSlot][high].size() && i < 8; i++)
			{
				char text[32];
				snprintf(text, sizeof(text), "%s%s $%04x", where.empty() ? "" : ", ", high ? "ROMH" : "ROML", changed[programmerSlot][high][i]);
				where += text;
			}
		}
		if (count > 8)
		{
			where += ", ...";
		}
		if ((changedSlots > 1 && !sameChanges) || count > kDetectRestoreMax)
		{
			printf("WARNING: programmer slot %d: %d bytes of ROML/ROMH changed during the detection (%s), not written back (%s)\n", programmerSlot + 1, count, where.c_str(),
				count > kDetectRestoreMax ? "too many for stored flash commands" : "more than one slot changed, other bytes, the writes go to all slots");
			continue;
		}
		int failed = 0;
		for (int high = 0; high < 2; high++)
		{
			for (int address : changed[programmerSlot][high])
			{
				failed += !DetectWriteBack(programmerSlot, high, address, keep[programmerSlot][high][address]);
			}
		}
		if (failed)
		{
			printf("WARNING: programmer slot %d: the detection wrote into %d bytes of ROML/ROMH (an EEPROM or RAM, not a flash: %s), %d of them could not be written back\n", programmerSlot + 1, count, where.c_str(), failed);
		}
		else
		{
			printf("Programmer slot %d: the detection wrote into %d bytes of ROML/ROMH (an EEPROM or RAM, not a flash: %s), they are written back and read as before; its type above can be wrong, the tests saw the data change\n", programmerSlot + 1, count, where.c_str());
		}
	}

	// After the reset the cartridges must read as at the start. A Super Snapshot 5 has RAM at ROML after a reset, the
	// flash commands of the tests above were written into it.
	for (int programmerSlot = 0; programmerSlot < kMaxProgrammerSlots; programmerSlot++)
	{
		unsigned char after[2][kDetectBytes];
		DetectReadBoth(programmerSlot, after);
		if (!ss5[programmerSlot] && memcmp(after, before[programmerSlot], sizeof(after)) != 0)
		{
			printf("WARNING: programmer slot %d reads other data than before the detection\n", programmerSlot + 1);
			for (int high = 0; high < 2; high++)
			{
				for (int line = 0; line < kDetectBytes; line += 16)
				{
					if (memcmp(after[high] + line, before[programmerSlot][high] + line, 16) == 0)
					{
						continue;
					}
					printf("  %s $%02x before", high ? "ROMH" : "ROML", line);
					for (int i = 0; i < 16; i++)
					{
						printf(" %02x", before[programmerSlot][high][line + i]);
					}
					printf("\n  %s $%02x after ", high ? "ROMH" : "ROML", line);
					for (int i = 0; i < 16; i++)
					{
						printf(" %02x", after[high][line + i]);
					}
					printf("\n");
				}
			}
		}
	}
	SelectProgrammerSlotForLines(theActiveSlot);
	if (needsPHI2)
	{
		DetectTeensyNotes();
	}
}
