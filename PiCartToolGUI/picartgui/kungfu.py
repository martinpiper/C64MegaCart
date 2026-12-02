"""Kung Fu Flash on the Pi: --detect can not name it (it needs a PHI2 clock and drives no data in the programmer), but
with the slot power on (J1 open) it shows up over USB as an STM32 virtual COM port (0483:5740, "Kung Fu Flash"), and
with BOOT0 set to +3.3V on J4 as the STM32 bootloader in DFU mode (0483:df11). The firmware is written with dfu-util
(dfu-util -a 0 -s 0x08000000 -D KungFuFlash_v1.xx.upd). The Pi needs dfu-util and a udev rule that keeps ModemManager
away from the serial port (as the PJRC rule does for the TeensyROM). No Qt in here.

The Kung Fu Flash 2 (STM32H7, https://codeberg.org/KimJorgensen/KungFuFlash2) has the same USB ID, but its product name
is "Kung Fu Flash 2", and it needs its own firmware (KungFuFlash_v2.xx.upd, 128 KB; v1.xx is for the first one). Its
BOOT0 jumper is on J1, and it is powered over USB as well (a Schottky diode from VBUS and one from the +5V of the C64),
so it shows up over USB with the slot power off."""
import re
from dataclasses import dataclass
from typing import List

VENDOR = "0483"   # STMicroelectronics
USB_IDS = {
    "5740": "Kung Fu Flash (USB serial)",
    "df11": "STM32 bootloader in DFU mode (Kung Fu Flash with BOOT0 set)",
}

RULE_FILE = "/etc/udev/rules.d/49-kungfuflash.rules"
# ModemManager probes every new ttyACM (it crashed piper1 with a TeensyROM), the port without echo as the PJRC rule
RULE = ('# Kung Fu Flash (STM32 virtual COM port) and the STM32 bootloader in DFU mode: no ModemManager, no echo\n'
        'ATTRS{idVendor}=="0483", ATTRS{idProduct}=="5740", ENV{ID_MM_DEVICE_IGNORE}="1"\n'
        'ATTRS{idVendor}=="0483", ATTRS{idProduct}=="df11", ENV{ID_MM_DEVICE_IGNORE}="1", MODE:="0666"\n'
        'KERNEL=="ttyACM*", ATTRS{idVendor}=="0483", ATTRS{idProduct}=="5740", MODE:="0666", '
        'RUN:="/bin/stty -F /dev/%k raw -echo"\n')

# Prints "rule yes|no", "dfu <path> <version>" or "dfu no", and "modemmanager <state>" (active, inactive, ...)
CHECK = ('if grep -qs "0483.*5740.*ID_MM_DEVICE_IGNORE" /etc/udev/rules.d/*.rules /lib/udev/rules.d/*.rules; '
         'then echo "rule yes"; else echo "rule no"; fi; '
         'p=$(PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin command -v dfu-util); '
         'if [ -n "$p" ]; then echo "dfu $p $("$p" --version 2>/dev/null | head -1 | sed "s/^dfu-util //")"; '
         'else echo "dfu no"; fi; '
         'echo "modemmanager $(systemctl is-active ModemManager 2>/dev/null || true)"')


@dataclass
class Device:
    product_id: str
    name: str
    line: str
    model: int = 1          # 1: Kung Fu Flash, 2: Kung Fu Flash 2 (by the USB product name)


# The firmware and the DFU jumper of each model
MODELS = {
    1: ("Kung Fu Flash", "KungFuFlash_v1.xx.upd of https://codeberg.org/KimJorgensen/KungFuFlash/releases",
        "BOOT0 to +3.3V on J4, J1 open (the power comes from the slot)"),
    2: ("Kung Fu Flash 2", "KungFuFlash_v2.xx.upd of https://codeberg.org/KimJorgensen/KungFuFlash2/releases",
        "BOOT0 to +3.3V on J1 (it is powered over USB)"),
}


@dataclass
class Status:
    rule: bool
    dfu: bool
    dfu_path: str = ""
    dfu_version: str = ""
    modemmanager: bool = False   # ModemManager runs: without the rule it probes /dev/ttyACM0 of the Kung Fu Flash

    def missing(self) -> List[str]:
        out = []
        if not self.dfu:
            out.append("dfu-util")
        if not self.rule:
            out.append("the udev rule %s" % RULE_FILE)
        return out


def parse_lsusb(output: str) -> List[Device]:
    """The Kung Fu Flash devices in the output of lsusb (other STM32 devices are left out). The lines "USBDEV
    0483:5740 <product>" of the probe (the product names of sysfs) tell the Kung Fu Flash 2 from the first one."""
    second = re.search(r"^USBDEV %s:5740 Kung Fu Flash 2\s*$" % VENDOR, output, re.M) is not None
    devices = []
    for line in output.splitlines():
        if line.startswith("USBDEV"):
            continue
        m = re.search(r"\bID %s:([0-9a-fA-F]{4})\b" % VENDOR, line)
        if m and m.group(1).lower() in USB_IDS:
            pid = m.group(1).lower()
            model = 2 if second and pid == "5740" else 1
            name = USB_IDS[pid].replace("Kung Fu Flash", "Kung Fu Flash 2", 1) if model == 2 else USB_IDS[pid]
            devices.append(Device(pid, name, line.strip(), model))
    return devices


def parse_check(output: str) -> Status:
    m = re.search(r"^dfu (/\S+) ?(\S*)", output, re.M)
    mm = re.search(r"^modemmanager active\s*$", output, re.M) is not None
    if m:
        return Status("rule yes" in output, True, m.group(1), m.group(2), mm)
    return Status("rule yes" in output, False, modemmanager=mm)


MODEMMANAGER_TEXT = ("ModemManager runs on %s. It opens every new USB serial port (/dev/ttyACM0) and sends modem commands "
                     "to it; with a TeensyROM this crashed piper1 twice. The udev rule %s keeps it away from the Kung Fu "
                     "Flash; ModemManager itself is not needed for the programmer and can be switched off in the "
                     "settings of the Pi → Services….")


def install_script(status: Status) -> str:
    """A bash script for root: dfu-util from the package (when it is missing) and the udev rule (when it is missing)."""
    parts = ["set -e"]
    if not status.dfu:
        parts += ['echo "Installing dfu-util"',
                  "DEBIAN_FRONTEND=noninteractive apt-get install -y dfu-util",
                  "dfu-util --version | head -1"]
    if not status.rule:
        parts += ["cat > %s <<'EOF'\n%sEOF" % (RULE_FILE, RULE),
                  "chmod 644 %s" % RULE_FILE,
                  "udevadm control --reload-rules",
                  "udevadm trigger",
                  'echo "Installed %s"' % RULE_FILE]
    return "\n".join(parts)
