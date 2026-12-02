"""Turbo Chameleon 64 (V1 and V2) on the Pi: it is not used in a programmer slot (its core only runs as a cartridge with a
PHI2 clock, and it draws about 420 mA), but over USB with its own power supply. Its 16 MB flash (16 slots of 1 MB, the
Chameleon core with the menu in slot 0) is read and written with chacocmd of https://gitlab.icomp.de/chameleon-dev/chaco
(submodule chaco/, built by build_chacocmd.sh into local/chaco/chacocmd of the repository). USB ID 18d8:201d. See
cartridges/turbochameleon64/README.md. No Qt in here.

The version (V1 or V2) is not given by chacocmd; the official flasher reads the flash ID. The GUI takes it from the name
of the core in slot 0 (chacocmd --info): chacocmd and the flasher name it after the file, "chameleon beta9r v2" for
chameleon_beta9r_v2.rbf (V2) and "chameleon beta9r" for chameleon_beta9r.rbf (V1)."""
import re
import shlex
from dataclasses import dataclass
from typing import List, Optional

VENDOR = "18d8"
PRODUCT = "201d"
USB_ID = "%s:%s" % (VENDOR, PRODUCT)
CHACOCMD = "local/chaco/chacocmd"           # in the repository on the Pi
RULE_SOURCE = "cartridges/turbochameleon64/99-chameleon.rules"
RULE_FILE = "/etc/udev/rules.d/99-chameleon.rules"
FLASH_BYTES = 16 * 1024 * 1024
SLOT_BYTES = 1024 * 1024
PACKAGES = ("build-essential", "libusb-1.0-0-dev")


def check_command(repo: str) -> str:
    """A shell command (as the user) that prints "usb yes|no", "chacocmd yes|no", "submodule yes|no", "libusb yes|no" and
    "rule yes|no" for the repository on the Pi."""
    r = shlex.quote(repo)
    return ('if lsusb -d %s > /dev/null 2>&1; then echo "usb yes"; else echo "usb no"; fi; '
            'if [ -x %s/%s ]; then echo "chacocmd yes"; else echo "chacocmd no"; fi; '
            'if [ -f %s/chaco/chacocmd/chacocmd.c ]; then echo "submodule yes"; else echo "submodule no"; fi; '
            'if [ -f /usr/include/libusb-1.0/libusb.h ] && command -v gcc > /dev/null; then echo "libusb yes"; '
            'else echo "libusb no"; fi; '
            'if grep -qs "18d8.*201d" /etc/udev/rules.d/*.rules; then echo "rule yes"; else echo "rule no"; fi'
            % (USB_ID, r, CHACOCMD, r))


@dataclass
class Status:
    usb: bool
    chacocmd: bool
    submodule: bool
    libusb: bool
    rule: bool

    def missing(self) -> List[str]:
        """What the Pi needs for chacocmd. The udev rule is not needed by the GUI (it runs chacocmd as root through
        PiCartTool --run), only for chacocmd by hand."""
        out = []
        if not self.libusb:
            out.append("gcc and libusb-1.0 (%s)" % " ".join(PACKAGES))
        if not self.chacocmd:
            out.append("chacocmd (%s, built by build_chacocmd.sh%s)"
                       % (CHACOCMD, "" if self.submodule else " from the chaco submodule, about 250 MB"))
        if not self.rule:
            out.append("the udev rule %s" % RULE_FILE)
        return out


def parse_check(output: str) -> Status:
    def yes(word):
        return re.search(r"^%s yes\s*$" % word, output, re.M) is not None
    return Status(yes("usb"), yes("chacocmd"), yes("submodule"), yes("libusb"), yes("rule"))


def install_script(status: Status, repo: str) -> str:
    """A bash script for root: the packages, the udev rule, and chacocmd built as the user who called sudo (the
    submodule and local/ belong to that user)."""
    r = shlex.quote(repo)
    parts = ["set -e"]
    if not status.libusb:
        parts += ['echo "Installing %s"' % " ".join(PACKAGES),
                  "DEBIAN_FRONTEND=noninteractive apt-get install -y %s" % " ".join(PACKAGES)]
    if not status.rule:
        parts += ["install -m 644 %s/%s %s" % (r, RULE_SOURCE, RULE_FILE),
                  "udevadm control --reload-rules",
                  "udevadm trigger",
                  'echo "Installed %s"' % RULE_FILE]
    if not status.chacocmd:
        parts += ['u="$SUDO_USER"; if [ -z "$u" ]; then u=$(stat -c %%U %s); fi' % r,
                  'echo "Building chacocmd as $u (fetches the chaco submodule when it is missing)"',
                  "runuser -u \"$u\" -- %s/build_chacocmd.sh" % r]
    return "\n".join(parts)


def version_from_info(info: str) -> Optional[str]:
    """V1 or V2 from the name of the core in slot 0 of chacocmd --info, None when it is not a Chameleon core."""
    m = re.search(r"^ ?0:\s+(.*)$", info, re.M)
    if not m or m.group(1).strip().startswith("empty"):
        return None
    name = m.group(1)[:41].strip().lower()
    if not name.startswith("chameleon"):
        return None
    return "V2" if name.split()[-1] == "v2" else "V1"


def version_from_core(path: str) -> Optional[str]:
    """V1 or V2 from the file name of a core (chameleon_beta9r.rbf, chameleon_beta9r_v2.rbf), None for another .rbf."""
    name = path.replace("\\", "/").rsplit("/", 1)[-1].lower()
    if not (name.startswith("chameleon") and name.endswith(".rbf")):
        return None
    return "V2" if name.endswith("v2.rbf") else "V1"


NOT_IN_SLOT = ("The Turbo Chameleon is used over USB with its own power (V2: Mini-USB with 1000 mA, V1: the breakout "
               "cable), not in a programmer slot: its core only runs as a cartridge with a PHI2 clock, and it draws "
               "about 420 mA.")
