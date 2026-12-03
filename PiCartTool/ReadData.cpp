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
#include "ReadData.h"

// Reads 8 KB of ROML of the bank that is set with ROML low for the whole bank: only the address changes from byte to
// byte, with one read each (as EF3ReadCurrentChip() does). For --verify, whose image shows a wrong read; --read keeps
// its two reads of every byte with ROML switched each time, for slow ROMs.
// Megabyter and Gmod2 on a Pi Zero 2W: 0.68 s per MB instead of 2.15 s, the same data in all 5 slots, also with the
// wait of GetInputByte() shortened by 4 of its 5 timer ticks.
void ReadBankRomlLow(unsigned char* data)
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
		data[address] = (unsigned char)GetInputByte();
	}
	C64Control::ClearLowROM();
	C64Control::UpdateLatch();
}

// One byte of ROML as --read reads it: ROML on and off for every read, with a growing wait, until two reads are the same
int ReadByteRomlTwice(int address)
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
