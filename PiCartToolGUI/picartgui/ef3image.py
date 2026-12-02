"""An EasyFlash 3 image of --readef3 (8 MB) on this computer: the names of its menu, slots 1 to 7, KERNAL 1 to 8 and
the freezers, changed like PiCartTool does it on the cartridge (EF3.cpp), without a cartridge. No Qt in here.

Layout (EF3.cpp, EF3.h): 8 slots of 64 banks, each bank 8 KB ROML followed by 8 KB ROMH. Slot 0 is the system area:
KERNAL 1 to 8 in banks 0 to 7 ROML, the menu directory in bank $10 ROML, the freezers in banks $10 to $37, EasyProg
and the EF3 menu in the rest."""
from typing import Dict, List, Optional, Tuple

BANK = 8192
BANKS = 64
SLOT_SIZE = BANKS * 2 * BANK
SLOTS = 8
IMAGE_SIZE = SLOTS * SLOT_SIZE
DIRECTORY_BANK = 0x10
SIGNATURE = bytes([0xc5, 0xc6, 0x2d, 0xc4, 0x49, 0x52, 0x45, 0x43, 0x54, 0x4f, 0x52, 0x59])

# Part -> (first bank, number of banks, ROML, ROMH, index in the directory), as EF3GetArea()
FREEZERS = {1: (0x10, 8, False, True, 24), 2: (0x18, 8, False, True, 25), 3: (0x20, 8, True, True, 26),
            4: (0x28, 16, True, True, 27)}
FREEZER_DEFAULTS = {24: "RR Slot", 25: "AR Slot", 26: "SS5 Slot", 27: "FC3 Slot"}

Part = Tuple[str, int]  # ("slot", 1 to 7), ("KERNAL", 1 to 8), ("freezer", 1 to 4)
PARTS: List[Part] = [("slot", n) for n in range(1, 8)] + [("KERNAL", n) for n in range(1, 9)] + \
    [("freezer", n) for n in range(1, 5)]


class EF3Error(Exception):
    pass


def petscii_to_ascii(data: bytes) -> str:
    out = []
    for c in data:
        if c == 0:
            break
        if 0xc1 <= c <= 0xda:
            c -= 0x80
        elif 0x41 <= c <= 0x5a:
            c += 0x20
        if 0x20 <= c <= 0x7e:
            out.append(chr(c))
    return "".join(out)


def ascii_to_petscii(name: str) -> bytes:
    """As EF3SetDirectoryName(): the upper/lower case character set, padded with $00 to 16 bytes."""
    out = bytearray(16)
    for i, ch in enumerate(name[:16]):
        c = ord(ch)
        if ord("A") <= c <= ord("Z"):
            c += 0x80
        elif ord("a") <= c <= ord("z"):
            c -= 0x20
        out[i] = c
    return bytes(out)


def valid_name(name: str) -> bool:
    return 1 <= len(name) <= 16 and all(0x20 <= ord(c) <= 0x7e for c in name)


def default_name(index: int) -> str:
    """The names EasyProg uses for empty entries, as EF3DefaultName()."""
    if 1 <= index <= 15:
        return "Slot %d" % index
    if 16 <= index <= 23:
        return "KERNAL %d" % (index - 15)
    return FREEZER_DEFAULTS[index]


def directory_index(part: Part) -> int:
    kind, n = part
    return n if kind == "slot" else 15 + n if kind == "KERNAL" else FREEZERS[n][4]


def area(part: Part) -> Tuple[int, int, bool, bool]:
    """First bank, number of banks, ROML, ROMH of a KERNAL or a freezer in slot 0."""
    kind, n = part
    if kind == "KERNAL":
        return n - 1, 1, True, False
    return FREEZERS[n][:4]


def load_slot_file(data: bytes, name: str = "file") -> bytes:
    """An EasyFlash .crt or a raw slot file (up to 1 MB, in the order of a slot) as 1 MB of a slot, as
    EF3LoadSlotFile()."""
    slot = bytearray(b"\xff" * SLOT_SIZE)
    if data[:16] != b"C64 CARTRIDGE   ":
        if len(data) > SLOT_SIZE:
            raise EF3Error("%s has %d bytes, a slot has at most %d" % (name, len(data), SLOT_SIZE))
        slot[:len(data)] = data
        return bytes(slot)
    if len(data) < 0x40 or int.from_bytes(data[0x16:0x18], "big") != 32:
        raise EF3Error("%s is no EasyFlash CRT (hardware type 32)" % name)
    offset = int.from_bytes(data[0x10:0x14], "big")
    while offset < len(data):
        if data[offset:offset + 4] != b"CHIP" or offset + 16 > len(data):
            raise EF3Error("%s: no CHIP packet at offset $%x" % (name, offset))
        length = int.from_bytes(data[offset + 4:offset + 8], "big")
        bank = int.from_bytes(data[offset + 10:offset + 12], "big")
        load = int.from_bytes(data[offset + 12:offset + 14], "big")
        size = int.from_bytes(data[offset + 14:offset + 16], "big")
        if load == 0x8000 and size in (BANK, 2 * BANK):
            high = 0
        elif load in (0xa000, 0xe000) and size == BANK:
            high = 1
        else:
            raise EF3Error("%s: CHIP packet of bank %d at $%04x with $%x bytes is not supported" % (name, bank, load, size))
        if bank >= BANKS or offset + 16 + size > len(data) or length < 16 + size:
            raise EF3Error("%s: wrong CHIP packet at offset $%x" % (name, offset))
        at = (bank * 2 + high) * BANK
        slot[at:at + size] = data[offset + 16:offset + 16 + size]
        offset += length
    return bytes(slot)


def crt_name(data: bytes) -> str:
    """The name in the header of a CRT file, for the menu (at most 16 characters), or ""."""
    if data[:16] != b"C64 CARTRIDGE   ":
        return ""
    return data[0x20:0x40].split(b"\0")[0].decode("latin-1").strip()[:16]


class EF3Image:
    def __init__(self, data: bytes):
        if len(data) > IMAGE_SIZE:
            raise EF3Error("%d bytes: an EF3 image of --readef3 has %d bytes" % (len(data), IMAGE_SIZE))
        if len(data) < (DIRECTORY_BANK * 2 + 1) * BANK:
            raise EF3Error("%d bytes: too short for the menu directory of an EF3 image" % len(data))
        self.data = bytearray(data) + b"\xff" * (IMAGE_SIZE - len(data))
        if not self.has_directory():
            raise EF3Error("no EF3 menu directory in bank $%02x of the system area" % DIRECTORY_BANK)
        self.modified = False

    @classmethod
    def load(cls, path: str) -> "EF3Image":
        with open(path, "rb") as f:
            return cls(f.read())

    def save(self, path: str) -> None:
        with open(path + ".tmp", "wb") as f:
            f.write(self.data)
        import os
        os.replace(path + ".tmp", path)
        self.modified = False

    # --- the chips -----------------------------------------------------------------------------------------------------
    @staticmethod
    def chip_offset(slot: int, bank: int, high: bool) -> int:
        return slot * SLOT_SIZE + (bank * 2 + (1 if high else 0)) * BANK

    def chip(self, slot: int, bank: int, high: bool) -> bytes:
        at = self.chip_offset(slot, bank, high)
        return bytes(self.data[at:at + BANK])

    def directory_offset(self) -> int:
        return self.chip_offset(0, DIRECTORY_BANK, False)

    def has_directory(self) -> bool:
        at = self.directory_offset()
        return bytes(self.data[at:at + len(SIGNATURE)]) == SIGNATURE

    def has_fc3(self) -> bool:
        """Entry 27 (freezer 4) only exists in the EF3 menu 1.3.0 and newer, as EF3MenuHasFC3()."""
        c = self.data[self.directory_offset() + 16 + 27 * 16]
        return 0x20 <= c != 0xff

    # --- names ---------------------------------------------------------------------------------------------------------
    def name(self, part: Part) -> str:
        at = self.directory_offset() + 16 + directory_index(part) * 16
        return petscii_to_ascii(bytes(self.data[at:at + 16]))

    def set_name(self, part: Part, name: str) -> None:
        if not valid_name(name):
            raise EF3Error('Name "%s" is not allowed: 1 to 16 characters, only ASCII letters, digits, space and '
                           'punctuation (no umlauts)' % name)
        self._check_fc3(part)
        at = self.directory_offset() + 16 + directory_index(part) * 16
        self.data[at:at + 16] = ascii_to_petscii(name)
        self.modified = True

    def names(self) -> Dict[Part, Tuple[str, bool]]:
        """Like parse_ef3dir() of the output of --ef3dir: part -> (name, empty); an empty slot has bank 0 ROML only
        $ff. Freezer 4 only with a menu that has it."""
        out = {}
        for part in PARTS:
            if part == ("freezer", 4) and not self.has_fc3():
                continue
            out[part] = (self.name(part), part[0] == "slot" and self.chip(part[1], 0, False) == b"\xff" * BANK)
        return out

    def _check_fc3(self, part: Part) -> None:
        if part == ("freezer", 4) and not self.has_fc3():
            raise EF3Error("The EF3 menu of this image has no FC3 slot (it is older than 1.3.0)")

    # --- contents ------------------------------------------------------------------------------------------------------
    def part_data(self, part: Part) -> bytes:
        """A slot: its 1 MB; a KERNAL or freezer: its banks (ROML, then ROMH of each bank), without the empty 8 KB at
        the end, as EF3AreaFromImage()."""
        kind, n = part
        if kind == "slot":
            return bytes(self.data[n * SLOT_SIZE:(n + 1) * SLOT_SIZE])
        first, count, low, high = area(part)
        out = bytearray()
        for bank in range(first, first + count):
            if low:
                out += self.chip(0, bank, False)
            if high:
                out += self.chip(0, bank, True)
        while out and out[-BANK:] == b"\xff" * BANK:
            del out[-BANK:]
        return bytes(out)

    def is_empty(self, part: Part) -> bool:
        return self.part_data(part).strip(b"\xff") == b""

    def put(self, part: Part, data: bytes, name: str = "file") -> None:
        """Writes a file into a part: a slot takes an EasyFlash CRT or a raw slot file, a KERNAL or freezer its banks
        (at most the size of the area; the rest is $ff). The names in the menu are not changed."""
        self._check_fc3(part)
        kind, n = part
        if kind == "slot":
            self.data[n * SLOT_SIZE:(n + 1) * SLOT_SIZE] = load_slot_file(data, name)
            self.modified = True
            return
        first, count, low, high = area(part)
        size = count * BANK * ((1 if low else 0) + (1 if high else 0))
        if data[:16] == b"C64 CARTRIDGE   ":
            raise EF3Error("%s is a CRT file; %s %d takes a raw file of up to %d bytes" % (name, kind, n, size))
        if len(data) > size:
            raise EF3Error("%s has %d bytes, %s %d has %d" % (name, len(data), kind, n, size))
        data = data + b"\xff" * (size - len(data))
        pos = 0
        for bank in range(first, first + count):
            for flag, chip_high in ((low, False), (high, True)):
                if flag:
                    at = self.chip_offset(0, bank, chip_high)
                    self.data[at:at + BANK] = data[pos:pos + BANK]
                    pos += BANK
        self.modified = True

    def erase(self, part: Part) -> None:
        """Like --eraseef3slot/kernal/freezer: $ff and the name back to the one of an empty entry."""
        self._check_fc3(part)
        kind, n = part
        if kind == "slot":
            self.data[n * SLOT_SIZE:(n + 1) * SLOT_SIZE] = b"\xff" * SLOT_SIZE
        else:
            first, count, low, high = area(part)
            for bank in range(first, first + count):
                for flag, chip_high in ((low, False), (high, True)):
                    if flag:
                        at = self.chip_offset(0, bank, chip_high)
                        self.data[at:at + BANK] = b"\xff" * BANK
        self.set_name(part, default_name(directory_index(part)))

    def slot_crt(self, n: int, name: Optional[str] = None) -> bytes:
        """Slot n as EasyFlash CRT (hardware type 32), chips that are only $ff left out, as EF3WriteCRT()."""
        name = (self.name(("slot", n)) if name is None else name).upper().encode("latin-1", "replace")[:32]
        out = bytearray(b"C64 CARTRIDGE   ")
        out += (0x40).to_bytes(4, "big") + (0x0100).to_bytes(2, "big") + (32).to_bytes(2, "big")
        out += bytes([1, 0]) + bytes(6) + name.ljust(32, b"\0")
        for bank in range(BANKS):
            for high in (False, True):
                chip = self.chip(n, bank, high)
                if chip == b"\xff" * BANK:
                    continue
                out += b"CHIP" + (0x10 + BANK).to_bytes(4, "big") + (2).to_bytes(2, "big") + bank.to_bytes(2, "big")
                out += (0xa000 if high else 0x8000).to_bytes(2, "big") + BANK.to_bytes(2, "big") + chip
        return bytes(out)
