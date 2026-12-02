"""The services and timers of a Raspberry Pi (systemd): read them, and switch them on or off for good.

Only units that can be switched (enabled or disabled; static, masked and generated ones can not) are listed. The ones
that keep the Pi reachable can never be switched off: SSH (the GUI talks to the Pi through it) and what the network
needs to come up (avahi-daemon too: it answers for the .local name of the Pi)."""

import fnmatch
import re
import shlex
from dataclasses import dataclass
from typing import Dict, List, Optional

# Never switched off: SSH, and what a Pi needs to be reachable over the network and to boot
PROTECTED = ("ssh", "sshd", "ssh*", "sshswitch", "regenerate_ssh_host_keys", "dbus", "dbus-*", "systemd-*",
             "networking", "NetworkManager", "NetworkManager-*", "dhcpcd", "wpa_supplicant", "wpa_supplicant@*",
             "getty@*", "serial-getty@*", "user@*", "polkit", "udev", "cron", "rsyslog", "keyboard-setup",
             "console-setup", "rpi-eeprom-update", "raspi-config", "avahi-daemon")

# Not needed for the programmer (TODO.md, "Services on the Pis that the programmer does not need", piper1 2026-11-24)
NOT_NEEDED = {
    "bluetooth": "Bluetooth",
    "hciuart": "the UART of the Bluetooth chip",
    "ModemManager": "mobile modems; it also probes every new ttyACM, which crashed piper1 with a TeensyROM",
    "triggerhappy": "keyboard hotkeys",
    "rpi-display-backlight": "the backlight of a display (no display)",
    "udisks2": "automount of USB drives",
    "man-db.timer": "rebuilds the man page index every day",
}

MARK = "@@picartgui-units@@"
COMMAND = ("systemctl list-unit-files --type=service,timer --no-legend --no-pager; echo %s; "
           "systemctl list-units --type=service,timer --all --no-legend --no-pager --plain" % MARK)


@dataclass
class Unit:
    name: str               # bluetooth, man-db.timer (".service" left out)
    enabled: bool           # starts at boot
    active: str             # active, inactive, failed, ...
    sub: str                # running, exited, dead, waiting, ...
    description: str

    @property
    def protected(self) -> bool:
        return is_protected(self.name)

    @property
    def hint(self) -> str:
        return NOT_NEEDED.get(self.name, "")


def short(unit: str) -> str:
    return unit[:-len(".service")] if unit.endswith(".service") else unit


def is_protected(name: str) -> bool:
    base = short(name)
    return any(fnmatch.fnmatchcase(base, pattern) for pattern in PROTECTED)


def parse(output: str) -> List[Unit]:
    """The units of COMMAND that can be switched: enabled or disabled in list-unit-files, with the state and the
    description of list-units (a unit that is not loaded is inactive)."""
    files, _, units = output.partition(MARK)
    states: Dict[str, str] = {}
    for line in files.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].endswith((".service", ".timer")):
            states[parts[0]] = parts[1]
    running: Dict[str, tuple] = {}
    for line in units.splitlines():
        parts = line.split(None, 4)
        if len(parts) >= 4 and parts[0].endswith((".service", ".timer")):
            running[parts[0]] = (parts[2], parts[3], parts[4] if len(parts) > 4 else "")
    out = []
    for unit, state in sorted(states.items(), key=lambda x: short(x[0]).lower()):
        if state not in ("enabled", "disabled") or unit.endswith("@.service") or unit.endswith("@.timer"):
            continue
        active, sub, description = running.get(unit, ("inactive", "dead", ""))
        out.append(Unit(short(unit), state == "enabled", active, sub, description))
    return out


def change_command(name: str, on: bool) -> str:
    """The command that switches a unit on (enable --now) or off (disable --now) for good."""
    if not on and is_protected(name):
        raise ValueError("%s can not be switched off: the Pi must stay reachable over SSH" % name)
    if not re.fullmatch(r"[A-Za-z0-9@._:-]+", name):
        raise ValueError("%s is not the name of a unit" % name)
    unit = name if "." in name else name + ".service"
    return "sudo -n systemctl %s --now %s" % ("enable" if on else "disable", shlex.quote(unit))


def changes(units: List[Unit], wanted: Dict[str, bool]) -> List[tuple]:
    """(name, on) of the units whose wanted state differs from now; protected units are never switched off."""
    out = []
    for u in units:
        on = wanted.get(u.name, u.enabled)
        if on != u.enabled and not (u.protected and not on):
            out.append((u.name, on))
    return out


def find(units: List[Unit], name: str) -> Optional[Unit]:
    return next((u for u in units if u.name == name), None)
