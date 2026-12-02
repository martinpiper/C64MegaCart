"""Reads the output of PiCartTool --detect."""
import re
from typing import Dict, List, Optional, Tuple

from . import options as o

_LINE = re.compile(r"^Programmer slot (\d): (.*)$")

# First words of the description, the longest first (DIY Gmod2 before Gmod2)
_PREFIXES = [
    ("Gmod2 (DIY", o.GMOD2DIY),
    ("EasyFlash 3", o.EF3),
    ("EasyFlash 1", o.EF1),
    ("Retro Replay", o.RETROREPLAY),
    ("IDE64", o.IDE64),
    ("RR-Net MK3", o.RRNETMK3),
    ("Megabyter", o.MEGABYTER),
    ("Gmod2", o.GMOD2),
    ("C64MegaCart", o.C64MEGACART),
    ("Magic Desk", o.MAGICDESK),
    ("8K ROM cartridge", o.ROMCART),
    ("16K ROM cartridge", o.ROMCART),
    ("Ultimax cartridge", o.ROMCART),
    ("empty", o.EMPTY),
]


def classify(description: str) -> str:
    for prefix, key in _PREFIXES:
        if description.startswith(prefix):
            return key
    return o.OTHER


def parse(output: str) -> Dict[int, str]:
    """Programmer slot (1-5) -> description, from the lines "Programmer slot n: ..." of --detect.

    --detect also prints other lines that start with "Programmer slot n:" (warnings about data that changed); the
    first line of each slot is the result."""
    slots: Dict[int, str] = {}
    for line in output.splitlines():
        m = _LINE.match(line.strip("\r"))
        if m and int(m.group(1)) not in slots:
            slots[int(m.group(1))] = m.group(2).strip()
    return slots


# The first lines of --detect when the data pins D0-D7 are open (patch 0019): no programmer, or some pins not driven
NO_PROGRAMMER = "No programmer at the GPIO pins"
FLOATING = "the programmer does not drive"


# The line of --detectset (patch 0024): "--detectset: Megabyter in programmer slots 1,3,5: --slotlist 1,3,5 ..."
_DETECTSET = re.compile(r"^--detectset: (.+) in programmer slots? ([1-5](?:,[1-5])*): --slotlist ")
_DETECTSET_TYPES = {"Megabyter": o.MEGABYTER, "Gmod2": o.GMOD2, "Gmod2 DIY": o.GMOD2DIY, "C64MegaCart": o.C64MEGACART,
                    "EasyFlash 3": o.EF3, "EasyFlash 1": o.EF1, "Retro Replay": o.RETROREPLAY, "IDE64": o.IDE64,
                    "RR-Net MK3": o.RRNETMK3}


def parse_detectset(output: str) -> Optional[Tuple[str, List[int]]]:
    """The cartridge type (key) and the programmer slots --detectset set, None when it set nothing."""
    for line in output.splitlines():
        m = _DETECTSET.match(line.strip("\r"))
        if m and m.group(1) in _DETECTSET_TYPES:
            return _DETECTSET_TYPES[m.group(1)], [int(x) for x in m.group(2).split(",")]
    return None


def programmer_problem(output: str) -> str:
    """The line of --detect about the programmer at the GPIO pins, "" when it is there."""
    for line in output.splitlines():
        if NO_PROGRAMMER in line or FLOATING in line:
            return line.strip()
    return ""
