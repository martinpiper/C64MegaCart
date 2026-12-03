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
#include "IDE64.h"
#include "Verify.h"


// The slots of --verify and --verifyserial: the used slots of --slots or --slotlist, with one slot the active slot
std::vector<int> VerifySlots(void)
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
bool LoadVerifyFile(const char* filename, size_t size, std::vector<unsigned char>& image)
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
void PrintVerifyResult(const char* what, int slot, size_t wrong, size_t first, size_t secondReads)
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
