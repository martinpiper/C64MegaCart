"""The progress lines of ef3cpld.py (EF3CPLD_PROGRESS=1) in the output of a run. No Qt in here."""
import re
from typing import List, Tuple

MARK = "@progress "
LINE = re.compile(r"@progress (\w+) (\d+)\r?\n?$")


class Filter:
    """Takes the lines "@progress <phase> <percent>" out of the output, which comes in pieces of any length."""

    def __init__(self):
        self.held = ""          # the start of a line that may become a progress line
        self.line_start = True

    def feed(self, text: str) -> Tuple[str, List[Tuple[str, int]]]:
        """The output without the progress lines, and (phase, percent) of those lines."""
        out = []
        found = []
        for piece in re.findall(r"[^\n]*\n|[^\n]+", self.held + text):
            if self.line_start and not piece.endswith("\n") and (piece.startswith(MARK) or MARK.startswith(piece)):
                self.held = piece
                return "".join(out), found
            m = LINE.match(piece) if self.line_start else None
            if m:
                found.append((m.group(1), min(100, int(m.group(2)))))
            else:
                out.append(piece)
            self.line_start = piece.endswith("\n")
        self.held = ""
        return "".join(out), found

    def flush(self) -> str:
        held, self.held = self.held, ""
        return held
