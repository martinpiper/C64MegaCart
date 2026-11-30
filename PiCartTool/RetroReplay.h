#pragma once

// Retro Replay and Nordic Replay (Individual Computers): --proberr, --rrdotclock, --rrid, --readrr, --writerr
// Retro Replay (Individual Computers), after Inside_Replay.txt (wiki.icomp.de), VICE retroreplay.c and the
// FlashUtility 3.8y of https://gitlab.icomp.de/c64-dev/replay (Flasher.src).
// 128 KB AMD 29F010 in two halves of 64 KB (8 banks of 8 KB each). The bank jumper selects the half that starts: open
// the upper half ("bank 1" of the FlashUtility), set the lower half ("bank 2"). The flash can only be written with the
// flash jumper set; then the cartridge starts with $de00 = $02 (off), $de00 bits 0-1 only map ROML, and with the bank
// jumper set as well, $de01 bit 5 selects the half (0 upper, 1 lower). $de00/$de01 read: bit 0 flash jumper, bits 3/4/7
// the bank. Flash commands as in the FlashUtility: $aa to $9555 in bank 2 ($5555 of the chip), $55 to $8aaa in bank 1
// ($2aaa), the command to $9555 in bank 2; the bank is set with $de01 between the writes. Sectors of 16 KB.
// The MACH logic makes every write cycle three dot clock cycles long. The programmer has no dot clock, so every write
// pulses the dot clock line (the flash write bit of the C64 control latch) during a C64 like write cycle: --rrdotclock
// sets how often (default 8, as many as one C64 cycle has; 0: none).
extern int sRrDotClocks;
void RrWrite(int address, int value, void (*select)(void), void (*deselect)(void));
void RrWriteIO1(int reg, int value);
void RrWriteROML(int address, int value);
int RrStatus(void);
int RrReadROML(int address);
void RrReset(void);
// The $de01 value of a bank (0-7) in a half, as bank1tab/bank2tab of the FlashUtility (bit 0 is set there as well)
int RrBankValue(int bank, bool lower);
void RrCommand(int command);
void RrReadReset(void);
// Every write goes to all programmer slots: the others must be empty, or read the same as the active slot
bool RrCheckOtherSlots(void);
// Writes the bank bits to $de01 and $de00 and checks them in the status register (bits 3/4/7, bit 0 is the flash
// jumper). True when the Retro Replay took both writes.
bool RrRegistersAnswer(int& status);
// --proberr: which way of writing the registers the Retro Replay takes. Only the bank bits of $de00/$de01 are written
// and read back, the flash is not touched. Ends with a reset.
bool RrProbe(void);
// Reset, check the registers, with the flash jumper: $de00 = $03 (8K, ROML), the read/reset command
bool RrPrepare(bool needFlashJumper, int& status);
void RrLeave(bool flashJumper);
// One half (64 KB) through ROML. With the flash jumper the half is selected with $de01 bit 5 (needs the bank jumper),
// without it the half that starts is read with the bank bits of $de00.
void RrReadHalf(bool flashJumper, bool lower, unsigned char* data);
// Reads a half until two reads in a row are the same (at most 5 reads)
bool RrReadHalfStable(bool flashJumper, bool lower, std::vector<unsigned char>& data);
// The name of the ROM in a half: the longest printable text around a known name (for example "CYBERPUNX RETRO REPLAY
// 64KB - 3.8B"), or empty/unknown content
std::string RrRomName(const std::vector<unsigned char>& half);
// An RR-Net on the clock port of the Retro Replay: $de01 bit 0 turns the clock port on, the CS8900A is in $de02-$de0f
// (product ID $630e at PacketPage $0000, the revision at $0002); on an RR-Net MK3 $de0c-$de0f read MAC_LO, MAC_HI and
// two check bytes (lo ^ hi ^ $55, (check0 + lo + hi) ^ $aa). The reads need dot clock pulses. False without a CS8900A.
bool RrReadClockPort(int de01, int& id, int& revision, unsigned char mac[4], bool& valid);
void RrShowClockPort(int de01);
// --rrid: the jumpers, the flash ID (with the flash jumper) and what is in the halves
bool RrID(void);
// --readrr <file>: with both jumpers the whole flash (128 KB, the upper half first as in VICE), without the flash
// jumper the half that starts (64 KB)
bool RrRead(const char* filename);
bool RrLoadImage(const char* filename, std::vector<unsigned char>& image);
// Waits until a byte of the flash reads the expected value (data polling), false after the timeout
bool RrWaitFor(int offset, int value, int timeoutMilliseconds);
// Writes one sector (16 KB, banks 2n and 2n+1) of a half, as the FlashUtility does: erase only when a bit must go from
// 0 to 1 (sector erase, $30 to $8000 of the sector), byte program with data polling, the sector compared 3 times, up
// to 5 attempts. The sector is left out when it is already the same.
bool RrWriteSector(bool lower, int sector, const unsigned char* data, bool& written);
// --writerr <file> [upper|lower]: an image of one half (8-64 KB, from bank 0 on) into the given half (default: the
// upper half, which starts with the bank jumper open), or 128 KB into both halves (the upper half first in the file, as
// --readrr writes it). Needs the flash jumper and the bank jumper.
bool RrWriteImage(const char* filename, const char* which);
