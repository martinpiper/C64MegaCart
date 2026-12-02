"""The state of a Raspberry Pi: temperature, core voltage and throttling (vcgencmd get_throttled). An under-voltage is
a usual reason for writes that fail now and then. No Qt in here."""
import re
from dataclasses import dataclass
from typing import Optional

COMMAND = "vcgencmd get_throttled; vcgencmd measure_temp; vcgencmd measure_volts core"

# Bits of get_throttled: now (0-3) and since the start (16-19)
NOW = {0: "under-voltage", 1: "frequency capped", 2: "throttled", 3: "soft temperature limit"}
SINCE = {16: "under-voltage", 17: "frequency capped", 18: "throttled", 19: "soft temperature limit"}


@dataclass
class Health:
    throttled: int
    temperature: Optional[float]
    volts: Optional[float]

    def now(self):
        return [text for bit, text in NOW.items() if self.throttled & (1 << bit)]

    def since(self):
        return [text for bit, text in SINCE.items() if self.throttled & (1 << bit)]

    def level(self) -> str:
        """"bad" (now), "warn" (since the start) or "ok"."""
        return "bad" if self.now() else "warn" if self.since() else "ok"

    def text(self) -> str:
        parts = []
        if self.temperature is not None:
            parts.append("%.0f °C" % self.temperature)
        if self.volts is not None:
            parts.append("%.2f V" % self.volts)
        if self.now():
            parts.append("⚠ " + ", ".join(self.now()) + " now")
        elif self.since():
            parts.append("⚠ " + ", ".join(self.since()) + " since the start")
        else:
            parts.append("✓")
        return " ".join(parts)


def parse(output: str) -> Optional[Health]:
    """The output of COMMAND, or None when there is no vcgencmd (not a Raspberry Pi)."""
    m = re.search(r"throttled=0x([0-9a-fA-F]+)", output)
    if not m:
        return None
    t = re.search(r"temp=([0-9.]+)", output)
    v = re.search(r"volt=([0-9.]+)V", output)
    return Health(int(m.group(1), 16), float(t.group(1)) if t else None, float(v.group(1)) if v else None)
