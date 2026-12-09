"""A rough estimate of how long a PiCartTool command takes, and the correction after each run. No Qt in here.

The start values are measurements of a Raspberry Pi Zero 2W (see TODO.md and README.md of the repository). Without
--gpiofast (C64MegaCart cabc767, 2026-11-22/23): Galencia on 5 Gmod2 36.3 s (522545 bytes not $ff at 48.8 us, EEPROM
4.1 s), Rat on 5 Megabyters 20.2 s (326866 bytes at 37 us), --read of 512 KB 3.6 s. With --gpiofast, the default
(patches 0001-0023, 2026-11-26): 5 Megabyters 13.1 us per byte, 5 Gmod2 17.8 us, --read 2.05 us per byte, --verify
0.65 us per byte and slot, the chip erase 6.1 s (Megabyter) and 4.0 s (Gmod2). --readef3 of 8 MB 20 s. A Pi 5 or
another programmer differs: after every run without an error the measured time corrects the values of that Pi, per
kind of command (write, read, erase, EF3, other).
"""
import json
import os
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

from . import hosts as h
from . import options as o

# us per written byte (not $ff): a + b * slots, without --gpiofast
WRITE_US = {o.GMOD2: (37.55, 2.25), o.GMOD2DIY: (39.55, 2.25), o.MEGABYTER: (26.1, 2.25), o.C64MEGACART: (37.55, 2.25)}
WRITE_FAST = 0.36
READ_US = 6.8          # us per byte of --read (one slot)
READ_FAST = 0.3
VERIFY_US = 2.2        # us per byte and slot of --verify (0.65 us with --gpiofast)
ERASE_S = {o.GMOD2: 4.1, o.GMOD2DIY: 4.1, o.MEGABYTER: 6.1, o.C64MEGACART: 8.0}
ERASE_BLOCK_S = 1.0
EEPROM_WRITE_S = 4.1   # --writeserial of 2 KB, waits for the chip
EEPROM_ERASE_S = 0.2
EEPROM_READ_S = 0.3
EF3_READ_ALL_S = 20.0  # --readef3, 8 MB
EF3_SLOT_WRITE_US = 43.0  # --writeef3slot: up to about 45 s for a full slot of 1 MB
START_S = 0.5          # login of sudo, start of PiCartTool, power on
CPLD_CHECK_S = 95.0    # EF3: CPLD check and Write CPLD firmware over USB-JTAG (Pi Zero 2W, 2026-12-07)
CPLD_WRITE_S = 380.0
DEFAULT_S = 1.0        # a step without its own value

# Steps that wait for someone: no estimate of the whole command
WAITING = {"--waitbutton", "--loop"}

CATEGORIES = ("write", "read", "erase", "ef3", "other")


@dataclass
class Part:
    flag: str
    seconds: float
    category: str
    exact: bool = True     # False: a guess without a measurement of this step


@dataclass
class Estimate:
    parts: List[Part] = field(default_factory=list)
    waiting: bool = False          # --waitbutton or --loop: the time of the button comes on top
    loop: bool = False             # --loop: the command runs again and again
    endless: bool = False          # --loop without --waitbutton before it: the rounds follow without a pause
    button: bool = False           # --waitbutton before the --loop: each round waits for the button
    missing: List[str] = field(default_factory=list)   # files whose size is not known yet

    def raw(self) -> float:
        return START_S + sum(p.seconds for p in self.parts)

    def category(self) -> str:
        """The kind of command: the category of the longest part."""
        if not self.parts:
            return "other"
        return max(self.parts, key=lambda p: p.seconds).category

    def corrected(self, factors: Dict[str, float]) -> float:
        total = START_S
        for p in self.parts:
            total += p.seconds * factors.get(p.category, 1.0)
        return total

    def guessed(self) -> bool:
        return any(not p.exact for p in self.parts)


def estimate(steps: List[Tuple[str, List[str]]], cart_type: str, slots: int, gpiofast: bool,
             counts: Callable[[str], Optional[Tuple[int, int]]]) -> Estimate:
    """steps: (flag, values with absolute paths). counts(path) gives (size, bytes not $ff) of a file, or None when it
    is not known yet."""
    e = Estimate()
    a, b = WRITE_US.get(cart_type, WRITE_US[o.GMOD2])
    write_us = (a + b * slots) * (WRITE_FAST if gpiofast else 1.0)
    read_us = READ_US * (READ_FAST if gpiofast else 1.0)
    erase_started = None   # --erasestart: the seconds of the parts before it
    for flag, values in steps:
        if flag in WAITING:
            e.waiting = True
            if flag == "--waitbutton":
                e.button = True
            elif not e.loop:
                e.loop = True
                e.endless = not e.button
            continue

        def file_count(path: str) -> Optional[Tuple[int, int]]:
            c = counts(path)
            if c is None:
                e.missing.append(path)
            return c

        if flag == "--write":
            c = file_count(values[0])
            if c:
                e.parts.append(Part(flag, c[1] * write_us / 1e6, "write"))
        elif flag in ("--erase", "--erasechips"):
            e.parts.append(Part(flag, ERASE_S.get(cart_type, 8.0), "erase"))
        elif flag == "--eraseifneeded":
            # The erase, or the read of an empty flash instead, which is shorter
            e.parts.append(Part(flag, ERASE_S.get(cart_type, 8.0), "erase"))
        elif flag == "--erasestart":
            erase_started = sum(p.seconds for p in e.parts)
        elif flag == "--erasewait":
            # What is left of the erase after the steps since --erasestart (the EEPROM of a Gmod2)
            done = sum(p.seconds for p in e.parts) - erase_started if erase_started is not None else 0.0
            e.parts.append(Part(flag, max(0.0, ERASE_S.get(cart_type, 8.0) - done), "erase"))
            erase_started = None
        elif flag == "--verify":
            banks = int(values[0], 0) if values and values[0].strip() else 64
            e.parts.append(Part(flag, banks * 8192 * VERIFY_US * (READ_FAST if gpiofast else 1.0) * slots / 1e6, "read"))
        elif flag == "--verifyserial":
            e.parts.append(Part(flag, EEPROM_READ_S * slots, "read"))
        elif flag == "--eraseblock":
            e.parts.append(Part(flag, ERASE_BLOCK_S, "erase", exact=False))
        elif flag == "--read":
            banks = int(values[0], 0) if values and values[0].strip() else 64
            e.parts.append(Part(flag, banks * 8192 * read_us / 1e6, "read"))
        elif flag == "--writeserial":
            c = file_count(values[0])
            if c:
                e.parts.append(Part(flag, EEPROM_WRITE_S * c[0] / 2048, "write"))
        elif flag == "--eraseserial":
            e.parts.append(Part(flag, EEPROM_ERASE_S, "erase"))
        elif flag == "--readserial":
            e.parts.append(Part(flag, EEPROM_READ_S, "read"))
        elif flag in ("--readef3", "--dumpef3"):
            e.parts.append(Part(flag, EF3_READ_ALL_S * (READ_FAST if gpiofast else 1.0), "ef3"))
        elif flag in ("--readef3slot",):
            e.parts.append(Part(flag, EF3_READ_ALL_S / 8, "ef3"))
        elif flag == "--writeef3slot":
            c = file_count(values[1]) if len(values) > 1 else None
            if c:
                e.parts.append(Part(flag, 2.0 + c[1] * EF3_SLOT_WRITE_US / 1e6 * (1 + 0.05 * (slots - 1)), "ef3"))
        elif flag == "--poweron":
            e.parts.append(Part(flag, float(int(values[0], 0)) if values and values[0].strip() else 0.0, "other"))
        elif flag in ("cpldcheck", "cpldwrite"):
            e.parts.append(Part(flag, CPLD_CHECK_S if flag == "cpldcheck" else CPLD_WRITE_S, "cpld"))
        elif flag in ("--detect", "--probe"):
            e.parts.append(Part(flag, 2.0, "other"))
        else:
            e.parts.append(Part(flag, DEFAULT_S, "other", exact=False))
    return e


def text(e: Estimate, factors: Dict[str, float]) -> str:
    """The line under the command, for example "Estimated time: about 27 s"."""
    if e.missing:
        return "Estimated time: counting the bytes of %s…" % os.path.basename(e.missing[0])
    if not e.parts and not e.waiting:
        return ""
    seconds = e.corrected(factors)
    out = "Estimated time: %s%s" % ("at least " if e.guessed() else "about ", duration(seconds))
    if e.endless:
        out += " per round, the rounds follow without a pause until Stop (no Wait for the button before Loop)"
    elif e.loop:
        out += " per round, plus the wait for the button"
    elif e.button:
        out += ", plus the wait for the button"
    return out


def duration(seconds: float) -> str:
    if seconds < 10:
        return "%.1f s" % seconds
    if seconds < 90:
        return "%d s" % round(seconds)
    return "%d min %02d s" % (seconds // 60, round(seconds) % 60)


# --- the correction per Pi ----------------------------------------------------------------------------------------
def timing_file() -> str:
    return os.path.join(h.config_dir(), "timing.json")


def load_factors(host_id: str, path: Optional[str] = None) -> Dict[str, float]:
    try:
        with open(path or timing_file(), encoding="utf-8") as f:
            return dict(json.load(f).get(host_id, {}))
    except (OSError, ValueError):
        return {}


def learn(host_id: str, e: Estimate, measured: float, path: Optional[str] = None) -> Optional[float]:
    """Corrects the factor of the kind of command after a run without an error. Returns the new factor, or None when
    the run says nothing (a wait for the button, nothing estimated, a very short run)."""
    if e.waiting or not e.parts or e.missing or measured < 1.0:
        return None
    path = path or timing_file()
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    factors = data.setdefault(host_id, {})
    category = e.category()
    others = sum(p.seconds * factors.get(p.category, 1.0) for p in e.parts if p.category != category)
    mine = sum(p.seconds for p in e.parts if p.category == category)
    if mine <= 0:
        return None
    seen = max(0.05, measured - START_S - others) / mine
    seen = min(10.0, max(0.1, seen))
    old = factors.get(category)
    # The first run counts fully, later ones half, so one odd run does not throw it off
    factors[category] = seen if old is None else 0.5 * old + 0.5 * seen
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)
    return factors[category]
