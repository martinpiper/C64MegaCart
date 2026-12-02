"""Reads the game scripts of the repository (cartridges/megabyter/*.sh, cartridges/gmod2/*.sh) into a command of the GUI.

Two forms are understood:
- the scripts since 2026-11-24: `exec .../flash_game.sh <megabyter|gmod2> <image.faf> [eeprom.fae] "$@"`
- a direct PiCartTool command line, as the scripts were before: `.../PiCartTool --waitbutton --slots 5 ... --loop`
"""
import shlex
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from . import options as o

# The cartridge type options of flash_game.sh, the same as options.PRESETS
FLASH_GAME_TYPES = {"megabyter": o.MEGABYTER, "gmod2": o.GMOD2}
VALUE_FLAGS = ("--slots", "--activeslot", "--cfwdci", "--crdms", "--cfct", "--cfrdd")


@dataclass
class Loaded:
    source: str                               # "flash_game.sh" or "PiCartTool"
    cart: Optional[str] = None                # cartridge type key, None: leave it
    slots: Optional[int] = None
    active: Optional[int] = None
    config: Optional[str] = None              # None: the preset of the type
    steps: List[Tuple[Optional[str], List[str]]] = field(default_factory=list)  # (flag, values); flag None: raw words
    note: str = ""


def _words(line: str) -> List[str]:
    try:
        return shlex.split(line, comments=True)
    except ValueError:
        return []


def _flash_game(words: List[str]) -> Optional[Loaded]:
    if len(words) < 2 or words[0] not in FLASH_GAME_TYPES:
        return None
    kind, image, rest = words[0], words[1], words[2:]
    loaded = Loaded("flash_game.sh", cart=FLASH_GAME_TYPES[kind], slots=5)
    eeprom = None
    if kind == "gmod2" and rest and not rest[0].startswith("-") and rest[0] != "$@":
        eeprom = rest.pop(0)
    i = 0
    while i < len(rest):
        if rest[i] == "--slots" and i + 1 < len(rest):
            loaded.slots = int(rest[i + 1])
            i += 1
        i += 1
    loaded.steps = [("--erase", []), ("--write", [image])]
    if eeprom:
        loaded.steps += [("--eraseserial", []), ("--writeserial", [eeprom])]
    loaded.note = ("flash_game.sh also checks the slots with --detect before and reads every slot back after; "
                   "the GUI runs only the PiCartTool part (use Detect and Read flash for the rest)")
    return loaded


def _picarttool(words: List[str]) -> Loaded:
    args = [a for a in words if a not in ("--loop", "-l")]
    loaded = Loaded("PiCartTool")
    config: List[str] = []
    while args and args[0] in o.CONFIG_FLAGS and args[0] != "--ef3noconfirm":
        flag = args.pop(0)
        if flag in VALUE_FLAGS and args:
            value = args.pop(0)
            if flag == "--slots":
                loaded.slots = int(value)
            elif flag == "--activeslot":
                loaded.active = int(value)
            else:
                config += [flag, value]
        else:
            config.append(flag)
    loaded.config = " ".join(config)
    loaded.steps = [(None, args)]
    loaded.note = "without --loop"
    return loaded


def parse(text: str) -> Optional[Loaded]:
    """The command of a script, or None when it has neither form."""
    for line in text.splitlines():
        words = _words(line)
        for i, w in enumerate(words):
            if w.endswith("flash_game.sh"):
                return _flash_game(words[i + 1:])
            if w.endswith("PiCartTool") or w.endswith("PiCartToolSim"):
                return _picarttool(words[i + 1:])
    return None
