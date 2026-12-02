"""Mass flashing: the state of one programmer that runs flash_game.sh round after round, read from its output. No Qt in
here.

flash_game.sh prints fixed lines (see flash_game.sh of the repository):
  >>> Round 3: insert 5 Megabyters, then press the button (the LED blinks)
      --detect found no Megabyter, again in 1 s
  !!! Only 4 of 5 slots hold a Megabyter, nothing was written:
  Erasing... / Writing... / Got bytes 8192 for bank 12 / Verifying 128 banks, ...   (PiCartTool)
      Slot 2: flash OK          or   flash FAIL, 12 bytes wrong, first at $1f00   (, EEPROM OK)
  === Round 3: 5 of 5 right (15 right, 0 wrong so far). Take them out.
  !!! PiCartTool ended with exit code 1 while writing
  Error! Waiting for button...                                   (PiCartTool: a byte could not be written)
"""
import re
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

# States, in the order of a round
IDLE = "idle"
WAITING = "waiting for the button"
CHECKING = "checking the cartridges"
WRONG = "wrong cartridges"
ERASING = "erasing"
WRITING = "writing"
VERIFYING = "reading back"
DONE = "round done"
ERROR = "error"
STOPPED = "stopped"

_ROUND = re.compile(r"^>>> Round (\d+): (?:insert )?(\d+) ")
_ROUND_SLOTS = re.compile(r"\(slots ([\d,]+)\)")
_ONLY = re.compile(r"^!!! Only (\d+) of (\d+) slots")
_BANK = re.compile(r"^Got bytes \d+ for bank (\d+)")
_SLOT = re.compile(r"^\s+Slot (\d+): (.*)$")
_WRITTEN = re.compile(r"^=== Round (\d+) written \(no read back\)")
_END = re.compile(r"^=== Round (\d+): (\d+) of (\d+) right \((\d+) right, (\d+) wrong so far\)")


@dataclass
class Programmer:
    """What one programmer does, after the lines of flash_game.sh it printed."""
    name: str
    state: str = IDLE
    round: int = 0
    slots: int = 5
    slots_used: List[int] = field(default_factory=lambda: [1, 2, 3, 4, 5])   # from ">>> Round … (slots 1,3,5)"
    good: int = 0                 # cartridges written and read back right, all rounds
    bad: int = 0                  # read back wrong
    unverified: int = 0           # written without a read back (--noverify)
    rounds_done: int = 0          # rounds with a read back (=== Round lines)
    bank: int = -1                # the bank PiCartTool writes now
    results: Dict[int, str] = field(default_factory=dict)   # slot -> "OK" or the FAIL text, of this round
    message: str = ""             # the last note (wrong cartridges, an error)
    round_started: Optional[float] = None
    last_round: Optional[float] = None    # seconds of the last round, from the button to the end of the read back
    clock: Callable[[], float] = time.monotonic
    _rest: str = ""

    def feed(self, text: str) -> bool:
        """Takes output of the script (any pieces). Returns True when the state changed."""
        changed = False
        self._rest += text.replace("\r", "")
        while "\n" in self._rest:
            line, self._rest = self._rest.split("\n", 1)
            changed = self.line(line) or changed
        return changed

    def line(self, line: str) -> bool:
        m = _ROUND.match(line)
        if m:
            self.round, self.slots = int(m.group(1)), int(m.group(2))
            listed = _ROUND_SLOTS.search(line)
            self.slots_used = [int(s) for s in listed.group(1).split(",")] if listed else \
                list(range(1, self.slots + 1))
            # With the button of each programmer it waits now; a round of --round (one button for all) checks at once
            waits = "press the button" in line
            self.state, self.results, self.bank, self.message = WAITING if waits else CHECKING, {}, -1, ""
            if not waits:
                self.round_started = self.clock()
            return True
        if "--detect found no" in line:
            self.state, self.message = CHECKING, line.strip()
            return True
        m = _ONLY.match(line)
        if m:
            self.state = WRONG
            self.message = "only %s of %s slots hold the right cartridge, nothing written" % (m.group(1), m.group(2))
            return True
        if line.startswith("Erasing"):
            if self.state in (WAITING, WRONG, IDLE) or self.round_started is None:
                self.round_started = self.clock()
            self.state, self.message = ERASING, ""
            return True
        if line.startswith("Writing..."):
            if self.round_started is None or self.state in (WAITING, CHECKING, WRONG, IDLE):
                self.round_started = self.clock()
            self.state = WRITING
            return True
        m = _BANK.match(line)
        if m:
            self.bank, self.state = int(m.group(1)), WRITING
            return True
        if line.startswith("Verifying"):
            self.state = VERIFYING
            return True
        if line.startswith("Error! Waiting for button"):
            self.state = ERROR
            self.message = "a byte could not be written: PiCartTool waits for the button (or Stop)"
            return True
        if line.startswith("!!! PiCartTool ended with exit code"):
            self.state, self.message = ERROR, line[4:].strip()
            return True
        m = _SLOT.match(line)
        if m:
            self.state = VERIFYING
            self.results[int(m.group(1))] = m.group(2).strip()
            return True
        m = _WRITTEN.match(line)
        if m:
            self.round = int(m.group(1))
            self.rounds_done += 1
            self.unverified += self.slots
            self.state, self.message = DONE, ""
            if self.round_started is not None:
                self.last_round = self.clock() - self.round_started
                self.round_started = None
            return True
        m = _END.match(line)
        if m:
            self.round = int(m.group(1))
            self.rounds_done += 1
            # Counted here round by round: a round of --round is a run of its own, its "so far" starts at 0
            right, used = int(m.group(2)), int(m.group(3))
            self.good += right
            self.bad += used - right
            self.state = DONE if int(m.group(2)) == int(m.group(3)) else ERROR
            if self.state == ERROR:
                wrong = [str(s) for s, r in sorted(self.results.items()) if "FAIL" in r]
                self.message = "slot %s read back wrong" % ", ".join(wrong) if wrong else "not all slots right"
            if self.round_started is not None:
                self.last_round = self.clock() - self.round_started
                self.round_started = None
            return True
        return False

    def failed_slots(self) -> List[int]:
        return [s for s, r in sorted(self.results.items()) if "FAIL" in r]

    def status_text(self) -> str:
        """For the column Status of the overview."""
        if self.state == WRITING and self.bank >= 0:
            text = "writing, bank %d" % self.bank
        elif self.state == VERIFYING:
            text = "reading back, slot %d of %d" % (len(self.results), self.slots)
        else:
            text = self.state
        if self.message and self.state in (WRONG, ERROR, CHECKING):
            text += ": " + self.message
        return text

    def results_text(self) -> str:
        return " ".join("%d %s" % (s, "OK" if r.startswith("flash OK") and "FAIL" not in r else "FAIL")
                        for s, r in sorted(self.results.items()))


def totals(programmers: List[Programmer]) -> str:
    good = sum(p.good for p in programmers)
    bad = sum(p.bad for p in programmers)
    rounds = sum(p.rounds_done for p in programmers)
    unverified = sum(p.unverified for p in programmers)
    text = "%d cartridges right, %d wrong, %d rounds" % (good, bad, rounds)
    return text + (", %d written without a read back" % unverified if unverified else "")
