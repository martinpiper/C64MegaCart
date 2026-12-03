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

// The data polling of --write gives up 5 ms after its first 100 passes. Programming a byte takes some us, the data sheets
// of these flash chips give at most some 100 us.
static const long long kPollTimeoutMicroseconds = 5000;

// The version: the build script gives it, for example "C64MegaCart 0c751e7 + patches 0001-0012 (cartridge 5f0272d)",
// with git describe: -DPICARTTOOL_VERSION="\"$(git describe --always --dirty)\"". Without it only the build time says
// which program it is.
#ifndef PICARTTOOL_VERSION
#define PICARTTOOL_VERSION "(no version given at the build)"
#endif

static void PrintVersion(void)
{
	printf("PiCartTool %s, built %s %s\n", PICARTTOOL_VERSION, __DATE__, __TIME__);
}

// --help: the lists of the options from ReadMe.md next to the program (sections "Command line arguments" and
// "Advanced configuration options"), so the help and the ReadMe can not differ
static void PrintHelp(const char* program)
{
	PrintVersion();
	printf("\n");
	std::string path;
	char exe[4096];
	ssize_t length = readlink("/proc/self/exe", exe, sizeof(exe) - 1);
	if (length > 0)
	{
		exe[length] = 0;
		path = exe;
	}
	else
	{
		path = program;
	}
	size_t slash = path.find_last_of('/');
	path = (slash == std::string::npos ? std::string(".") : path.substr(0, slash)) + "/ReadMe.md";
	FILE* readMe = fopen(path.c_str(), "r");
#ifdef PICARTTOOL_README
	// A build somewhere else (the simulator) can give the path
	if (!readMe)
	{
		path = PICARTTOOL_README;
		readMe = fopen(path.c_str(), "r");
	}
#endif
	if (!readMe)
	{
		printf("Usage: PiCartTool <options>, executed in order. The options are in ReadMe.md, not found at %s:\n", path.c_str());
		printf("https://github.com/martinpiper/C64MegaCart/blob/main/PiCartTool/ReadMe.md\n");
		return;
	}
	printf("Usage: PiCartTool <options>, executed in order (from %s)\n\n", path.c_str());
	char line[4096];
	bool inside = false;
	while (fgets(line, sizeof(line), readMe))
	{
		if (line[0] == '#')
		{
			inside = strstr(line, "Command line arguments") != NULL || strstr(line, "Advanced configuration options") != NULL;
			if (inside)
			{
				printf("%s", line + strspn(line, "# "));
			}
			continue;
		}
		if (inside)
		{
			printf("%s", line);
		}
	}
	fclose(readMe);
}

// Reads 8 KB of ROML of the bank that is set with ROML low for the whole bank: only the address changes from byte to
// byte, with one read each (as EF3ReadCurrentChip() does). For --verify, whose image shows a wrong read; --read keeps
// its two reads of every byte with ROML switched each time, for slow ROMs.
// Megabyter and Gmod2 on a Pi Zero 2W: 0.68 s per MB instead of 2.15 s, the same data in all 5 slots, also with the
// wait of GetInputByte() shortened by 4 of its 5 timer ticks.
static void ReadBankRomlLow(unsigned char* data)
{
	C64Control::ClearFlashWrite();
	C64Control::ClearDataLatchOut();
	C64Control::ClearHighROM();
	DataLatchOut::SetAddress(0);
	C64Control::SetLowROM();
	C64Control::UpdateLatch();
	for (int address = 0; address < 8192; address++)
	{
		DataLatchOut::SetAddress(address);
		data[address] = (unsigned char) GetInputByte();
	}
	C64Control::ClearLowROM();
	C64Control::UpdateLatch();
}

// One byte of ROML as --read reads it: ROML on and off for every read, with a growing wait, until two reads are the same
static int ReadByteRomlTwice(int address)
{
	DataLatchOut::SetAddress(address);
	int gotPrevious = -1;
	int gotNow = -2;
	for (int tries = 0; tries < 40 && gotPrevious != gotNow; tries++)
	{
		gotPrevious = gotNow;
		C64Control::SetLowROM();
		C64Control::UpdateLatch();
		delayMicroseconds(1 + tries / 2);
		gotNow = GetInputByte();
		C64Control::ClearLowROM();
		C64Control::UpdateLatch();
	}
	return gotNow;
}

// The slots of --verify and --verifyserial: the used slots of --slots or --slotlist, with one slot the active slot
static std::vector<int> VerifySlots(void)
{
	std::vector<int> slots = UsedSlots();
	if (slots.size() <= 1 && usedSlotMask == 1)
	{
		slots.assign(1, theActiveSlot);
	}
	return slots;
}

// The file of --verify or --verifyserial followed by $ff up to size. False (with a message) when it can not be read or
// is longer.
static bool LoadVerifyFile(const char* filename, size_t size, std::vector<unsigned char>& image)
{
	FILE* in = fopen(filename, "rb");
	if (!in)
	{
		printf("Error reading input file\n");
		return false;
	}
	image.assign(size + 1, 0xff);
	size_t length = fread(image.data(), 1, size + 1, in);
	fclose(in);
	if (length > size)
	{
		printf("%s is longer than the %zu bytes to verify\n", filename, size);
		return false;
	}
	image.resize(size);
	std::fill(image.begin() + length, image.end(), 0xff);
	return true;
}

// The result line of a slot, "Verify slot 2: OK" or "Verify slot 2: FAIL, 12 bytes wrong, first at $1f00"
static void PrintVerifyResult(const char* what, int slot, size_t wrong, size_t first, size_t secondReads)
{
	if (wrong)
	{
		printf("%s slot %d: FAIL, %zu bytes wrong, first at $%zx\n", what, slot + 1, wrong, first);
		sExitCode = 1;
	}
	else if (secondReads)
	{
		printf("%s slot %d: OK (%zu bytes only right with a second read)\n", what, slot + 1, secondReads);
	}
	else
	{
		printf("%s slot %d: OK\n", what, slot + 1);
	}
	fflush(stdout);
}

// Waits for the erase in every used slot. False, with a message, when a slot does not end it: the flash is not erased,
// so the caller stops.
static bool WaitForEraseOfUsedSlots(void)
{
	bool erased = true;
	for (int slot : UsedSlots())
	{
		InterfaceControl::SetActiveSlot(slot);
		if (!WaitForStatusRegisterEqual(0xff))
		{
			printf("Programmer slot %d: the erase did not end, nothing more is done\n", slot + 1);
			erased = false;
			break;
		}
	}
	InterfaceControl::SetActiveSlot(theActiveSlot);
	return erased;
}

int main(int argc, char** argv)
{
	unsigned char bankData[8192];
	FILE* fp;

	auto start = std::chrono::steady_clock::now();

	// Before the hardware is set up: no power on and no reset of the cartridges for them
	for (int i = 1; i < argc; i++)
	{
		if (strcasecmp(argv[i], "--help") == 0 || strcmp(argv[i], "-h") == 0)
		{
			PrintHelp(argv[0]);
			return 0;
		}
		if (strcasecmp(argv[i], "--version") == 0)
		{
			PrintVersion();
			return 0;
		}
	}

	HardwareInit();
	InitCartTool();
	// Ctrl-C, Stop of the GUI (the terminal sends Ctrl-C), a lost SSH connection (SIGHUP) or kill: the power of the
	// cartridges off and every line low as at the normal end, not left on
	{
		struct sigaction action = {};
		action.sa_handler = [](int sig)
		{
			PowerOffCartridges();
			static const char text[] = "\nStopped: the power of the cartridges is off\n";
			ssize_t written = write(STDOUT_FILENO, text, sizeof(text) - 1);
			(void) written;
			_exit(128 + sig);
		};
		sigemptyset(&action.sa_mask);
		for (int sig : { SIGINT, SIGTERM, SIGHUP, SIGQUIT })
		{
			sigaction(sig, &action, nullptr);
		}
	}

	int argPos = 1;
	while (argPos < argc)
	{
		// Parse cartridge options
		if (strcasecmp(argv[argPos], "--cfwch") == 0)
		{
			argPos++;
			flashWriteCommandIsHiROM = true;
			continue;
		}
		if (strcasecmp(argv[argPos], "--cfwcl") == 0)
		{
			argPos++;
			flashWriteCommandIsHiROM = false;
			continue;
		}
		if (strcasecmp(argv[argPos], "--cfwdci") == 0)
		{
			argPos++;
			flashWriteToggleDotClockIterations = std::stoi(argv[argPos], nullptr, 0);
			argPos++;
			continue;
		}
		if (strcasecmp(argv[argPos], "--crdms") == 0)
		{
			argPos++;
			RegisterDelayMicroSeconds = std::stoi(argv[argPos], nullptr, 0);
			argPos++;
			continue;
		}
		if (strcasecmp(argv[argPos], "--cfwec") == 0)
		{
			argPos++;
			flashWriteCommandExtraClocking = true;
			continue;
		}
		if (strcasecmp(argv[argPos], "--cfwnec") == 0)
		{
			argPos++;
			flashWriteCommandExtraClocking = false;
			continue;
		}
		if (strcasecmp(argv[argPos], "--cfrev") == 0)
		{
			argPos++;
			flashCommandsReversed = true;
			continue;
		}
		if (strcasecmp(argv[argPos], "--cfub") == 0)
		{
			argPos++;
			flashUnlockBypass = true;
			continue;
		}
		if (strcasecmp(argv[argPos], "--cfrdd") == 0)
		{
			argPos++;
			readDelayMicroSeconds = std::stoi(argv[argPos], nullptr, 0);
			argPos++;
			continue;
		}
		// On by default, kept for the command lines that give it
		if (strcasecmp(argv[argPos], "--gpiofast") == 0)
		{
			argPos++;
			gpioFast = true;
			gpioFastRequested = true;
			continue;
		}
		if (strcasecmp(argv[argPos], "--gpioslow") == 0)
		{
			argPos++;
			gpioFast = false;
			continue;
		}
		if (strcasecmp(argv[argPos], "--latchpulse") == 0)
		{
			argPos++;
			latchPulseWrites = std::max(0, std::stoi(argv[argPos], nullptr, 0));
			argPos++;
			continue;
		}
		// Before the power relay is switched on: the cartridges stay off
		if (strcasecmp(argv[argPos], "--gpiotest") == 0)
		{
			argPos++;
			int iterations = std::stoi(argv[argPos], nullptr, 0);
			argPos++;
			HardwareInit();
			InitCartTool();
			GpioTest(iterations);
			continue;
		}
		if (strcasecmp(argv[argPos], "--cfct") == 0)
		{
			argPos++;
			flashChipType = (FlashChipType) std::stoi(argv[argPos], nullptr, 0);
			argPos++;
			continue;
		}

		// The slots and --loop touch no cartridge: they come before the power on and the reset that every option below
		// starts with (each of them cost 100 ms and a reset of the cartridges)
		if (strcasecmp(argv[argPos], "--slots") == 0 || strcasecmp(argv[argPos], "-s") == 0)
		{
			argPos++;
			int count = std::stoi(argv[argPos], nullptr, 0);
			argPos++;
			if (count < 1 || count > 5)
			{
				printf("--slots needs 1 to 5\n");
				sExitCode = 1;
				break;
			}
			SetSlotCount(count);

			continue;
		}

		// --slotlist 1,3,5: only these programmer slots are used, for example with cartridges in a case that do not
		// fit next to each other. All slots still get every write; erasing and the data polling wait only for these.
		if (strcasecmp(argv[argPos], "--slotlist") == 0)
		{
			argPos++;
			if (argPos >= argc || !SetSlotList(argv[argPos]))
			{
				printf("--slotlist needs a list of the slots 1 to 5, for example 1,3,5\n");
				sExitCode = 1;
				break;
			}
			argPos++;
			printf("Programmer slots used: %s\n", UsedSlotsText().c_str());

			continue;
		}

		if (strcasecmp(argv[argPos], "--activeslot") == 0 || strcasecmp(argv[argPos], "-as") == 0)
		{
			argPos++;
			theActiveSlot = std::stoi(argv[argPos], nullptr, 0);
			argPos++;

			continue;
		}

		if (strcasecmp(argv[argPos], "--loop") == 0 || strcasecmp(argv[argPos], "-l") == 0)
		{
			argPos = 1;
			continue;
		}

		HardwareInit();
		InitCartTool();

		InterfaceControl::ClearRelay1();
		InterfaceControl::UpdateLatch();

		if (strcasecmp(argv[argPos], "--waitbutton") == 0 || strcasecmp(argv[argPos], "-b") == 0)
		{
			argPos++;
			// The relay is off; InitCartTool() above set the lines to their high idle levels, which would power the
			// cartridges through their signal lines while waiting (the game scripts wait here, often for minutes)
			PowerOffCartridges();
			printf("Waiting for button...\n");
			while (digitalRead(24) == HIGH)
			{
				delay(100);
				AlternateLED2();
			}
			while (digitalRead(24) == LOW)
			{
				delay(100);
				AlternateLED2();
			}
			InterfaceControl::ClearLED2();
			InterfaceControl::UpdateLatch();
			continue;
		}

		// Default to the first slot...
		InterfaceControl::SetActiveSlot(theActiveSlot);
		InterfaceControl::UpdateLatch();

		// Enable power
		InterfaceControl::SetRelay1();
		InterfaceControl::UpdateLatch();
		// A small delay to allow the relay to physically switch on the cartridge power: 100 ms after it was switched
		// on. InitCartTool() above switches it off for a few microseconds before every option, which the relay does
		// not follow: when the power was on for the option before, there is nothing to wait for.
		WaitForCartridgePower();

		ResetCartridge();

		if (strcasecmp(argv[argPos], "--erasechips") == 0 || strcasecmp(argv[argPos], "-ec") == 0)
		{
			argPos++;
			int numChips = std::stoi(argv[argPos], nullptr, 0);
			argPos++;

			InterfaceControl::SetLED0();
			InterfaceControl::UpdateLatch();

			for (int chip = 0; chip < numChips; chip++)
			{
				printf("Erasing chip %d\n" , chip);
				SetDataIO2(chip);
				SendChipCommandErase();
			}

			bool chipsErased = true;
			for (int slot : UsedSlots())
			{
				InterfaceControl::SetActiveSlot(slot);

				for (int chip = 0; chip < numChips; chip++)
				{
					printf("Waiting for chip %d\n", chip);
					SetDataIO2(chip);
					if (!WaitForStatusRegisterEqual(0xff))
					{
						printf("Programmer slot %d: the erase of chip %d did not end, nothing more is done\n", slot + 1, chip);
						chipsErased = false;
						break;
					}
				}

				SetDataIO2(0);
				if (!chipsErased)
				{
					break;
				}
			}

			InterfaceControl::ClearLED0();
			InterfaceControl::UpdateLatch();

			if (!chipsErased)
			{
				sExitCode = 1;
				break;
			}
			continue;
		}

		if (strcasecmp(argv[argPos], "--erase") == 0 || strcasecmp(argv[argPos], "-e") == 0)
		{
			argPos++;

			InterfaceControl::SetLED0();
			InterfaceControl::UpdateLatch();

			printf("Erasing...\n");
			SendChipCommandErase();

			bool erased = WaitForEraseOfUsedSlots();

			InterfaceControl::ClearLED0();
			InterfaceControl::UpdateLatch();

			if (!erased)
			{
				sExitCode = 1;
				break;
			}
			continue;
		}

		// --erasestart sends the chip erase and does not wait, --erasewait waits for it. Between them only what leaves
		// the flash alone: the serial EEPROM of the Gmod2 is written through $de00 with ROML and ROMH off, so
		// --eraseserial and --writeserial (about 4 s) fit into the 4 s of the chip erase. Every option starts with a
		// reset and $00 in the bank register; the Am29F040 of the Gmod2 has no reset pin, its erase goes on.
		// 5 Gmod2 on a Pi Zero 2W, 3 runs: flash and EEPROM right in all slots, 0 to 0.13 s of the erase were left.
		if (strcasecmp(argv[argPos], "--erasestart") == 0)
		{
			argPos++;

			InterfaceControl::SetLED0();
			InterfaceControl::UpdateLatch();

			printf("Erasing, --erasewait waits for it...\n");
			SendChipCommandErase();

			continue;
		}

		if (strcasecmp(argv[argPos], "--erasewait") == 0)
		{
			argPos++;

			InterfaceControl::SetLED0();
			InterfaceControl::UpdateLatch();

			printf("Waiting for the erase...\n");
			bool erased = WaitForEraseOfUsedSlots();

			InterfaceControl::ClearLED0();
			InterfaceControl::UpdateLatch();

			if (!erased)
			{
				sExitCode = 1;
				break;
			}
			continue;
		}

		// --eraseifneeded <banks>: no erase when the banks read $ff in every used slot (a new flash). The read stops at
		// the first other byte, so with used cartridges it costs nothing. 5 empty Megabyters: 3.4 s instead of 6 s.
		if (strcasecmp(argv[argPos], "--eraseifneeded") == 0)
		{
			argPos++;
			if (argPos >= argc)
			{
				printf("--eraseifneeded needs the number of banks\n");
				sExitCode = 1;
				break;
			}
			int numBanks = std::stoi(argv[argPos], nullptr, 0);
			argPos++;

			InterfaceControl::SetLED0();
			InterfaceControl::UpdateLatch();

			printf("Looking for data in %d banks...\n", numBanks);
			int usedSlot = -1, usedBank = 0;
			for (int slot : VerifySlots())
			{
				InterfaceControl::SetActiveSlot(slot);
				InterfaceControl::UpdateLatch();
				for (int bank = 0; bank < numBanks && usedSlot < 0; bank++)
				{
					SetDataIO1(0, bank);
					SetDataIO2(bank >> 8);
					ReadBankRomlLow(bankData);
					for (int address = 0; address < (int) sizeof(bankData); address++)
					{
						// A byte that is not $ff is read again the way --read does it
						if (bankData[address] != 0xff && ReadByteRomlTwice(address) != 0xff)
						{
							usedSlot = slot;
							usedBank = bank;
							break;
						}
					}
				}
				if (usedSlot >= 0)
				{
					break;
				}
			}
			InterfaceControl::SetActiveSlot(theActiveSlot);
			InterfaceControl::UpdateLatch();
			SetDataIO1(0, 0);
			SetDataIO2(0);

			bool erased = true;
			if (usedSlot < 0)
			{
				printf("Empty: %d banks read $ff in every slot, no erase\n", numBanks);
			}
			else
			{
				printf("Programmer slot %d has data in bank %d\n", usedSlot + 1, usedBank);
				printf("Erasing...\n");
				SendChipCommandErase();
				erased = WaitForEraseOfUsedSlots();
			}

			InterfaceControl::ClearLED0();
			InterfaceControl::UpdateLatch();

			if (!erased)
			{
				sExitCode = 1;
				break;
			}
			continue;
		}

		if (strcasecmp(argv[argPos], "--write") == 0 || strcasecmp(argv[argPos], "-w") == 0)
		{
			argPos++;

			InterfaceControl::SetLED1();
			InterfaceControl::UpdateLatch();

			printf("Writing...\n");
			// Write some data to the flash, using the program command sequence
			fp = fopen(argv[argPos], "rb");
			argPos++;
			if (fp == 0)
			{
				printf("Error reading input file\n");
				sExitCode = 1;
				continue;
			}

			bool gotError = false;
			int bank = 0;
			// The data polling: the slot that is selected, and the direction of the next pass (see below)
			const std::vector<int> pollSlots = UsedSlots();
			int polledSlot = theActiveSlot;
			bool pollForward = true;
			if (flashUnlockBypass)
			{
				SendChipCommandUnlockBypass();
			}
			while (!feof(fp))
			{
				size_t numBytes = fread(bankData, sizeof(bankData[0]), sizeof(bankData), fp);
				if (gotError)
				{
					break;
				}
				if (numBytes == 0)
				{
					break;
				}
				// The last bank of a file that is not a multiple of 8 KB: the rest of the buffer still holds the bank
				// before. As $ff it is left out, so the flash stays erased behind the end of the file.
				memset(bankData + numBytes, 0xff, sizeof(bankData) - numBytes);
				printf("Got bytes %d for bank %d\n", numBytes, bank);

				// Set the bank register
				SetDataIO1(0, bank);
				SetDataIO2(bank >> 8);

				for (int address = 0; address < (int)sizeof(bankData); address++)
				{
					if (gotError)
					{
						break;
					}

					if ((address & 0xff) == 0)
					{
						printf(".");
						fflush(stdout);
					}

					// If it's going to be the same as an erased flash byte then skip it :)
					if (bankData[address] == 0xff)
					{
						continue;
					}

					// Program commands
					if (flashUnlockBypass)
					{
						// At the address of the byte, so the address latches need no update for it
						SendChipCommand(address, 0xa0);
					}
					else
					{
						SendChipCommandProgram();
					}

					// Program command4 (the actual byte)
					DataLatchOut::SetAddress(address);
					int theWriteValue = bankData[address];
					DataLatchOut::SetData(theWriteValue);

					PerformCartridgeWriteCycle();

					// Data polling of all slots in passes. ROML is low for all passes of a byte: with it every slot drives
					// its data, so a slot only needs the latch update of its select (the data bus follows it in less than
					// 100ns, the wait in GetInputByte() covers it). The passes go forwards and backwards through the slots
					// by turns, so the first slot of a pass is the one that is selected already, for the next byte as well.
					// The commands and the bank register reach every slot, whichever is selected; the active slot is
					// selected again after the last byte.
					// Before, every pass switched ROML on and off, and every byte ended with the slot select of the active
					// slot: 5 Megabyters 14.08 us per byte, now 13.11 (Pi Zero 2W), 5 Gmod2 18.42 and 17.76.
					int slotsNotDone = usedSlotMask;
					int iterations = 0;
					std::chrono::steady_clock::time_point pollTimeoutStart;
					C64Control::SetLowROM();
					C64Control::UpdateLatch();
					while (slotsNotDone != 0)
					{
						//				delay(0);	// Certainly more than the 20ns for a bus read
						if (iterations > 50)
						{
							delayMicroseconds(1);
						}
						for (size_t i = 0; i < pollSlots.size(); i++)
						{
							int slot = pollForward ? pollSlots[i] : pollSlots[pollSlots.size() - 1 - i];
							if ((slotsNotDone & (1 << slot)) == 0)
							{
								continue;
							}
							if (slot != polledSlot)
							{
								InterfaceControl::SetActiveSlot(slot);
								polledSlot = slot;
							}
							// Without it the data polling of the DIY Gmod2 can read DQ7 (on D0) as done too early
							if (readDelayMicroSeconds > 0)
							{
								delayMicroseconds(readDelayMicroSeconds);
							}
							if (GetInputByte() == theWriteValue)
							{
								slotsNotDone &= ~(1 << slot);
							}
						}
						pollForward = !pollForward;
						// Gives up after 100 passes and then kPollTimeoutMicroseconds more. The passes alone are a short time on
						// a fast Pi (on the Pi 5 much less than on the Zero 2W), the time makes sure a slow byte is not reported
						// as an error. The clock is only read from pass 100 on, so the normal case costs nothing.
						if (slotsNotDone != 0 && iterations++ > 100)
						{
							auto now = std::chrono::steady_clock::now();
							if (iterations == 102)
							{
								pollTimeoutStart = now;
							}
							if (std::chrono::duration_cast<std::chrono::microseconds>(now - pollTimeoutStart).count() < kPollTimeoutMicroseconds)
							{
								continue;
							}
							C64Control::ClearLowROM();
							C64Control::UpdateLatch();
							for (int slot : pollSlots)
							{
								if ((slotsNotDone & (1 << slot)) != 0)
								{
									printf("There seems to be a problem verifying the byte at address $%04x slot %d\n", address, slot+1);
								}
							}
							ReportCartridgeError();
							gotError = true;
							sExitCode = 1;
							break;
						}
					}
					C64Control::ClearLowROM();
					C64Control::UpdateLatch();
				}

				if (gotError)
				{
					break;
				}

				printf("\nBank done\n");
				bank++;
			}
			fclose(fp);
			if (flashUnlockBypass)
			{
				SendChipCommandUnlockBypassReset();
			}

			// The polling left its last slot selected
			InterfaceControl::SetActiveSlot(theActiveSlot);
			InterfaceControl::ClearLED1();
			InterfaceControl::UpdateLatch();

			continue;
		}

		if (strcasecmp(argv[argPos], "--eraseblock") == 0 || strcasecmp(argv[argPos], "-eb") == 0)
		{
			argPos++;

			InterfaceControl::SetLED0();
			InterfaceControl::UpdateLatch();

			int bank = std::stoi(argv[argPos], nullptr, 0);
			argPos++;
			printf("Erasing one block at bank %d\n" , bank);
			// Write some data to the flash, using the erase block command sequence
			DataLatchOut::SetAddress(0);
			SetDataIO1(0, bank);
			SetDataIO2(bank >> 8);

			SendChipCommandBlockErase();

			bool erased = WaitForEraseOfUsedSlots();

			InterfaceControl::ClearLED0();
			InterfaceControl::UpdateLatch();

			if (!erased)
			{
				sExitCode = 1;
				break;
			}
			continue;
		}

		// --read16: ROML and then ROMH of every bank (normal 8K/16K and Ultimax cartridges, and those with both)
		if (strcasecmp(argv[argPos], "--read") == 0 || strcasecmp(argv[argPos], "-r") == 0 ||
			strcasecmp(argv[argPos], "--read16") == 0)
		{
			bool bothHalves = strcasecmp(argv[argPos], "--read16") == 0;
			argPos++;
			int numBanks = std::stoi(argv[argPos], nullptr, 0);
			argPos++;
			InterfaceControl::SetLED2();
			InterfaceControl::UpdateLatch();

			printf("Reading...\n");
			int maxDelayNeeded = 0;
			fp = fopen(argv[argPos], "wb");
			argPos++;
			if (fp == 0)
			{
				printf("Error writing output file\n");
				sExitCode = 1;
				continue;
			}

			for (int bank = 0; bank < numBanks; bank++)
			{
				printf("Bank %d\n", bank);
				SetDataIO1(0, bank);
				SetDataIO2(bank >> 8);

				for (int half = 0; half < (bothHalves ? 2 : 1); half++)
				{
				for (int address = 0; address < (int)sizeof(bankData); address++)
				{
					/*
								if ((address & 0x3ff) == 0)
								{
									printf(".");
									fflush(stdout);
								}
					*/

					DataLatchOut::SetAddress(address);
					C64Control::ClearFlashWrite();
					C64Control::ClearDataLatchOut();

					// Tries two reads without any delay, then progressively increases the delay until we get two reads that are the same
					int gotPrevious = -1;
					int gotNow = -2;
					int progressiveDelay = 0;
					while (gotPrevious != gotNow)
					{
						gotPrevious = gotNow;

						if (half == 0)
						{
							C64Control::SetLowROM();
						}
						else
						{
							C64Control::SetHighROM();
						}
						C64Control::UpdateLatch();
						if (readDelayMicroSeconds > 0)
						{
							delayMicroseconds(readDelayMicroSeconds);
						}
						if (progressiveDelay >= 2)
						{
							delayMicroseconds(progressiveDelay / 2);
							maxDelayNeeded = std::max(maxDelayNeeded, progressiveDelay / 2);
						}
						gotNow = (unsigned char)GetInputByte();
						C64Control::ClearLowROM();
						C64Control::ClearHighROM();
						C64Control::UpdateLatch();
						progressiveDelay++;
					}
					bankData[address] = (unsigned char)gotNow;
				}

				fwrite(bankData, sizeof(bankData[0]), sizeof(bankData), fp);
				}
				//		printf("\nBank done\n");
			}
			fclose(fp);
			printf("maxDelayNeeded = %d\n", maxDelayNeeded);

			InterfaceControl::ClearLED2();
			InterfaceControl::UpdateLatch();

			continue;
		}

		// --verify: every used slot against the file followed by $ff, without files of the reads. A byte that differs is
		// read again the way --read does it, so only what the flash really holds counts as wrong.
		if (strcasecmp(argv[argPos], "--verify") == 0)
		{
			argPos++;
			if (argPos + 1 >= argc)
			{
				printf("--verify needs the number of banks and the file\n");
				sExitCode = 1;
				break;
			}
			int numBanks = std::stoi(argv[argPos], nullptr, 0);
			argPos++;
			const char* filename = argv[argPos];
			argPos++;
			std::vector<unsigned char> image;
			if (numBanks < 1 || !LoadVerifyFile(filename, (size_t) numBanks * sizeof(bankData), image))
			{
				if (numBanks < 1)
				{
					printf("--verify needs at least 1 bank\n");
				}
				sExitCode = 1;
				continue;
			}
			InterfaceControl::SetLED2();
			InterfaceControl::UpdateLatch();

			// With the time since the start: the time of what came before (erase, write), for time_flash.sh
			printf("Verifying %d banks, %f seconds after the start...\n", numBanks,
				std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count());
			for (int slot : VerifySlots())
			{
				InterfaceControl::SetActiveSlot(slot);
				InterfaceControl::UpdateLatch();
				size_t wrong = 0, first = 0, secondReads = 0;
				for (int bank = 0; bank < numBanks; bank++)
				{
					SetDataIO1(0, bank);
					SetDataIO2(bank >> 8);
					ReadBankRomlLow(bankData);
					const unsigned char* expected = image.data() + (size_t) bank * sizeof(bankData);
					if (memcmp(bankData, expected, sizeof(bankData)) == 0)
					{
						continue;
					}
					for (int address = 0; address < (int) sizeof(bankData); address++)
					{
						if (bankData[address] == expected[address])
						{
							continue;
						}
						// A slot with 16 wrong bytes is wrong: the rest of what differs is counted as it was read (with
						// another image in the flash the second reads of 1 MB took 4 s for each slot)
						if (wrong < 16 && ReadByteRomlTwice(address) == expected[address])
						{
							secondReads++;
							continue;
						}
						if (!wrong)
						{
							first = (size_t) bank * sizeof(bankData) + address;
						}
						wrong++;
					}
				}
				PrintVerifyResult("Verify", slot, wrong, first, secondReads);
			}
			InterfaceControl::SetActiveSlot(theActiveSlot);
			InterfaceControl::ClearLED2();
			InterfaceControl::UpdateLatch();

			continue;
		}

		// --verifyserial: the serial EEPROM of every used slot against the file followed by $ff
		if (strcasecmp(argv[argPos], "--verifyserial") == 0)
		{
			argPos++;
			if (argPos >= argc)
			{
				printf("--verifyserial needs the file\n");
				sExitCode = 1;
				break;
			}
			const char* filename = argv[argPos];
			argPos++;
			std::vector<unsigned char> image;
			const size_t size = (size_t) 2 << kSerialEEPROM_AddressBits;
			if (!LoadVerifyFile(filename, size, image))
			{
				sExitCode = 1;
				continue;
			}
			InterfaceControl::SetLED2();
			InterfaceControl::UpdateLatch();

			printf("Verifying serial...\n");
			for (int slot : VerifySlots())
			{
				InterfaceControl::SetActiveSlot(slot);
				InterfaceControl::UpdateLatch();

				SerialEEPROM_Init();
				// Reset instruction, start bit, read command from address 0 on, the dummy bit: as --readserial
				SerialEEPROM_Reset();
				SerialEEPROM_SendBit(1);
				SerialEEPROM_SendBit(1);
				SerialEEPROM_SendBit(0);
				SerialEEPROM_SendAddress(0);
				SerialEEPROM_DoClock();

				size_t wrong = 0, first = 0;
				for (size_t i = 0; i < size; i++)
				{
					if (SerialEEPROM_ReadByte() != image[i])
					{
						if (!wrong)
						{
							first = i;
						}
						wrong++;
					}
				}
				PrintVerifyResult("Verify serial", slot, wrong, first, 0);
			}
			InterfaceControl::SetActiveSlot(theActiveSlot);
			InterfaceControl::ClearLED2();
			InterfaceControl::UpdateLatch();

			continue;
		}

		if (strcasecmp(argv[argPos], "--testefram") == 0)
		{
			argPos++;
			if (!EFRamTest())
			{
				sExitCode = 1;
			}
			continue;
		}

		if (strcasecmp(argv[argPos], "--ef1id") == 0)
		{
			argPos++;
			if (!EF1ID())
			{
				sExitCode = 1;
			}
			continue;
		}

		if (strcasecmp(argv[argPos], "--readef1") == 0 || strcasecmp(argv[argPos], "--writeef1") == 0)
		{
			bool write = strcasecmp(argv[argPos], "--writeef1") == 0;
			argPos++;
			if (!(write ? EF1Write(argv[argPos]) : EF1Read(argv[argPos])))
			{
				sExitCode = 1;
			}
			argPos++;
			continue;
		}

		if (strcasecmp(argv[argPos], "--ef3id") == 0)
		{
			argPos++;
			InterfaceControl::SetLED2();
			InterfaceControl::UpdateLatch();

			// Autoselect, the IDs are read from every programmer slot
			EF3FlashCommand(0x90);
			for (int programmerSlot : EF3ProgrammerSlots())
			{
				EF3SelectProgrammerSlot(programmerSlot);
				int manufacturer = GetDataROML(0);
				int device = GetDataROML(2);
				printf("Programmer slot %d: EasyFlash 3 flash manufacturer $%02x device $%02x, %s\n", programmerSlot + 1, manufacturer, device,
					manufacturer == 0xc2 && device == 0xcb ? "MX29LV640EB found" : "expected MX29LV640EB (manufacturer $c2 device $cb)");
			}
			// Back to read mode
			SetDataROMLWithPHI2Edge(0, 0xf0);

			// The slot register $de01 is read back before every write, so check that it works: write 0 to 7 and read it back
			std::vector<int> programmerSlots = EF3ProgrammerSlots();
			std::vector<std::string> readBack(8);
			std::vector<bool> slotRegisterWorks(8, true);
			for (int slot = 0; slot < 8; slot++)
			{
				SetDataIO1WithPHI2Edge(1, slot);
				for (int programmerSlot : programmerSlots)
				{
					EF3SelectProgrammerSlot(programmerSlot);
					int got = GetDataIO1(1);
					char text[8];
					snprintf(text, sizeof(text), " $%02x", got);
					readBack[programmerSlot] += text;
					if ((got & 0x07) != slot)
					{
						slotRegisterWorks[programmerSlot] = false;
					}
				}
			}
			SetDataIO1WithPHI2Edge(1, 0);
			for (int programmerSlot : programmerSlots)
			{
				printf("Programmer slot %d: slot register $de01 %s, writing 0 to 7 reads%s\n", programmerSlot + 1,
					slotRegisterWorks[programmerSlot] ? "works" : "DOES NOT WORK", readBack[programmerSlot].c_str());
			}
			EF3SelectProgrammerSlot(theActiveSlot);

			InterfaceControl::ClearLED2();
			InterfaceControl::UpdateLatch();

			continue;
		}

		if (strcasecmp(argv[argPos], "--writeef3slot") == 0)
		{
			argPos++;
			int slot = std::stoi(argv[argPos], nullptr, 0);
			argPos++;
			const char* filename = argv[argPos];
			argPos++;

			// Slot 0 holds the menu, the KERNALs and the freezers
			if (slot < 1 || slot > 7)
			{
				printf("Slot %d cannot be written, only slots 1 to 7\n", slot);
				continue;
			}

			static unsigned char slotData[kEF3SlotSize];
			if (!EF3LoadSlotFile(filename, slotData))
			{
				continue;
			}

			InterfaceControl::SetLED1();
			InterfaceControl::UpdateLatch();

			printf("Writing EasyFlash 3 slot %d\n", slot);
			bool gotError = !EF3CheckChips();
			bool anyChanged = false;

			// The slot has 16 sectors of 64KB, each one is 8 banks of either ROML or ROMH
			for (int sector = 0; sector < 16 && !gotError; sector++)
			{
				bool high = (sector & 1) != 0;
				auto target = [&](int bank) { return (const unsigned char*)slotData + (bank * 2 + (high ? 1 : 0)) * kEF3BankSize; };
				bool changed = false;
				bool skipped = false;
				gotError = !EF3WriteSector(slot, (sector / 2) * 8, 8, high, target, changed, skipped);
				anyChanged = anyChanged || changed;
			}

			if (gotError)
			{
				// Back to read mode
				SetDataROMLWithPHI2Edge(0, 0xf0);
				printf("Writing slot %d failed%s\n", slot, anyChanged ? "" : ", nothing was changed");
			}
			else
			{
				printf("Slot %d written and verified\n", slot);
			}

			InterfaceControl::ClearLED1();
			InterfaceControl::UpdateLatch();

			continue;
		}

		if (strcasecmp(argv[argPos], "--ef3slotname") == 0 || strcasecmp(argv[argPos], "--ef3kernalname") == 0 || strcasecmp(argv[argPos], "--ef3freezername") == 0)
		{
			const char* option = argv[argPos];
			argPos++;
			int number = std::stoi(argv[argPos], nullptr, 0);
			argPos++;
			const char* name = argv[argPos];
			argPos++;

			if (strcasecmp(option, "--ef3slotname") == 0)
			{
				if (number < 1 || number > 15)
				{
					printf("Slot %d has no name in the directory, only slots 1 to 15\n", number);
					continue;
				}
				EF3SetName(number, ("Slot " + std::to_string(number)).c_str(), name);
				continue;
			}

			EF3Area area;
			static unsigned char directory[kEF3BankSize];
			if (EF3GetArea(strcasecmp(option, "--ef3kernalname") == 0, number, area) && EF3ReadDirectory(directory) && EF3CheckFC3(directory, area))
			{
				EF3SetName(area.directoryIndex, (std::string(area.type) + " " + std::to_string(number)).c_str(), name);
			}

			continue;
		}

		if (strcasecmp(argv[argPos], "--ef3noconfirm") == 0)
		{
			argPos++;
			ef3NoConfirm = true;
			continue;
		}

		if (strcasecmp(argv[argPos], "--writeef3") == 0 || strcasecmp(argv[argPos], "--writeef3all") == 0)
		{
			bool all = strcasecmp(argv[argPos], "--writeef3all") == 0;
			argPos++;
			const char* filename = argv[argPos];
			argPos++;

			EF3WriteImage(filename, all);

			continue;
		}

		if (strcasecmp(argv[argPos], "--eraseef3slot") == 0 || strcasecmp(argv[argPos], "--eraseef3kernal") == 0 || strcasecmp(argv[argPos], "--eraseef3freezer") == 0)
		{
			const char* option = argv[argPos];
			argPos++;
			int number = std::stoi(argv[argPos], nullptr, 0);
			argPos++;

			std::vector<EF3Sector> sectors;
			std::vector<int> nameIndices;
			std::string what;
			if (strcasecmp(option, "--eraseef3slot") == 0)
			{
				// Slot 0 holds the menu, the KERNALs and the freezers
				if (number < 1 || number > 7)
				{
					printf("Slot %d cannot be erased, only slots 1 to 7\n", number);
					continue;
				}
				EF3AddSlotSectors(number, sectors);
				nameIndices.push_back(number);
				what = "erases slot " + std::to_string(number);
			}
			else
			{
				EF3Area area;
				static unsigned char directory[kEF3BankSize];
				if (!EF3GetArea(strcasecmp(option, "--eraseef3kernal") == 0, number, area) || !EF3ReadDirectory(directory) || !EF3CheckFC3(directory, area))
				{
					continue;
				}
				EF3AddAreaSectors(area, sectors);
				nameIndices.push_back(area.directoryIndex);
				what = "erases " + std::string(area.type) + " " + std::to_string(number) + " in slot 0 (system area)";
			}
			EF3Erase(what.c_str(), sectors, nameIndices, "yes");

			continue;
		}

		if (strcasecmp(argv[argPos], "--eraseef3all") == 0)
		{
			argPos++;

			// Like a new EasyFlash 3: everything except the EF3 menu and EasyProg
			std::vector<EF3Sector> sectors;
			std::vector<int> nameIndices;
			for (int slot = 1; slot < kEF3NumSlots; slot++)
			{
				EF3AddSlotSectors(slot, sectors);
			}
			// The FC3 freezer only with the EF3 menu 1.3.0 and newer, an older menu keeps its directory as it was
			static unsigned char directory[kEF3BankSize];
			bool fc3 = EF3ReadDirectory(directory) && EF3MenuHasFC3(directory);
			for (int pass = 0; pass < 2; pass++)
			{
				for (int number = 1; number <= (pass == 0 ? 8 : (fc3 ? 4 : 3)); number++)
				{
					EF3Area area;
					EF3GetArea(pass == 0, number, area);
					EF3AddAreaSectors(area, sectors);
				}
			}
			for (int index = 1; index <= (fc3 ? 27 : 26); index++)
			{
				nameIndices.push_back(index);
			}
			EF3Erase("erases slots 1 to 7, all KERNALs and all freezers, and sets all names back. The EF3 menu and EasyProg stay", sectors, nameIndices, "ERASE ALL");

			continue;
		}

		if (strcasecmp(argv[argPos], "--ef3dir") == 0)
		{
			argPos++;
			EF3SelectProgrammerSlot(theActiveSlot);
			EF3PrintDirectory();
			continue;
		}

		if (strcasecmp(argv[argPos], "--ef3resetnames") == 0)
		{
			argPos++;

			// Only the menu directory sector is rewritten, much faster than --eraseef3all
			std::vector<int> nameIndices;
			static unsigned char directory[kEF3BankSize];
			bool fc3 = EF3ReadDirectory(directory) && EF3MenuHasFC3(directory);
			for (int index = 1; index <= (fc3 ? 27 : 26); index++)
			{
				nameIndices.push_back(index);
			}
			EF3Erase("sets all names in the menu back. The slots, KERNALs and freezers keep their content, so the menu starts them as before", std::vector<EF3Sector>(), nameIndices, "yes");

			continue;
		}

		if (strcasecmp(argv[argPos], "--probeio1") == 0)
		{
			argPos++;
			ProbeIO1();
			continue;
		}

		if (strcasecmp(argv[argPos], "--ide64devices") == 0)
		{
			argPos++;
			if (!Ide64Devices())
			{
				sExitCode = 1;
			}
			continue;
		}

		if (strcasecmp(argv[argPos], "--ide64id") == 0)
		{
			argPos++;
			if (!Ide64ID())
			{
				sExitCode = 1;
			}
			continue;
		}

		if (strcasecmp(argv[argPos], "--readide64") == 0)
		{
			argPos++;
			if (!Ide64Read(argv[argPos]))
			{
				sExitCode = 1;
			}
			argPos++;
			continue;
		}

		if (strcasecmp(argv[argPos], "--readide64setup") == 0)
		{
			argPos++;
			if (!Ide64ReadSetup(argv[argPos]))
			{
				sExitCode = 1;
			}
			argPos++;
			continue;
		}

		// --showide64setup [setup file]: the setup by name, from the file or, without a file name (the next argument is
		// missing or an option), read from the IDE64
		if (strcasecmp(argv[argPos], "--showide64setup") == 0)
		{
			argPos++;
			const char* filename = nullptr;
			if (argPos < argc && argv[argPos][0] != '-')
			{
				filename = argv[argPos++];
			}
			if (!Ide64ShowSetupByName(filename))
			{
				sExitCode = 1;
			}
			continue;
		}

		if (strcasecmp(argv[argPos], "--setide64clock") == 0)
		{
			argPos++;
			if (!Ide64SetClock(argv[argPos]))
			{
				sExitCode = 1;
			}
			argPos++;
			continue;
		}

		if (strcasecmp(argv[argPos], "--writeide64setup") == 0)
		{
			argPos++;
			if (!Ide64WriteSetup(argv[argPos]))
			{
				sExitCode = 1;
			}
			argPos++;
			continue;
		}

		// The PGM jumper must be set when PiCartTool resets the IDE64 (at the start of this option) and removed before
		// the flash can be seen, so it waits for the button. --ide64nowait leaves this out (the jumper is handled otherwise).
		if (strcasecmp(argv[argPos], "--rrdotclock") == 0)
		{
			argPos++;
			sRrDotClocks = std::stoi(argv[argPos], nullptr, 0);
			argPos++;
			continue;
		}

		if (strcasecmp(argv[argPos], "--proberr") == 0)
		{
			argPos++;
			if (!RrProbe())
			{
				sExitCode = 1;
			}
			continue;
		}

		if (strcasecmp(argv[argPos], "--rrnetid") == 0)
		{
			argPos++;
			if (!RrNetID())
			{
				sExitCode = 1;
			}
			continue;
		}

		if (strcasecmp(argv[argPos], "--rrid") == 0)
		{
			argPos++;
			if (!RrID())
			{
				sExitCode = 1;
			}
			continue;
		}

		if (strcasecmp(argv[argPos], "--readrr") == 0)
		{
			argPos++;
			if (!RrRead(argv[argPos]))
			{
				sExitCode = 1;
			}
			argPos++;
			continue;
		}

		if (strcasecmp(argv[argPos], "--readrrnet") == 0)
		{
			argPos++;
			if (!RrNetRead(argv[argPos]))
			{
				sExitCode = 1;
			}
			argPos++;
			continue;
		}

		// --writerr <file> [upper|lower]
		if (strcasecmp(argv[argPos], "--writerr") == 0)
		{
			argPos++;
			const char* file = argv[argPos++];
			const char* which = nullptr;
			if (argPos < argc && (strcasecmp(argv[argPos], "upper") == 0 || strcasecmp(argv[argPos], "lower") == 0))
			{
				which = argv[argPos++];
			}
			if (!RrWriteImage(file, which))
			{
				sExitCode = 1;
			}
			continue;
		}

		// --setrrnetmac <mac> [ip]
		if (strcasecmp(argv[argPos], "--setrrnetmac") == 0)
		{
			argPos++;
			const char* mac = argv[argPos++];
			const char* ip = nullptr;
			if (argPos < argc && argv[argPos][0] != '-' && strchr(argv[argPos], '.'))
			{
				ip = argv[argPos++];
			}
			if (!RrNetSetMac(mac, ip))
			{
				sExitCode = 1;
			}
			continue;
		}

		// --writerrnet <file> [filemac | <MAC>]
		if (strcasecmp(argv[argPos], "--writerrnet") == 0)
		{
			argPos++;
			const char* file = argv[argPos++];
			bool fileMac = argPos < argc && strcasecmp(argv[argPos], "filemac") == 0;
			const char* mac = nullptr;
			if (fileMac)
			{
				argPos++;
			}
			else if (argPos < argc && argv[argPos][0] != '-' && strchr(argv[argPos], ':'))
			{
				mac = argv[argPos++];
			}
			if (!RrNetWriteRom(file, fileMac, mac))
			{
				sExitCode = 1;
			}
			continue;
		}

		// --swapide64 [backup]: swaps the two IDEDOS halves of a 128 KB flash, after saving it. Without a file name (the
		// next argument is missing or an option) the backup is ide64_backup_<date>_<time>.bin in the current directory.
		// The PGM jumper as with --writeide64, --swapide64nowait does not wait for the button.
		if (strcasecmp(argv[argPos], "--swapide64") == 0 || strcasecmp(argv[argPos], "--swapide64nowait") == 0)
		{
			bool wait = strcasecmp(argv[argPos], "--swapide64") == 0;
			argPos++;
			std::string backup;
			if (argPos < argc && argv[argPos][0] != '-')
			{
				backup = argv[argPos++];
			}
			else
			{
				char name[64];
				time_t now = time(nullptr);
				strftime(name, sizeof(name), "ide64_backup_%Y%m%d_%H%M%S.bin", localtime(&now));
				backup = name;
			}
			if (!Ide64Swap(backup.c_str(), wait))
			{
				sExitCode = 1;
			}
			continue;
		}

		if (strcasecmp(argv[argPos], "--writeide64") == 0 || strcasecmp(argv[argPos], "--writeide64nowait") == 0)
		{
			bool wait = strcasecmp(argv[argPos], "--writeide64") == 0;
			argPos++;
			if (!Ide64Write(argv[argPos], wait))
			{
				sExitCode = 1;
			}
			argPos++;
			continue;
		}

		if (strcasecmp(argv[argPos], "--detect") == 0)
		{
			argPos++;
			Detect();
			continue;
		}

		// --detectset: --detect, then the options of the flash cartridge type found and the slot list of the slots that
		// hold one, so "--detectset --erase --write game.bin" is enough. Every write goes to all programmer slots, so
		// all cartridges must be of the same type; otherwise, or with no flash cartridge, it stops (exit code 1).
		if (strcasecmp(argv[argPos], "--detectset") == 0)
		{
			argPos++;
			Detect();
			std::string type, slots, others;
			bool mixed = false;
			for (int slot = 0; slot < kDetectMaxProgrammerSlots; slot++)
			{
				const std::string& detected = sDetected[slot];
				if (detected.empty())
				{
					continue;
				}
				if (detected == "other")
				{
					others += (others.empty() ? "" : ", ") + std::to_string(slot + 1);
					continue;
				}
				mixed = mixed || (!type.empty() && type != detected);
				type = type.empty() ? detected : type;
				slots += (slots.empty() ? "" : ",") + std::to_string(slot + 1);
			}
			if (!others.empty() || mixed || type.empty())
			{
				printf("--detectset: %s, nothing is set\n", !others.empty() ? ("programmer slot " + others + " holds a cartridge whose flash options are not known (see above)").c_str() :
					mixed ? "the programmer slots hold cartridges of different types, but every write goes to all slots" : "no cartridge found");
				sExitCode = 1;
				break;
			}
			// The options as the scripts of the cartridge types use them, all of them set (also the defaults)
			std::string options;
			flashWriteCommandIsHiROM = true;
			flashWriteToggleDotClockIterations = 0;
			RegisterDelayMicroSeconds = 0;
			flashWriteCommandExtraClocking = false;
			flashChipType = M29F160;
			flashCommandsReversed = false;
			flashUnlockBypass = false;
			readDelayMicroSeconds = 0;
			latchPulseWrites = 16;
			if (type == "Megabyter")
			{
				// The faster values of the scripts (--cfwdci 2 --crdms 0, the unlock bypass); --latchpulse 8: the
				// Megabyter reads right from 4 on
				flashWriteCommandIsHiROM = false;
				flashWriteToggleDotClockIterations = 2;
				flashWriteCommandExtraClocking = true;
				flashUnlockBypass = true;
				latchPulseWrites = 8;
				options = "--cfwcl --cfwdci 2 --crdms 0 --cfwec --cfub --latchpulse 8";
			}
			else if (type == "Gmod2")
			{
				flashWriteCommandExtraClocking = true;
				flashChipType = M29F040;
				latchPulseWrites = 8;
				options = "--cfwec --cfct 1 --latchpulse 8";
			}
			else if (type == "Gmod2 DIY")
			{
				flashWriteCommandExtraClocking = true;
				flashChipType = M29F040;
				flashCommandsReversed = true;
				readDelayMicroSeconds = 2;
				options = "--cfwec --cfct 1 --cfrev --cfrdd 2";
			}
			else if (type == "C64MegaCart")
			{
				options = "(the defaults: --cfwch --cfwdci 0 --crdms 0 --cfwnec)";
			}
			else
			{
				options = "(no flash options: the " + type + " has options of its own, --erase and --write are not for it)";
			}
			SetSlotList(slots.c_str());
			theActiveSlot = slots[0] - '1';
			printf("--detectset: %s in programmer slot%s %s: --slotlist %s %s\n", type.c_str(), slots.size() > 1 ? "s" : "", slots.c_str(), slots.c_str(), options.c_str());
			continue;
		}

		if (strcasecmp(argv[argPos], "--probe") == 0)
		{
			argPos++;
			Probe();
			continue;
		}

		if (strcasecmp(argv[argPos], "--readef3slot") == 0)
		{
			argPos++;
			int slot = std::stoi(argv[argPos], nullptr, 0);
			argPos++;
			const char* filename = argv[argPos];
			argPos++;

			if (slot < 1 || slot > 7)
			{
				printf("Slot %d cannot be read as .crt, only slots 1 to 7\n", slot);
				continue;
			}
			EF3ReadSlot(slot, filename);

			continue;
		}

		if (strcasecmp(argv[argPos], "--readef3kernal") == 0 || strcasecmp(argv[argPos], "--readef3freezer") == 0 ||
			strcasecmp(argv[argPos], "--writeef3kernal") == 0 || strcasecmp(argv[argPos], "--writeef3freezer") == 0)
		{
			const char* option = argv[argPos];
			argPos++;
			int number = std::stoi(argv[argPos], nullptr, 0);
			argPos++;
			const char* filename = argv[argPos];
			argPos++;

			EF3Area area;
			if (!EF3GetArea(strstr(option, "kernal") != nullptr, number, area))
			{
				continue;
			}
			if (strncasecmp(option, "--read", 6) == 0)
			{
				EF3ReadArea(area, filename);
			}
			else
			{
				EF3WriteArea(area, filename);
			}

			continue;
		}

		if (strcasecmp(argv[argPos], "--readef3") == 0 || strcasecmp(argv[argPos], "-ref3") == 0)
		{
			argPos++;
			const char* filename = argv[argPos];
			argPos++;

			static unsigned char image[kEF3ImageSize];
			if (EF3ReadImage(image))
			{
				WriteFile(filename, image, kEF3ImageSize);
			}

			continue;
		}

		if (strcasecmp(argv[argPos], "--dumpef3") == 0)
		{
			argPos++;
			std::string folder = argv[argPos];
			argPos++;

			static unsigned char image[kEF3ImageSize];
			mkdir(folder.c_str(), 0755);
			if (EF3ReadImage(image) && WriteFile(folder + "/ef3.bin", image, kEF3ImageSize))
			{
				printf("%s/ef3.bin: whole EasyFlash 3\n", folder.c_str());
				EF3Extract(image, folder);
			}

			continue;
		}

		if (strcasecmp(argv[argPos], "--extractef3") == 0)
		{
			argPos++;
			const char* filename = argv[argPos];
			argPos++;
			std::string folder = argv[argPos];
			argPos++;

			static unsigned char image[kEF3ImageSize];
			fp = fopen(filename, "rb");
			if (!fp)
			{
				printf("Cannot open %s\n", filename);
				continue;
			}
			size_t numBytes = fread(image, 1, kEF3ImageSize, fp);
			bool tooLong = fgetc(fp) != EOF;
			fclose(fp);
			if (numBytes != (size_t)kEF3ImageSize || tooLong)
			{
				printf("%s has %d bytes, expected %d\n", filename, (int)numBytes, kEF3ImageSize);
				continue;
			}
			EF3Extract(image, folder);

			continue;
		}

		// --poweron and --run keep the power of the cartridges on (switched on above, the reset is released), for
		// cartridges that are updated over USB and get their power only from the slot: TeensyROM, Kung Fu Flash
		if (strcasecmp(argv[argPos], "--poweron") == 0)
		{
			argPos++;
			if (argPos >= argc)
			{
				printf("--poweron needs the number of seconds\n");
				sExitCode = 1;
				break;
			}
			int seconds = std::stoi(argv[argPos], nullptr, 0);
			argPos++;
			printf("Power on for %d seconds\n", seconds);
			fflush(stdout);
			for (int i = 0; i < seconds * 10; i++)
			{
				delay(100);
			}
			printf("Power on done\n");
			continue;
		}

		if (strcasecmp(argv[argPos], "--run") == 0)
		{
			argPos++;
			if (argPos >= argc)
			{
				printf("--run needs a command\n");
				sExitCode = 1;
				break;
			}
			const char* command = argv[argPos];
			argPos++;
			// A long command (a script of several lines) only with the start of its first line
			std::string shown = command;
			size_t newline = shown.find('\n');
			if (newline != std::string::npos || shown.size() > 200)
			{
				shown = shown.substr(0, std::min<size_t>(newline, 200)) + " ...";
			}
			printf("Running with the power on: %s\n", shown.c_str());
			// A firmware update of a TeensyROM: its bootloader only starts with the program button of the Teensy, the
			// soft reboot (-s) of teensy_loader_cli does not reach it
			bool teensy = strstr(command, "teensy_loader_cli") != NULL;
			if (teensy)
			{
				if (!TeensyUdevRuleInstalled())
				{
					printf("Note: the udev rule of PJRC is missing (https://www.pjrc.com/teensy/00-teensy.rules as /etc/udev/rules.d/00-teensy.rules)\n");
				}
				if (strstr(command, " -w") == NULL)
				{
					printf("Note: without -w teensy_loader_cli does not wait for the bootloader, the button can only be pressed after the power is on\n");
				}
				printf("Teensy: press the white program button on the Teensy module now (TeensyROM in a case: through the small hole of the case).\n");
				printf("Its bootloader starts with it, teensy_loader_cli -w waits for it and writes the file in about 20 s. Leave the power on until it ends.\n");
			}
			fflush(stdout);
			int status = system(command);
			if (status == -1 || !WIFEXITED(status))
			{
				printf("The command could not be run or was stopped\n");
				sExitCode = 1;
			}
			else if (WEXITSTATUS(status) != 0)
			{
				printf("The command exited with %d\n", WEXITSTATUS(status));
				if (teensy)
				{
					printf("If teensy_loader_cli said \"error writing to Teensy\": use teensy_loader_cli 2.3 or newer, 2.2 gives up while the Teensy 4.1 erases.\n");
					printf("If lsusb shows no Teensy any more after a failed write (its red LED blinks), switch the Pi off and on before the next try: the USB port of a Pi Zero can hang then.\n");
				}
				sExitCode = 1;
			}
			else
			{
				printf("The command exited with 0\n");
			}
			continue;
		}


		if (strcasecmp(argv[argPos], "--dump") == 0 || strcasecmp(argv[argPos], "-d") == 0)
		{
			argPos++;
			int address = std::stoi(argv[argPos], nullptr, 0);
			argPos++;
			int numBytes = std::stoi(argv[argPos], nullptr, 0);
			argPos++;
			InterfaceControl::SetLED2();
			InterfaceControl::UpdateLatch();

			int maxDelayNeeded = 0;
			for (int slot : UsedSlots())
			{
				printf("Dumping slot %d\n", slot + 1);
				InterfaceControl::SetActiveSlot(slot);

				for (int bytes = 0; bytes < numBytes; bytes++)
				{
					int bank = (address + bytes) / sizeof(bankData);
					SetDataIO1(0, bank);
					SetDataIO2(bank >> 8);

					DataLatchOut::SetAddress(address + bytes);
					C64Control::ClearFlashWrite();
					C64Control::ClearDataLatchOut();

					// Tries two reads without any delay, then progressively increases the delay until we get two reads that are the same
					int gotPrevious = -1;
					int gotNow = -2;
					int progressiveDelay = 0;
					while (gotPrevious != gotNow)
					{
						gotPrevious = gotNow;

						C64Control::SetLowROM();
						C64Control::UpdateLatch();
						if (readDelayMicroSeconds > 0)
						{
							delayMicroseconds(readDelayMicroSeconds);
						}
						if (progressiveDelay >= 2)
						{
							delayMicroseconds(progressiveDelay / 2);
							maxDelayNeeded = std::max(maxDelayNeeded, progressiveDelay / 2);
						}
						gotNow = (unsigned char)GetInputByte();
						C64Control::ClearLowROM();
						C64Control::UpdateLatch();
						progressiveDelay++;
					}

					printf(" %02x ", gotNow);
					fflush(stdout);
				}
				printf("\n");
			}

			printf("maxDelayNeeded = %d\n", maxDelayNeeded);

			InterfaceControl::ClearLED2();
			InterfaceControl::UpdateLatch();

			continue;
		}

		if (strcasecmp(argv[argPos], "--dumpserial") == 0 || strcasecmp(argv[argPos], "-ds") == 0)
		{
			argPos++;
			int address = std::stoi(argv[argPos], nullptr, 0);
			argPos++;
			int numBytes = std::stoi(argv[argPos], nullptr, 0);
			argPos++;
			InterfaceControl::SetLED2();
			InterfaceControl::UpdateLatch();

			for (int slot : UsedSlots())
			{
				printf("Dumping serial slot %d\n", slot + 1);
				InterfaceControl::SetActiveSlot(slot);

				SerialEEPROM_Init();

				// https://www.st.com/resource/en/datasheet/m93c76-r.pdf
				/*
				Chip: m93C86
				Page 8
				Each instruction is preceded by a rising edge on Chip Select Input (S) with Serial Clock (C) being held low.
					
				A start bit, which is the first '1' read on Serial Data Input (D) during the rising edge of Serial Clock (C).
					
				Two op-code bits, read on Serial Data Input (D) during the rising edge of Serial Clock (C). (Some
				instructions also use the first two bits of the address to define the op - code)
					
				The address bits of the byte or word that is to be accessed.
				For the M93C86, the address is made up of 10 bits for the x16 organization or 11 bits for the x8 organization
				Page 9 for M93C86
				READ Read Data from Memory 1 10 A10-A0 Q7-Q0
				*/


				// Reset instruction
				SerialEEPROM_Reset();
				// Start bit
				SerialEEPROM_SendBit(1);

				// Read command
				SerialEEPROM_SendBit(1);
				SerialEEPROM_SendBit(0);

				SerialEEPROM_SendAddress(address);

				// Skip dummy bit...
				SerialEEPROM_DoClock();

				for (int i = 0; i < numBytes; i++)
				{
					int byte = SerialEEPROM_ReadByte();
					printf("%02x ", byte);
					fflush(stdout);
				}

				printf("\n");
			}

			InterfaceControl::ClearLED2();
			InterfaceControl::UpdateLatch();

			continue;
		}

		if (strcasecmp(argv[argPos], "--readserial") == 0 || strcasecmp(argv[argPos], "-rs") == 0)
		{
			argPos++;
			fp = fopen(argv[argPos], "wb");
			argPos++;
			if (fp == 0)
			{
				printf("Error writing output file\n");
				sExitCode = 1;
				continue;
			}

			InterfaceControl::SetLED2();
			InterfaceControl::UpdateLatch();

			printf("Reading serial\n");

			SerialEEPROM_Init();

			// Reset instruction
			SerialEEPROM_Reset();
			// Start bit
			SerialEEPROM_SendBit(1);

			// Read command
			SerialEEPROM_SendBit(1);
			SerialEEPROM_SendBit(0);

			SerialEEPROM_SendAddress(0);

			// Skip dummy bit...
			SerialEEPROM_DoClock();

			for (int i = 0; i < (1<<kSerialEEPROM_AddressBits); i++)
			{
				if ((i & 0xff) == 0)
				{
					printf(".");
					fflush(stdout);
				}

				int byte = SerialEEPROM_ReadByte();
				fputc(byte, fp);
				byte = SerialEEPROM_ReadByte();
				fputc(byte, fp);
			}

			fclose(fp);
			printf("\nDone reading serial\n");

			InterfaceControl::ClearLED2();
			InterfaceControl::UpdateLatch();

			continue;
		}

		if (strcasecmp(argv[argPos], "--writebyte") == 0 || strcasecmp(argv[argPos], "-wb") == 0)
		{
			argPos++;
			int address = std::stoi(argv[argPos], nullptr, 0);
			argPos++;
			int byte = std::stoi(argv[argPos], nullptr, 0);
			argPos++;
			InterfaceControl::SetLED2();
			InterfaceControl::UpdateLatch();

			printf("Writing single byte $%x at $%x...\n" , byte , address);
			int maxDelayNeeded = 0;

			int bank = address / sizeof(bankData);
			SetDataIO1(0, bank);
			SetDataIO2(bank >> 8);

			SendChipCommandProgram();

			DataLatchOut::SetAddress(address);
			DataLatchOut::SetData(byte);

			PerformCartridgeWriteCycle();

			C64Control::SetRead();
			C64Control::ClearLowROM();
			C64Control::ClearHighROM();
			C64Control::UpdateLatch();

			for (int slot : UsedSlots())
			{
				InterfaceControl::SetActiveSlot(slot);

				// Tries two reads without any delay, then progressively increases the delay until we get two reads that are the same
				int gotPrevious = -1;
				int gotNow = -2;
				int progressiveDelay = 0;
				while ((gotPrevious != gotNow) && (gotNow != byte))
				{
					gotPrevious = gotNow;

					C64Control::SetLowROM();
					C64Control::UpdateLatch();
					if (readDelayMicroSeconds > 0)
					{
						delayMicroseconds(readDelayMicroSeconds);
					}
					if (progressiveDelay >= 2)
					{
						delayMicroseconds(progressiveDelay / 2);
						maxDelayNeeded = std::max(maxDelayNeeded, progressiveDelay / 2);
					}
					if (progressiveDelay > 20)
					{
						printf("Error the read delay is too long, perhaps the flash write is failing...\n");
						break;
					}
					gotNow = (unsigned char)GetInputByte();
					C64Control::ClearLowROM();
					C64Control::UpdateLatch();
					progressiveDelay++;
				}

				InterfaceControl::SetActiveSlot(theActiveSlot);
			}

			printf("\n");
			printf("maxDelayNeeded = %d\n", maxDelayNeeded);

			InterfaceControl::ClearLED2();
			InterfaceControl::UpdateLatch();

			continue;
		}

		if (strcasecmp(argv[argPos], "--eraseserial") == 0 || strcasecmp(argv[argPos], "-es") == 0)
		{
			bool gotError = false;
			argPos++;

			InterfaceControl::SetLED2();
			InterfaceControl::UpdateLatch();

			InterfaceControl::SetActiveSlot(theActiveSlot);
			InterfaceControl::UpdateLatch();

			SerialEEPROM_Init();

			SerialEEPROM_SendWriteEnable();

			// Reset instruction
			SerialEEPROM_Reset();
			// Start bit
			SerialEEPROM_SendBit(1);

			// Erase command
			SerialEEPROM_SendBit(0);
			SerialEEPROM_SendBit(0);

			// Send expected address...
			SerialEEPROM_SendBit(1);
			SerialEEPROM_SendBit(0);
			for (int i = 0; i < kSerialEEPROM_AddressBits - 2; i++)
			{
				SerialEEPROM_SendBit(0);
			}

			SerialEEPROM_WaitForReadyAllslots(gotError);

			printf("\n");

			InterfaceControl::ClearLED2();
			InterfaceControl::UpdateLatch();

			continue;
		}


		if (strcasecmp(argv[argPos], "--writeserial") == 0 || strcasecmp(argv[argPos], "-ws") == 0)
		{
			bool gotError = false;
			argPos++;

			InterfaceControl::SetLED1();
			InterfaceControl::UpdateLatch();

			printf("Writing serial...\n");

			// Write some data to the flash, using the program command sequence
			fp = fopen(argv[argPos], "rb");
			argPos++;
			if (fp == 0)
			{
				printf("Error reading input file\n");
				sExitCode = 1;
				continue;
			}

			// An odd number of bytes: the last word gets $ff as its second byte, not what the buffer held before
			memset(bankData, 0xff, sizeof(bankData));
			size_t numBytes = fread(bankData, sizeof(bankData[0]), sizeof(bankData), fp);
			fclose(fp);

			if (numBytes == 0)
			{
				printf("The input file is empty\n");
				sExitCode = 1;
				continue;
			}

			printf("Got bytes %d\n", numBytes);

			InterfaceControl::SetActiveSlot(theActiveSlot);
			InterfaceControl::UpdateLatch();

			SerialEEPROM_Init();

			SerialEEPROM_SendWriteEnable();

			for (int address = 0; address < (int)numBytes; address += 2)
			{
				if ((address & 0xff) == 0)
				{
					printf(".");
					fflush(stdout);
				}

				// Reset instruction
				SerialEEPROM_Reset();
				// Start bit
				SerialEEPROM_SendBit(1);

				// Write command
				SerialEEPROM_SendBit(0);
				SerialEEPROM_SendBit(1);

				SerialEEPROM_SendAddress(address >> 1);

				SerialEEPROM_SendByte(bankData[address]);
				SerialEEPROM_SendByte(bankData[address+1]);

				SerialEEPROM_WaitForReadyAllslots(gotError);

				if (gotError)
				{
					break;
				}
			}

			printf("\nWrite serial done\n");

			InterfaceControl::SetActiveSlot(theActiveSlot);
			InterfaceControl::UpdateLatch();

			InterfaceControl::ClearLED1();
			InterfaceControl::UpdateLatch();

			continue;
		}


		printf("Unknown argument: %s (PiCartTool --help shows the options)\n", argv[argPos]);
		argPos++;
	}

	// Final power off, all lines of the slots low
	PowerOffCartridges();

	auto end = std::chrono::steady_clock::now();

	// Calculate elapsed time as a double in seconds
	std::chrono::duration<double> elapsed = end - start;

	printf("Elapsed time: %f seconds\n" , elapsed.count());
	return sExitCode;
}
