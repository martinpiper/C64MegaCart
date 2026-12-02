"""CRT files (the cartridge format of VICE) and the raw images PiCartTool writes and reads. No Qt in here.

--write of the flash cartridges takes a raw image, --read writes one:
- Gmod2 and Megabyter: 8 KB banks one after the other, each is ROML of that bank
- C64MegaCart: 16 KB banks, ROML and then ROMH of each bank (it has no CRT hardware type, so raw only)
The EasyFlash 3 functions take and write .crt files themselves.
"""
from dataclasses import dataclass, field
from typing import Dict, Optional

from . import options as o

SIGNATURE = b"C64 CARTRIDGE   "
BANK = 0x2000

# CRT hardware type of each cartridge type that can be converted (the numbers of VICE)
HARDWARE = {o.GMOD2: 60, o.GMOD2DIY: 60, o.MEGABYTER: 86}
HARDWARE_NAMES = {0: "normal cartridge", 1: "Action Replay", 3: "Final Cartridge III", 5: "Ocean", 19: "Magic Desk",
                  32: "EasyFlash", 36: "Retro Replay", 60: "GMod2", 62: "GMod3", 86: "Megabyter"}
# Number of 8 KB banks of the flash
BANKS = {o.GMOD2: 64, o.GMOD2DIY: 64, o.MEGABYTER: 128}


@dataclass
class Crt:
    hardware: int
    name: str
    exrom: int
    game: int
    roml: Dict[int, bytes] = field(default_factory=dict)
    romh: Dict[int, bytes] = field(default_factory=dict)


def is_crt(data: bytes) -> bool:
    return data[:16] == SIGNATURE


def hardware_name(hardware: int) -> str:
    return HARDWARE_NAMES.get(hardware, "hardware type %d" % hardware)


def parse(data: bytes) -> Crt:
    if not is_crt(data) or len(data) < 0x40:
        raise ValueError("not a CRT file")
    header = int.from_bytes(data[0x10:0x14], "big")
    crt = Crt(int.from_bytes(data[0x16:0x18], "big"), data[0x20:0x40].split(b"\0")[0].decode("latin-1").strip(),
              data[0x18], data[0x19])
    pos = header
    while pos + 16 <= len(data) and data[pos:pos + 4] == b"CHIP":
        length = int.from_bytes(data[pos + 4:pos + 8], "big")
        bank = int.from_bytes(data[pos + 10:pos + 12], "big")
        load = int.from_bytes(data[pos + 12:pos + 14], "big")
        size = int.from_bytes(data[pos + 14:pos + 16], "big")
        if length < 16 or pos + 16 + size > len(data):
            raise ValueError("broken CHIP packet at offset $%x" % pos)
        body = data[pos + 16:pos + 16 + size]
        # A 16 KB chip at $8000 holds ROML and ROMH
        for offset in range(0, size, BANK):
            address = load + offset
            line = crt.romh if address >= 0xa000 else crt.roml
            line[bank] = body[offset:offset + BANK].ljust(BANK, b"\xff")
        pos += length
    if not crt.roml and not crt.romh:
        raise ValueError("the CRT file has no data")
    return crt


def chips(data: bytes) -> bytes:
    """The data of the CHIP packets of a CRT file one after the other, as they are in the file (the same as
    romdb.load_bytes(data).data), for files of any hardware type, also of the C128; a packet cut short ends it."""
    if data[:16] not in (SIGNATURE, b"C128 CARTRIDGE  ") or len(data) < 0x40:
        raise ValueError("not a CRT file")
    pos = int.from_bytes(data[0x10:0x14], "big")
    out = bytearray()
    while pos + 16 <= len(data) and data[pos:pos + 4] == b"CHIP":
        length = int.from_bytes(data[pos + 4:pos + 8], "big")
        size = int.from_bytes(data[pos + 14:pos + 16], "big")
        if length < 16:
            break
        out += data[pos + 16:pos + 16 + size]
        pos += length
    return bytes(out)


def to_raw(data: bytes, cart_type: str) -> bytes:
    """The raw image for --write of cart_type from a CRT file. ValueError when it does not fit the cartridge."""
    crt = parse(data)
    want = HARDWARE.get(cart_type)
    if want is None:
        raise ValueError("%s has no CRT hardware type, use a raw image" % o.TYPE_NAMES.get(cart_type, cart_type))
    if crt.hardware != want:
        raise ValueError("the CRT file is for %s, not for %s" % (hardware_name(crt.hardware),
                                                                  o.TYPE_NAMES.get(cart_type, cart_type)))
    if crt.romh:
        raise ValueError("the CRT file has ROMH data, the %s only has ROML" % o.TYPE_NAMES[cart_type])
    last = max(crt.roml)
    if last >= BANKS[cart_type]:
        raise ValueError("the CRT file has bank %d, the %s has %d banks" % (last, o.TYPE_NAMES[cart_type],
                                                                            BANKS[cart_type]))
    return b"".join(crt.roml.get(b, b"\xff" * BANK) for b in range(last + 1))


def from_raw(raw: bytes, cart_type: str, name: str = "") -> bytes:
    """A CRT file of cart_type from a raw image of --read. ValueError for a type without a CRT hardware type."""
    hardware = HARDWARE.get(cart_type)
    if hardware is None:
        raise ValueError("%s has no CRT hardware type" % o.TYPE_NAMES.get(cart_type, cart_type))
    header = bytearray(0x40)
    header[0:16] = SIGNATURE
    header[0x10:0x14] = (0x40).to_bytes(4, "big")
    header[0x14:0x16] = (0x0100).to_bytes(2, "big")   # version 1.0
    header[0x16:0x18] = hardware.to_bytes(2, "big")
    header[0x18], header[0x19] = 0, 1                 # EXROM active, GAME inactive: 8K at $8000, as VICE writes them
    header[0x20:0x40] = name.encode("latin-1", "replace")[:32].ljust(32, b"\0")
    out = bytearray(header)
    for bank in range(0, (len(raw) + BANK - 1) // BANK):
        chunk = raw[bank * BANK:(bank + 1) * BANK].ljust(BANK, b"\xff")
        out += b"CHIP" + (16 + BANK).to_bytes(4, "big") + (0).to_bytes(2, "big") + bank.to_bytes(2, "big") + \
            (0x8000).to_bytes(2, "big") + BANK.to_bytes(2, "big") + chunk
    return bytes(out)
