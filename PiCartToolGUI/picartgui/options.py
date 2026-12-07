"""The PiCartTool options as data: what the GUI shows for each cartridge type.

Every flag here is checked against C64MegaCart/PiCartTool/ReadMe.md by tests/test_options.py, so a renamed or removed
option shows up there.
"""
import re
import shlex
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

# Kinds of arguments
INT = "int"            # decimal or $/0x hex number
TEXT = "text"
CHOICE = "choice"      # one of Arg.choices
INFILE = "infile"      # file on the Pi that PiCartTool reads (can be uploaded from this computer)
OUTFILE = "outfile"    # file on the Pi that PiCartTool writes (can be downloaded after the run)
OUTDIR = "outdir"      # folder on the Pi that PiCartTool writes into
DATETIME = "datetime"  # now or "YYYY-MM-DD HH:MM:SS"
RRNETMAC = "rrnetmac"  # MAC of an RR-Net MK3: 28:CD:4C:FF:xx:xx or only xx:xx (hexadecimal)
IPV4 = "ipv4"          # a.b.c.d, each 0-255
RRNETFWMAC = "rrnetfwmac"  # --writerrnet: empty (the MAC of the cartridge), "filemac", or a MAC as RRNETMAC


@dataclass
class Arg:
    name: str
    kind: str
    default: str = ""
    choices: Tuple[str, ...] = ()
    optional: bool = False   # may be left empty (only as the last argument)
    minimum: int = 0
    maximum: int = 0x7fffffff


@dataclass
class Action:
    flag: str
    label: str
    group: str
    types: Tuple[str, ...]
    args: List[Arg] = field(default_factory=list)
    help: str = ""
    danger: str = ""          # shown in a confirmation dialog before the run
    confirm_word: str = ""    # the user has to type this word to go on
    ef3_confirm: bool = False  # PiCartTool asks on the console; the GUI asks instead and adds --ef3noconfirm
    pgm: bool = False         # IDE64: the PGM jumper must be set before the start
    teensy: bool = False      # TeensyROM: the program button of the Teensy must be pressed after the start
    rr: bool = False          # Retro Replay: the flash jumper and the bank jumper must be set before the start
    kff: int = 0              # Kung Fu Flash 1 or 2: BOOT0 must be set before the start and removed at the button
    jtag: bool = False        # EasyFlash 3: the 4 jumpers in the JTAG position and USB to the Pi before the start
    after: Tuple[str, ...] = ()   # more PiCartTool words after the --run (Kung Fu Flash: --waitbutton, --run <check>)
    run: str = ""             # no option of its own: the command for --run (power on), {0} {1} the values (quoted)

    @property
    def key(self) -> str:
        """Unique name of the action: the flag, or "--run:<label>" for an action that is made of --run."""
        return "--run:" + self.label if self.run else self.flag


# Cartridge type keys, from the first words of the --detect line of a slot
C64MEGACART = "c64megacart"
MEGABYTER = "megabyter"
GMOD2 = "gmod2"
GMOD2DIY = "gmod2diy"
EF3 = "ef3"
EF1 = "ef1"
RETROREPLAY = "retroreplay"
IDE64 = "ide64"
RRNETMK3 = "rrnetmk3"
TEENSYROM = "teensyrom"
KUNGFU = "kungfuflash"
KUNGFU2 = "kungfuflash2"
CHAMELEON = "chameleon"   # Turbo Chameleon 64 over USB (chacocmd), not in a programmer slot
MAGICDESK = "magicdesk"
ROMCART = "romcart"
EMPTY = "empty"
OTHER = "other"
UNKNOWN = "unknown"   # not detected yet

TYPE_NAMES = {
    C64MEGACART: "C64MegaCart",
    MEGABYTER: "Megabyter",
    GMOD2: "Gmod2",
    GMOD2DIY: "DIY Gmod2 (reversed data bus)",
    EF3: "EasyFlash 3",
    EF1: "EasyFlash 1",
    RETROREPLAY: "Retro Replay",
    IDE64: "IDE64 V4.x",
    RRNETMK3: "RR-Net MK3",
    TEENSYROM: "TeensyROM (USB)",
    KUNGFU: "Kung Fu Flash (USB)",
    KUNGFU2: "Kung Fu Flash 2 (USB)",
    CHAMELEON: "Turbo Chameleon 64 (USB)",
    MAGICDESK: "Magic Desk",
    ROMCART: "ROM cartridge (8K/16K/Ultimax)",
    EMPTY: "empty",
    OTHER: "other cartridge (read only)",
    UNKNOWN: "not detected yet",
}

# The cartridge type options PiCartTool needs before the first access, as the scripts of this repository use them
PRESETS = {
    C64MEGACART: "",
    MEGABYTER: "--cfwcl --cfwdci 2 --crdms 0 --cfwec --cfub --latchpulse 8",
    GMOD2: "--cfwec --cfct 1 --latchpulse 8",
    GMOD2DIY: "--cfwec --cfct 1 --cfrev --cfrdd 2",
    EF3: "",
    EF1: "",
    RETROREPLAY: "",
    IDE64: "",
    RRNETMK3: "",
    TEENSYROM: "",
    KUNGFU: "",
    KUNGFU2: "",
    CHAMELEON: "",
    MAGICDESK: "",
    ROMCART: "",
    EMPTY: "",
    OTHER: "",
    UNKNOWN: "",
}

FLASH = (C64MEGACART, MEGABYTER, GMOD2, GMOD2DIY)
SERIAL = (GMOD2, GMOD2DIY)
# Bytes of the flash of each type
FLASH_BYTES = {GMOD2: 0x80000, GMOD2DIY: 0x80000, MEGABYTER: 0x100000, C64MEGACART: 0x200000}


def image_types(path: str, size: Optional[int] = None, eeprom: bool = False) -> Tuple[str, ...]:
    """The flash cartridge types a raw image of --write can be for, from what is known of it: the folder of the game
    in this repository (cartridges/megabyter/, cartridges/gmod2/, cartridges/gmod2diy/), an EEPROM written with it
    (only a Gmod2 has one) and its size (it must fit into the flash). All of FLASH when nothing is known."""
    types = set(FLASH)
    folder = path.replace("\\", "/")
    if "/cartridges/megabyter/" in folder:
        types &= {MEGABYTER}
    elif "/cartridges/gmod2/" in folder or "/cartridges/gmod2diy/" in folder:
        types &= set(SERIAL)
    if eeprom:
        types &= set(SERIAL)
    if size is not None:
        types &= {t for t in FLASH if size <= FLASH_BYTES[t]}
    return tuple(t for t in FLASH if t in types)
READABLE = FLASH + (OTHER, MAGICDESK, ROMCART, UNKNOWN)
ALL = (C64MEGACART, MEGABYTER, GMOD2, GMOD2DIY, EF3, EF1, RETROREPLAY, IDE64, RRNETMK3, TEENSYROM, KUNGFU, KUNGFU2, CHAMELEON, MAGICDESK, ROMCART, EMPTY,
       OTHER, UNKNOWN)

EF3_SLOT = Arg("EF3 slot", INT, "1", minimum=1, maximum=7)
EF3_NAME_SLOT = Arg("EF3 slot", INT, "1", minimum=1, maximum=15)
EF3_KERNAL = Arg("KERNAL", INT, "1", minimum=1, maximum=8)
EF3_FREEZER = Arg("Freezer", CHOICE, "1", choices=("1", "2", "3", "4"))
# Waits until the TeensyROM runs (16c0:0489, up to 20 s: after the power on or a firmware write it shows up first as
# USB Serial 0483) and a /dev/ttyACM* is there, then reads the firmware version: VersionInfo ($64 $76) with the port
# set to raw without echo (never single letters: "e" resets the settings of the TeensyROM). It still boots then and prints
# its boot messages, or the minimal firmware answers, and it shows up twice over USB (the minimal firmware, then the
# full one, then often as ttyACM1): up to 12 tries, each with the newest /dev/ttyACM* opened again and the input flushed.
TEENSY_READ_VERSION = ("t=0; until lsusb -d 16c0:0489 > /dev/null && ls /dev/ttyACM* > /dev/null 2>&1; do t=$((t + 1)); "
                       "if [ $t -ge 20 ]; then echo \"The TeensyROM does not show up over USB (16c0:0489, /dev/ttyACM*)\"; "
                       "exit 1; fi; sleep 1; done; sleep 1; python3 -I -c '"
                       "import glob,os,select,termios,time\n"
                       "text=\"No answer\"\n"
                       "for attempt in range(12):\n"
                       " try:\n"
                       "  ports=sorted(glob.glob(\"/dev/ttyACM*\"),key=os.path.getctime)\n"
                       "  if not ports: raise OSError(\"no /dev/ttyACM*\")\n"
                       "  fd=os.open(ports[-1],os.O_RDWR|os.O_NOCTTY|os.O_NONBLOCK)\n"
                       "  a=termios.tcgetattr(fd); a[0]=a[1]=a[3]=0; a[2]|=termios.CS8|termios.CREAD|termios.CLOCAL\n"
                       "  termios.tcsetattr(fd,termios.TCSANOW,a); termios.tcflush(fd,termios.TCIFLUSH)\n"
                       "  os.write(fd,bytes([0x64,0x76]))\n"
                       "  out=b\"\"; end=time.time()+2\n"
                       "  while time.time()<end:\n"
                       "   r,_,_=select.select([fd],[],[],0.2)\n"
                       "   if r:\n"
                       "    try: out+=os.read(fd,4096)\n"
                       "    except BlockingIOError: pass\n"
                       "  os.close(fd)\n"
                       "  i=out.find(bytes([0xcc,0x64]))\n"
                       "  if i>=0:\n"
                       "   text=out[i+2:].decode(\"latin1\").strip()\n"
                       "   if \"minimal\" not in text: break\n"
                       "  else: text=\"No answer: %r\" % out[:80]\n"
                       " except OSError as e: text=\"No answer: %s\" % e\n"
                       " time.sleep(1)\n"
                       "print(text)'")
TEENSY_VERSION = TEENSY_READ_VERSION
# Writes a firmware: waits up to 5 minutes for the bootloader (16c0:0478, after the program button), then writes
# without a time limit, so the power stays on until teensy_loader_cli ends, and shows the version of the new firmware.
# A hangup (the SSH connection of the GUI drops) does not stop the write: the shell and teensy_loader_cli ignore
# SIGHUP. Stop (Ctrl-C) still works.
TEENSY_FLASH = ('trap "" HUP; t=0; until lsusb -d 16c0:0478 > /dev/null; do t=$((t + 1)); if [ $t -ge 300 ]; then '
                'echo "No Teensy bootloader after 5 minutes: the program button was not pressed, nothing was written"; '
                'exit 1; fi; sleep 1; done; echo "Teensy bootloader found, writing (about 20 s, leave the power on)"; '
                'teensy_loader_cli --mcu=TEENSY41 -w -v {0} && echo "Written. The firmware of the TeensyROM now:" && '
                + TEENSY_READ_VERSION)

TEENSY_TEXT = ("After the start press the white program button on the Teensy module (TeensyROM in a case: through the small "
               "hole of the case); a window follows the run. It waits up to 5 minutes for the bootloader, then writes "
               "the file in about 20 s without a time limit: the power of the slots stays on until the write has ended. "
               "Do not press Stop while it writes. The other programmer slots should be empty. At the end it shows the "
               "version of the new firmware.")
# Kung Fu Flash and Kung Fu Flash 2 in DFU mode (BOOT0 to +3.3V: J4 on the first one, J1 on the second), with dfu-util.
# The STM32 bootloader shows up as 0483:df11; the first Kung Fu Flash gets its power from the slot (--run), the second
# one from USB as well. A hangup does not stop a write (trap HUP), Stop (Ctrl-C) still works. ({{ }}: str.format)
# It waits until dfu-util lists it, not only lsusb: on piper1 (2026-12-01) it did not show up in 2 of 5 power ons
# (dmesg: a new device without its strings), the next power on worked.
KFF_DFU = ('t=0; until dfu-util -l 2>/dev/null | grep -qi "0483:df11"; do t=$((t + 1)); if [ $t -ge 20 ]; then '
           'echo "No STM32 bootloader in DFU mode (USB 0483:df11) after 10 s: BOOT0 is not set to +3.3V (Kung Fu Flash: '
           'J4, Kung Fu Flash 2: J1), or the USB cable is missing. It also happens now and then with BOOT0 set (the '
           'Kung Fu Flash does not show up over USB after the power on): start again. Nothing was read or written"; '
           'exit 1; fi; sleep 0.5; done; echo "STM32 bootloader in DFU mode found:"; '
           'dfu-util -l 2>/dev/null | grep -i "0483:df11" | head -2')
KFF_CHECK = 'trap "" HUP; ' + KFF_DFU
# Reads the first 128 KB of the STM32 flash (the whole firmware of both: 64 KB on the first one, 128 KB on the second)
KFF_BACKUP = ('trap "" HUP; f={0}; if [ -e "$f" ]; then echo "$f is there already, choose another file name"; exit 1; '
              'fi; ' + KFF_DFU + '; dfu-util -a 0 -s 0x08000000:131072 -U "$f" > /dev/null && '
              'echo "Read 128 KB of the STM32 flash to $f. The firmware in it: $(strings -n 8 "$f" | '
              'grep -m1 "KUNG FU FLASH V" || echo "no version text found")"')


def kff_flash(major: int, size: int) -> str:
    """Writes a firmware of version major.xx (size bytes) in DFU mode, reads it back and compares it."""
    return ('trap "" HUP; f={0}; n=$(stat -c %%s "$f"); if [ "$n" != %d ] || ! grep -aq "KUNG FU FLASH V%d\\." "$f"; then '
            'echo "$f is not a firmware v%d.xx ($n bytes, %d expected): nothing was written"; exit 1; fi; '
            'echo "$f: $(strings -n 8 "$f" | grep -m1 "KUNG FU FLASH V")"; '
            % (size, major, major, size) + KFF_DFU +
            '; back=$(mktemp -u); dfu-util -a 0 -s 0x08000000 -D "$f" && dfu-util -a 0 -s 0x08000000:$n -U "$back" '
            '> /dev/null && cmp -s "$f" "$back" && echo "Written and read back the same as $f." && echo "' + KFF_REMOVE[major] + '"; '
            'r=$?; rm -f "$back"; '
            'if [ $r != 0 ]; then echo "Writing or the check failed (exit $r): leave BOOT0 set, press Stop and write it '
            'again, it stays in DFU mode while BOOT0 is set"; fi; exit $r')


# After the write PiCartTool switches the power off and waits for the button (--waitbutton, the LED blinks); then the
# Kung Fu Flash must start without BOOT0 as "Kung Fu Flash" (0483:5740), as on piper1 on 2026-12-01
KFF_REMOVE = {
    1: "Remove the BOOT0 jumper (J4) now, then press the button on the programmer (its LED blinks): the power goes "
       "on again and it is checked that the Kung Fu Flash starts.",
    2: "Remove the BOOT0 jumper (J1) now, unplug the USB cable of the Kung Fu Flash 2 and plug it in again (USB powers "
       "it), then press the button on the programmer (its LED blinks): it is checked that it starts.",
}
KFF_STARTED = ('trap "" HUP; t=0; until lsusb -d 0483:5740 > /dev/null; do t=$((t + 1)); if [ $t -ge 20 ]; then '
               'if lsusb -d 0483:df11 > /dev/null; then echo "Still in DFU mode after 10 s: BOOT0 is still set. Remove '
               'it, switch it off and on (Kung Fu Flash 2: unplug USB) and run DFU mode check or Started check"; '
               'else echo "No Kung Fu Flash over USB (0483:5740) after 10 s: check it on a C64"; fi; exit 1; fi; '
               'sleep 0.5; done; p=$(for d in /sys/bus/usb/devices/*; do [ "$(cat $d/idVendor 2>/dev/null)" = 0483 ] && '
               '[ "$(cat $d/idProduct)" = 5740 ] && cat $d/product; done | head -1); '
               'echo "Started without BOOT0: $p (USB 0483:5740). The new version is shown by its launcher on the C64."')
KFF_AFTER = ("--waitbutton", "--run", KFF_STARTED)
KFF_FLASH1 = kff_flash(1, 65536)
KFF_FLASH2 = kff_flash(2, 131072)
KFF_TEXT = ("Set BOOT0 to +3.3V before the start: Kung Fu Flash on J4 (J1 open, the power comes from the slot), Kung Fu "
            "Flash 2 on J1. The Kung Fu Flash goes into the programmer alone (it disturbs the other slots).")
# The steps of Flash firmware, as for the PGM jumper of the IDE64: shown before the start and in the window of the run
KFF_STEPS = {
    1: ("1. Switched off (D5 dark): BOOT0 to +3.3V on J4, J1 open, the Kung Fu Flash alone in the programmer, USB to "
        "the Pi.\n2. Start: the power goes on, the firmware is written, read back and compared.\n3. When the LED of the "
        "programmer blinks (the power is off): remove the BOOT0 jumper, then press the button.\n4. The power goes on "
        "again: it is checked that the Kung Fu Flash starts without BOOT0."),
    2: ("1. BOOT0 to +3.3V on J1, the Kung Fu Flash 2 alone in the programmer, USB to the Pi (plug USB in after "
        "the jumper: USB powers it).\n2. Start: the firmware is written, read back and compared.\n3. When the LED of "
        "the programmer blinks: remove the BOOT0 jumper, unplug USB and plug it in again, then press the button.\n"
        "4. It is checked that the Kung Fu Flash 2 starts without BOOT0."),
}
# The lines of the run that the window of Flash firmware follows
KFF_FOUND = "STM32 bootloader in DFU mode found"
KFF_WRITTEN = "Written and read back the same as"
KFF_BUTTON = "Waiting for button"
KFF_OK = "Started without BOOT0"


# Turbo Chameleon 64 (V1 and V2) over USB with chacocmd (chameleon.py, cartridges/turbochameleon64/README.md). It has its
# own power and is not in a programmer slot; --run is only the way the GUI runs a command as root on the Pi (the power of
# the programmer slots is on meanwhile). {repo}: the repository on the Pi. chacocmd does not check its reads and writes
# (its exit code is 0 after a failed USB transfer), so every read is done twice and every write read back.
CHAM_PRE = ('trap "" HUP; c={repo}/local/chaco/chacocmd; if [ ! -x "$c" ]; then echo "No chacocmd at $c: build it with '
            './build_chacocmd.sh in the repository (Tools → Turbo Chameleon check… offers it). Nothing was read or '
            'written"; exit 1; fi; t=0; until lsusb -d 18d8:201d > /dev/null; do t=$((t + 1)); if [ $t -ge 10 ]; then '
            'echo "No Turbo Chameleon over USB (18d8:201d) after 10 s: the USB cable from the Pi, and its own power '
            '(V2: Mini-USB with 1000 mA, V1: the breakout cable). Nothing was read or written"; exit 1; fi; sleep 1; '
            'done; ')
# The core in slot 0 (chacocmd --info: " 0:  <name, 41 characters> <offsets and lengths>") gives the version: $hw is V1,
# V2 or unknown, $s0 the name
CHAM_INFO = ('if ! info=$("$c" --noprogress --info); then echo "chacocmd --info failed: nothing was read or written"; '
             'exit 1; fi; s0=$(echo "$info" | grep -E "^ ?0: " | cut -c6-46 | sed "s/ *$//"); hw=unknown; '
             'case "$s0" in [Cc]hameleon*" v2"|[Cc]hameleon*" V2") hw=V2;; [Cc]hameleon*) hw=V1;; esac; ')
CHAM_STATUS = (CHAM_PRE + CHAM_INFO + '"$c" --noprogress --status; echo "$info"; if [ $hw = unknown ]; then '
               'echo "Turbo Chameleon: the version is not known, slot 0 holds no Chameleon core ($s0)"; else '
               'echo "Turbo Chameleon $hw (the core in slot 0: $s0)"; fi')


def cham_read(option: str, size: int, what: str) -> str:
    """Reads twice with chacocmd (--readimage <file>, or --readslot <n> <file> with {0} the slot) and compares."""
    out = "{1}" if "{0}" in option else "{0}"
    return ('f=%s; if [ -e "$f" ]; then echo "$f is there already, choose another file name"; exit 1; fi; ' % out +
            CHAM_PRE + CHAM_INFO + 'b=$(mktemp); "$c" --noprogress %s "$f" && "$c" --noprogress %s "$b" && '
            '[ "$(stat -c %%s "$f")" = %d ] && cmp -s "$f" "$b"; r=$?; rm -f "$b"; if [ $r = 0 ]; then '
            'echo "Read %s twice the same to $f (Turbo Chameleon $hw, SHA-1 $(sha1sum < "$f" | cut -c1-40))"; else '
            'echo "Reading failed or the two reads differ (exit $r): $f is not a reliable backup"; exit 1; fi'
            % (option, option, size, what))


CHAM_READ_FLASH = cham_read("--readimage", 16 * 1024 * 1024, "the whole flash (16 MB)")
CHAM_READ_SLOT = cham_read("--readslot {0}", 1024 * 1024, "slot {0} (1 MB)")
# Core and menu ROM into slot 0, as the manual does it (chacocmd --flashrbf 0 <core> rom-menu.bin --start 0). A core of
# the other version is refused (a wrong core gives a black screen); afterwards --info must show the new core with the
# lengths of both files, then the core is started.
CHAM_FLASH_CORE = ('core={0}; rom={1}; base=$(basename "$core"); case "$base" in [Cc]hameleon*[_-][vV]2.rbf) want=V2;; '
                   '[Cc]hameleon*.rbf) want=V1;; *) echo "$base is not a core of the Chameleon (chameleon_<version>.rbf '
                   'for V1, chameleon_<version>_v2.rbf for V2; chacocmd names the core after the file): nothing was '
                   'written"; exit 1;; esac; for x in "$core" "$rom"; do if [ ! -s "$x" ]; then echo "$x is missing or '
                   'empty: nothing was written"; exit 1; fi; done; ' + CHAM_PRE + CHAM_INFO +
                   'if [ $hw = unknown ]; then echo "The version of this Chameleon is not known (slot 0: $s0); $base is '
                   'for $want. A wrong core gives a black screen, then write the right one."; elif [ $hw != $want ]; then '
                   'echo "This Turbo Chameleon is a $hw (the core in slot 0: $s0), $base is for $want: nothing was '
                   'written"; exit 1; fi; "$c" --noprogress --flashrbf 0 "$core" "$rom" || exit 1; '
                   'line=$("$c" --noprogress --info | grep -E "^ ?0: "); set -- $(echo "$line" | cut -c47-); '
                   'if [ "$2" != "$(printf %06x $(stat -c %s "$core"))" ] || [ "$6" != "$(printf %06x $(stat -c %s "$rom"))" ]; '
                   'then echo "Slot 0 after the write: $line"; echo "The core or ROM length in slot 0 is not that of the '
                   'files: the write failed, write it again (the SD card must be out)"; exit 1; fi; '
                   'echo "Written: $line"; "$c" --noprogress --start 0')
# A whole image (16 MB, a backup of Read flash) or one slot image, read back and compared
CHAM_WRITE_FLASH = ('f={0}; if [ "$(stat -c %s "$f" 2>/dev/null)" != 16777216 ]; then echo "$f is not a backup of the whole '
                    'flash (16777216 bytes): nothing was written"; exit 1; fi; ' + CHAM_PRE + CHAM_INFO +
                    'echo "Turbo Chameleon $hw, slot 0 now: $s0"; "$c" --noprogress --flashimage "$f" || exit 1; '
                    'b=$(mktemp); "$c" --noprogress --readimage "$b" && cmp -s "$f" "$b"; r=$?; rm -f "$b"; '
                    'if [ $r = 0 ]; then echo "Written and read back the same as $f"; else echo "The flash does not read '
                    'back as $f (exit $r): write it again (the SD card must be out)"; exit 1; fi')
CHAM_WRITE_SLOT = ('f={1}; n=$(stat -c %s "$f" 2>/dev/null || echo 0); if [ "$n" = 0 ] || [ "$n" -gt 1048576 ]; then '
                   'echo "$f is not a slot image (1 to 1048576 bytes): nothing was written"; exit 1; fi; ' + CHAM_PRE +
                   CHAM_INFO + '"$c" --noprogress --flashslot {0} "$f" || exit 1; b=$(mktemp); '
                   '"$c" --noprogress --readslot {0} "$b" && cmp -s -n "$n" "$f" "$b"; r=$?; rm -f "$b"; '
                   'if [ $r = 0 ]; then echo "Written and read back the same as $f"; else echo "Slot {0} does not read '
                   'back as $f (exit $r): write it again (the SD card must be out)"; exit 1; fi')
CHAM_START = CHAM_PRE + '"$c" --noprogress --start {0}'
CHAM_TEXT = ("Over USB with chacocmd (local/chaco/chacocmd, Tools → Turbo Chameleon check…). The Chameleon has its own "
             "power (V2: Mini-USB with 1000 mA, V1: the breakout cable) and is not in a programmer slot; the power of "
             "the slots is on while it runs (--run).")
CHAM_SD = " Take the SD card out of the Chameleon first: chacocmd does not write with it in."

# The window that follows Flash firmware, and the line of TEENSY_FLASH it waits for
TEENSY_PRESS = ("Press the white program button on the Teensy module now (TeensyROM in a case: through the small hole of "
                "the case).\n\nWaiting for its bootloader, up to 5 minutes…")
TEENSY_FOUND = "Teensy bootloader found"
TEENSY_WRITING = ("Bootloader found: writing the firmware (about 20 s).\n\nLeave the power on and do not press Stop.")

RR_TEXT = ("Set the flash jumper and the bank jumper of the Retro Replay before the start (they may be changed with the "
           "power on). The upper half is bank 1 of the FlashUtility (starts on the C64 with the bank jumper open), the "
           "lower half bank 2 (starts with the bank jumper set). When a jumper is missing, PiCartTool says so and waits "
           "for the button on the programmer. For the C64 remove the flash jumper afterwards: with it the Retro Replay "
           "does not start (\"38911 BASIC BYTES FREE\").")
PGM_TEXT = ("Set the PGM jumper of the IDE64 before the start. When the LED of the programmer blinks, remove the jumper, "
            "then press the button. The other programmer slots must be empty.")

# EasyFlash 3 CPLD over its USB-JTAG connection (ef3cpld/ of the GUI folder, {gui}: on the Pi in the cartridge
# repository C64MegaCart/PiCartToolGUI/ef3cpld, in C64MegaCart alone PiCartToolGUI/ef3cpld). --run powers the slot, ef3cpld.sh
# makes its virtual environment with pyftdi at the first run. After it the power goes off at --waitbutton for the
# jumpers, then --detect reads the version register $de08 again.
EF3CPLD = ('trap "" HUP; d={gui}/ef3cpld; if ! lsusb -d 0403:8738 > /dev/null; then echo "No EasyFlash 3 over USB (0403:8738): the USB cable of the '
           'EF3 is not on the Pi"; exit 1; fi; EF3CPLD_PROGRESS=1 "$d/ef3cpld.sh"')
EF3CPLD_ID = EF3CPLD
EF3CPLD_WRITE = EF3CPLD + " --write {0}"
EF3CPLD_AFTER = ("--waitbutton", "--detect")
EF3CPLD_VERSIONS = ("1.1.1", "1.1.2", "1.2.0", "1.2.1", "1.2.2")
JTAG_TEXT = ("1. Switched off (D5 dark): the 4 jumpers of the EF3 from the USB position to the JTAG/PROG position (each "
             "one from P2 \"USB-JTAG\" to the pin of P1 \"JTAG\" next to it), the EF3 in the programmer, its mini USB on "
             "the Pi (the micro USB port \"USB\" of a Pi Zero).\n2. Start: the slot is switched on, the CPLD is read over "
             "JTAG (and written). The EF3 does not work meanwhile.\n3. The LED of the programmer blinks (the power is "
             "off): put the 4 jumpers back into the USB position, then press the button.\n4. --detect reads the version "
             "of the CPLD from $de08 again.")
EF3CPLD_FIRMWARE = "CPLD firmware: "
EF3CPLD_WRITTEN = "CPLD written and verified: "

ACTIONS: List[Action] = [
    # Detection, for every slot
    Action("--detect", "Detect cartridges", "Detection", ALL,
           help="Names the cartridge type in each of the 5 programmer slots. Nothing is erased or written."),
    Action("--detectset", "Detect and set the options", "Detection", ALL,
           help="Detects the cartridges and sets the options of the type found and the slots that hold one "
                "(--slotlist), for the functions after it in the command: Detect and set, Erase, Write image is "
                "enough. Megabyter, Gmod2 (also the DIY one) and C64MegaCart get their flash options, the other types "
                "only the slots. All cartridges must be of the same type, otherwise nothing is set and the run stops. "
                "The GUI takes the type and the slots afterwards (Slots used, Type options). Nothing is erased. Before "
                "an erase or write the GUI runs it alone first and checks that the cartridges fit the image."),
    Action("--probe", "Probe flash ID variants", "Detection", ALL,
           help="Shows how each slot answers to the flash ID command in several variants. Nothing is erased or written."),
    Action("--probeio1", "Probe $de00 writes (Magic Desk)", "Detection", (MAGICDESK, OTHER, UNKNOWN),
           help="Writes $de00 in several ways and shows whether a Magic Desk takes the value. Only for a Magic Desk "
                "alone in the programmer."),

    # Flash cartridges: C64MegaCart, Megabyter, Gmod2
    Action("--erase", "Erase flash (first chip)", "Flash", FLASH,
           help="Erases the whole flash memory, first chip only.", danger="The whole flash of the cartridge is erased."),
    Action("--eraseifneeded", "Erase flash unless it is empty", "Flash", FLASH,
           [Arg("Banks", INT, "64", minimum=1, maximum=256)],
           help="Erases like --erase, unless the banks read $ff in every used slot (a new, empty flash): then nothing "
                "is erased. Megabyter 128 banks, Gmod2 64, C64MegaCart 256. A flash whose erase was interrupted can "
                "read empty and still not be erased properly: use Erase flash for it.",
           danger="The whole flash of the cartridge is erased, unless it is empty."),
    Action("--erasestart", "Erase flash, do not wait", "Flash", FLASH,
           help="Sends the chip erase and does not wait for it. \"Wait for the erase\" (--erasewait) must follow before "
                "the flash is read or written. For the Gmod2: its EEPROM can be erased and written meanwhile "
                "(--erasestart --eraseserial --writeserial … --erasewait --write …), about 4 s less.",
           danger="The whole flash of the cartridge is erased."),
    Action("--erasewait", "Wait for the erase", "Flash", FLASH,
           help="Waits for the erase of --erasestart in every used slot."),
    Action("--erasechips", "Erase flash chips", "Flash", FLASH, [Arg("Chips", INT, "1", minimum=1, maximum=8)],
           help="Erases the whole flash memory for the number of chips, in parallel.",
           danger="The whole flash of the cartridge is erased."),
    Action("--eraseblock", "Erase one block", "Flash", FLASH, [Arg("Block (bank)", INT, "0", minimum=0, maximum=255)],
           help="Erases one block of the flash memory. Each flash chip has 256 blocks (banks).",
           danger="One block of the flash is erased."),
    Action("--write", "Write image", "Flash", FLASH, [Arg("Image (.faf, .bin)", INFILE)],
           help="Writes the file to the flash memory. Erase it first (--erase), bytes of $ff are left out."),
    Action("--writebyte", "Write one byte", "Flash", FLASH, [Arg("Address", INT, "0x0"), Arg("Byte", INT, "0x0", maximum=255)],
           help="Writes a single byte to the address."),
    Action("--read", "Read flash", "Flash", READABLE, [Arg("Banks", INT, "64", minimum=1, maximum=256), Arg("Output file", OUTFILE, "read.bin")],
           help="Reads the cartridge for the number of banks (8 KB each) into a file. Megabyter 128, Gmod2 64, "
                "C64MegaCart 256. Reads the slot of --activeslot."),
    Action("--verify", "Compare flash with an image", "Flash", FLASH,
           [Arg("Banks", INT, "64", minimum=1, maximum=256), Arg("Image (.faf, .bin)", INFILE)],
           help="Reads the banks (8 KB each) of every used slot and compares them with the file followed by $ff, "
                "without writing a file: \"Verify slot 2: OK\" or \"FAIL, 12 bytes wrong, first at $1f00\". About "
                "three times as fast as Read flash. Megabyter 128 banks, Gmod2 64, C64MegaCart 256."),
    Action("--dump", "Dump flash", "Flash", READABLE, [Arg("Address", INT, "0x0"), Arg("Bytes", INT, "0x100")],
           help="Dumps the flash memory from the address for the number of bytes."),

    # Serial EEPROM of the Gmod2
    Action("--eraseserial", "Erase EEPROM", "Serial EEPROM", SERIAL,
           help="Erases the whole serial EEPROM.", danger="The whole EEPROM (2 KB) is erased."),
    Action("--writeserial", "Write EEPROM", "Serial EEPROM", SERIAL, [Arg("EEPROM file (.fae)", INFILE)],
           help="Writes the file to the serial EEPROM."),
    Action("--readserial", "Read EEPROM", "Serial EEPROM", SERIAL, [Arg("Output file", OUTFILE, "eeprom.bin")],
           help="Reads the whole serial EEPROM into a file."),
    Action("--verifyserial", "Compare EEPROM with a file", "Serial EEPROM", SERIAL, [Arg("EEPROM file (.fae)", INFILE)],
           help="Reads the serial EEPROM of every used slot and compares it with the file followed by $ff."),
    Action("--dumpserial", "Dump EEPROM", "Serial EEPROM", SERIAL, [Arg("Address", INT, "0x0"), Arg("Bytes", INT, "0x10")],
           help="Dumps the serial EEPROM from the address for the number of bytes."),

    # EasyFlash 3
    # EasyFlash 1 (patch 0007-easyflash1): two 512 KB flash chips at ROML and ROMH, 64 banks
    Action("--ef1id", "Flash ID and bank register", "EasyFlash 1", (EF1,),
           help="The flash IDs of ROML and ROMH (Am29F040, M29F040, MX29F040, SST39SF040) and whether the bank register "
                "$de00 takes the writes. With the slots used for all of them. Nothing is written."),
    Action("--readef1", "Read EasyFlash 1 (.crt)", "EasyFlash 1", (EF1,), [Arg("Output file (.crt)", OUTFILE, "ef1.crt")],
           help="Reads the whole EasyFlash 1 (1 MB) as EasyFlash .crt, empty chips are left out. Reads the slot of "
                "--activeslot."),
    Action("--writeef1", "Write EasyFlash 1", "EasyFlash 1", (EF1,), [Arg("EasyFlash .crt or raw file", INFILE)],
           help="Writes an EasyFlash .crt (or a raw file of up to 1 MB, each bank 8 KB ROML and 8 KB ROMH) and checks it. "
                "Unchanged sectors of 64 KB are left out. With the slots used all of them get the same data and each "
                "one is checked; the other programmer slots must be empty.",
           danger="The sectors of the EasyFlash 1 that differ from the file are erased and written."),

    # Retro Replay (patch 0014-retroreplay): 128 KB flash in two halves of 64 KB, the bank jumper selects the one that starts
    Action("--rrdotclock", "Dot clock pulses", "Retro Replay", (RETROREPLAY,), [Arg("Pulses", INT, "8", maximum=255)],
           help="The number of dot clock pulses in every Retro Replay write of the following functions (default 8, "
                "0: none), as found with Probe writes."),
    Action("--proberr", "Probe writes", "Retro Replay", (RETROREPLAY,),
           help="Tries which way of writing reaches the registers (no dot clock, 3, 8 and 16 dot clock pulses). Only the "
                "bank bits of $de00/$de01 are written and read back, the flash is not touched. The other programmer slots "
                "must be empty."),
    Action("--rrid", "Flash jumper, flash ID and ROMs", "Retro Replay", (RETROREPLAY,),
           help="Whether the flash jumper is set, with it the flash ID and the ROM in both halves, upper (bank 1) and lower "
                "(bank 2) (both the same: the bank jumper is probably not set), without it the ROM that starts; the MAC "
                "of an RR-Net MK3 on the clock port. Set the flash jumper and the bank jumper to see both halves."),
    Action("--readrr", "Read Retro Replay", "Retro Replay", (RETROREPLAY,), [Arg("Output file", OUTFILE, "rr.bin")],
           help="With the flash jumper and the bank jumper set the whole flash (128 KB, the upper half, bank 1, first), "
                "without the flash jumper the 64 KB that start.", rr=True),
    Action("--writerr", "Write Retro Replay", "Retro Replay", (RETROREPLAY,),
           [Arg("ROM (.bin of 8 to 64 KB, .crt, or 128 KB of Read)", INFILE), Arg("Half", CHOICE, "upper", choices=("upper", "lower"))],
           help="Writes the ROM into the upper half (bank 1, starts with the bank jumper open) or the lower half "
                "(bank 2, starts with the bank jumper set); a file of 128 KB goes into both halves. Unchanged sectors "
                "of 16 KB are left out. The other programmer slots must be empty.",
           danger="The sectors of the Retro Replay flash that differ from the file are erased and written.", rr=True),

    Action("--ef3dir", "Show the EF3 menu", "EasyFlash 3: info", (EF3,),
           help="Shows the names of the EF3 menu: slots 1 to 7 (with the empty ones), KERNAL 1 to 8 and the freezers. "
                "Reads one bank of each slot, nothing is written. The EF3 menu editor (double click on the slot) uses it."),
    Action("--ef3id", "Flash ID", "EasyFlash 3: info", (EF3,),
           help="Reads the flash manufacturer and device ID (MX29LV640EB: $c2 $cb). With --slots n for all slots 1 to n."),
    Action("--readef3", "Read whole EF3 (8 MB)", "EasyFlash 3: read", (EF3,), [Arg("Output file", OUTFILE, "ef3.bin")],
           help="Reads all 8 slots (8 MB) into a file. Reads the slot of --activeslot."),
    Action("--dumpef3", "Read and extract EF3", "EasyFlash 3: read", (EF3,), [Arg("Folder", OUTDIR, "ef3dump")],
           help="Reads the EF3 into <folder>/ef3.bin and extracts it into the same folder."),
    Action("--readef3slot", "Read slot", "EasyFlash 3: read", (EF3,), [EF3_SLOT, Arg("Output file (.crt)", OUTFILE, "slot.crt")],
           help="Reads slot 1 to 7 as EasyFlash .crt."),
    Action("--readef3kernal", "Read KERNAL", "EasyFlash 3: read", (EF3,), [EF3_KERNAL, Arg("Output file", OUTFILE, "kernal.bin")],
           help="Reads KERNAL 1 to 8 (8 KB)."),
    Action("--readef3freezer", "Read freezer", "EasyFlash 3: read", (EF3,), [EF3_FREEZER, Arg("Output file", OUTFILE, "freezer.bin")],
           help="Reads freezer 1 (Retro Replay), 2 (Action Replay), 3 (Super Snapshot 5) or 4 (Final Cartridge III)."),
    Action("--extractef3", "Extract image", "EasyFlash 3: read", (EF3,), [Arg("Image of --readef3", INFILE), Arg("Folder", OUTDIR, "ef3extract")],
           help="Extracts an image of --readef3: slots as .crt, KERNALs and freezers as .bin. Does not access the cartridge."),
    Action("--run", "CPLD check (USB-JTAG)", "EasyFlash 3: CPLD", (EF3,),
           help="Reads the CPLD (XC95144XL) back over the USB port of the EF3 and compares it with the CPLD firmware "
                "files 1.1.1, 1.1.2, 1.2.0, 1.2.1 and 1.2.2: names the exact firmware, also a build that reports a known "
                "number in $de08. Only reading instructions are sent, the erase and program parts of the files are "
                "left out. Firmware 0.9.x, 1.0.0 and 1.1.0 have no file any more: --detect names them by $de08. The "
                "first run makes a virtual environment with pyftdi on the Pi (needs the internet).",
           run=EF3CPLD_ID, jtag=True, after=EF3CPLD_AFTER),
    Action("--run", "Write CPLD firmware (USB-JTAG)", "EasyFlash 3: CPLD", (EF3,),
           [Arg("CPLD firmware", CHOICE, "1.2.1", choices=EF3CPLD_VERSIONS)],
           help="Erases the CPLD, writes the firmware and compares it (a few minutes), then reads it back and names it. "
                "1.1.1: skoe, the last official one (AR/RR/NP, SS5, KERNAL, USB). 1.2.0 and 1.2.1: Kim Jørgensen, "
                "with the Final Cartridge III (1.2.1 also FC3+), needs the EF3 menu 1.3.x. 1.1.2 and 1.2.2: "
                "adrianglz64, 1.1.1 and 1.2.1 with 128 KB Super Snapshot 5 ROMs. The EF3 menu in the flash must fit "
                "the firmware: write the menu that belongs to it (ef3-menu-init of the same release) afterwards if "
                "needed, else the C64 shows a black screen (button Special starts BASIC).",
           danger="The CPLD of the EF3 is erased and written. Until it is written right the EF3 does not work; a write "
                  "that failed can be repeated over USB-JTAG (leave the jumpers in the JTAG position).",
           confirm_word="WRITE CPLD", run=EF3CPLD_WRITE, jtag=True, after=EF3CPLD_AFTER),
    Action("--writeef3slot", "Write slot", "EasyFlash 3: write", (EF3,), [EF3_SLOT, Arg("Slot file (.crt or raw)", INFILE)],
           help="Erases and writes slot 1 to 7 and verifies it. With --slots n all slots 1 to n get the same data.",
           danger="The EF3 slot is erased and written."),
    Action("--writeef3kernal", "Write KERNAL", "EasyFlash 3: write", (EF3,), [EF3_KERNAL, Arg("KERNAL file (8 KB)", INFILE)],
           help="Erases and writes KERNAL 1 to 8 and verifies it.", danger="The KERNAL is erased and written.", ef3_confirm=True),
    Action("--writeef3freezer", "Write freezer", "EasyFlash 3: write", (EF3,), [EF3_FREEZER, Arg("Freezer file", INFILE)],
           help="Erases and writes freezer 1 to 4 and verifies it.", danger="The freezer is erased and written.", ef3_confirm=True),
    Action("--writeef3", "Write image (without menu)", "EasyFlash 3: write", (EF3,), [Arg("Image of --readef3", INFILE)],
           help="Writes an image back: slots 1 to 7, KERNALs, freezers and the menu directory, not the EF3 menu and "
                "EasyProg. Unchanged sectors are skipped.",
           danger="The EF3 is written with the image.", ef3_confirm=True),
    Action("--writeef3all", "Write all 8 MB", "EasyFlash 3: write", (EF3,), [Arg("Image of --readef3", INFILE)],
           help="Writes all 8 MB including the EF3 menu and EasyProg. Unchanged sectors are skipped.",
           danger="All 8 MB are written, including the EF3 menu. If it is interrupted the EF3 may not start its menu any more.",
           confirm_word="WRITE ALL", ef3_confirm=True),
    Action("--eraseef3slot", "Erase slot", "EasyFlash 3: erase", (EF3,), [EF3_SLOT],
           help='Erases slot 1 to 7 and sets its name back to "Slot n".', danger="The EF3 slot is erased.", ef3_confirm=True),
    Action("--eraseef3kernal", "Erase KERNAL", "EasyFlash 3: erase", (EF3,), [EF3_KERNAL],
           help="Erases KERNAL 1 to 8.", danger="The KERNAL is erased.", ef3_confirm=True),
    Action("--eraseef3freezer", "Erase freezer", "EasyFlash 3: erase", (EF3,), [EF3_FREEZER],
           help="Erases freezer 1 to 4.", danger="The freezer is erased.", ef3_confirm=True),
    Action("--eraseef3all", "Erase all (like new)", "EasyFlash 3: erase", (EF3,),
           help="Erases slots 1 to 7, all KERNALs and freezers and sets all names back. The EF3 menu and EasyProg stay.",
           danger="Everything except the EF3 menu and EasyProg is erased.", confirm_word="ERASE ALL", ef3_confirm=True),
    Action("--ef3slotname", "Slot name", "EasyFlash 3: names", (EF3,), [EF3_NAME_SLOT, Arg("Name (1-16 characters)", TEXT)],
           help="Sets the name of slot 1 to 15 in the EF3 menu.",
           danger="The menu directory in the system area of the EF3 is erased and written again.", ef3_confirm=True),
    Action("--ef3kernalname", "KERNAL name", "EasyFlash 3: names", (EF3,), [EF3_KERNAL, Arg("Name (1-16 characters)", TEXT)],
           help="Sets the name of KERNAL 1 to 8 in the EF3 menu.",
           danger="The menu directory in the system area of the EF3 is erased and written again.", ef3_confirm=True),
    Action("--ef3freezername", "Freezer name", "EasyFlash 3: names", (EF3,), [EF3_FREEZER, Arg("Name (1-16 characters)", TEXT)],
           help="Sets the name of freezer 1 to 4 in the EF3 menu.",
           danger="The menu directory in the system area of the EF3 is erased and written again.", ef3_confirm=True),
    Action("--ef3resetnames", "Reset all names", "EasyFlash 3: names", (EF3,),
           help='Sets all names back to "Slot n", "KERNAL n", "RR Slot", "AR Slot" and "SS5 Slot" without erasing.',
           danger="All names in the EF3 menu are set back.", ef3_confirm=True),

    # IDE64
    Action("--ide64id", "Status and flash ID", "IDE64", (IDE64,),
           help="Shows the status, the banks, the clock and the flash chip. The flash ID only after a reset with the "
                "PGM jumper set (" + PGM_TEXT + ")"),
    Action("--ide64devices", "ATA devices", "IDE64", (IDE64,),
           help="Shows the ATA devices (CompactFlash, disk, ATAPI) and a UART in the clock port. Reads nothing from the medium."),
    Action("--readide64", "Read flash (backup)", "IDE64", (IDE64,), [Arg("Output file", OUTFILE, "ide64.bin")],
           help="Reads the whole flash into a file, for example as a backup before an IDEDOS update."),
    Action("--writeide64", "Write IDEDOS", "IDE64", (IDE64,), [Arg("IDEDOS image (multiple of 16 KB)", INFILE)],
           help="Writes an IDEDOS image from flash address 0. Unchanged pages or sectors are left out, everything is checked.",
           danger="The flash of the IDE64 is written.", pgm=True),
    Action("--writeide64nowait", "Write IDEDOS (no button)", "IDE64", (IDE64,), [Arg("IDEDOS image (multiple of 16 KB)", INFILE)],
           help="Like Write IDEDOS, without waiting for the button.", danger="The flash of the IDE64 is written.", pgm=True),
    Action("--swapide64", "Swap IDEDOS halves", "IDE64", (IDE64,), [Arg("Backup file", OUTFILE, "", optional=True)],
           help="Swaps the two IDEDOS images of 64 KB, so the one in the upper half starts. The whole flash is saved "
                "to the backup file first (empty: ide64_backup_<date>_<time>.bin).",
           danger="The flash of the IDE64 is written.", pgm=True),
    Action("--swapide64nowait", "Swap IDEDOS halves (no button)", "IDE64", (IDE64,), [Arg("Backup file", OUTFILE, "", optional=True)],
           help="Like Swap IDEDOS halves, without waiting for the button.", danger="The flash of the IDE64 is written.", pgm=True),
    Action("--readide64setup", "Read setup", "IDE64 setup and clock", (IDE64,), [Arg("Output file", OUTFILE, "setup.bin")],
           help="Reads the 31 bytes of the DS1302 RAM (the IDEDOS setup) into a file."),
    Action("--showide64setup", "Show setup", "IDE64 setup and clock", (IDE64,), [Arg("Setup file (empty: from the IDE64)", INFILE, optional=True)],
           help="Shows the IDEDOS setup by name, from the IDE64 or from a file of Read setup."),
    Action("--writeide64setup", "Write setup", "IDE64 setup and clock", (IDE64,), [Arg("Setup file", INFILE)],
           help="Writes a file of Read setup back into the DS1302 RAM and reads it back.", danger="The IDEDOS setup is written."),
    Action("--setide64clock", "Set clock", "IDE64 setup and clock", (IDE64,), [Arg("Time", DATETIME, "now")],
           help='Sets the clock to the time of the Pi ("now") or to "YYYY-MM-DD HH:MM:SS".'),

    # RR-Net MK3 plugged directly into the slot (patch 0016-rrnetmk3): the 8 KB EEPROM with the firmware and the MAC
    Action("--rrnetid", "Status, MAC and IP", "RR-Net MK3", (RRNETMK3,),
           help="The CS8900A, whether the ROM is on after the reset (off with the flash jumper) and $DE88 turns it off, and the MAC "
                "(28:CD:4C:FF:xx:xx with its check bytes) and the default IP at the end of the EEPROM. Reads the slot of "
                "--activeslot, nothing is written. A card whose CS8900A does not answer is still taken by a valid MAC at the "
                "end of the EEPROM."),
    Action("--readrrnet", "Read EEPROM (backup)", "RR-Net MK3", (RRNETMK3,), [Arg("Output file", OUTFILE, "rrnet.bin")],
           help="Reads the 8 KB EEPROM into a file, until two reads in a row are the same. Keep the backup: it holds "
                "the MAC of the cartridge."),
    Action("--writerrnet", "Write firmware", "RR-Net MK3", (RRNETMK3,),
           [Arg("Firmware (8 KB .bin, .prg or .crt)", INFILE),
            Arg("MAC (empty: the one of the cartridge, filemac, or 28:CD:4C:FF:xx:xx)", RRNETFWMAC, optional=True)],
           help="Writes an 8 KB firmware into the EEPROM, as the mk3flasher of Individual Computers does it. J1 can "
                "stay open (a real MK3 took the writes without it). The MAC of the cartridge is kept, \"filemac\" writes the one of "
                "the file instead; with a MAC that MAC and its check bytes go into the firmware. A firmware "
                "that would have no valid MAC is refused (the R96 built from the source has the placeholder FF:FF). "
                "The other programmer slots must be empty.",
           danger="The EEPROM of the RR-Net MK3 is written: read a backup first."),
    Action("--setrrnetmac", "Set MAC and IP", "RR-Net MK3", (RRNETMK3,),
           [Arg("MAC (28:CD:4C:FF:xx:xx or xx:xx)", RRNETMAC), Arg("Default IP (a.b.c.d, empty: unchanged)", IPV4, optional=True)],
           help="Writes the MAC with its two check bytes, and with an IP address the default IP of the firmware, into "
                "the end of the EEPROM. Only these bytes change. The MAC is checked before the start.",
           danger="The MAC of the RR-Net MK3 is changed for good."),

    # The programmer itself
    Action("--gpiotest", "Test the GPIO access", "Programmer", ALL, [Arg("Number", INT, "100000", minimum=1)],
           help="Measures the GPIO accesses the given number of times, with and without --gpiofast, and checks that "
                "both give the same levels on the output pins. The cartridges stay switched off, no latch is clocked."),

    Action("--poweron", "Keep the power on", "Programmer", ALL, [Arg("Seconds", INT, "60", minimum=1, maximum=3600)],
           help="Keeps the power of the cartridges on for the number of seconds, out of reset: for an update over USB "
                "by hand or checks (lsusb, the LEDs of the cartridge)."),
    Action("--run", "Run a command with the power on", "Programmer", ALL, [Arg("Command", TEXT)],
           help="Switches the power of the cartridges on, releases the reset, runs the command on the Pi and waits "
                "until it ends; PiCartTool exits with 1 when it fails. For an update over USB of a cartridge that only "
                "gets its power from the slot, for example: teensy_loader_cli --mcu=TEENSY41 -w -v TeensyROM_0.9_full.hex "
                "(TeensyROM) or dfu-util -a 0 -s 0x08000000 -D KungFuFlash_v1.55.upd (Kung Fu Flash with BOOT0 set).",
           danger="The command runs on the Pi as root (PiCartTool runs with sudo)."),

    # The RAM of an EasyFlash 1 or 3 at $df00 (patch 0009-efram)
    Action("--testefram", "RAM test ($df00)", "EasyFlash RAM", (EF1, EF3),
           help="Tests the 256 bytes of RAM at $df00-$dfff: the data lines ($00, $ff, $55, $aa, walking one and zero), "
                "the address lines A0-A7, March C- and 3 seconds of retention. Shows for each slot passed, or the wrong "
                "data bits and address lines and the first wrong reads. The flash is not touched; with one slot the old "
                "content of the RAM is written back. Every programmer slot gets the writes to $df00-$dfff. Only these "
                "256 bytes are seen, and the programmer does not have the timing of a C64: a chip that is a little too "
                "slow for a C64 can pass."),

    # Normal 8K/16K and Ultimax cartridges (patch 0013): ROML and ROMH, --read reads only ROML
    Action("--read16", "Read ROM (ROML and ROMH)", "ROM cartridge", (ROMCART, OTHER, UNKNOWN),
           [Arg("Banks", INT, "1", minimum=1, maximum=256), Arg("Output file", OUTFILE, "rom.bin")],
           help="Reads ROML and then ROMH of every bank (16 KB per bank): a normal 16K cartridge with 1 bank, an 8K one "
                "(ROMH stays $ff) or an Ultimax one (ROML stays $ff). --read reads only ROML. Reads the slot of "
                "--activeslot."),

    # TeensyROM over USB: PiCartTool has no option of its own for it, --run keeps the power on while the command runs
    Action("--run", "Flash firmware (.hex)", "TeensyROM", (TEENSYROM,), [Arg("Firmware (.hex)", INFILE)],
           help="Writes a TeensyROM firmware with teensy_loader_cli (2.3 or newer, the Pi also needs the udev rule of PJRC, "
                "Tools → TeensyROM check…) while the power of the cartridges is on. TeensyROM PCB v0.2-0.3: "
                "TeensyROM_<version>_full.hex, TeensyROM+ (PCB v0.4): TeensyROM+_<version>_full.hex; teensy_loader_cli "
                "does not check this. Settings in the EEPROM are reset when the update comes from before 0.8.",
           danger="The firmware of the Teensy is erased and written. A wrong file (TR or TR+) makes the TeensyROM unusable "
                  "until the right one is written.",
           teensy=True, run=TEENSY_FLASH),
    Action("--run", "Firmware version (USB)", "TeensyROM", (TEENSYROM,),
           help="Switches the power on, waits until the TeensyROM shows up over USB and asks for its firmware version (VersionInfo, /dev/ttyACM* "
                "set to raw -echo first). Needs the udev rule of PJRC (Tools → TeensyROM check…).",
           run=TEENSY_VERSION),

    # Kung Fu Flash (1 and 2) over USB in DFU mode: dfu-util (Tools → Kung Fu Flash check…), --run for the power
    Action("--run", "DFU mode check", "Kung Fu Flash", (KUNGFU, KUNGFU2),
           help="Switches the power on and waits up to 10 s for the STM32 bootloader in DFU mode (USB 0483:df11): shows "
                "whether the BOOT0 jumper is set. " + KFF_TEXT, run=KFF_CHECK),
    Action("--run", "Read firmware (DFU backup)", "Kung Fu Flash", (KUNGFU, KUNGFU2),
           [Arg("Output file", OUTFILE, "kff_backup.bin")],
           help="Reads the first 128 KB of the STM32 flash in DFU mode with dfu-util (the whole firmware) and names the "
                "version in it. " + KFF_TEXT, run=KFF_BACKUP),
    Action("--run", "Flash firmware v1 (.upd)", "Kung Fu Flash", (KUNGFU,), [Arg("Firmware (KungFuFlash_v1.xx.upd)", INFILE)],
           help="Writes a firmware v1.xx (64 KB, codeberg.org/KimJorgensen/KungFuFlash/releases) in DFU mode with "
                "dfu-util, reads it back and compares it, then waits for the button while BOOT0 is removed and checks "
                "that it starts. A file of another version or size is refused. " + KFF_TEXT,
           danger="The firmware of the Kung Fu Flash is written. While BOOT0 is set it starts in DFU mode again, so a "
                  "failed write can be repeated. Read a backup first.", run=KFF_FLASH1, kff=1, after=KFF_AFTER),
    Action("--run", "Flash firmware v2 (.upd)", "Kung Fu Flash", (KUNGFU2,), [Arg("Firmware (KungFuFlash_v2.xx.upd)", INFILE)],
           help="Writes a firmware v2.xx (128 KB, codeberg.org/KimJorgensen/KungFuFlash2/releases) in DFU mode with "
                "dfu-util, reads it back and compares it, then waits for the button while BOOT0 is removed and checks "
                "that it starts. A file of another version or size is refused (v1.xx is for the first Kung Fu Flash). "
                + KFF_TEXT,
           danger="The firmware of the Kung Fu Flash 2 is written. While BOOT0 is set it starts in DFU mode again, so a "
                  "failed write can be repeated. Read a backup first.", run=KFF_FLASH2, kff=2, after=KFF_AFTER),
    Action("--run", "Started check (without BOOT0)", "Kung Fu Flash", (KUNGFU, KUNGFU2),
           help="Switches the power on and waits up to 10 s for the Kung Fu Flash over USB (0483:5740), as it starts "
                "without BOOT0; says so when it is still in DFU mode.", run=KFF_STARTED),

    # Turbo Chameleon 64 (V1 and V2) over USB with chacocmd, --run to run it as root on the Pi
    Action("--run", "Status and slots", "Turbo Chameleon", (CHAMELEON,),
           help="Shows the status of the core (chacocmd --status), the 16 slots of the flash with their cores (--info) "
                "and the version (V1 or V2) from the name of the core in slot 0. " + CHAM_TEXT, run=CHAM_STATUS),
    Action("--run", "Read flash (backup, 16 MB)", "Turbo Chameleon", (CHAMELEON,),
           [Arg("Output file", OUTFILE, "chameleon_flash.bin")],
           help="Reads the whole flash (16 slots of 1 MB) twice with chacocmd --readimage and compares both reads; the "
                "SD card may stay in. Keep the backup in cartridges/turbochameleon64/backup/. " + CHAM_TEXT,
           run=CHAM_READ_FLASH),
    Action("--run", "Read slot (1 MB)", "Turbo Chameleon", (CHAMELEON,),
           [Arg("Slot", INT, "0", minimum=0, maximum=15), Arg("Output file", OUTFILE, "chameleon_slot0.bin")],
           help="Reads one slot of the flash twice with chacocmd --readslot and compares both reads. " + CHAM_TEXT,
           run=CHAM_READ_SLOT),
    Action("--run", "Flash core and menu (slot 0)", "Turbo Chameleon", (CHAMELEON,),
           [Arg("Core (.rbf)", INFILE), Arg("Menu ROM (rom-menu.bin)", INFILE)],
           help="Writes the Chameleon core with the menu ROM into slot 0 (chacocmd --flashrbf 0 <core> <rom> --start 0, "
                "as the manual does it), from cartridges/turbochameleon64/firmware/Chameleon_Beta-9r.zip: "
                "chameleon_beta9r.rbf for V1, chameleon_beta9r_v2.rbf for V2, and rom-menu.bin. A core of the other "
                "version than the one in slot 0 is refused. Afterwards slot 0 must hold the lengths of both files, "
                "then the core is started." + CHAM_SD + " " + CHAM_TEXT,
           danger="Slot 0 of the Chameleon is erased and written. Read a backup of the flash first. A failed or wrong "
                  "core can be written again over USB (the USB controller works without the FPGA).",
           run=CHAM_FLASH_CORE),
    Action("--run", "Write flash image (restore, 16 MB)", "Turbo Chameleon", (CHAMELEON,),
           [Arg("Flash image (16 MB)", INFILE)],
           help="Writes a backup of the whole flash (Read flash) back with chacocmd --flashimage and reads it back. "
                "A file of another size is refused." + CHAM_SD + " " + CHAM_TEXT,
           danger="The whole flash of the Chameleon (all 16 slots) is erased and written.", run=CHAM_WRITE_FLASH),
    Action("--run", "Write slot image (1 MB)", "Turbo Chameleon", (CHAMELEON,),
           [Arg("Slot", INT, "1", minimum=0, maximum=15), Arg("Slot image", INFILE)],
           help="Writes an image of one slot (Read slot, at most 1 MB) with chacocmd --flashslot and reads it back. For "
                "other cores in slots 1-15; slot 0 is the Chameleon core." + CHAM_SD + " " + CHAM_TEXT,
           danger="The slot of the Chameleon is erased and written.", run=CHAM_WRITE_SLOT),
    Action("--run", "Start core", "Turbo Chameleon", (CHAMELEON,), [Arg("Slot", INT, "0", minimum=0, maximum=15)],
           help="Starts the core of a slot (chacocmd --start) and shows the status. " + CHAM_TEXT, run=CHAM_START),

    # Flow
    Action("--waitbutton", "Wait for the button", "Flow", ALL,
           help="Waits for the button on the programmer. The LED blinks while it waits."),
    Action("--loop", "Loop", "Flow", ALL,
           help="Starts again at the first option. Stop it with the Stop button."),
]

# Options that only configure the run; the GUI has its own fields for them
CONFIG_FLAGS = {
    "--gpiofast": "D0-D7 and the output byte with one GPIO register access each (the default since patch 0010).",
    "--gpioslow": "D0-D7 and the output byte with single calls, as before (setting of the Pi).",
    "--latchpulse": "With --gpiofast: the latch clock low for that many register writes (default 16; 0: four calls of digitalWrite() as before; 4 is the least that worked on a Pi Zero 2W, 8 sometimes failed with an EasyFlash 1).",
    "--slots": "The number of programmer slots used, from the front (1-5).",
    "--slotlist": "Only these programmer slots, for example 1,3,5 (cartridges in a case); set by Slots used.",
    "--activeslot": "The slot (0-4) for single slot operations.",
    "--cfwch": "HIROM writes the flash (C64MegaCart).",
    "--cfwcl": "LOROM writes the flash (Megabyter).",
    "--cfwdci": "Dot clock toggles during IO, read and write.",
    "--crdms": "Register delay in microseconds.",
    "--cfwec": "Extra clocking, closer to the C64 timing.",
    "--cfwnec": "No extra clocking, faster.",
    "--cfct": "Flash chip type: 0 = M29F160, 1 = M29F040.",
    "--cfrev": "Flash commands with the bits reversed (DIY Gmod2).",
    "--cfub": "Unlock bypass for --write (Megabyter).",
    "--cfrdd": "Delay in microseconds before each read.",
    "--ef3noconfirm": "No confirmation questions for EF3 writes.",
}


# The files each function reads (lower case). A .crt for --write is converted by the GUI (crt.py).
FILE_TYPES = {
    "--write": (".faf", ".bin", ".crt"),
    "--writeserial": (".fae", ".bin"),
    "--verify": (".faf", ".bin"),
    "--verifyserial": (".fae", ".bin"),
    "--extractef3": (".bin",),
    "--writeef3slot": (".crt", ".bin"),
    "--writeef1": (".crt", ".bin"),
    "--writerr": (".bin", ".crt"),
    "--writerrnet": (".bin", ".prg", ".crt"),
    "--run:Flash firmware (.hex)": (".hex",),
    "--run:Flash firmware v1 (.upd)": (".upd",),
    "--run:Flash firmware v2 (.upd)": (".upd",),
    "--run:Flash core and menu (slot 0)": (".rbf", ".bin"),
    "--run:Write flash image (restore, 16 MB)": (".bin",),
    "--run:Write slot image (1 MB)": (".bin",),
    "--writeef3kernal": (".bin", ".rom"),
    "--writeef3freezer": (".bin", ".rom"),
    "--writeef3": (".bin",),
    "--writeef3all": (".bin",),
    "--writeide64": (".bin", ".rom"),
    "--writeide64nowait": (".bin", ".rom"),
    "--showide64setup": (".bin",),
    "--writeide64setup": (".bin",),
}


def file_types(action: Optional[Action], arg: Arg) -> Tuple[str, ...]:
    """The endings the file dialog shows for this argument; () shows every file."""
    if arg.kind == INFILE and action is not None:
        return FILE_TYPES.get(action.key, FILE_TYPES.get(action.flag, ()))
    if arg.kind == OUTFILE and "." in arg.default:
        return ("." + arg.default.rsplit(".", 1)[1].lower(),)
    return ()


def actions_for(cart_type: str) -> List[Action]:
    return [a for a in ACTIONS if cart_type in a.types]


def find_action(flag: str) -> Optional[Action]:
    """The action of a PiCartTool option, or of Action.key ("--run:<label>" for the TeensyROM actions)."""
    for a in ACTIONS:
        if a.key == flag:
            return a
    return None


def parse_int(text: str) -> int:
    """Accepts 123, 0x7b and $7b."""
    t = text.strip()
    if t.startswith("$"):
        return int(t[1:], 16)
    return int(t, 0)


RRNET_MAC_PREFIX = ("28", "CD", "4C", "FF")


def valid_rrnet_mac(text: str) -> bool:
    """A MAC that --setrrnetmac takes: 28:CD:4C:FF:xx:xx (also with - between the bytes) or only the last two bytes
    xx:xx, each byte two hexadecimal digits."""
    parts = re.split(r"[:-]", text.strip())
    if len(parts) not in (2, 6) or not all(re.fullmatch(r"[0-9A-Fa-f]{2}", b) for b in parts):
        return False
    return len(parts) == 2 or tuple(b.upper() for b in parts[:4]) == RRNET_MAC_PREFIX


def valid_ipv4(text: str) -> bool:
    parts = text.strip().split(".")
    return len(parts) == 4 and all(re.fullmatch(r"[0-9]{1,3}", b) and int(b) <= 255 for b in parts)


def validate(action: Action, values: List[str]) -> Optional[str]:
    """Returns an error text or None."""
    for arg, value in zip(action.args, values):
        v = value.strip()
        if not v:
            if arg.optional:
                continue
            return "%s is empty" % arg.name
        if arg.kind == INT:
            try:
                n = parse_int(v)
            except ValueError:
                return "%s is not a number" % arg.name
            if n < arg.minimum or n > arg.maximum:
                return "%s must be between %d and %d" % (arg.name, arg.minimum, arg.maximum)
        if arg.kind == CHOICE and v not in arg.choices:
            return "%s must be one of %s" % (arg.name, ", ".join(arg.choices))
        if arg.kind == RRNETMAC and not valid_rrnet_mac(v):
            return ("%s is not a MAC of an RR-Net MK3: 28:CD:4C:FF:xx:xx or xx:xx, xx two hexadecimal digits "
                    "(the first four bytes are the same on every RR-Net MK3)" % v)
        if arg.kind == RRNETFWMAC and v != "filemac" and not valid_rrnet_mac(v):
            return ("%s: give nothing (the MAC of the cartridge is kept), filemac (the one of the file), or a MAC "
                    "28:CD:4C:FF:xx:xx or xx:xx" % v)
        if arg.kind == IPV4 and not valid_ipv4(v):
            return "%s is not an IP address: a.b.c.d, each number 0 to 255" % v
        if arg.kind == TEXT and action.flag.startswith("--ef3") and action.flag.endswith("name") and not (1 <= len(v) <= 16):
            return "The name must have 1 to 16 characters"
    return None


def tokens(action: Action, values: List[str], repo: str = ".", gui: str = "PiCartToolGUI") -> List[str]:
    """The command line words of one action. An empty optional argument is left out. repo: the repository on the Pi,
    {repo} in the command of --run (chacocmd of the Turbo Chameleon); gui: the GUI folder there, {gui} (ef3cpld/)."""
    if action.run:
        return ["--run", action.run.format(*[shlex.quote(v.strip()) for v in values], repo=shlex.quote(repo),
                                           gui=shlex.quote(gui))] + list(action.after)
    out = [action.flag]
    for arg, value in zip(action.args, values):
        v = value.strip()
        if not v and arg.optional:
            break
        if arg.kind == INT:
            v = str(parse_int(v)) if not v.lower().startswith(("0x", "$")) else "0x%x" % parse_int(v)
        if arg.kind == RRNETMAC or (arg.kind == RRNETFWMAC and v != "filemac"):
            v = ":".join(re.split(r"[:-]", v)).upper()
        out.append(v)
    return out
