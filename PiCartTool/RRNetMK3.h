#pragma once

// RR-Net MK3 (Individual Computers) plugged directly into the slot: --rrnetid, --readrrnet, --writerrnet, --setrrnetmac
// A write like the C64: PHI2 rises with the select line, falls while select and data are still there
void RrNetWrite(int address, int value, void (*select)(void), void (*deselect)(void));
void RrNetWriteIO1(int reg, int value);
int RrNetReadROML(int offset);
// The product ID of the CS8900A (PacketPage $0000): $630e
int RrNetChipID(void);
// The ROM is on when it pulls _EXROM (8K, as VICE has it) or _GAME (Ultimax, as the wiki says) low
bool RrNetRomOn(void);
bool RrNetMacValid(const unsigned char* rom, int& hi, int& lo);
void RrNetReset(void);
// Every write goes to all programmer slots: the others must be empty, or read the same as the active slot
bool RrNetCheckOtherSlots(void);
// Reset, the CS8900A must answer with $630e, or ROML must end with a MAC 28:CD:4C:FF:xx:xx and its check bytes (an MK3
// whose CS8900A does not answer on its own in a slot). $de80 turns the ROM on. romOffAtReset: the ROM was off after the
// reset (flash jumper set, as in VICE). False without an RR-Net MK3.
bool RrNetPrepare(bool& romOffAtReset);
bool RrNetReadRom(std::vector<unsigned char>& rom);
std::string RrNetDescribe(const std::vector<unsigned char>& rom);
// --rrnetid: the CS8900A, whether the ROM is on after the reset and $de88 turns it off, the EEPROM (start, MAC, default IP)
bool RrNetID(void);
// --readrrnet <file>: the 8 KB EEPROM
bool RrNetRead(const char* filename);
bool RrNetWriteImage(std::vector<unsigned char>& rom, const std::vector<unsigned char>& image, const char* what);
// --writerrnet <file> [filemac | <MAC>]: an 8 KB firmware (.bin, or a CRT file with hardware ID 58) into the EEPROM. The MAC of
// the cartridge ($1ff8-$1fff, when its check bytes match) is kept, unless "filemac" is given. J1 can stay open.
// As the mk3flasher: every byte that differs is written with the ROM on and read back, written again up to 3 times,
// then everything is compared.
// With a MAC (28:CD:4C:FF:xx:xx or xx:xx) that MAC and its check bytes go into the firmware. A firmware that would
// have no valid MAC is not written (it would start without one).
bool RrNetWriteRom(const char* filename, bool fileMac, const char* macText = nullptr);
// Writes every byte of the image that differs from rom (the EEPROM as read), then compares everything. The flash
// jumper is set and the ROM on (RrNetPrepare()). Ends with a reset.
// --setrrnetmac <mac> [ip]: writes the MAC of an RR-Net MK3 (28:CD:4C:FF:xx:xx, or only the last two bytes xx:xx) with
// its two check bytes into the end of the EEPROM, and with an IP address the default IP of the firmware ($1ff4-$1ff7).
// Only these bytes change, the firmware stays. (setmac.prg of Devia/Ancients sets the MAC only
// in the CS8900A until the next reset, for the older RR-Net on an MMC64 or Retro Replay.)
bool RrNetSetMac(const char* macText, const char* ipText);
