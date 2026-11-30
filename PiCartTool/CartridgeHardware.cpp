// Page numbers reference "For M29F160FT55N3E2 - M29FxxFT_FB-2999423.pdf"
#include <stdio.h>
#include <wiringPi.h>
#include "Hardware.h"
#include "CartridgePort.h"
#include "CartridgeHardware.h"
#include "ProgrammerHardware.h"

// Some cartridges need a slightly longer delay for accurate writes
int RegisterDelayMicroSeconds = 0;
// Some cartridges need extra clocking of output signals to simulate slightly staggered bus signals from the C64.
// This is slower but more accurate.
bool flashWriteCommandExtraClocking = false;

FlashChipType flashChipType = M29F160;

bool flashCommandsReversed = false;
bool flashUnlockBypass = false;
int readDelayMicroSeconds = 0;

int ReverseBits(int value)
{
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

void ResetCartridge(void)
{
	// Reset the cartridge before any operations
	printf("Before reset\n");
	ShowCartridgeState();
	InterfaceControl::SetReset();
	InterfaceControl::UpdateLatch();
	printf("During reset\n");
	ShowCartridgeState();
	InterfaceControl::ClearReset();
	InterfaceControl::UpdateLatch();
	printf("After reset\n");
	ShowCartridgeState();
	ClearCartridgeIO();
	printf("After IO clear\n");
	ShowCartridgeState();
}

void ClearCartridgeIO(void)
{
	// Clear any cartridge IO, to common values
	for (int i = 0; i < 256; i++)
	{
		SetDataIO1(i, 0);
		SetDataIO2(i, 0);
	}
}

void SendChipCommand(int address, int data)
{
	if (flashCommandsReversed)
	{
		data = ReverseBits(data);
	}
	DataLatchOut::SetAddress(address);
	DataLatchOut::SetData(data);

	if (flashWriteCommandExtraClocking)
	{
		C64Control::SetDataLatchOut();
		C64Control::UpdateLatch();
		C64Control::SetWrite();
		C64Control::UpdateLatch();
		C64Control::SetFlashWrite();
		C64Control::UpdateLatch();
		C64Control::ToggleDotClock();
		safeDelayMicroseconds(RegisterDelayMicroSeconds);
		C64Control::ClearFlashWrite();
		C64Control::UpdateLatch();
		C64Control::SetRead();
		C64Control::UpdateLatch();
		C64Control::ToggleDotClock();
		// Will clear flash write a little before the data output, this might generate a momentary logic contention state
			// TODO: See if both the write and the latch out can be cleared at the same time
		C64Control::ClearDataLatchOut();
		C64Control::UpdateLatch();
	}
	else
	{
		C64Control::SetDataLatchOut();
		C64Control::SetFlashWrite();
		C64Control::UpdateLatch();
		C64Control::ToggleDotClock();
		safeDelayMicroseconds(RegisterDelayMicroSeconds);
		C64Control::ClearFlashWrite();
		C64Control::ToggleDotClock();

		//	C64Control::UpdateLatch();
			// Will clear flash write a little before the data output, this might generate a momentary logic contention state
			// TODO: See if both the write and the latch out can be cleared at the same time
		C64Control::ClearDataLatchOut();
		C64Control::UpdateLatch();
		C64Control::ToggleDotClock();
	}
}


void SendChipCommandErase(void)
{
	// Write some data to the flash, using the erase command sequence
	switch (flashChipType)
	{
	case M29F160:
		SendChipCommand(0xaaa, 0xaa);
		SendChipCommand(0x555, 0x55);
		SendChipCommand(0xaaa, 0x80);
		SendChipCommand(0xaaa, 0xaa);
		SendChipCommand(0x555, 0x55);
		SendChipCommand(0xaaa, 0x10);
		break;

	case M29F040:
		SendChipCommand(0x555, 0xaa);
		SendChipCommand(0x2aa, 0x55);
		SendChipCommand(0x555, 0x80);
		SendChipCommand(0x555, 0xaa);
		SendChipCommand(0x2aa, 0x55);
		SendChipCommand(0x555, 0x10);
		break;
	}
}

void SendChipCommandBlockErase(void)
{
	// Block erase commands
	// The actual block (sector in some datasheets) to erase usually comes from the bank register(s), from the upper address bits
	switch (flashChipType)
	{
	case M29F160:
		SendChipCommand(0xaaa, 0xaa);
		SendChipCommand(0x555, 0x55);
		SendChipCommand(0xaaa, 0x80);
		SendChipCommand(0xaaa, 0xaa);
		SendChipCommand(0x555, 0x55);
		SendChipCommand(0xba, 0x30);
		break;
	case M29F040:
		SendChipCommand(0x555, 0xaa);
		SendChipCommand(0x2aa, 0x55);
		SendChipCommand(0x555, 0x80);
		SendChipCommand(0x555, 0xaa);
		SendChipCommand(0x2aa, 0x55);
		SendChipCommand(0xba, 0x30);
		break;
	}
}

void SendChipCommandProgram(void)
{
	switch (flashChipType)
	{
	case M29F160:
		SendChipCommand(0xaaa, 0xaa);
		SendChipCommand(0x555, 0x55);
		SendChipCommand(0xaaa, 0xa0);
		break;
	case M29F040:
		SendChipCommand(0x555, 0xaa);
		SendChipCommand(0x2aa, 0x55);
		SendChipCommand(0x555, 0xa0);
		break;
	}
}

void SendChipCommandUnlockBypass(void)
{
	switch (flashChipType)
	{
	case M29F160:
		SendChipCommand(0xaaa, 0xaa);
		SendChipCommand(0x555, 0x55);
		SendChipCommand(0xaaa, 0x20);
		break;
	case M29F040:
		SendChipCommand(0x555, 0xaa);
		SendChipCommand(0x2aa, 0x55);
		SendChipCommand(0x555, 0x20);
		break;
	}
}

// Back to read mode, the addresses do not matter
void SendChipCommandUnlockBypassReset(void)
{
	SendChipCommand(0, 0x90);
	SendChipCommand(0, 0x00);
}

void PerformCartridgeWriteCycle(void)
{
	if (flashWriteCommandExtraClocking)
	{
		C64Control::SetDataLatchOut();
		C64Control::UpdateLatch();
		C64Control::SetWrite();
		C64Control::UpdateLatch();
		C64Control::SetFlashWrite();
		C64Control::UpdateLatch();
		C64Control::ToggleDotClock();
		safeDelayMicroseconds(RegisterDelayMicroSeconds);
		C64Control::ClearFlashWrite();
		C64Control::UpdateLatch();
		C64Control::SetRead();
		C64Control::UpdateLatch();
		C64Control::ToggleDotClock();
		// The flash write and the data output are off now; a second latch update with the same value came here
		C64Control::ClearDataLatchOut();
		C64Control::UpdateLatch();
	}
	else
	{
		// Page 37: During Program operations the Data Polling Bit outputs the complement of the bit being programmed to DQ7.
		C64Control::SetDataLatchOut();
		C64Control::SetFlashWrite();
		C64Control::UpdateLatch();
		delayMicroseconds(1);
		C64Control::ClearFlashWrite();
		//			C64Control::UpdateLatch();
		C64Control::ClearDataLatchOut();
		C64Control::UpdateLatch();
	}
}

// Waits until the status register of the selected slot (ROML at the address on the bus) reads waitFor, $ff after an
// erase. It polls every 5 ms and returns with the first read that fits. Before, it polled every 251 ms and waited
// 250 ms after the last poll as well: with 5 slots a chip erase took 1.0 to 1.3 s longer than the chips needed
// (5 Megabyters 7.3 s instead of 6.0 s, 5 Gmod2 5.0 s instead of 4.0 s). The status is printed for the first poll,
// then every 250 ms and at the end. After 4 minutes it gives up (the chip erase of the M29F160 takes up to 120 s):
// an empty or dead slot made it wait for ever.
bool WaitForStatusRegisterEqual(int waitFor)
{
	const int kPollMilliseconds = 5;
	const int kPollsPerPrint = 250 / kPollMilliseconds;
	const int kTimeoutSeconds = 240;
	const int kMaxPolls = kTimeoutSeconds * 1000 / kPollMilliseconds;
	int statusRegister = 0;
	for (int iterations = 0; iterations < kMaxPolls; iterations++)
	{
		C64Control::SetLowROM();
		C64Control::UpdateLatch();
		delay(1);	// Certainly more than the 20ns for a bus read
		statusRegister = GetInputByte();
		int ryby = digitalRead(27);
		C64Control::ClearLowROM();
		C64Control::UpdateLatch();
		bool done = statusRegister == waitFor;
		if (done || iterations % kPollsPerPrint == 0)
		{
			printf("statusRegister $%x RYBY %d iterations %d\n", statusRegister, ryby, iterations);
		}
		if (done)
		{
			return true;
		}
		delay(kPollMilliseconds - 1);
	}
	printf("The status register is still $%x after %d seconds\n", statusRegister, kTimeoutSeconds);
	return false;
}


// Can be configurable later on...
int kSerialEEPROM_DataOut = 0b10000000;
int kSerialEEPROM_ChipSelect = 0b01000000;
int kSerialEEPROM_Clock = 0b00100000;
int kSerialEEPROM_DataIn = 0b00010000;
int kSerialEEPROM_IOAddress = 0;
int kSerialEEPROM_AddressBits = 10;
int serialState = 0;

void SerialEEPROM_Init(void)
{
	SetDataIO1(0, 0);
	SetDataIO2(0);

	C64Control::ClearHighROM();
	C64Control::ClearLowROM();

	C64Control::SetIO1();
	C64Control::UpdateLatch();
}

void SerialEEPROM_DoClock(void)
{
	SetDataIO1(kSerialEEPROM_IOAddress, serialState);
	serialState |= kSerialEEPROM_Clock;
	SetDataIO1(kSerialEEPROM_IOAddress, serialState);
	serialState &= ~kSerialEEPROM_Clock;
	// But no need to send serialState yet... Wait for the next data...
}

void SerialEEPROM_Reset(void)
{
	SetDataIO1(kSerialEEPROM_IOAddress, 0);
	serialState = kSerialEEPROM_ChipSelect;
	SetDataIO1(kSerialEEPROM_IOAddress, serialState);
}

void SerialEEPROM_SendBit(const int bit)
{
	serialState = kSerialEEPROM_ChipSelect;
	if (bit)
	{
		serialState |= kSerialEEPROM_DataIn;
	}
	SetDataIO1(kSerialEEPROM_IOAddress, serialState);
	SerialEEPROM_DoClock();
}

void SerialEEPROM_SendAddress(const int address)
{
	for (int i = kSerialEEPROM_AddressBits - 1; i >= 0; i--)
	{
		SerialEEPROM_SendBit(address & (1 << i));
	}
}

int SerialEEPROM_ReadByte(void)
{
	int theByte = 0;
	for (int i = 0; i < 8; i++)
	{
		C64Control::ClearDataLatchOut();
		C64Control::SetRead();
		C64Control::SetIO1();
		C64Control::UpdateLatch();
		int byte = GetInputByte();
		theByte <<= 1;
		if (byte & kSerialEEPROM_DataOut)
		{
			//			printf("1"); // Debug
			theByte |= 1;
		}
		else
		{
			//			printf("0"); // Debug
		}
		SerialEEPROM_DoClock();
	}
	return theByte;
}

bool SerialEEPROM_WaitForReady(void)
{
	SerialEEPROM_Reset();
	int iterations = 0;
	C64Control::ClearDataLatchOut();
	C64Control::SetRead();
	C64Control::SetIO1();
	C64Control::UpdateLatch();
	// Polls every 50us for up to 5s: the write of a word takes about 4ms, a poll every 1ms lost about 1ms per word
	while (iterations < 100000)
	{
		int byte = GetInputByte();
		//		printf("%02x ", byte);
		//		fflush(stdout);
		if ((byte & kSerialEEPROM_DataOut))
		{
			//			printf("EEPROM ready %d\n", iterations);
			return true;
		}
		delayMicroseconds(50);
		C64Control::ToggleDotClock();
		iterations++;
	}
	printf("SerialEEPROM_WaitForReady had problems\n");
	return false;
}

void SerialEEPROM_WaitForReadyAllslots(bool& gotError)
{
	for (int slot : UsedSlots())
	{
		if (gotError)
		{
			break;
		}
		InterfaceControl::SetActiveSlot(slot);

		if (!SerialEEPROM_WaitForReady())
		{
			ReportCartridgeError();
			gotError = true;
			break;
		}
	}
}

void SerialEEPROM_SendWriteEnable(void)
{
	// Reset instruction
	SerialEEPROM_Reset();
	// Start bit
	SerialEEPROM_SendBit(1);

	// Write Enable command
	SerialEEPROM_SendBit(0);
	SerialEEPROM_SendBit(0);

	// Send expected address...
	SerialEEPROM_SendBit(1);
	SerialEEPROM_SendBit(1);
	for (int i = 0; i < kSerialEEPROM_AddressBits - 2; i++)
	{
		SerialEEPROM_SendBit(0);
	}
}

void SerialEEPROM_SendByte(int byte)
{
	for (int i = 7; i >= 0; i--)
	{
		SerialEEPROM_SendBit(byte & (1 << i));
	}
}



// Bits of test code

#if 0
while (true)
{
	delay(500);

	printf("Read %d %d %d %d\n", digitalRead(24), digitalRead(25), digitalRead(26), digitalRead(27));
}
#endif

#if 0
while (true)
{
	InterfaceControl::ClearLED0();
	InterfaceControl::ClearLED1();
	InterfaceControl::ClearLED2();
	InterfaceControl::ClearRelay1();
	InterfaceControl::UpdateLatch();
	delay(1000);
	//		InterfaceControl::SetLED0();
	//		InterfaceControl::SetLED1();
	InterfaceControl::SetLED2();
	InterfaceControl::SetRelay1();
	InterfaceControl::UpdateLatch();
	delay(1000);
	C64Control::SetIO1();
	C64Control::UpdateLatch();
	C64Control::ClearIO1();
	C64Control::UpdateLatch();
	C64Control::SetIO2();
	C64Control::UpdateLatch();
	C64Control::ClearIO2();
	C64Control::UpdateLatch();
	C64Control::SetLowROM();
	C64Control::UpdateLatch();
	C64Control::ClearLowROM();
	C64Control::UpdateLatch();
	C64Control::SetHighROM();
	C64Control::UpdateLatch();
	C64Control::ClearHighROM();
	C64Control::UpdateLatch();

	printf("Read %d %d %d %d\n", digitalRead(24), digitalRead(25), digitalRead(26), digitalRead(27));
}
#endif

#if 0
InterfaceControl::SetLED0();
InterfaceControl::SetLED1();
InterfaceControl::SetLED2();
InterfaceControl::SetRelay1();
InterfaceControl::UpdateLatch();
#endif
