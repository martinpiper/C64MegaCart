"""TeensyROM on the Pi: --detect can not name it (it needs a PHI2 clock and drives no data in the programmer), but with
the slot power on it shows up over USB. For the USB side the Pi needs the PJRC udev rule (without it ModemManager and
the echo of /dev/ttyACM0 send the output of the TeensyROM back to it as commands; a single "e" resets its EEPROM) and
teensy_loader_cli for firmware updates. No Qt in here."""
import re
from dataclasses import dataclass, field
from typing import List

# The hint of --detect for a slot that pulls _GAME or _EXROM but drives no data
HINT = "needs a PHI2 clock"

# USB IDs of a Teensy (vendor 16c0, PJRC)
USB_IDS = {
    "0489": "TeensyROM",
    "0483": "Teensy (USB serial, the TeensyROM while it starts)",
    "0478": "Teensy bootloader (HalfKay)",
}

# PiCartTool --run: the power on, then the USB devices (the TeensyROM needs about 2 to 4 s to show up); all of them, so
# the same run finds a Kung Fu Flash too (kungfu.py)
PROBE_RUN = ("sleep 5; lsusb || true; for d in /sys/bus/usb/devices/*/; do [ -f \"$d/idVendor\" ] && "
             "echo \"USBDEV $(cat \"$d/idVendor\"):$(cat \"$d/idProduct\") $(cat \"$d/product\" 2>/dev/null)\"; done; true")

RULE_URL = "https://www.pjrc.com/teensy/00-teensy.rules"
RULE_FILE = "/etc/udev/rules.d/00-teensy.rules"

# teensy_loader_cli 2.2 (the package of Debian and Raspberry Pi OS) gives up at the first block of a Teensy 4.1 ("error
# writing to Teensy", the erase takes longer than its timeout); 2.3 waits 45 s
LOADER_MIN = (2, 3)
LOADER_COMMIT = "03fca41"


def loader_build(local: str) -> str:
    """The commands to build teensy_loader_cli 2.3 on the Pi, in the local/ folder of the GUI on the Pi (layout.Place.local:
    the home folder stays clean, local/ is in .gitignore)."""
    import shlex
    local = shlex.quote(local.rstrip("/"))
    return ("sudo apt-get install -y git build-essential libusb-dev\n"
            "mkdir -p %s && cd %s\n"
            "git clone https://github.com/PaulStoffregen/teensy_loader_cli\n"
            "cd teensy_loader_cli && git checkout %s && make\n"
            "sudo install -m 755 teensy_loader_cli /usr/local/bin/teensy_loader_cli" % (local, local, LOADER_COMMIT))

# Prints "udev yes|no" (a rule that keeps ModemManager away from 16c0 devices) and "loader <path> <version>" or
# "loader no"; the version is the one the program prints with -v (it is in the program file)
CHECK = ('if grep -qs "16c0.*ID_MM_DEVICE_IGNORE" /etc/udev/rules.d/*.rules /lib/udev/rules.d/*.rules; '
         'then echo "udev yes"; else echo "udev no"; fi; '
         'p=$(PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin command -v teensy_loader_cli); '
         'if [ -n "$p" ]; then echo "loader $p $(grep -ao "Command Line, Version [0-9.]*" "$p" | head -1 | '
         'sed "s/.*Version //")"; else echo "loader no"; fi')


@dataclass
class Status:
    udev: bool
    loader: bool
    loader_path: str = ""
    loader_version: str = ""

    def loader_ok(self) -> bool:
        try:
            return self.loader and tuple(int(x) for x in self.loader_version.split(".")[:2]) >= LOADER_MIN
        except ValueError:
            return False

    def missing(self) -> List[str]:
        out = []
        if not self.udev:
            out.append("udev rule %s (PJRC)" % RULE_FILE)
        if not self.loader:
            out.append("teensy_loader_cli %d.%d or newer" % LOADER_MIN)
        elif not self.loader_ok():
            out.append("teensy_loader_cli %d.%d or newer (%s is version %s)"
                       % (LOADER_MIN + (self.loader_path, self.loader_version or "unknown")))
        return out


@dataclass
class Device:
    product_id: str
    name: str
    line: str = field(default="")


def has_hint(description: str) -> bool:
    return HINT in description


def parse_lsusb(output: str) -> List[Device]:
    """The Teensy devices in the output of lsusb -d 16c0: (other 16c0 devices, for example V-USB, are left out)."""
    devices = []
    for line in output.splitlines():
        m = re.search(r"\bID 16c0:([0-9a-fA-F]{4})\b", line)
        if m and m.group(1).lower() in USB_IDS:
            pid = m.group(1).lower()
            devices.append(Device(pid, USB_IDS[pid], line.strip()))
    return devices


def parse_check(output: str) -> Status:
    m = re.search(r"^loader (/\S+) ?([0-9.]*)\s*$", output, re.M)
    if m:
        return Status("udev yes" in output, True, m.group(1), m.group(2))
    return Status("udev yes" in output, False)


def install_script(status: Status) -> str:
    """A bash script for root that installs the udev rule when it is missing. The rule is downloaded into a temporary
    folder and only installed when it is the PJRC rule (it has ID_MM_DEVICE_IGNORE for 16c0). teensy_loader_cli is
    not installed here: the package has 2.2, which does not work with the Teensy 4.1 (see loader_build())."""
    parts = ["set -e"]
    if not status.udev:
        parts += [
            'tmp=$(mktemp -d)',
            'echo "Downloading %s"' % RULE_URL,
            '(command -v wget > /dev/null && wget -q -O "$tmp/rules" %s) || curl -fsSL -o "$tmp/rules" %s'
            % (RULE_URL, RULE_URL),
            'grep -q "16c0.*ID_MM_DEVICE_IGNORE" "$tmp/rules" || { echo "The file is not the PJRC rule:"; '
            'cat "$tmp/rules"; rm -r "$tmp"; exit 1; }',
            'grep -v "^#" "$tmp/rules" | grep -v "^[[:space:]]*$"',
            'install -m 644 "$tmp/rules" %s' % RULE_FILE,
            'rm -r "$tmp"',
            'udevadm control --reload-rules',
            'udevadm trigger',
            'echo "Installed %s"' % RULE_FILE,
        ]
    return "\n".join(parts)
