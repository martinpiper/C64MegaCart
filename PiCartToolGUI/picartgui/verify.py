"""Reads the lines of PiCartTool --verify and --verifyserial (patch 0020): every used slot compared with a file.

  Verify slot 2: OK                       or   Verify slot 2: FAIL, 12 bytes wrong, first at $1f00
  Verify slot 2: OK (3 bytes only right with a second read)
  Verify serial slot 2: OK                (the serial EEPROM of a Gmod2)

No Qt in here."""
import re
from typing import Dict, List

_LINE = re.compile(r"^Verify (serial )?slot (\d): (.*)$")
MISSING = "FAIL, not compared"


def supported(output: str) -> bool:
    """False for a PiCartTool built without patch 0020: it does not know the option."""
    return "Unknown argument: --verify" not in output


def parse(output: str, slots: List[int], eeprom: bool) -> Dict[int, str]:
    """slot -> "flash OK" or "flash FAIL, ..." (with the EEPROM: ", EEPROM OK" after it), as flash_game.sh prints it.
    A slot without its line is a FAIL."""
    flash: Dict[int, str] = {}
    serial: Dict[int, str] = {}
    for line in output.replace("\r", "").split("\n"):
        m = _LINE.match(line)
        if m:
            (serial if m.group(1) else flash)[int(m.group(2))] = m.group(3).strip()
    out = {}
    for n in slots:
        text = "flash " + flash.get(n, MISSING)
        if eeprom:
            text += ", EEPROM " + serial.get(n, MISSING)
        out[n] = text
    return out

