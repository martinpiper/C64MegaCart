"""Menu images for the Megabyter made with UC-Builder (tools/uc-builder/UC-Builder.exe, v1.16 Beta, a Windows program;
on Linux and macOS it runs with wine).

UC-Builder builds a Magic Desk image with a menu from a list of programs (menu.csv); parse_menu() reads the programs
of such an image back from its menu table (without UC-Builder). Its loader turns a Magic Desk off with $80 in $de00; the Megabyter takes only the bank from $de00 and is
turned off with $02 in $de02 (_EXROM high, _GAME high; VICE megabyter.c). patch_megabyter() changes the two places of the
loader, checked in VICE 3.10 with the image as a Megabyter: $8000 is RAM after the start, a PRG of 37 KB over 5 banks
came over right."""
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from typing import List, Optional, Tuple

from . import about, layout

# In tools/uc-builder/ of the cartridge repository; in C64MegaCart alone it is not included: put it into tools/uc-builder/
# of the GUI folder
BUILDER = os.path.join(about.REPO if layout.CARTRIDGE else layout.GUI, "tools", "uc-builder", "UC-Builder.exe")
SIZE = 1024 * 1024          # the flash of the Megabyter
BANK = 0x2000
NAME_LENGTH = 17            # the menu shows 17 characters of a name
# The start modes of a PRG: RUN, or loaded and READY
STARTS = ("RUN", "READY")
LOAD_ADDRESS = 0x0801       # UC-Builder takes PRGs of the C64 only with the BASIC start
LOADER_SIZE = 0x734         # the UC-Loader of v1.16 at the start of bank 0, before the menu
# The loader writes these (in RAM at $034D and $03A5); for the Megabyter:
#   ORA $0104 / STA $DE00 / RTS     ->  ASL / ROL / ASL / STA $DE02 / RTS   bit 7 of the start mode: $02 (off), else $00
#   LDA #$80 / STA $DE00            ->  LDA #$02 / STA $DE02               off before the test of $8004
PATCHES = ((bytes.fromhex("0d04018d00de60"), bytes.fromhex("0a2a0a8d02de60")),
           (bytes.fromhex("a9808d00de"), bytes.fromhex("a9028d02de")))
TIMEOUT = 120


class UCError(Exception):
    pass


@dataclass
class Entry:
    name: str               # the name in the menu
    data: bytes             # the PRG, with its load address
    start: str = "RUN"
    source: str = ""        # the file it came from, or the image

    @property
    def load(self) -> int:
        return self.data[0] | self.data[1] << 8 if len(self.data) >= 2 else -1


def builder_command() -> List[str]:
    """The command that starts UC-Builder; UCError when it can not be started here."""
    if not os.path.isfile(BUILDER):
        raise UCError("UC-Builder is missing: %s (UC-Builder v1.16, a Windows program, is not part of PiCartTool: "
                      "put UC-Builder.exe there)" % BUILDER)
    if sys.platform.startswith("win"):
        return [BUILDER]
    wine = shutil.which("wine")
    if wine is None:
        raise UCError("UC-Builder is a Windows program and needs wine on this computer (Debian/Ubuntu: "
                      "sudo apt install wine)")
    return [wine, BUILDER]


def unavailable() -> Optional[str]:
    """Why UC-Builder can not run here, or None."""
    try:
        builder_command()
    except UCError as e:
        return str(e)
    return None


def run_builder(args: List[str], cwd: str) -> Tuple[int, str]:
    env = dict(os.environ, WINEDEBUG="-all")
    try:
        p = subprocess.run(builder_command() + args, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        raise UCError("UC-Builder did not end within %d s" % TIMEOUT)
    except OSError as e:
        raise UCError("UC-Builder could not be started: %s" % e)
    return p.returncode, p.stdout.decode("latin-1", "replace").replace("\r\n", "\n")


# The characters UC-Builder puts into the menu as they are (others become $7F or another character, " and ; break
# menu.csv)
NAME_CHARACTERS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789 !#$%&'()+,-.=@")
MIN_PRG = 16                # UC-Builder refuses smaller PRGs ("error accessing file", rc=-3)


def menu_name(name: str) -> str:
    """A name the menu shows as it is: umlauts written out, other characters as spaces, at most NAME_LENGTH."""
    name = name.replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("Ä", "Ae").replace("Ö", "Oe") \
        .replace("Ü", "Ue").replace("ß", "ss")
    name = " ".join("".join(c if c in NAME_CHARACTERS else " " for c in name).split())
    return name[:NAME_LENGTH].rstrip() or "?"


def name_from_file(path: str) -> str:
    base = os.path.splitext(os.path.basename(path))[0]
    return menu_name(base)


def check_prg(data: bytes, what: str = "the file") -> None:
    if len(data) < MIN_PRG:
        raise UCError("%s is too short (%d bytes), UC-Builder takes PRGs from %d bytes on" % (what, len(data), MIN_PRG))
    load = data[0] | data[1] << 8
    if load != LOAD_ADDRESS:
        raise UCError("%s loads to $%04X; UC-Builder takes only PRGs that load to $0801 (the start of BASIC)"
                      % (what, load))
    if LOAD_ADDRESS + len(data) - 2 > 0x10000:
        raise UCError("%s is longer than the memory of the C64" % what)


def entry_from_file(path: str) -> Entry:
    with open(path, "rb") as f:
        data = f.read()
    check_prg(data, os.path.basename(path))
    return Entry(name_from_file(path), data, "RUN", path)


def used_bytes(entries: List[Entry]) -> int:
    """About the bytes the image needs: the loader, the menu (about 35 bytes an entry) and the programs. build() gives
    the exact number."""
    return LOADER_SIZE + 0x40 + sum(0x23 + len(e.data) - 2 for e in entries)


def csv_text(entries: List[Entry], files: List[str]) -> str:
    """menu.csv: UC-Builder skips the first line, the columns are separated by ;"""
    lines = ["NAME;TYPE;FILE;START"]
    for e, f in zip(entries, files):
        if e.start not in STARTS:
            raise UCError("unknown start mode %s" % e.start)
        lines.append("%s;PRG;%s;%s" % (menu_name(e.name), f, e.start))
    return "\r\n".join(lines) + "\r\n"


def patch_megabyter(data: bytes) -> bytes:
    """The loader of a Magic Desk image of UC-Builder for the Megabyter (see PATCHES)."""
    out = bytearray(data)
    loader = bytes(out[:LOADER_SIZE])
    for old, new in PATCHES:
        if loader.count(old) != 1:
            raise UCError("the loader is not the one of UC-Builder v1.16 (%s found %d times), it can not be changed "
                          "for the Megabyter" % (old.hex(" "), loader.count(old)))
        i = loader.find(old)
        out[i:i + len(old)] = new
    return bytes(out)


def is_megabyter_patched(data: bytes) -> bool:
    loader = data[:LOADER_SIZE]
    return all(loader.count(new) == 1 and loader.count(old) == 0 for old, new in PATCHES)


def is_uc_image(data: bytes) -> bool:
    """An image of UC-Builder: the cartridge signature CBM80 and the name of the menu in bank 0."""
    return data[4:9] == b"\xc3\xc2\xcd80" and b"mAGICdESK" in data[:BANK]


def trimmed(image: bytes) -> bytes:
    """Without the erased banks at the end ($ff); --write leaves out $ff bytes anyway, the verify reads fewer banks."""
    end = len(image.rstrip(b"\xff"))
    return image[:max(BANK, (end + BANK - 1) // BANK * BANK)]


def build(entries: List[Entry]) -> Tuple[bytes, int]:
    """The Megabyter image (1 MB) of the entries, and the bytes it uses. UCError with the message of UC-Builder."""
    if not entries:
        raise UCError("the menu has no programs")
    for e in entries:
        check_prg(e.data, e.name)
    folder = tempfile.mkdtemp(prefix="picartgui-ucmenu-")
    try:
        files = []
        for n, e in enumerate(entries):
            files.append("p%03d.prg" % n)
            with open(os.path.join(folder, files[-1]), "wb") as f:
                f.write(e.data)
        with open(os.path.join(folder, "menu.csv"), "w", encoding="ascii", newline="") as f:
            f.write(csv_text(entries, files))
        code, output = run_builder(["--MD", "-s", "1024", "-m", "menu.csv", "-i", "menu.bin", "-c", "menu.crt", "-v"],
                                   folder)
        image_path = os.path.join(folder, "menu.bin")
        if code != 0 or "Image File ok." not in output or not os.path.isfile(image_path):
            raise UCError("UC-Builder: %s" % builder_error(output, code))
        with open(image_path, "rb") as f:
            image = f.read()
        m = re.search(r"Image size:\s+\$([0-9A-Fa-f]+)", output)
        used = int(m.group(1), 16) if m else len(image.rstrip(b"\xff"))
        entries_found = re.search(r"Menu programs:\s+(\d+)", output)
        if entries_found and int(entries_found.group(1)) != len(entries):
            raise UCError("UC-Builder took %s of %d programs:\n%s" % (entries_found.group(1), len(entries), output))
        if len(image) != SIZE:
            raise UCError("UC-Builder made an image of %d bytes, not %d" % (len(image), SIZE))
        return patch_megabyter(image), used
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def builder_error(output: str, code: int) -> str:
    lines = [line.strip() for line in output.splitlines() if "error" in line.lower()]
    return "\n".join(lines) if lines else "exit %d\n%s" % (code, output.strip())


# The keys of the menu, one page after the other
KEYS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789=-+*/."
STARTS_BY_CODE = {2: "RUN", 4: "READY"}


def petscii_name(raw: bytes) -> str:
    """A name of the menu table: $C1-$DA upper case, $41-$5A lower case (the C64 in its lower case set)."""
    out = []
    for c in raw:
        if 0xc1 <= c <= 0xda:
            out.append(chr(c - 0x80))
        elif 0x41 <= c <= 0x5a:
            out.append(chr(c + 0x20))
        else:
            out.append(chr(c) if 0x20 <= c <= 0x7e else "?")
    return "".join(out)


def menu_table(image: bytes) -> List[Tuple[str, str, int, int, int]]:
    """The menu table of an image of UC-Builder v1.16 (also one patched for the Megabyter): (name, start mode, load
    address, offset in the image, size) of each program.

    The menu starts after the loader with one block for each page (42 programs): at +0 the offset of the first entry,
    $aa $55 at +2, at +4 the number of entries. An entry: +0 its length, +2 the size of the program (without the load
    address), +4 the load address, +6 the start mode (2 RUN, 4 READY), +9 the bank and +10 the address in the bank of
    the program, +16 the key, +18 the name; a 0 ends the page, the next block follows. Found by building images with
    UC-Builder and checked with its own dump (-e). UCError when the table is broken or goes beyond the image (a part
    read from a cartridge: read more banks)."""
    if not is_uc_image(image):
        raise UCError("no menu image of UC-Builder (no UC menu in bank 0)")
    table = []
    block = LOADER_SIZE
    while image[block + 2:block + 4] == b"\xaa\x55":
        count = image[block + 4] | image[block + 5] << 8
        p = block + image[block]
        for _ in range(count):
            e = image[p:p + image[p]] if p < len(image) else b""
            if len(e) < 22 or len(e) != e[0]:
                raise UCError("the menu table is broken at $%X" % p)
            start = STARTS_BY_CODE.get(e[6])
            name = petscii_name(e[18:].split(b"\0")[0])
            if start is None:
                raise UCError("%s has the start mode %d; this editor only keeps PRGs with RUN or READY" % (name, e[6]))
            table.append((name, start, e[4] | e[5] << 8, e[9] * BANK + (e[10] | e[11] << 8), e[2] | e[3] << 8))
            p += e[0]
        if p >= len(image) or image[p] != 0:
            raise UCError("the menu table does not end at $%X" % p)
        block = p + 1
    if not table:
        raise UCError("the menu has no programs")
    return table


def banks_used(image: bytes) -> int:
    """The number of banks the programs of the menu use, from the menu table (bank 0 is enough for it)."""
    return max((at + size + BANK - 1) // BANK for _n, _s, _l, at, size in menu_table(image))


def parse_menu(image: bytes, source: str = "") -> List[Entry]:
    """The programs of a menu image of UC-Builder (see menu_table())."""
    entries = []
    for name, start, load, at, size in menu_table(image):
        data = image[at:at + size]
        if len(data) != size:
            raise UCError("%s lies beyond the end of the image" % name)
        entries.append(Entry(name, bytes([load & 0xff, load >> 8]) + data, start, source))
    return entries

