"""The ROM database of the repository (romdb/romdb.py and romdb/roms.tsv) for the GUI: which ROM a file read from a
cartridge is. Without the romdb folder (for example a GUI built with PyInstaller alone) it says so and does nothing.
No Qt in here."""
import importlib.util
import os
import re
from dataclasses import dataclass
from typing import List, Optional, Tuple

from . import about
from . import options as o

ROMDB = os.path.join(about.REPO, "romdb")

# Functions whose output file is a ROM image the database can name
READS = ("--read", "--read16", "--readef1", "--readrr", "--readrrnet", "--readef3", "--readef3slot", "--readef3kernal",
         "--readef3freezer", "--readide64")
# Reads of the whole cartridge in the slot of --activeslot: their answer goes into the column ROM of the slot table
WHOLE_READS = ("--read", "--read16", "--readef1", "--readrr")


def answer_slot_rom(answer: "Answer") -> Optional["SlotRom"]:
    """The column ROM of the slot table for the answer of a whole read; None for answers that name no single ROM."""
    if answer.verdict in ("known", "contains") and answer.rom:
        return SlotRom("known", answer.rom)
    if answer.verdict == "new":
        return SlotRom("new", "new (not in the ROM database)")
    if answer.verdict == "empty":
        return SlotRom("empty", "empty (erased)")
    if answer.lines and answer.verdict in ("partly known", "part of"):
        # "partly known: 7 of 8 banks of Retro_Replay_ROM_v3.8b_PAL (retroreplay, ...)": without the part in brackets
        return SlotRom("partly", answer.lines[0].split(" (")[0])
    return None

_module = None
_database = None


@dataclass
class Answer:
    verdict: str            # known, contains, part of, partly known, new, empty
    lines: List[str]        # the answer of romdb.py, the first line is the main one
    name: str = ""          # the name of the known ROM, for the file name when saving
    rom: str = ""           # the name of the known ROM for the column ROM of the slot table


def available() -> bool:
    return os.path.isfile(os.path.join(ROMDB, "romdb.py")) and os.path.isfile(os.path.join(ROMDB, "roms.tsv"))


def _romdb():
    global _module
    if _module is None:
        spec = importlib.util.spec_from_file_location("romdb", os.path.join(ROMDB, "romdb.py"))
        _module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_module)
    return _module


def database():
    global _database
    if _database is None:
        r = _romdb()
        # roms.tsv of the repository and the files of scanned archives (roms-nas.tsv)
        _database = r.Database(r.read_all(ROMDB))
    return _database


def crt_check(path: str) -> Optional[str]:
    """The check of a CRT file of this computer as cartconv -c of VICE does it, without VICE ("CRT check (as cartconv
    of VICE): broken: CHIP tag not found; ..."), None for a raw image or without romdb.py."""
    if not os.path.isfile(os.path.join(ROMDB, "romdb.py")):
        return None
    with open(path, "rb") as f:
        data = f.read()
    try:
        check = _romdb().crt_check(data)
    except Exception as e:  # noqa: BLE001 - a second opinion only
        return "CRT check: could not run (%s)" % e
    return "CRT check (as cartconv of VICE): " + check.text if check else None


def identify(path: str) -> Optional[Answer]:
    """The answer of the database for a file of this computer, or None without the database."""
    if not available():
        return None
    r = _romdb()
    image = r.load(path)
    results = database().match(image)
    first = results[0]
    lines = [first.text] + ["or " + x.text for x in results[1:]] + kernal_lines(image.data)
    name = ""
    if first.verdict in ("known", "contains") and first.entry is not None:
        name = file_name(first.entry.names[0])
    rom = display(first.entry.names[0]) if name else ""
    return Answer(first.verdict, lines, name, rom)


def kernal_lines(data: bytes) -> List[str]:
    """The name of an 8 KB KERNAL by the checksum of worldofjani.com (romdb/kernals.tsv), or nothing."""
    if not available():
        return []
    r = _romdb()
    return r.kernal_text(data) if hasattr(r, "kernal_text") else []


# The files of the EF3 backups of this repository (cartridges/easyflash3/slot_n/): slot1_prince_of_persia, kernal3_exos_v3, freezer4_fc3_slot,
# and the whole backups (slot_1/ef3)
_BACKUP_NAME = re.compile(r"(^|/)(slot|kernal|freezer)\d_|(^|/)slot_\d+/ef3$")


_without = None


def _without_backups():
    """The database without the files of the EF3 backups of this repository."""
    global _without
    if _without is None:
        _without = _romdb().Database([e for e in database().entries if not all(_BACKUP_NAME.search(n) for n in e.names)])
    return _without


def _banks_text(result) -> str:
    m = re.search(r"\d+ of (its )?\d+ banks", result.text)
    return m.group(0) if m else result.text.split(":", 1)[0]


def part_answer(data: bytes) -> Tuple[str, str]:
    """What the database knows of a part of an EasyFlash 3 (a slot as CRT, a KERNAL, a freezer): (kind, text); kind is
    "known", "partly" (part of, partly known), "checksum" (a KERNAL named by its checksum), "unknown" or "" (no
    database)."""
    if not available():
        return "", ""
    r = _romdb()
    results = database().match(r.load_bytes(data))
    first = results[0]
    if first.verdict == "empty":
        return "", ""

    def names(entry) -> str:
        # The names of other sources first: the files of the EF3 backups (cartridges/easyflash3/slot_n/kernal3_exos_v3) name only themselves
        ordered = sorted(entry.names, key=lambda n: bool(_BACKUP_NAME.search(n)))
        shown = ordered[:3]
        return " / ".join(shown) + (" / …" if len(entry.names) > 3 else "")

    def only_backup(entry) -> bool:
        return all(_BACKUP_NAME.search(n) for n in entry.names)

    kernal = kernal_lines(data) if len(data) == 0x2000 else []
    by_checksum = (" or ".join(k.split(": ", 1)[1].split(" (here ")[0] for k in kernal) +
                   (", other colours" if "other colours" in kernal[0] else "")) if kernal else ""
    if first.verdict in ("known", "contains") and first.entry is not None:
        if only_backup(first.entry):
            # Only the backup itself: the KERNAL checksum may name it, or the ROMs of other sources share banks with it
            if by_checksum:
                return "checksum", "checksum: %s; only in the EF3 backups: %s" % (by_checksum, names(first.entry))
            other = _without_backups().match(r.load_bytes(data))[0]
            if other.entry is not None and other.verdict not in ("new", "empty"):
                return "partly", "%s: %s (%s)" % (other.verdict, names(other.entry), _banks_text(other))
            return "backup", "only in the EF3 backups: " + names(first.entry)
        return "known", names(first.entry) + ("; checksum: %s" % by_checksum if by_checksum else "")
    if by_checksum:
        return "checksum", "checksum: " + by_checksum
    if first.entry is not None:
        return "partly", "%s: %s" % (first.verdict, names(first.entry))
    return "unknown", "unknown"


def kernal_colours(data: bytes):
    """(cursor, border, background) of an 8 KB KERNAL, or None (not at the usual places, or no database)."""
    if not available() or not hasattr(_romdb(), "kernal_colours"):
        return None
    return _romdb().kernal_colours(data)


def set_kernal_colours(data: bytes, colours) -> bytes:
    return _romdb().set_kernal_colours(data, *colours)


def colours_text(colours) -> str:
    return _romdb().colours_text(colours)


def file_name(name: str) -> str:
    """A name of the database as a file name: hunters_moon/hm -> hunters_moon_hm."""
    return re.sub(r"[^A-Za-z0-9._+-]+", "_", name).strip("_") or "rom"


# Identify (the button): the cartridge types whose flash --read reads, and the banks of each round. The first round
# reads 2 banks; when several ROMs start with them, 16; then the whole flash.
FLASH_TYPES = (o.MEGABYTER, o.GMOD2, o.GMOD2DIY, o.C64MEGACART)
FULL = {o.MEGABYTER: 128, o.GMOD2: 64, o.GMOD2DIY: 64, o.C64MEGACART: 256}
# Identify also reads these ROM cartridges: --read with the default options switches their banks through $de00 (a
# Magic Desk, checked with Frogger on piper1); the number of banks comes from the line of --detect
ROM_TYPES = (o.MAGICDESK, o.ROMCART)
IDENTIFY_TYPES = FLASH_TYPES + ROM_TYPES


def read_flag(cart_type: str) -> str:
    """--read16 for a normal 8K/16K or Ultimax cartridge (ROML and ROMH of a bank, patch 0013), else --read (ROML of
    each bank, $de00 switches it)."""
    return "--read16" if cart_type == o.ROMCART else "--read"


def strip_mirror(path: str) -> None:
    """A read of 16 KB whose ROMH is the same as its ROML is an 8K ROM seen at both: only the 8K stay in the file, so
    the ROM database compares the ROM itself."""
    with open(path, "rb") as f:
        data = f.read()
    if len(data) == 0x4000 and data[:0x2000] == data[0x2000:]:
        with open(path, "wb") as f:
            f.write(data[:0x2000])


def full_banks(cart_type: str, description: str = "") -> int:
    """The banks of the whole cartridge: the size of the flash, or for a ROM cartridge the "<n> banks" of --detect
    (8 when it does not say)."""
    if cart_type in FULL:
        return FULL[cart_type]
    if cart_type == o.ROMCART:
        return 1   # one --read16 bank: 8 KB ROML and 8 KB ROMH
    m = re.search(r"(\d+) banks", description)
    return int(m.group(1)) if m else 8


def rounds(cart_type: str, description: str = "") -> List[int]:
    """The banks of the three rounds: 2, 16, all; never more than the cartridge has."""
    full = full_banks(cart_type, description)
    return [min(2, full), min(16, full), full]


@dataclass
class SlotRom:
    state: str              # "known", "ambiguous", "new", "empty", "partly" (after a whole read: partly known, part of)
    text: str               # for the column ROM of the slot table


def display(name: str) -> str:
    """steel_ranger2/sr2 -> steel_ranger2 (the folder of a game is its name), the rest stays."""
    return name.split("/")[0] if "/" in name else name


def slot_rom(path: str, last: bool) -> SlotRom:
    """What a short read of the start of a flash says: the ROM, several, new or empty. last: the whole flash was read,
    so the answer of the whole database counts (it knows images that are filled up)."""
    r = _romdb()
    image = r.load(path)
    if all(r.empty(b) for _, b in image.blocks):
        return SlotRom("empty", "empty (erased)")
    if last:
        answer = identify(path)
        if answer and answer.verdict in ("known", "contains"):
            return SlotRom("known", display(database().match(image)[0].entry.names[0]))
    found = r.starts_with(database(), image)
    names = sorted({display(e.names[0]) for e in found})
    if len(names) == 1:
        return SlotRom("known", names[0])
    if names:
        return SlotRom("ambiguous", "one of: " + " / ".join(names))
    return SlotRom("new", "new (not in the ROM database)")


def entries():
    """All ROMs of the database (romdb.Entry), for the search of the GUI; [] without the database."""
    return database().entries if available() else []


def summary() -> str:
    """For the Info window: "751 ROMs from 789 files, 7693 banks, 11 sources"."""
    if not available():
        return "not there (%s needs romdb.py and roms.tsv)" % ROMDB
    e = entries()
    files = sum(len(x.names) for x in e)
    sources = len({s for x in e for s in x.sources})
    tsv = [os.path.basename(p) for p in _romdb().database_files(ROMDB) if os.path.exists(p)]
    return "%d ROMs from %d files, %d banks, %d sources (%s in %s)" % (
        len(e), files, sum(len(x.banks) for x in e), sources, ", ".join(tsv), ROMDB)


def kind_text(entry) -> str:
    r = _romdb()
    return r.CRT_TYPES.get(entry.crt, "CRT type %d" % entry.crt) if entry.crt is not None else "raw"


def search(text: str, limit: int = 0):
    """The ROMs whose names, type, CRT type, sources or SHA-1 hold every word of text (any case, _ in a name counts as
    a space). Those with every word in a name come first."""
    words = text.lower().split()
    first, then = [], []
    for e in entries():
        names = " ".join(e.names).lower().replace("_", " ")
        hay = " ".join([names, e.kind, kind_text(e), " ".join(e.sources), " ".join(e.where), e.sha1]).lower()
        if all(w in hay for w in words):
            (first if all(w in names for w in words) else then).append(e)
    out = first + then
    return out[:limit] if limit else out


# --- adding a dump to the database ------------------------------------------------------------------------------------
FOLDERS = {o.MEGABYTER: "megabyter", o.GMOD2: "gmod2", o.GMOD2DIY: "gmod2", o.C64MEGACART: "c64megacart",
           o.MAGICDESK: "magicdesk", o.ROMCART: "normal"}


def trim(data: bytes) -> bytes:
    """A read of the whole flash without the erased banks ($ff) at its end: the ROM itself."""
    end = len(data)
    while end >= 0x2000 and data[end - 0x2000:end] == b"\xff" * 0x2000:
        end -= 0x2000
    return data[:end]


def safe_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._+-]+", "_", name.strip()).strip("_.")


def add_dump(path: str, cart_type: str, name: str, source: str, repo: str = None) -> str:
    """Puts a dump into detect/<type>/dumps/ of the repository (without the erased banks at its end), writes its source
    into romdb/sources.tsv and builds roms.tsv again. Returns the new file. ValueError when it can not be added."""
    repo = repo or about.REPO
    name = safe_name(name)
    if not name:
        raise ValueError("the name is empty")
    if "\t" in source or "\n" in source or not source.strip():
        raise ValueError("the source must be one line of text")
    with open(path, "rb") as f:
        data = f.read()
    # A CRT file stays as it is, a raw read loses the erased banks at its end
    extension = ".crt" if data[:16] == b"C64 CARTRIDGE   " else ".bin"
    if extension == ".bin":
        data = trim(data)
    if not data or len(set(data)) <= 1:
        raise ValueError("the dump is empty (only one byte value)")
    romdb_dir = os.path.join(repo, "romdb")
    spec = importlib.util.spec_from_file_location("romdb_add", os.path.join(romdb_dir, "romdb.py"))
    r = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(r)
    db = r.Database(r.read(os.path.join(romdb_dir, "roms.tsv")))
    folder = os.path.join(repo, "detect", FOLDERS.get(cart_type, cart_type), "dumps")
    target = os.path.join(folder, name + extension)
    if os.path.exists(target):
        raise ValueError("%s exists already" % os.path.relpath(target, repo))
    os.makedirs(folder, exist_ok=True)
    tmp = os.path.join(folder, "." + name + ".tmp" + extension)
    with open(tmp, "wb") as f:
        f.write(data)
    known = db.match(r.load(tmp))[0]
    if known.verdict in ("known", "contains"):
        os.remove(tmp)
        raise ValueError("it is known already: " + known.text)
    os.replace(tmp, target)
    # The source of this one file, before the patterns of the folders
    relative = os.path.relpath(target, repo).replace(os.sep, "/")
    sources = os.path.join(romdb_dir, "sources.tsv")
    with open(sources, encoding="utf-8") as f:
        lines = f.read().splitlines(True)
    first_rule = next(i for i, line in enumerate(lines) if line.strip() and not line.startswith("#"))
    lines.insert(first_rule, "%s\t%s\n" % (relative, source.strip()))
    with open(sources, "w", encoding="utf-8") as f:
        f.writelines(lines)
    r.build(repo, os.path.join(romdb_dir, "roms.tsv"), sources)
    if os.path.abspath(repo) == os.path.abspath(about.REPO):
        global _database
        _database = None
    return target


# --- details of a slot: the known image and the bytes that differ ------------------------------------------------------
_images = None


def find_image(sha1: str) -> Optional[str]:
    """The image file of a ROM of the database in the repository (by the SHA-1 of its ROM data), or None."""
    global _images
    if _images is None:
        r = _romdb()
        _images = {}
        for top in r.SCAN:
            folder = os.path.join(about.REPO, top)
            if os.path.isdir(folder):
                for sha, path in r.find_files(folder).items():
                    _images.setdefault(sha, path)
    return _images.get(sha1)


def bank_places(path: str):
    """label -> (offset in the ROM data, size) of every bank of an image file."""
    r = _romdb()
    image = r.load(path)
    offsets = r.offsets(image)
    return {label: (offsets[label], len(block)) for label, block in image.blocks}, image.data


def hex_diff(theirs: bytes, ours: bytes, base: int = 0, limit: int = 200) -> str:
    """The rows of 16 bytes that differ: the image, the dump and ^ under each byte that differs."""
    out = []
    for i in range(0, max(len(theirs), len(ours)), 16):
        a, b = theirs[i:i + 16], ours[i:i + 16]
        if a == b:
            continue
        if len(out) >= limit * 3:
            out.append("… more rows differ")
            break
        hexa = " ".join("%02x" % x for x in a)
        hexb = " ".join("%02x" % x for x in b)
        marks = " ".join("^^" if i + k >= len(a) or i + k >= len(b) or a[k] != b[k] else "  "
                         for k in range(max(len(a), len(b))))
        out.append("$%04x image %s" % (base + i, hexa))
        out.append("      dump  %s" % hexb)
        out.append("            %s" % marks.rstrip())
    return "\n".join(out) or "no difference"
