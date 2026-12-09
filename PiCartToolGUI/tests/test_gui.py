"""Tests of the GUI without a Pi: the options against PiCartTool, --detect, a run of the simulator, and the window.

Run from the GUI folder: .venv/bin/python -m unittest discover -s tests -v
The simulator must be built first: sim/build.sh. Tests with games and dumps of the cartridge repository are skipped
without them (the GUI in C64MegaCart alone, layout.py).
"""
import importlib.util
import hashlib
import os
import queue
import subprocess
import re
import shlex
import sys
import tempfile
import threading
import time
import unittest

# The tests write their settings (timing.json, the column widths) into a folder of their own, not into the user's
os.environ["XDG_CONFIG_HOME"] = tempfile.mkdtemp(prefix="picartgui-test-")

GUI = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, GUI)

from picartgui import layout  # noqa: E402

REPO = layout.REPO      # the cartridge repository (games, dumps, ROM database), or C64MegaCart

SIM = layout.SIM
PICARTTOOL = os.path.join(layout.SOURCES, "PiCartTool")


def repo_file(*parts):
    """A file of the cartridge repository (games, dumps, backups); the test is skipped without it."""
    path = os.path.join(REPO, *parts)
    if not os.path.exists(path):
        raise unittest.SkipTest("not in this repository: %s" % os.path.join(*parts))
    return path


cartridge_only = unittest.skipUnless(layout.CARTRIDGE, "only in the cartridge repository")

from picartgui import batch, crt, detect, estimate, hosts as h, identify, jobs, options as o, runner, scripts  # noqa: E402
from picartgui import services as sv  # noqa: E402
from picartgui import chameleon, kungfu, teensy  # noqa: E402


def picarttool_flags():
    flags = set()
    for name in os.listdir(PICARTTOOL):
        if name.endswith(".cpp"):
            with open(os.path.join(PICARTTOOL, name), encoding="utf-8", errors="replace") as f:
                flags |= set(re.findall(r'strcasecmp\(argv\[argPos\], "(--[a-z0-9]+)"\)', f.read()))
    return flags


def readme_args():
    """--flag -> number of <...> and [...] arguments in the option list of the ReadMe."""
    out = {}
    with open(os.path.join(PICARTTOOL, "ReadMe.md"), encoding="utf-8") as f:
        for line in f:
            m = re.match(r"^\t(--[a-z0-9]+)((?: (?:<[^>]*>|\[[^\]]*\]))*)", line)
            if m:
                # The first line of an option; the examples further down use the options with values
                out.setdefault(m.group(1), len(re.findall(r"<[^>]*>|\[[^\]]*\]", m.group(2))))
    return out


class OptionTests(unittest.TestCase):
    def test_every_flag_of_picarttool_is_in_the_gui(self):
        mine = {a.flag for a in o.ACTIONS} | set(o.CONFIG_FLAGS)
        real = picarttool_flags()
        self.assertEqual(sorted(real - mine), [], "options of PiCartTool missing in the GUI")
        self.assertEqual(sorted(mine - real), [], "options of the GUI that PiCartTool does not know")

    def test_argument_counts_match_the_readme(self):
        counts = readme_args()
        for a in o.ACTIONS:
            # The TeensyROM actions are --run with a command of their own: one argument for PiCartTool
            if a.flag in counts and not a.run:
                self.assertEqual(len(a.args), counts[a.flag], a.flag)

    def test_tokens(self):
        self.assertEqual(o.tokens(o.find_action("--read"), ["$40", "/tmp/x.bin"]), ["--read", "0x40", "/tmp/x.bin"])
        self.assertEqual(o.tokens(o.find_action("--swapide64"), [""]), ["--swapide64"])
        self.assertEqual(o.tokens(o.find_action("--eraseblock"), ["12"]), ["--eraseblock", "12"])

    def test_validate(self):
        self.assertIsNone(o.validate(o.find_action("--readef3slot"), ["7", "s.crt"]))
        self.assertIsNotNone(o.validate(o.find_action("--readef3slot"), ["8", "s.crt"]))
        self.assertIsNotNone(o.validate(o.find_action("--write"), [""]))
        self.assertIsNotNone(o.validate(o.find_action("--ef3slotname"), ["1", "x" * 17]))

    def test_only_the_functions_of_the_type(self):
        megabyter = {a.flag for a in o.actions_for(o.MEGABYTER)}
        self.assertIn("--write", megabyter)
        for flag in megabyter:
            groups = o.find_action(flag).group
            self.assertFalse(groups.startswith(("EasyFlash 3", "IDE64", "Serial EEPROM")), flag)
        self.assertIn("--extractef3", {a.flag for a in o.actions_for(o.EF3)})
        self.assertIn("--showide64setup", {a.flag for a in o.actions_for(o.IDE64)})

    def test_every_type_has_detect(self):
        for key in o.ALL:
            self.assertIn("--detect", [a.flag for a in o.actions_for(key)], key)


class DetectTests(unittest.TestCase):
    SAMPLE = ("Detecting the cartridges in programmer slots 1 to 5, nothing is erased or written\r\n"
              "Programmer slot 1: Gmod2 (flash ID $01 $a4, Am29F040)\r\n"
              "Programmer slot 2: Megabyter (flash ID $c2 $58, MX29F800)\r\n"
              "Programmer slot 3: EasyFlash 3\r\n"
              "Programmer slot 4: IDE64 V4.x ($DE32 reads $22, $DE60-$DEFF show the ROM, --ide64id shows more)\r\n"
              "Programmer slot 5: empty\r\n"
              "Programmer slot 1: data afterwards the same as before\r\n"
              "Programmer slot 2: the detection wrote into 4 bytes of ROML/ROMH (an EEPROM or RAM, not a flash: "
              "ROML $0000), they are written back and read as before; its type above can be wrong\r\n")

    def test_parse(self):
        slots = detect.parse(self.SAMPLE)
        self.assertEqual([detect.classify(slots[n]) for n in range(1, 6)], [o.GMOD2, o.MEGABYTER, o.EF3, o.IDE64, o.EMPTY])

    def test_diy_gmod2_and_others(self):
        self.assertEqual(detect.classify("Gmod2 (DIY by Daniel Mantione, the data bus ...)"), o.GMOD2DIY)
        self.assertEqual(detect.classify("Final Cartridge III (IO1 and IO2 show the ROM)"), o.OTHER)


    def test_script_slot_args(self):
        """Run script gives a game script the slots of the GUI: --slotlist for gaps (1, 3, 5)."""
        from picartgui import app as gui
        self.assertEqual(gui.script_slot_args([1, 2, 3, 4, 5]), [])
        self.assertEqual(gui.script_slot_args([1, 2, 3]), ["--slots", "3"])
        self.assertEqual(gui.script_slot_args([5, 1, 3]), ["--slotlist", "1,3,5"])
        self.assertEqual(gui.script_slot_args([2]), ["--slotlist", "2"])

    def test_rom_cartridges(self):
        """Normal 8K/16K and Ultimax cartridges are the type ROM cartridge, read with --read16; an 8K ROM seen at ROML
        and ROMH is compared as 8K."""
        from picartgui import identify
        for line in ("16K ROM cartridge (normal 16K, the bank in $de00 does not change the data; ROMH shows the same 8K "
                     "as ROML: an 8K ROM seen at both)",
                     "8K ROM cartridge (normal 8K, or a Magic Desk or Ocean whose bank in $de00 does not change the data)",
                     "Ultimax cartridge (the bank in $de00 does not change the data)"):
            self.assertEqual(detect.classify(line), o.ROMCART, line)
        self.assertEqual(identify.read_flag(o.ROMCART), "--read16")
        self.assertEqual(identify.read_flag(o.MAGICDESK), "--read")
        self.assertEqual(identify.full_banks(o.ROMCART), 1)
        self.assertEqual(identify.rounds(o.ROMCART), [1, 1, 1])
        self.assertIn(o.find_action("--read16"), o.actions_for(o.ROMCART))
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "r.bin")
            with open(f, "wb") as out:
                out.write(b"\x12" * 0x2000 * 2)
            identify.strip_mirror(f)
            self.assertEqual(os.path.getsize(f), 0x2000)
            with open(f, "wb") as out:
                out.write(b"\x12" * 0x2000 + b"\x34" * 0x2000)
            identify.strip_mirror(f)
            self.assertEqual(os.path.getsize(f), 0x4000)

    def test_identify_rounds_of_a_magic_desk(self):
        from picartgui import identify
        line = "Magic Desk (no flash ID, the data changes with the bank in $de00, bit 7 turns it off, 8 banks)"
        self.assertIn(o.MAGICDESK, identify.IDENTIFY_TYPES)
        self.assertEqual(identify.full_banks(o.MAGICDESK, line), 8)
        self.assertEqual(identify.rounds(o.MAGICDESK, line), [2, 8, 8])
        self.assertEqual(identify.rounds(o.MAGICDESK, "Magic Desk (... 64 banks)"), [2, 16, 64])
        self.assertEqual(identify.full_banks(o.MAGICDESK, "Magic Desk"), 8)
        self.assertEqual(identify.rounds(o.MEGABYTER), [2, 16, 128])
        # Add to database puts a new Magic Desk into detect/magicdesk/dumps
        self.assertEqual(identify.FOLDERS[o.MAGICDESK], "magicdesk")

    def test_ram_test_for_both_easyflash(self):
        ram = o.find_action("--testefram")
        self.assertEqual(ram.types, (o.EF1, o.EF3))
        self.assertIn(ram, o.actions_for(o.EF1))
        self.assertIn(ram, o.actions_for(o.EF3))
        self.assertEqual(o.tokens(ram, []), ["--testefram"])

    def test_easyflash1(self):
        self.assertEqual(detect.classify("EasyFlash 1 or compatible (flash ID $bf $b7 in ROML and ROMH, SST39SF040)"), o.EF1)
        self.assertEqual([a.flag for a in o.ACTIONS if o.EF1 in a.types and a.group == "EasyFlash 1"],
                         ["--ef1id", "--readef1", "--writeef1"])

    def test_retroreplay(self):
        self.assertEqual(detect.classify("Retro Replay or Nordic Replay (Action Replay compatible, $de01 reads back the bank, flash jumper set)"),
                         o.RETROREPLAY)
        self.assertEqual(detect.classify("Retro Replay or Nordic Replay ($de01 reads back the bank, but only after writes with dot clock pulses)"),
                         o.RETROREPLAY)
        self.assertEqual([a.flag for a in o.ACTIONS if o.RETROREPLAY in a.types and a.group == "Retro Replay"],
                         ["--rrdotclock", "--proberr", "--rrid", "--readrr", "--writerr"])
        self.assertEqual(o.tokens(o.find_action("--writerr"), ["rr.bin", "lower"]), ["--writerr", "rr.bin", "lower"])
        # The jumpers: the text in the help and before the start of Read and Write, bank 1 and bank 2
        self.assertTrue(o.find_action("--writerr").rr and o.find_action("--readrr").rr)
        self.assertIn("bank 1", o.RR_TEXT)
        self.assertIn("bank 2", o.RR_TEXT)

    def test_rrnetmk3(self):
        self.assertEqual(detect.classify("RR-Net MK3 or another card with a CS8900A at $de00 (product ID $630e at PacketPage "
                                         "$0000, --rrnetid shows more)"), o.RRNETMK3)
        self.assertEqual([a.flag for a in o.ACTIONS if o.RRNETMK3 in a.types and a.group == "RR-Net MK3"],
                         ["--rrnetid", "--readrrnet", "--writerrnet", "--setrrnetmac"])
        self.assertEqual(o.tokens(o.find_action("--writerrnet"), ["fw.bin", ""]), ["--writerrnet", "fw.bin"])
        self.assertEqual(o.tokens(o.find_action("--writerrnet"), ["fw.bin", "filemac"]), ["--writerrnet", "fw.bin", "filemac"])
        self.assertEqual(o.tokens(o.find_action("--setrrnetmac"), ["12:34", ""]), ["--setrrnetmac", "12:34"])
        self.assertIsNone(o.validate(o.find_action("--writerrnet"), ["fw.bin", ""]))
        # With a MAC: checked and sent with ":" in upper case; filemac and empty as before
        write = o.find_action("--writerrnet")
        self.assertEqual(o.tokens(write, ["fw.bin", "28-cd-4c-ff-fa-13"]), ["--writerrnet", "fw.bin", "28:CD:4C:FF:FA:13"])
        self.assertEqual(o.tokens(write, ["fw.bin", "fa:13"]), ["--writerrnet", "fw.bin", "FA:13"])
        self.assertIsNone(o.validate(write, ["fw.bin", "filemac"]))
        self.assertIsNotNone(o.validate(write, ["fw.bin", "00:11:22:33:44:55"]))
        self.assertIsNotNone(o.validate(write, ["fw.bin", "fa:1"]))
        # Without a working CS8900A: found by the MAC at the end of ROML
        self.assertEqual(detect.classify("RR-Net MK3 (ROML ends with the MAC 28:CD:4C:FF:FA:13 and its check bytes), but its "
                                         "CS8900A does not answer (PacketPage $0000 reads $030e, not $630e), --rrnetid shows more"),
                         o.RRNETMK3)

    @unittest.skipUnless(identify.available(), "no ROM database")
    def test_whole_read_slot_rom(self):
        """After Read EasyFlash 1, Read Retro Replay and the other whole reads the column ROM names the ROM."""
        self.assertIn("--readef1", identify.WHOLE_READS)
        self.assertIn("--readrr", identify.WHOLE_READS)
        known = identify.identify(repo_file("detect/easyflash/Fahrenheit451_1024k/fahrenheit451.crt"))
        self.assertEqual(identify.answer_slot_rom(known), identify.SlotRom("known", "fahrenheit451"))
        # The EF1 backup holds Wizard of the NAS archive, but one bank differs
        partly = identify.answer_slot_rom(identify.identify(repo_file("cartridges/easyflash1/backup/ef1_original.crt")))
        self.assertEqual(partly.state, "partly")
        self.assertIn("Wizard", partly.text)
        with tempfile.TemporaryDirectory() as d:
            unknown = os.path.join(d, "unknown.bin")
            with open(unknown, "wb") as f:
                f.write(b"".join(hashlib.sha256(b"no such ROM %d" % i).digest() for i in range(512)))
            self.assertEqual(identify.answer_slot_rom(identify.identify(unknown)).state, "new")
        rr = identify.answer_slot_rom(identify.identify(repo_file("cartridges/retroreplay/backup/rr_backup_3.8b.bin")))
        # The whole 64 KB are only a raw file in the NAS archive, which is not in the database (only reliable CRT files)
        self.assertEqual(rr.state, "partly")
        self.assertIn("Retro_Replay_ROM_v3.8b_PAL", rr.text)

    def test_kungfu(self):
        """The Kung Fu Flash over USB (lsusb of piper1), the check of dfu-util and the rule, the install script."""
        out = ("Bus 001 Device 094: ID 0483:5740 STMicroelectronics Virtual COM Port\n"
               "Bus 001 Device 095: ID 0483:df11 STMicroelectronics STM Device in DFU Mode\n"
               "Bus 001 Device 096: ID 0483:3748 STMicroelectronics ST-LINK/V2\n"
               "Bus 001 Device 003: ID 16c0:0489 Van Ooijen Technische Informatica TeensyROM\n")
        self.assertEqual([d.product_id for d in kungfu.parse_lsusb(out)], ["5740", "df11"])
        self.assertEqual([d.model for d in kungfu.parse_lsusb(out)], [1, 1])
        two = kungfu.parse_lsusb("Bus 001 Device 104: ID 0483:5740 STMicroelectronics Virtual COM Port\n"
                                 "USBDEV 0483:5740 Kung Fu Flash 2\nUSBDEV 1d6b:0002 DWC OTG Controller\n")
        self.assertEqual([(d.model, d.name) for d in two], [(2, "Kung Fu Flash 2 (USB serial)")])
        self.assertIn("KungFuFlash2", kungfu.MODELS[2][1])
        self.assertEqual([d.product_id for d in teensy.parse_lsusb(out)], ["0489"])
        self.assertIn("lsusb", teensy.PROBE_RUN)
        self.assertNotIn("lsusb -d", teensy.PROBE_RUN)   # all devices: the Kung Fu Flash too
        self.assertIn("/sys/bus/usb/devices", teensy.PROBE_RUN)
        status = kungfu.parse_check("rule no\ndfu /usr/bin/dfu-util 0.11\nmodemmanager active\n")
        self.assertTrue(status.modemmanager)
        self.assertFalse(kungfu.parse_check("rule no\ndfu no\nmodemmanager inactive\n").modemmanager)
        self.assertEqual((status.rule, status.dfu, status.dfu_path, status.dfu_version), (False, True, "/usr/bin/dfu-util", "0.11"))
        self.assertEqual(status.missing(), ["the udev rule %s" % kungfu.RULE_FILE])
        none = kungfu.parse_check("rule no\ndfu no\n")
        self.assertEqual(none.missing()[0], "dfu-util")
        script = kungfu.install_script(none)
        self.assertIn("apt-get install -y dfu-util", script)
        self.assertIn('ENV{ID_MM_DEVICE_IGNORE}="1"', script)
        self.assertNotIn("apt-get", kungfu.install_script(status))
        self.assertEqual(kungfu.install_script(kungfu.Status(True, True, "/usr/bin/dfu-util", "0.11")), "set -e")
        # The CHECK of a Pi with the rule finds it
        with tempfile.TemporaryDirectory() as d:
            rule = os.path.join(d, "49-kungfuflash.rules")
            with open(rule, "w") as f:
                f.write(kungfu.RULE)
            check = kungfu.CHECK.replace("/etc/udev/rules.d/*.rules", rule)
            self.assertIn("rule yes", subprocess.run(["bash", "-c", check], capture_output=True, text=True).stdout)

    # A chacocmd for the tests: the flash is a 16 MB file, the core names and lengths of slot 0 in a file (as --info
    # shows them); FAKE_NOSD=1: the SD card is in (no writes), FAKE_BADREAD=1: every second read differs
    FAKE_CHACOCMD = r"""#!/bin/bash
d=$(dirname "$0"); fl=$d/flash.bin; s0=$d/slot0
[ -f "$fl" ] || head -c 16777216 /dev/zero | tr '\0' '\377' > "$fl"
n=$(cat "$d/reads" 2>/dev/null || echo 0)
read_to() { n=$((n + 1)); echo $n > "$d/reads"; dd if="$fl" of="$2" bs=1048576 skip="$1" count="$3" status=none;
            if [ "$FAKE_BADREAD" = 1 ] && [ $((n % 2)) = 0 ]; then printf x | dd of="$2" conv=notrunc status=none; fi; }
nosd() { if [ "$FAKE_NOSD" = 1 ]; then echo "please remove the sd card before flashing."; exit 1; fi; }
while [ $# -gt 0 ]; do case "$1" in
--noprogress) ;;
--status) echo "core is valid:        yes";;
--info) if [ -f "$s0" ]; then printf " 0:  %-41s %s\n" "$(head -1 "$s0")" "$(tail -1 "$s0")"; else echo " 0:  empty."; fi
        for i in $(seq 1 15); do printf "%2d:  empty.\n" $i; done;;
--readimage) read_to 0 "$2" 16; shift;;
--readslot) read_to "$2" "$3" 1; shift 2;;
--flashrbf) nosd; name=$(basename "$3" .rbf | tr _ ' '); cl=$(stat -c %s "$3"); rl=$(stat -c %s "$4")
            printf "%s\n000003 %06x 000000 000060 000000 %06x\n" "$name" $cl $rl > "$s0"
            cat "$3" "$4" | dd of="$fl" conv=notrunc status=none; shift 3;;
--flashimage) nosd; cp "$2" "$fl"; shift;;
--flashslot) nosd; dd if="$3" of="$fl" bs=1048576 seek="$2" conv=notrunc status=none; shift 2;;
--start) echo "started core $2"; shift;;
*) echo "unknown $1"; exit 1;;
esac; shift; done
"""

    def chameleon_run(self, label, values, env=None, usb=True):
        """Runs the command of a Turbo Chameleon function with the fake chacocmd in repo/local/chaco and a fake lsusb."""
        action = o.find_action("--run:" + label)
        command = o.tokens(action, values, self.cham_repo)[1]
        e = dict(os.environ, PATH=self.cham_bin + ":" + os.environ["PATH"], FAKE_USB="1" if usb else "0")
        e.update(env or {})
        return subprocess.run(["bash", "-c", command], capture_output=True, text=True, env=e, cwd=self.cham_repo,
                              timeout=60)

    def test_chameleon(self):
        """Turbo Chameleon: USB check, version from slot 0, and the chacocmd commands of its functions against a fake
        chacocmd (reads twice, writes read back, a core of the other version and a wrong size are refused)."""
        self.assertEqual([a.label for a in o.actions_for(o.CHAMELEON) if a.group == "Turbo Chameleon"],
                         ["Status and slots", "Read flash (backup, 16 MB)", "Read slot (1 MB)",
                          "Flash core and menu (slot 0)", "Write flash image (restore, 16 MB)", "Write slot image (1 MB)",
                          "Start core"])
        self.assertIn(o.CHAMELEON, o.ALL)
        self.assertEqual(chameleon.version_from_core("UPDATE/chameleon_beta9r_v2.rbf"), "V2")
        self.assertEqual(chameleon.version_from_core("chameleon_beta9r.rbf"), "V1")
        self.assertIsNone(chameleon.version_from_core("minimig.rbf"))
        info = (" 0:  %-41s 000003 060d46 060d49 000060 060da9 094000\n 1:  empty.\n" % "chameleon beta9r v2")
        self.assertEqual(chameleon.version_from_info(info), "V2")
        self.assertEqual(chameleon.version_from_info(info.replace(" v2", "   ")), "V1")
        self.assertIsNone(chameleon.version_from_info(" 0:  empty.\n"))
        status = chameleon.parse_check("usb yes\nchacocmd no\nsubmodule no\nlibusb no\nrule yes\n")
        self.assertEqual((status.usb, status.chacocmd, status.rule), (True, False, True))
        self.assertEqual(len(status.missing()), 2)
        script = chameleon.install_script(status, "/home/pi/git/cartridge")
        self.assertIn("apt-get install -y build-essential libusb-1.0-0-dev", script)
        self.assertIn('runuser -u "$u" -- /home/pi/git/cartridge/build_chacocmd.sh', script)
        self.assertNotIn("udevadm", script)
        self.assertIn("usb", subprocess.run(["bash", "-c", chameleon.check_command(REPO)], capture_output=True,
                                            text=True).stdout)
        # The rule of the repository has the USB ID that the check looks for
        if layout.CARTRIDGE:
            with open(repo_file(chameleon.RULE_SOURCE)) as f:
                self.assertIn('ATTR{idVendor}=="18d8", ATTR{idProduct}=="201d"', f.read())

        with tempfile.TemporaryDirectory() as d:
            self.cham_repo = os.path.join(d, "repo with space")
            self.cham_bin = os.path.join(d, "bin")
            os.makedirs(os.path.join(self.cham_repo, "local", "chaco"))
            os.makedirs(self.cham_bin)
            cmd = os.path.join(self.cham_repo, "local", "chaco", "chacocmd")
            with open(cmd, "w") as f:
                f.write(self.FAKE_CHACOCMD)
            lsusb = os.path.join(self.cham_bin, "lsusb")
            with open(lsusb, "w") as f:
                f.write('#!/bin/bash\n[ "$FAKE_USB" = 1 ] && [ "$2" = 18d8:201d ]\n')
            os.chmod(cmd, 0o755)
            os.chmod(lsusb, 0o755)
            core = os.path.join(d, "chameleon_beta9r_v2.rbf")
            core1 = os.path.join(d, "chameleon_beta9r.rbf")
            rom = os.path.join(d, "rom-menu.bin")
            for path, size in ((core, 396582), (core1, 424108), (rom, 606208)):
                with open(path, "wb") as f:
                    f.write(os.urandom(size))

            done = self.chameleon_run("Status and slots", [])
            self.assertEqual(done.returncode, 0, done.stdout)
            self.assertIn("the version is not known", done.stdout)
            # The first core: the version is not known yet, it is written; then slot 0 holds it with both lengths
            done = self.chameleon_run("Flash core and menu (slot 0)", [core, rom])
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertIn("The version of this Chameleon is not known", done.stdout)
            self.assertIn("Written:  0:  chameleon beta9r v2", done.stdout)
            self.assertIn("started core 0", done.stdout)
            self.assertIn("Turbo Chameleon V2 (the core in slot 0: chameleon beta9r v2)",
                          self.chameleon_run("Status and slots", []).stdout)
            # The V1 core on a V2 is refused
            done = self.chameleon_run("Flash core and menu (slot 0)", [core1, rom])
            self.assertEqual(done.returncode, 1)
            self.assertIn("This Turbo Chameleon is a V2", done.stdout)
            done = self.chameleon_run("Flash core and menu (slot 0)", [rom, rom])
            self.assertIn("is not a core of the Chameleon", done.stdout)
            # The SD card is in: chacocmd refuses, nothing was written
            done = self.chameleon_run("Flash core and menu (slot 0)", [core, rom], {"FAKE_NOSD": "1"})
            self.assertEqual(done.returncode, 1)
            self.assertIn("please remove the sd card", done.stdout)
            # Backup: two reads the same; a file that is there is not overwritten; reads that differ are an error
            backup = os.path.join(d, "flash.bin")
            done = self.chameleon_run("Read flash (backup, 16 MB)", [backup])
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertIn("Read the whole flash (16 MB) twice the same", done.stdout)
            self.assertIn("Turbo Chameleon V2", done.stdout)
            self.assertEqual(os.path.getsize(backup), 16 * 1024 * 1024)
            self.assertIn("is there already", self.chameleon_run("Read flash (backup, 16 MB)", [backup]).stdout)
            done = self.chameleon_run("Read slot (1 MB)", ["3", os.path.join(d, "s3.bin")], {"FAKE_BADREAD": "1"})
            self.assertEqual(done.returncode, 1)
            self.assertIn("is not a reliable backup", done.stdout)
            done = self.chameleon_run("Read slot (1 MB)", ["0", os.path.join(d, "s0.bin")])
            self.assertIn("Read slot 0 (1 MB) twice the same", done.stdout)
            # Restore and slot image, read back
            done = self.chameleon_run("Write flash image (restore, 16 MB)", [backup])
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertIn("Written and read back the same", done.stdout)
            self.assertIn("is not a backup of the whole flash", self.chameleon_run(
                "Write flash image (restore, 16 MB)", [rom]).stdout)
            done = self.chameleon_run("Write slot image (1 MB)", ["2", rom])
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertIn("Written and read back the same", done.stdout)
            self.assertIn("is not a slot image", self.chameleon_run("Write slot image (1 MB)", ["2", backup]).stdout)
            # Without chacocmd or without the Chameleon over USB nothing is done
            done = self.chameleon_run("Status and slots", [], usb=False)
            self.assertEqual(done.returncode, 1)
            self.assertIn("No Turbo Chameleon over USB", done.stdout)
            os.remove(cmd)
            self.assertIn("No chacocmd at", self.chameleon_run("Start core", ["0"]).stdout)

    def test_kungfu_actions(self):
        """Kung Fu Flash 1 and 2: DFU check, backup and the firmware of each model; a wrong file is refused by the shell
        before dfu-util is started."""
        self.assertEqual([a.label for a in o.ACTIONS if o.KUNGFU2 in a.types and a.group == "Kung Fu Flash"],
                         ["DFU mode check", "Read firmware (DFU backup)", "Flash firmware v2 (.upd)",
                          "Started check (without BOOT0)"])
        self.assertEqual([a.label for a in o.ACTIONS if o.KUNGFU in a.types and a.group == "Kung Fu Flash"],
                         ["DFU mode check", "Read firmware (DFU backup)", "Flash firmware v1 (.upd)",
                          "Started check (without BOOT0)"])
        flash2 = o.find_action("--run:Flash firmware v2 (.upd)")
        self.assertEqual(o.file_types(flash2, flash2.args[0]), (".upd",))
        with tempfile.TemporaryDirectory() as d:
            wrong = os.path.join(d, "KungFuFlash_v1.55.upd")
            with open(wrong, "wb") as f:
                f.write(b"KUNG FU FLASH V1.55" + bytes(65536 - 19))
            command = o.tokens(flash2, [wrong])[1]
            done = subprocess.run(["bash", "-c", command], capture_output=True, text=True)
            self.assertEqual(done.returncode, 1)
            self.assertIn("is not a firmware v2.xx (65536 bytes, 131072 expected): nothing was written", done.stdout)
            self.assertNotIn("dfu-util", done.stdout + done.stderr)

    def test_kungfu_flash_steps(self):
        """Flash firmware of the Kung Fu Flash as the IDE64 does it with its PGM jumper: write and compare in DFU mode,
        then --waitbutton (BOOT0 removed), then the check that it starts as "Kung Fu Flash". Run with the simulator
        (the button pressed) and a dfu-util and lsusb of the test in the PATH."""
        flash1 = o.find_action("--run:Flash firmware v1 (.upd)")
        self.assertEqual(flash1.kff, 1)
        # Each model its own firmware folder in the cartridge repository, with only its own firmware
        from picartgui import app as gui
        if layout.CARTRIDGE:    # the firmware is in the cartridge repository
            for key, major in ((o.KUNGFU, 1), (o.KUNGFU2, 2)):
                folder = os.path.join(REPO, "cartridges", gui.CARTRIDGE_FOLDERS[key])
                files = [f for f in os.listdir(folder) if f.endswith(".upd")]
                self.assertTrue(files, folder)
                for name in files:
                    self.assertTrue(name.startswith("KungFuFlash_v%d." % major), name)
                    with open(os.path.join(folder, name), "rb") as f:
                        data = f.read()
                    self.assertEqual(len(data), 65536 * major, name)
                    self.assertIn(b"KUNG FU FLASH V%d." % major, data, name)
        self.assertEqual(o.find_action("--run:Flash firmware v2 (.upd)").kff, 2)
        self.assertIn("J4", o.KFF_STEPS[1])
        self.assertIn("J1", o.KFF_STEPS[2])
        with tempfile.TemporaryDirectory() as d:
            upd = os.path.join(d, "KungFuFlash_v1.55.upd")
            with open(upd, "wb") as f:
                f.write(b"KUNG FU FLASH V1.55" + bytes(65536 - 19))
            words = o.tokens(flash1, [upd])
            self.assertEqual(words[0], "--run")
            self.assertEqual(words[2:], ["--waitbutton", "--run", o.KFF_STARTED])
            bin_dir = os.path.join(d, "bin")
            os.mkdir(bin_dir)
            log = os.path.join(d, "calls")
            # dfu-util: -l lists the bootloader, -D writes (logged), -U reads the file back; lsusb: 5740 after the button
            with open(os.path.join(bin_dir, "dfu-util"), "w") as f:
                f.write('#!/bin/bash\necho "dfu-util $*" >> %s\ncase "$*" in\n'
                        '  -l) echo \'Found DFU: [0483:df11] ver=2200, devnum=5, alt=0, name="@Internal Flash"\';;\n'
                        '  *-U*) cp %s "${@: -1}";;\nesac\n' % (log, shlex.quote(upd)))
            with open(os.path.join(bin_dir, "lsusb"), "w") as f:
                f.write('#!/bin/bash\necho "lsusb $*" >> %s\n[ "$2" = 0483:5740 ] && grep -q waitdone %s\n' % (log, log))
            for name in ("dfu-util", "lsusb"):
                os.chmod(os.path.join(bin_dir, name), 0o755)
            env = dict(os.environ, PATH=bin_dir + os.pathsep + os.environ["PATH"], PICARTSIM_BUTTON="1",
                       PICARTSIM_SLOTS="kungfuflash,empty,empty,empty,empty")
            # The button: the check after it finds 5740 only once the run went past --waitbutton
            words[3:3] = ["--run", "echo waitdone >> %s" % log]
            done = subprocess.run([SIM] + words, capture_output=True, text=True, env=env, timeout=60)
            out = done.stdout
            self.assertEqual(done.returncode, 0, out)
            self.assertIn(o.KFF_FOUND, out)
            self.assertIn(o.KFF_WRITTEN, out)
            self.assertIn(o.KFF_REMOVE[1], out)
            self.assertIn(o.KFF_BUTTON, out)
            self.assertIn(o.KFF_OK, out)
            self.assertLess(out.index(o.KFF_WRITTEN), out.index(o.KFF_BUTTON))
            self.assertLess(out.index(o.KFF_BUTTON), out.index(o.KFF_OK))
            with open(log) as f:
                calls = f.read()
            self.assertIn("dfu-util -a 0 -s 0x08000000 -D %s" % upd, calls)
            # Still in DFU mode after the button: BOOT0 is still set
            with open(os.path.join(bin_dir, "lsusb"), "w") as f:
                f.write('#!/bin/bash\n[ "$2" = 0483:df11 ]\n')
            done = subprocess.run(["bash", "-c", o.KFF_STARTED], capture_output=True, text=True, env=env, timeout=30)
            self.assertEqual(done.returncode, 1)
            self.assertIn("Still in DFU mode after 10 s: BOOT0 is still set", done.stdout)

    def test_services(self):
        """The services of a Pi (systemctl output of piper1): only switchable ones, SSH can not be switched off."""
        output = """avahi-daemon.service                       enabled         enabled
bluetooth.service                          enabled         enabled
bthelper@.service                          static          -
console-getty.service                      disabled        disabled
dbus.service                               static          -
getty@.service                             enabled         enabled
hciuart.service                            enabled         enabled
man-db.timer                               enabled         enabled
ssh.service                                enabled         enabled
alsa-utils.service                         masked          enabled
%s
avahi-daemon.service     loaded    active   running Avahi mDNS/DNS-SD Stack
bluetooth.service        loaded    active   running Bluetooth service
hciuart.service          loaded    active   running Configure Bluetooth Modems connected by UART
man-db.timer             loaded    active   waiting Daily man-db regeneration
ssh.service              loaded    active   running OpenBSD Secure Shell server
auditd.service           not-found inactive dead    auditd.service
""" % sv.MARK
        units = sv.parse(output)
        self.assertEqual([u.name for u in units], ["avahi-daemon", "bluetooth", "console-getty", "hciuart", "man-db.timer", "ssh"])
        bt = sv.find(units, "bluetooth")
        self.assertTrue(bt.enabled and bt.active == "active" and bt.sub == "running" and bt.hint and not bt.protected)
        self.assertEqual(sv.find(units, "console-getty").active, "inactive")
        for name in ("ssh", "sshd", "avahi-daemon", "systemd-networkd", "dhcpcd", "NetworkManager", "wpa_supplicant"):
            self.assertTrue(sv.is_protected(name), name)
            self.assertTrue(sv.is_protected(name + ".service"), name)
        with self.assertRaises(ValueError):
            sv.change_command("ssh", False)
        with self.assertRaises(ValueError):
            sv.change_command("x; rm -rf /", True)
        self.assertEqual(sv.change_command("bluetooth", False), "sudo -n systemctl disable --now bluetooth.service")
        self.assertEqual(sv.change_command("man-db.timer", False), "sudo -n systemctl disable --now man-db.timer")
        self.assertEqual(sv.change_command("ssh", True), "sudo -n systemctl enable --now ssh.service")
        # Unchecked SSH and bluetooth: only bluetooth is switched off
        self.assertEqual(sv.changes(units, {"ssh": False, "bluetooth": False, "console-getty": False}), [("bluetooth", False)])

    def test_rrnet_mac_check(self):
        mac = o.find_action("--setrrnetmac")
        for good in (["28:CD:4C:FF:FA:13", ""], ["28:cd:4c:ff:fa:13", "192.168.178.64"], ["fa:13", ""], ["FA-13", "10.0.0.1"]):
            self.assertIsNone(o.validate(mac, good), good)
        for bad in (["", ""], ["fa:1", ""], ["fa:13:00", ""], ["00:11:22:33:44:55", ""], ["28:CD:4C:FF:FA:1G", ""],
                    ["fa13", ""], ["fa:13", "256.1.1.1"], ["fa:13", "192.168.1"], ["fa:13", "a.b.c.d"]):
            self.assertIsNotNone(o.validate(mac, bad), bad)
        # Sent to PiCartTool with ":" and in upper case
        self.assertEqual(o.tokens(mac, ["28-cd-4c-ff-fa-13", ""]), ["--setrrnetmac", "28:CD:4C:FF:FA:13"])
        self.assertEqual(o.tokens(mac, ["fa:13", "192.168.178.64"]), ["--setrrnetmac", "FA:13", "192.168.178.64"])


class HostTests(unittest.TestCase):
    def test_save_and_load(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "hosts.json")
            hosts = [h.Host(name="a", hostname="piper1.fritz.box"), h.Host(name="b", kind=h.LOCAL)]
            h.save(hosts, path)
            again = h.load(path)
            self.assertEqual([(x.name, x.hostname, x.kind, x.id) for x in again],
                             [(x.name, x.hostname, x.kind, x.id) for x in hosts])
            with open(path) as f:
                self.assertNotIn("password\":", f.read().replace("save_password", "").replace("sudo_password", ""))

    def test_repository(self):
        self.assertEqual(h.Host().repository(), "/home/soenke/git/cartridge" if layout.CARTRIDGE else "/home/pi/C64MegaCart")

    def test_command_line(self):
        c = runner.SshConnection(h.Host(picarttool="/x/PiCartTool"))
        self.assertEqual(c.command_line(["--write", "a b.faf"]), "sudo -n /x/PiCartTool --write 'a b.faf'")
        self.assertEqual(c.command_line(["--once"], "/r/gmod2/galencia.sh"), "sudo -n /r/gmod2/galencia.sh --once")

    def test_run_other_program(self):
        conn = runner.make_connection(h.Host(name="local", kind=h.LOCAL, picarttool="/bin/true"))
        conn.connect()
        out = []
        code = conn.run(["round", "one"], out.append, queue.Queue(), threading.Event(), "/bin/echo")
        self.assertEqual((code, "".join(out).strip()), (0, "round one"))


class SelfTestTests(unittest.TestCase):
    def test_local_program(self):
        conn = runner.make_connection(h.Host(kind=h.LOCAL, picarttool=SIM if os.path.exists(SIM) else sys.executable))
        conn.connect()
        self.assertEqual([ok for ok, _ in runner.self_test(conn)], [True])
        conn.host.picarttool = os.path.join(GUI, "README.md")   # there, but not executable
        self.assertEqual([ok for ok, _ in runner.self_test(conn)], [False])


class CrtTests(unittest.TestCase):
    GMOD2_CRT = ("detect", "gmod2", "oneload64", "Grid_Pix_GMod2.crt")
    EF_CRT = ("detect", "easyflash", "Fahrenheit451_1024k", "fahrenheit451.crt")

    def test_gmod2_crt_to_raw_and_back(self):
        data = open(repo_file(*self.GMOD2_CRT), "rb").read()
        raw = crt.to_raw(data, o.GMOD2)
        self.assertEqual(len(raw), 64 * crt.BANK)
        again = crt.parse(crt.from_raw(raw, o.GMOD2, "Grid Pix"))
        self.assertEqual((again.hardware, again.exrom, again.game, again.name), (60, 0, 1, "Grid Pix"))
        self.assertEqual(again.roml, crt.parse(data).roml)

    def test_wrong_type_is_refused(self):
        data = open(repo_file(*self.GMOD2_CRT), "rb").read()
        with self.assertRaisesRegex(ValueError, "for GMod2, not for Megabyter"):
            crt.to_raw(data, o.MEGABYTER)
        with self.assertRaisesRegex(ValueError, "no CRT hardware type"):
            crt.to_raw(data, o.C64MEGACART)
        with self.assertRaisesRegex(ValueError, "EasyFlash"):
            crt.to_raw(open(repo_file(*self.EF_CRT), "rb").read(), o.GMOD2)
        with self.assertRaises(ValueError):
            crt.parse(b"no crt file")

    def test_megabyter_has_128_banks(self):
        raw = bytes(range(256)) * (crt.BANK // 256) * 128
        self.assertEqual(crt.to_raw(crt.from_raw(raw, o.MEGABYTER), o.MEGABYTER), raw)
        with self.assertRaisesRegex(ValueError, "has 128 banks"):
            crt.to_raw(crt.from_raw(raw + raw[:crt.BANK], o.MEGABYTER), o.MEGABYTER)

    @unittest.skipUnless(os.path.exists(SIM), "sim/PiCartToolSim not built")
    def test_write_a_crt_with_the_simulator(self):
        with tempfile.TemporaryDirectory() as d:
            # A CRT of 1.5 banks (the simulator writes a whole Gmod2 slowly): converted, written, read, saved as CRT
            small = bytes((i * 13 + i // 512) % 251 for i in range(12288))
            image = os.path.join(d, "small.bin")
            with open(image, "wb") as f:
                f.write(crt.to_raw(crt.from_raw(small, o.GMOD2, "small"), o.GMOD2))
            read = os.path.join(d, "read.bin")
            host = h.Host(name="sim", kind=h.LOCAL, picarttool=SIM, environment="PICARTSIM_SLOTS=gmod2:blank:keep")
            conn = runner.make_connection(host)
            conn.connect()
            out = []
            args = o.PRESETS[o.GMOD2].split() + ["--write", image, "--read", "2", read]
            self.assertEqual(conn.run(args, out.append, queue.Queue(), threading.Event()), 0, "".join(out)[-2000:])
            back = crt.parse(crt.from_raw(open(read, "rb").read(), o.GMOD2))
            self.assertEqual(back.roml[0] + back.roml[1][:4096], small)
            self.assertEqual(set(back.roml[1][4096:]), {0xff})


class ProgressTests(unittest.TestCase):
    def test_progress_lines_in_pieces(self):
        from picartgui.progress import Filter
        text = "a\n@progress write 3\r\nb @progress x 1\n@progress check 100\nPress? "
        for size in (1, 2, 5, 100):
            f = Filter()
            out, found = "", []
            for i in range(0, len(text), size):
                o_, f_ = f.feed(text[i:i + size])
                out += o_
                found += f_
            self.assertEqual(out + f.flush(), "a\nb @progress x 1\nPress? ")
            self.assertEqual(found, [("write", 3), ("check", 100)])

    def test_cpld_estimate(self):
        e = estimate.estimate([("cpldwrite", []), ("--waitbutton", []), ("--detect", [])], o.EF3, 1, True, lambda p: None)
        self.assertIn("6 min", estimate.text(e, {}))
        self.assertIn("plus the wait for the button", estimate.text(e, {}))


class EstimateTests(unittest.TestCase):
    """The estimate against the times measured on piper2 (Pi Zero 2W, 5 slots, README flash times and TODO)."""
    @staticmethod
    def counts(path):
        with open(path, "rb") as f:
            data = f.read()
        return len(data), len(data) - data.count(b"\xff")

    def galencia(self, gpiofast):
        g = os.path.join(repo_file("cartridges", "gmod2", "galencia"), "gggmod2")
        steps = [("--erase", []), ("--write", [g + ".faf"]), ("--eraseserial", []), ("--writeserial", [g + ".fae"])]
        return estimate.estimate(steps, o.GMOD2, 5, gpiofast, self.counts)

    def test_gmod2(self):
        self.assertAlmostEqual(self.galencia(False).corrected({}), 36.3, delta=3.6)
        # With --gpiofast and patches 0001-0023 (piper2, 2026-11-26): erase 4.0 s, write 9.3 s, EEPROM 4.3 s
        self.assertAlmostEqual(self.galencia(True).corrected({}), 18.0, delta=1.8)

    def test_round_in_one_run(self):
        """The command of flash_game.sh: the EEPROM while the flash erases, then the write and the comparison."""
        g = os.path.join(repo_file("cartridges", "gmod2", "galencia"), "gggmod2")
        steps = [("--erasestart", []), ("--eraseserial", []), ("--writeserial", [g + ".fae"]), ("--erasewait", []),
                 ("--write", [g + ".faf"]), ("--verify", ["64", g + ".faf"]), ("--verifyserial", [g + ".fae"])]
        e = estimate.estimate(steps, o.GMOD2, 5, True, self.counts)
        # Measured on piper2: 15.4 s with the comparison of the flash, and 5 EEPROMs of 0.3 s each
        self.assertAlmostEqual(e.corrected({}), 16.9, delta=1.7)
        wait = [p for p in e.parts if p.flag == "--erasewait"][0]
        self.assertLess(wait.seconds, 0.5)     # the EEPROM takes as long as the erase
        # Without the EEPROM between them --erasewait is the whole erase
        both = estimate.estimate([("--erasestart", []), ("--erasewait", [])], o.GMOD2, 5, True, self.counts)
        self.assertAlmostEqual(both.corrected({}), estimate.START_S + estimate.ERASE_S[o.GMOD2], delta=0.01)
        # 5 Megabyters with 1 MB: 0.68 s per slot
        mb = repo_file("cartridges", "megabyter", "a_pig_quest", "apq.faf")
        v = estimate.estimate([("--verify", ["128", mb])], o.MEGABYTER, 5, True, self.counts)
        self.assertAlmostEqual(v.corrected({}), estimate.START_S + 3.4, delta=0.4)
        full = estimate.estimate([("--erase", []), ("--write", [mb]), ("--verify", ["128", mb])], o.MEGABYTER, 5, True,
                                 self.counts)
        self.assertAlmostEqual(full.corrected({}), 23.1, delta=2.3)   # 6.1 s + 13.0 s + 3.4 s on piper1

    def test_megabyter(self):
        steps = [("--erase", []), ("--write", [repo_file("cartridges", "megabyter", "rat", "rat.faf")])]
        self.assertAlmostEqual(estimate.estimate(steps, o.MEGABYTER, 5, False, self.counts).corrected({}), 20.2,
                               delta=2.0)

    def test_read(self):
        e = estimate.estimate([("--read", ["64", "/tmp/x.bin"])], o.GMOD2, 1, False, self.counts)
        self.assertAlmostEqual(e.corrected({}), 3.56 + estimate.START_S, delta=0.5)

    def test_text(self):
        e = self.galencia(False)
        self.assertRegex(estimate.text(e, {}), r"^Estimated time: about \d+ s$")
        loop = estimate.estimate([("--waitbutton", []), ("--erase", [])], o.GMOD2, 5, False, self.counts)
        self.assertIn("plus the wait for the button", estimate.text(loop, {}))
        endless = estimate.estimate([("--erase", []), ("--loop", [])], o.GMOD2, 5, False, self.counts)
        self.assertIn("without a pause until Stop", estimate.text(endless, {}))
        rounds = estimate.estimate([("--waitbutton", []), ("--erase", []), ("--loop", [])], o.GMOD2, 5, False,
                                   self.counts)
        self.assertIn("per round, plus the wait for the button", estimate.text(rounds, {}))
        unknown = estimate.estimate([("--write", ["/x.faf"])], o.GMOD2, 5, False, lambda p: None)
        self.assertIn("counting the bytes of x.faf", estimate.text(unknown, {}))
        self.assertEqual(estimate.duration(125), "2 min 05 s")

    def test_learn(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "timing.json")
            e = self.galencia(False)
            # A Pi that writes twice as slowly: the write factor goes up, the erase stays
            factor = estimate.learn("pi", e, e.raw() * 2, path)
            self.assertGreater(factor, 2.0)
            factors = estimate.load_factors("pi", path)
            self.assertNotIn("erase", factors)
            self.assertAlmostEqual(e.corrected(factors), e.raw() * 2, delta=1.0)
            # A run that waits for the button says nothing
            loop = estimate.estimate([("--waitbutton", []), ("--erase", [])], o.GMOD2, 5, False, self.counts)
            self.assertIsNone(estimate.learn("pi", loop, 100, path))


class VerifyTests(unittest.TestCase):
    def test_parse(self):
        from picartgui import verify
        out = ("Verifying 64 banks, 12.300000 seconds after the start...\nVerify slot 1: OK\n"
               "Verify slot 2: FAIL, 12 bytes wrong, first at $1f00\r\nVerify slot 3: OK (2 bytes only right with a second read)\n"
               "Verifying serial...\nVerify serial slot 1: OK\nVerify serial slot 2: OK\n")
        self.assertEqual(verify.parse(out, [1, 2, 3, 4], False),
                         {1: "flash OK", 2: "flash FAIL, 12 bytes wrong, first at $1f00",
                          3: "flash OK (2 bytes only right with a second read)", 4: "flash FAIL, not compared"})
        self.assertEqual(verify.parse(out, [1, 3], True),
                         {1: "flash OK, EEPROM OK", 3: "flash OK (2 bytes only right with a second read), EEPROM FAIL, not compared"})
        self.assertTrue(verify.supported(out))
        self.assertFalse(verify.supported("Unknown argument: --verify (PiCartTool --help shows the options)\n"))

    def test_round_states(self):
        """The lines of a round of flash_game.sh with the comparison in the run of PiCartTool."""
        p = batch.Programmer("pi")
        p.feed(">>> Round 1: 2 Gmod2s (slots 1,2)\nErasing, --erasewait waits for it...\n")
        self.assertEqual(p.state, batch.ERASING)
        p.feed("Writing serial...\nWrite serial done\nWaiting for the erase...\n")
        self.assertEqual(p.state, batch.ERASING)
        p.feed("Writing...\nGot bytes 8192 for bank 3\n")
        self.assertEqual((p.state, p.bank), (batch.WRITING, 3))
        p.feed("Verifying 64 banks, 13.700000 seconds after the start...\n")
        self.assertEqual(p.state, batch.VERIFYING)
        p.feed("    Slot 1: flash OK, EEPROM OK\n    Slot 2: flash FAIL, 3 bytes wrong, first at $10, EEPROM OK\n"
               "=== Round 1: 1 of 2 right (1 right, 1 wrong so far)\n")
        self.assertEqual((p.good, p.bad, p.failed_slots()), (1, 1, [2]))


class UploadTests(unittest.TestCase):
    def test_upload_replaces_a_file_that_can_not_be_written(self):
        # As a file that PiCartTool wrote with sudo: it belongs to root, the folder to the user
        with tempfile.TemporaryDirectory() as d:
            target = os.path.join(d, "read.bin")
            with open(target, "wb") as f:
                f.write(b"old")
            os.chmod(target, 0o444)
            local = os.path.join(d, "new.bin")
            with open(local, "wb") as f:
                f.write(b"new")
            runner.LocalConnection(h.Host(kind=h.LOCAL)).upload(local, target)
            with open(target, "rb") as f:
                self.assertEqual(f.read(), b"new")
            self.assertEqual(sorted(os.listdir(d)), ["new.bin", "read.bin"])   # no .part file left


class IdentifyTests(unittest.TestCase):
    @unittest.skipUnless(identify.available(), "no ROM database")
    def test_a_read_of_a_known_game(self):
        with tempfile.TemporaryDirectory() as d:
            # As --read 128 of a Gmod2 image: filled up with $ff
            path = os.path.join(d, "read.bin")
            with open(repo_file("cartridges", "gmod2", "hunters_moon", "hm.faf"), "rb") as f:
                data = f.read()
            with open(path, "wb") as f:
                f.write(data + b"\xff" * (1048576 - len(data)))
            answer = identify.identify(path)
            self.assertEqual((answer.verdict, answer.name), ("known", "hunters_moon_hm"))
            with open(path, "wb") as f:
                f.write(os.urandom(16384))
            self.assertEqual(identify.identify(path).verdict, "new")


class AddTests(unittest.TestCase):
    def repo(self, d):
        """A repository with romdb/ and one Gmod2 game, so the real detect/ stays as it is."""
        import shutil
        repo = os.path.join(d, "repo")
        os.makedirs(os.path.join(repo, "romdb"))
        for name in ("romdb.py", "sources.tsv"):
            shutil.copy(repo_file("romdb", name), os.path.join(repo, "romdb", name))
        os.makedirs(os.path.join(repo, "cartridges", "gmod2", "galencia"))
        shutil.copy(repo_file("cartridges", "gmod2", "galencia", "gggmod2.faf"), os.path.join(repo, "cartridges", "gmod2", "galencia"))
        spec = importlib.util.spec_from_file_location("romdb_t", os.path.join(repo, "romdb", "romdb.py"))
        r = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(r)
        r.build(repo, os.path.join(repo, "romdb", "roms.tsv"), os.path.join(repo, "romdb", "sources.tsv"))
        return repo, r

    def test_add_a_new_dump(self):
        with tempfile.TemporaryDirectory() as d:
            repo, r = self.repo(d)
            dump = os.path.join(d, "read.bin")
            data = os.urandom(3 * 8192)
            with open(dump, "wb") as f:
                f.write(data + b"\xff" * 8192 * 125)   # --read 128 of a Megabyter
            target = identify.add_dump(dump, o.MEGABYTER, "my game v1", "own dump, test", repo)
            self.assertEqual(os.path.relpath(target, repo), os.path.join("detect", "megabyter", "dumps", "my_game_v1.bin"))
            with open(target, "rb") as f:
                self.assertEqual(f.read(), data)          # without the erased banks
            with open(os.path.join(repo, "romdb", "roms.tsv")) as f:
                text = f.read()
            self.assertIn("my_game_v1\town dump, test", text)
            self.assertIn("galencia/gggmod2", text)
            # Now it is known, the same dump can not be added again; a known game neither
            db = r.Database(r.read(os.path.join(repo, "romdb", "roms.tsv")))
            self.assertEqual(db.match(r.load(dump))[0].verdict, "known")
            with self.assertRaisesRegex(ValueError, "known already"):
                identify.add_dump(dump, o.MEGABYTER, "again", "x", repo)
            with self.assertRaisesRegex(ValueError, "known already"):
                identify.add_dump(os.path.join(repo, "cartridges", "gmod2", "galencia", "gggmod2.faf"), o.GMOD2, "g", "x", repo)
            with self.assertRaisesRegex(ValueError, "exists already"):
                identify.add_dump(dump, o.MEGABYTER, "my game v1", "x", repo)
            with open(dump, "wb") as f:
                f.write(b"\xff" * 8192 * 4)
            with self.assertRaisesRegex(ValueError, "empty"):
                identify.add_dump(dump, o.MEGABYTER, "empty", "x", repo)


class BatchTests(unittest.TestCase):
    OUTPUT = """sr2.faf on 5 Megabyters, round after round, Ctrl-C ends it

>>> Round 1: insert 5 Megabyters, then press the button (the LED blinks)
    --detect found no Megabyter, again in 1 s
Erasing...
Writing...
Got bytes 8192 for bank 0
.
Got bytes 8192 for bank 71
    Slot 1: flash OK
    Slot 2: flash OK
    Slot 3: flash FAIL, 12 bytes wrong, first at $1f00
    Slot 4: flash OK
    Slot 5: flash OK
=== Round 1: 4 of 5 right (4 right, 1 wrong so far). Take them out.

>>> Round 2: insert 5 Megabyters, then press the button (the LED blinks)
"""

    def test_a_round(self):
        clock = [100.0]
        p = batch.Programmer("piper1", clock=lambda: clock[0])
        lines = self.OUTPUT.split("\n")
        p.feed("\n".join(lines[:4]) + "\n")
        self.assertEqual(p.state, batch.CHECKING)
        p.feed("Erasing...\nWriting...\nGot bytes 8192 for ba")     # pieces as they come over SSH
        self.assertEqual(p.state, batch.WRITING)
        p.feed("nk 12\n")
        self.assertEqual(p.status_text(), "writing, bank 12")
        clock[0] = 125.0
        p.feed("\n".join(lines[9:15]) + "\n")
        self.assertEqual((p.state, p.good, p.bad, p.rounds_done), (batch.ERROR, 4, 1, 1))
        self.assertEqual(p.failed_slots(), [3])
        self.assertEqual(p.results_text(), "1 OK 2 OK 3 FAIL 4 OK 5 OK")
        self.assertEqual(p.last_round, 25.0)
        self.assertIn("slot 3 read back wrong", p.status_text())
        p.feed("\n".join(lines[15:]))
        self.assertEqual((p.state, p.round, p.results), (batch.WAITING, 2, {}))
        self.assertEqual(batch.totals([p, batch.Programmer("x")]), "4 cartridges right, 1 wrong, 1 rounds")

    def test_without_read_back(self):
        p = batch.Programmer("x")
        p.feed(">>> Round 1: insert 2 Megabyters, then press the button (the LED blinks)\nWriting...\n"
               "=== Round 1 written (no read back)\n")
        self.assertEqual((p.state, p.rounds_done, p.unverified), (batch.DONE, 1, 2))
        self.assertIn("2 written without a read back", batch.totals([p]))

    def test_errors(self):
        p = batch.Programmer("x")
        p.feed("!!! Only 4 of 5 slots hold a Megabyter, nothing was written:\n")
        self.assertEqual(p.state, batch.WRONG)
        p.feed("Writing...\nError! Waiting for button...\n")
        self.assertEqual(p.state, batch.ERROR)
        self.assertIn("could not be written", p.status_text())


class ScriptTests(unittest.TestCase):
    def test_every_game_script(self):
        import glob
        paths = sorted(glob.glob(os.path.join(repo_file("cartridges", "megabyter"), "*.sh")) + glob.glob(os.path.join(repo_file("cartridges", "gmod2"), "*.sh")))
        self.assertGreater(len(paths), 10)
        for path in paths:
            loaded = scripts.parse(open(path).read())
            self.assertIsNotNone(loaded, path)
            kind = os.path.basename(os.path.dirname(path))
            self.assertEqual(loaded.cart, o.MEGABYTER if kind == "megabyter" else o.GMOD2, path)
            self.assertEqual(loaded.slots, 5)
            flags = [f for f, _ in loaded.steps]
            expected = ["--erase", "--write"] + (["--eraseserial", "--writeserial"] if kind == "gmod2" else [])
            self.assertEqual(flags, expected, path)
            for flag, values in loaded.steps:
                for v in values:
                    self.assertTrue(v.endswith((".faf", ".fae")), (path, v))
                    self.assertTrue(os.path.exists(repo_file(v.split("/cartridge/", 1)[1])), (path, v))

    def test_old_picarttool_script(self):
        text = ("#!/bin/bash\n/home/soenke/git/cartridge/C64MegaCart/PiCartTool/PiCartTool --waitbutton --slots 5 "
                "--cfwec --cfct 1 --erase --write /x/a.faf --eraseserial --writeserial /x/a.fae --loop\n")
        loaded = scripts.parse(text)
        self.assertEqual(loaded.source, "PiCartTool")
        self.assertEqual(loaded.slots, None)   # --waitbutton comes first, so --slots stays in the steps
        self.assertEqual(loaded.steps, [(None, ["--waitbutton", "--slots", "5", "--cfwec", "--cfct", "1", "--erase",
                                                "--write", "/x/a.faf", "--eraseserial", "--writeserial", "/x/a.fae"])])
        loaded = scripts.parse("PiCartTool --slots 5 --cfwec --cfct 1 --erase\n")
        self.assertEqual((loaded.slots, loaded.config, loaded.steps), (5, "--cfwec --cfct 1", [(None, ["--erase"])]))

    def test_nothing(self):
        self.assertIsNone(scripts.parse("#!/bin/bash\necho hello\n"))


@unittest.skipUnless(os.path.exists(SIM), "sim/PiCartToolSim not built")
class HealthTests(unittest.TestCase):
    def test_parse(self):
        from picartgui import health
        x = health.parse("throttled=0x50005\ntemp=48.3'C\nvolt=1.2000V\n")
        self.assertEqual(x.level(), "bad")
        self.assertEqual(x.now(), ["under-voltage", "throttled"])
        self.assertIn("48 °C", x.text())
        self.assertEqual(health.parse("throttled=0x50000\n").level(), "warn")
        self.assertEqual(health.parse("throttled=0x0\n").level(), "ok")
        self.assertIsNone(health.parse("vcgencmd: command not found"))

    def test_ef3dir_parse(self):
        from picartgui import app as gui
        out = gui.parse_ef3dir("EF3 slot 1: Prince of Persia\r\nEF3 slot 3: ef3usb (empty)\nEF3 KERNAL 8: Turbo Tape\n")
        self.assertEqual(out[("slot", 1)], ("Prince of Persia", False))
        self.assertEqual(out[("slot", 3)], ("ef3usb", True))
        self.assertEqual(out[("KERNAL", 8)], ("Turbo Tape", False))


class TeensyTests(unittest.TestCase):
    def test_parse(self):
        from picartgui import teensy
        out = ("Bus 001 Device 003: ID 16c0:0489 Van Ooijen Technische Informatica TeensyROM\n"
               "Bus 001 Device 004: ID 16c0:05dc Van Ooijen Technische Informatica shared ID for use with libusb\n"
               "Bus 001 Device 005: ID 16c0:0478 Van Ooijen Technische Informatica Teensy Halfkay Bootloader\n")
        self.assertEqual([d.product_id for d in teensy.parse_lsusb(out)], ["0489", "0478"])
        self.assertEqual(teensy.parse_lsusb("Bus 001 Device 001: ID 1d6b:0002 Linux Foundation 2.0 root hub"), [])
        self.assertTrue(teensy.has_hint("_GAME=0: pulls _GAME or _EXROM, but drives no data, maybe a cartridge that "
                                        "needs a PHI2 clock (Kung Fu Flash, TeensyROM, GMod4)"))
        status = teensy.parse_check("udev no\nloader /usr/local/bin/teensy_loader_cli 2.3\n")
        self.assertEqual((status.udev, status.loader, status.loader_ok()), (False, True, True))
        self.assertEqual(len(status.missing()), 1)
        self.assertEqual(teensy.parse_check("udev yes\nloader /usr/local/bin/teensy_loader_cli 2.3\n").missing(), [])
        old = teensy.parse_check("udev yes\nloader /usr/bin/teensy_loader_cli 2.2\n")
        self.assertFalse(old.loader_ok())
        self.assertIn("is version 2.2", old.missing()[0])
        self.assertFalse(teensy.parse_check("udev yes\nloader /usr/bin/teensy_loader_cli\n").loader_ok())
        self.assertFalse(teensy.parse_check("udev yes\nloader no\n").loader)

    def test_firmware_actions(self):
        """The TeensyROM functions are made of --run: their own key, the file quoted in the command."""
        flash = o.find_action("--run:Flash firmware (.hex)")
        self.assertTrue(flash.teensy)
        run = o.tokens(flash, ["/home/pi/my files/TeensyROM_0.9_full.hex"])
        self.assertEqual(run[0], "--run")
        self.assertIn("teensy_loader_cli --mcu=TEENSY41 -w -v '/home/pi/my files/TeensyROM_0.9_full.hex' && ", run[1])
        self.assertNotIn("timeout", run[1])
        # The wait for the bootloader: with a fake lsusb that finds it at the third look, and a fake loader
        with tempfile.TemporaryDirectory() as d:
            # lsusb finds the bootloader at the third look; the version read afterwards fails (no /dev/ttyACM0), the
            # write is done by then
            for name, body in (("lsusb", '[ -f %s/n ] && [ $(cat %s/n) -ge 2 ] && [ "$2" = 16c0:0478 ] && exit 0; echo $(( $(cat %s/n 2>/dev/null || echo 0) + 1 )) > %s/n; exit 1' % ((d,) * 4)),
                               ("teensy_loader_cli", 'echo "loader $*"'), ("sleep", "true")):
                with open(os.path.join(d, name), "w") as f:
                    f.write("#!/bin/sh\n" + body + "\n")
                os.chmod(os.path.join(d, name), 0o755)
            out = subprocess.run(["sh", "-c", run[1]], capture_output=True, text=True,
                                 env=dict(os.environ, PATH=d + ":" + os.environ["PATH"]))
            self.assertIn("Teensy bootloader found", out.stdout)
            self.assertIn("Written. The firmware of the TeensyROM now:", out.stdout)
            self.assertIn("does not show up over USB", out.stdout)
            self.assertIn("loader --mcu=TEENSY41 -w -v /home/pi/my files/TeensyROM_0.9_full.hex", out.stdout)
        self.assertEqual(o.file_types(flash, flash.args[0]), (".hex",))
        self.assertEqual(o.find_action("--run").label, "Run a command with the power on")
        version = o.find_action("--run:Firmware version (USB)")
        cmd = o.tokens(version, [])[1]
        self.assertIn("a[3]=0", cmd)   # no echo: the port is set to raw before anything is written
        self.assertIn("0x64,0x76", cmd)
        # The script as the shell gives it to python3 (the command runs with sh -c through PiCartTool --run)
        script = cmd[cmd.index("python3 -I -c"):].replace("python3 -I -c",
                                                           "python3 -I -c 'import ast,sys; ast.parse(sys.argv[1])'", 1)
        out = subprocess.run(["sh", "-c", script], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        # After the write the flash command reads the version the same way
        self.assertIn(o.TEENSY_READ_VERSION, o.TEENSY_FLASH)
        self.assertEqual(len({a.key for a in o.ACTIONS}), len(o.ACTIONS))
        self.assertEqual({a.label for a in o.actions_for(o.TEENSYROM) if a.group == "TeensyROM"},
                         {"Flash firmware (.hex)", "Firmware version (USB)"})

    def test_check_and_install_scripts(self):
        """CHECK finds a rule with ID_MM_DEVICE_IGNORE for 16c0; the install script only installs the PJRC rule."""
        from picartgui import teensy
        out = subprocess.run(["bash", "-c", teensy.CHECK], capture_output=True, text=True).stdout
        self.assertRegex(out, r"udev (yes|no)\nloader (no|/\S+ [0-9.]*)")
        rule = teensy.install_script(teensy.Status(False, False))
        self.assertIn(teensy.RULE_URL, rule)
        self.assertIn("install -m 644", rule)
        self.assertIn("ID_MM_DEVICE_IGNORE", rule)
        # teensy_loader_cli is never installed from the package (2.2), only named with the build of 2.3
        self.assertNotIn("apt-get", rule)
        self.assertNotIn("udevadm", teensy.install_script(teensy.Status(True, False)))
        build = teensy.loader_build("/home/pi/git/cartridge/local")
        self.assertIn(teensy.LOADER_COMMIT, build)
        self.assertIn("cd /home/pi/git/cartridge/local\n", build)
        # The version is read from the program file, as teensy_loader_cli -v prints it
        with tempfile.TemporaryDirectory() as d:
            fake = os.path.join(d, "teensy_loader_cli")
            with open(fake, "wb") as f:
                f.write(b"#!/bin/sh\n\x00Teensy Loader, Command Line, Version 2.2\n\x00")
            os.chmod(fake, 0o755)
            check = teensy.CHECK.replace("PATH=/usr/local/sbin", "PATH=%s:/usr/local/sbin" % d)
            out = subprocess.run(["bash", "-c", check], capture_output=True, text=True).stdout
            self.assertIn("loader %s 2.2" % fake, out)
            self.assertFalse(teensy.parse_check(out).loader_ok())
        # A download that is not the rule is not installed (the rule file is a temporary one here)
        with tempfile.TemporaryDirectory() as d:
            fake = os.path.join(d, "fake.rules")
            target = os.path.join(d, "00-teensy.rules")
            with open(fake, "w") as f:
                f.write("<html>not found</html>\n")
            script = (teensy.install_script(teensy.Status(False, True))
                      .replace('(command -v wget > /dev/null && wget -q -O "$tmp/rules" %s) || curl -fsSL -o "$tmp/rules" %s'
                               % (teensy.RULE_URL, teensy.RULE_URL), 'cp %s "$tmp/rules"' % fake)
                      .replace(teensy.RULE_FILE, target))
            r = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("not the PJRC rule", r.stdout)
            self.assertFalse(os.path.exists(target))


def basic_prg(text: str) -> bytes:
    """A PRG of one BASIC line: 10 PRINT "text"."""
    line = b"\x0a\x00\x99\x22" + text.encode("ascii") + b"\x22\x00"
    return b"\x01\x08" + (0x0801 + 2 + len(line)).to_bytes(2, "little") + line + b"\x00\x00"


class EF3CpldTests(unittest.TestCase):
    """The CPLD of the EasyFlash 3 over USB-JTAG (ef3cpld/), with its simulated CPLD instead of the hardware."""
    FOLDER = os.path.join(GUI, "ef3cpld")

    def ef3cpld(self, *args):
        result = subprocess.run([sys.executable, "-I", os.path.join(self.FOLDER, "ef3cpld.py")] + list(args),
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=600)
        return result.returncode, result.stdout

    def test_actions(self):
        check = o.find_action("--run:CPLD check (USB-JTAG)")
        write = o.find_action("--run:Write CPLD firmware (USB-JTAG)")
        self.assertTrue(check.jtag and write.jtag)
        self.assertEqual(write.confirm_word, "WRITE CPLD")
        self.assertIn(check, o.actions_for(o.EF3))
        run = o.tokens(check, [], "/home/pi/C64MegaCart", "/home/pi/C64MegaCart/PiCartToolGUI")
        self.assertEqual(run[0], "--run")
        self.assertIn("d=/home/pi/C64MegaCart/PiCartToolGUI/ef3cpld;", run[1])
        # The GUI folder on a Pi in both layouts
        self.assertEqual(layout.Place("/home/pi/C64MegaCart", False).gui(), "/home/pi/C64MegaCart/PiCartToolGUI")
        self.assertTrue(layout.Place("/home/soenke/git/cartridge", True).gui().endswith("/C64MegaCart/PiCartToolGUI")
                        or not layout.CARTRIDGE)
        self.assertTrue(run[1].endswith('"$d/ef3cpld.sh"'))
        self.assertEqual(run[2:], ["--waitbutton", "--detect"])
        self.assertTrue(o.tokens(write, ["1.2.2"], ".")[1].endswith('"$d/ef3cpld.sh" --write 1.2.2'))
        self.assertIsNone(o.validate(write, ["1.1.1"]))
        self.assertIsNotNone(o.validate(write, ["9.9.9"]))
        for version in o.EF3CPLD_VERSIONS:
            self.assertTrue(os.path.isfile(os.path.join(self.FOLDER, "svf", "ef3-cpld-%s.svf" % version)), version)

    def test_identify_every_version(self):
        for version in o.EF3CPLD_VERSIONS:
            code, out = self.ef3cpld("--fake", version)
            self.assertEqual(code, 0, out)
            self.assertIn(o.EF3CPLD_FIRMWARE + "ef3-cpld-%s.svf" % version, out)
            self.assertEqual(out.count("MATCH"), 1, out)
        code, out = self.ef3cpld("--fake", "blank")
        self.assertEqual(code, 1, out)
        self.assertIn(o.EF3CPLD_FIRMWARE + "none of the known files", out)

    def test_identify_sends_only_reading_instructions(self):
        sys.path.insert(0, self.FOLDER)
        try:
            import ef3cpld
        finally:
            sys.path.remove(self.FOLDER)
        for version in o.EF3CPLD_VERSIONS:
            statements = ef3cpld.check_statements(ef3cpld.load(ef3cpld.resolve(version)), False)
            sent = {ef3cpld.scan_args(t)[1]["TDI"] for t in statements if t[0] == "SIR"}
            self.assertEqual(sent - set(ef3cpld.READ_IR), set(), version)
            written = {ef3cpld.scan_args(t)[1]["TDI"] for t in ef3cpld.check_statements(
                ef3cpld.load(ef3cpld.resolve(version)), True) if t[0] == "SIR"}
            self.assertTrue({0xED, 0xEA} <= written, version)
        with tempfile.NamedTemporaryFile("w", suffix=".svf", delete=False) as f:
            f.write("SIR 8 TDI (fe);\nSDR 32 TDI (0);\nSIR 8 TDI (12);\n")
        try:
            code, out = self.ef3cpld("--list", f.name)
            self.assertEqual(code, 3, out)
            self.assertIn("not on the list of reading instructions", out)
        finally:
            os.unlink(f.name)

    def test_write(self):
        code, out = self.ef3cpld("--fake", "1.2.1", "--write", "1.2.2")
        self.assertEqual(code, 0, out)
        self.assertIn(o.EF3CPLD_WRITTEN + "ef3-cpld-1.2.2.svf", out)
        self.assertIn(o.EF3CPLD_FIRMWARE + "ef3-cpld-1.2.2.svf", out)
        code, out = self.ef3cpld("--fake", "blank", "--write", "ef3-cpld-1.1.1.svf")
        self.assertEqual(code, 0, out)
        self.assertIn(o.EF3CPLD_FIRMWARE + "ef3-cpld-1.1.1.svf", out)
        code, out = self.ef3cpld("--fake", "blank", "--write", "0.9.0")
        self.assertEqual(code, 3, out)
        self.assertIn("no SVF file 0.9.0", out)


class UCMenuTests(unittest.TestCase):
    """The menu of UC-Builder for the Megabyter (ucmenu.py); the builds need UC-Builder (wine on Linux)."""

    def test_names_csv_and_checks(self):
        from picartgui import ucmenu
        self.assertEqual(ucmenu.menu_name("Gänse; Spiel/2: ein langer Name"), "Gaense Spiel 2 ei")
        self.assertEqual(ucmenu.menu_name("*?"), "?")
        self.assertEqual(ucmenu.name_from_file("/x/giana_sisters.prg"), "giana sisters")
        entries = [ucmenu.Entry("A", basic_prg("A")), ucmenu.Entry("B", basic_prg("B"), "READY")]
        self.assertEqual(ucmenu.csv_text(entries, ["a.prg", "b.prg"]),
                         "NAME;TYPE;FILE;START\r\nA;PRG;a.prg;RUN\r\nB;PRG;b.prg;READY\r\n")
        with self.assertRaises(ucmenu.UCError):
            ucmenu.check_prg(b"\x00\x10\x60", "x")       # loads to $1000
        with self.assertRaises(ucmenu.UCError):
            ucmenu.check_prg(b"\x01\x08" + bytes(13), "x")    # UC-Builder takes 16 bytes and more
        ucmenu.check_prg(b"\x01\x08" + bytes(14), "x")
        image = b"\x00" * 0x2000 + b"\x12" + b"\xff" * 0x3fff
        self.assertEqual(len(ucmenu.trimmed(image)), 0x4000)
        self.assertEqual(len(ucmenu.trimmed(b"\xff" * 0x10000)), 0x2000)

    def test_patch(self):
        """The two places of the loader, each exactly once; a second patch or another loader is refused."""
        from picartgui import ucmenu
        loader = bytearray(ucmenu.LOADER_SIZE)
        loader[0x100:0x107] = bytes.fromhex("0d04018d00de60")
        loader[0x200:0x205] = bytes.fromhex("a9808d00de")
        patched = ucmenu.patch_megabyter(bytes(loader) + b"\xff" * 16)
        self.assertEqual(patched[0x100:0x107], bytes.fromhex("0a2a0a8d02de60"))
        self.assertEqual(patched[0x200:0x205], bytes.fromhex("a9028d02de"))
        self.assertTrue(ucmenu.is_megabyter_patched(patched))
        self.assertFalse(ucmenu.is_megabyter_patched(bytes(loader)))
        with self.assertRaises(ucmenu.UCError):
            ucmenu.patch_megabyter(patched)

    def test_parse_menu(self):
        """The menu table of an image, made here as UC-Builder v1.16 makes it (two pages, a program over a bank end)."""
        from picartgui import ucmenu
        image = bytearray(b"\xff" * 0x10000)
        image[4:9] = b"\xc3\xc2\xcd80"
        image[0x100:0x109] = b"mAGICdESK"
        programs = [("Spiel %d" % n, basic_prg("S%d" % n), "READY" if n == 3 else "RUN") for n in range(1, 45)]
        programs[0] = ("Gross", b"\x01\x08" + bytes(range(256)) * 40, "RUN")
        at = 0x2000 - 0x100                 # the first program runs over the end of bank 0
        block = ucmenu.LOADER_SIZE
        for page in (programs[:42], programs[42:]):
            image[block:block + 6] = bytes([0x3c, 1, 0xaa, 0x55, len(page), 0])
            p = block + 0x3c
            for key, (name, prg, start) in zip(ucmenu.KEYS, page):
                raw = bytes(c | 0x80 if c in range(0x41, 0x5b) else c - 0x20 if c in range(0x61, 0x7b) else c
                            for c in name.encode("ascii"))
                entry = bytes([22 + len(raw), 0x80]) + (len(prg) - 2).to_bytes(2, "little") + prg[:2] + \
                    bytes([{"RUN": 2, "READY": 4}[start], 0, 0, at // 0x2000]) + (at % 0x2000).to_bytes(2, "little") + \
                    bytes([0, 1, 0xc8, 0x40, ord(key), ord(key.lower())]) + raw + bytes(4)
                image[p:p + len(entry)] = entry
                image[at:at + len(prg) - 2] = prg[2:]
                p += len(entry)
                at += len(prg) - 2
            image[p] = 0
            block = p + 1
        entries = ucmenu.parse_menu(bytes(image), "x")
        self.assertEqual([(e.name, e.data, e.start) for e in entries], programs)
        self.assertEqual(entries[0].source, "x")
        self.assertEqual(ucmenu.petscii_name(b"\xd3PIEL 1"), "Spiel 1")
        with self.assertRaises(ucmenu.UCError):
            ucmenu.parse_menu(b"\xff" * 0x2000)

    @unittest.skipIf(__import__("picartgui.ucmenu", fromlist=["x"]).unavailable(), "UC-Builder can not run here")
    def test_build_and_read_back(self):
        """Built, taken apart and built again: the same programs and the same image; too much is refused."""
        from picartgui import ucmenu
        big = b"\x01\x08" + bytes(range(256)) * 140
        entries = [ucmenu.Entry("Eins", basic_prg("EINS")), ucmenu.Entry("Gross", big),
                   ucmenu.Entry("Zwei", basic_prg("ZWEI"), "READY")]
        image, used = ucmenu.build(entries)
        self.assertEqual(len(image), ucmenu.SIZE)
        self.assertTrue(ucmenu.is_uc_image(image))
        self.assertTrue(ucmenu.is_megabyter_patched(image))
        self.assertGreater(used, len(big))
        back = ucmenu.parse_menu(ucmenu.trimmed(image), "test")
        self.assertEqual([(e.name, e.start, e.data) for e in back], [(e.name, e.start, e.data) for e in entries])
        self.assertEqual(ucmenu.build(back)[0], image)
        with self.assertRaises(ucmenu.UCError) as caught:
            ucmenu.build([ucmenu.Entry("Gross", b"\x01\x08" + bytes(0xf000))] * 20)
        self.assertIn("too big", str(caught.exception))
        # Names with all characters the menu takes, and more than one page
        names = ["Ab Cd-1+2=3.4,5", "x@y!#$%&'()", "UPPER lower 09", "a*b/c:d_e[f]"] + ["P%d" % n for n in range(50)]
        many = [ucmenu.Entry(n, basic_prg("X" * 20)) for n in names]
        image, _used = ucmenu.build(many)
        self.assertEqual([e.name for e in ucmenu.parse_menu(image)], [ucmenu.menu_name(n) for n in names])

    @unittest.skipIf(__import__("picartgui.ucmenu", fromlist=["x"]).unavailable(), "UC-Builder can not run here")
    def test_dialog(self):
        """The editor: add, rename, move, RUN/READY, save the image and open it again."""
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox
        from picartgui import app as gui
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as d:
            files = []
            for name in ("one_game", "two_game"):
                files.append(os.path.join(d, name + ".prg"))
                with open(files[-1], "wb") as f:
                    f.write(basic_prg(name.upper()))
            bad = os.path.join(d, "bad.prg")
            with open(bad, "wb") as f:
                f.write(b"\x00\xc0\x60")
            warnings = []
            saved = QMessageBox.warning, QInputDialog.getText
            QMessageBox.warning = lambda *a, **k: warnings.append(a[2])
            QInputDialog.getText = lambda *a, **k: ("Erstes Spiel", True)
            try:
                dlg = gui.UCMenuDialog(None)
                dlg.add(files + [bad])
                self.assertEqual(len(warnings), 1)
                self.assertIn("too short", warnings[0])
                self.assertEqual([e.name for e in dlg.entries], ["one game", "two game"])
                self.assertEqual(dlg.table.item(1, 0).text(), "B")
                dlg.table.selectRow(1)
                dlg.move(-1)
                dlg.rename()
                dlg.toggle_start()
                self.assertEqual([(e.name, e.start) for e in dlg.entries],
                                 [("Erstes Spiel", "READY"), ("one game", "RUN")])
                self.assertIn("*", dlg.windowTitle())
                out = os.path.join(d, "menu.faf")
                dlg.build_then(lambda image, used: dlg.save_built(out, image, used))
                self._wait(app, lambda: os.path.exists(out) and not dlg.busy)
                self.assertFalse(dlg.modified)
                self.assertNotIn("*", dlg.windowTitle())
                with open(out, "rb") as f:
                    self.assertEqual(len(f.read()), 0x2000)
                crt_out = os.path.join(d, "menu.crt")
                dlg.build_then(lambda image, used: dlg.save_built(crt_out, image, used))
                self._wait(app, lambda: os.path.exists(crt_out) and not dlg.busy)
                again = gui.UCMenuDialog(None, crt_out)
                self._wait(app, lambda: not again.busy)
                self.assertEqual([(e.name, e.start, e.data) for e in again.entries],
                                 [(e.name, e.start, e.data) for e in dlg.entries])
                self.assertFalse(again.modified)
                self.assertEqual(warnings, [warnings[0]])
                # Closing a changed menu: Cancel keeps it open, Save saves the image and then closes, Discard closes
                from PySide6.QtWidgets import QFileDialog
                answers = []
                saved_question, saved_file = QMessageBox.question, QFileDialog.getSaveFileName
                QMessageBox.question = staticmethod(lambda *a, **k: answers.pop(0))
                closed_save = os.path.join(d, "closed.faf")
                QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (closed_save, "Megabyter image (*.faf)"))
                try:
                    dlg.show()
                    dlg.toggle_start()
                    answers.append(QMessageBox.Cancel)
                    dlg.close()
                    self._wait(app, lambda: not answers)
                    app.processEvents()
                    self.assertTrue(dlg.isVisible())
                    self.assertTrue(dlg.modified)
                    answers.append(QMessageBox.Save)
                    dlg.close()
                    self._wait(app, lambda: not dlg.isVisible())
                    self.assertTrue(os.path.exists(closed_save))
                    self.assertFalse(dlg.modified)
                    again.show()
                    again.toggle_start()
                    answers.append(QMessageBox.Discard)
                    again.close()
                    self._wait(app, lambda: not again.isVisible())
                    self.assertEqual(answers, [])
                finally:
                    QMessageBox.question, QFileDialog.getSaveFileName = saved_question, saved_file
                again.table.selectRow(0)
            finally:
                QMessageBox.warning, QInputDialog.getText = saved

    @unittest.skipIf(__import__("picartgui.ucmenu", fromlist=["x"]).unavailable() or not os.path.exists(SIM),
                     "UC-Builder can not run here, or the simulator is not built")
    def test_read_and_write_megabyters(self):
        """With the simulator: Read from the Megabyter gives the programs of the menu in its flash, Write to the
        Megabyters erases and writes the built image (PiCartTool checks every byte it writes)."""
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QMessageBox
        from picartgui import app as gui, ucmenu
        app = QApplication.instance() or QApplication([])
        entries = [ucmenu.Entry("Eins", basic_prg("EINS")), ucmenu.Entry("Zwei", basic_prg("ZWEI"), "READY")]
        image, _used = ucmenu.build(entries)
        with tempfile.TemporaryDirectory() as d:
            cart = os.path.join(d, "menu.crt")
            with open(cart, "wb") as f:
                f.write(crt.from_raw(ucmenu.trimmed(image), o.MEGABYTER))
            path = os.path.join(d, "hosts.json")
            h.save([h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM, verify_after_write=False,
                           environment="PICARTSIM_SLOTS=megabyter:keep=%s,megabyter:keep" % cart)], path)
            w = gui.MainWindow(path)
            panel = next(iter(w.panels.values()))
            panel.connect()
            self._wait(app, lambda: panel.connected())
            panel.cart.setCurrentIndex(o.ALL.index(o.MEGABYTER))
            saved = QMessageBox.question, QMessageBox.warning, QMessageBox.information
            shown = []
            QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
            QMessageBox.warning = QMessageBox.information = staticmethod(lambda *a, **k: shown.append(a[2]))
            try:
                dlg = gui.UCMenuDialog(w)
                dlg.read_cartridge()
                self._wait(app, lambda: dlg.entries and not dlg.busy and not panel.running)
                # Bank 0 with the menu table, then the one bank its programs use
                self.assertEqual(re.findall(r"--read (\d+) ", panel.output.toPlainText()), ["1"])
                self.assertEqual([(e.name, e.start, e.data) for e in dlg.entries],
                                 [(e.name, e.start, e.data) for e in entries])
                self.assertEqual(dlg.entries[0].source, "sim (local), slot 1")
                # Programmer slot 2 holds the generated data of the simulator, no menu
                panel.active.setCurrentIndex(1)
                panel.cart.setCurrentIndex(o.ALL.index(o.MEGABYTER))
                dlg.read_cartridge()
                self._wait(app, lambda: shown and not dlg.busy and not panel.running)
                self.assertIn("holds no menu", shown[-1])
                panel.slots.setValue(2)
                logged = len(panel.output.toPlainText())
                dlg.write_cartridges()
                self._wait(app, lambda: "[exit" in panel.output.toPlainText()[logged:] and not panel.running)
                out = panel.output.toPlainText()[logged:]
                self.assertIn("--erase --write", out)
                self.assertIn("ucmenu.faf", out)
                self.assertIn("[exit 0]", out)
                dlg.close()
            finally:
                QMessageBox.question, QMessageBox.warning, QMessageBox.information = saved
            w.close()

    _wait = staticmethod(lambda app, condition, timeout=60: UCMenuTests._wait_for(app, condition, timeout))

    @staticmethod
    def _wait_for(app, condition, timeout):
        end = time.monotonic() + timeout
        while not condition():
            if time.monotonic() > end:
                raise AssertionError("timeout")
            app.processEvents()
            time.sleep(0.01)


class EF3ImageTests(unittest.TestCase):
    def test_the_same_bytes_as_picarttool(self):
        """Renaming, erasing and writing a slot in the image give the same 8 MB as PiCartTool on the cartridge."""
        from picartgui import ef3image
        ef3 = repo_file("cartridges", "easyflash3", "slot_1")
        crt_file = os.path.join(ef3, "slot2_eye_beholder.crt")
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "out.bin")
            subprocess.run([SIM, "--ef3noconfirm", "--ef3slotname", "2", "Hello World", "--eraseef3kernal", "3",
                            "--eraseef3slot", "5", "--writeef3slot", "6", crt_file, "--readef3", out],
                           env=dict(os.environ, PICARTSIM_SLOTS="ef3=" + os.path.join(ef3, "ef3.bin")),
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300)
            image = ef3image.EF3Image.load(os.path.join(ef3, "ef3.bin"))
            image.set_name(("slot", 2), "Hello World")
            image.erase(("KERNAL", 3))
            image.erase(("slot", 5))
            with open(crt_file, "rb") as f:
                image.put(("slot", 6), f.read())
            with open(out, "rb") as f:
                self.assertTrue(bytes(image.data) == f.read())

    def test_extract_like_picarttool(self):
        from picartgui import ef3image
        ef3 = repo_file("cartridges", "easyflash3", "slot_1")
        image = ef3image.EF3Image.load(os.path.join(ef3, "ef3.bin"))
        with open(os.path.join(ef3, "slot1_prince_of_persia.crt"), "rb") as f:
            self.assertTrue(image.slot_crt(1) == f.read())
        with open(os.path.join(ef3, "kernal8_turbo_tape.bin"), "rb") as f:
            self.assertTrue(image.part_data(("KERNAL", 8)) == f.read())
        self.assertEqual(image.names()[("slot", 3)], ("ef3usb", True))
        with self.assertRaises(ef3image.EF3Error):
            image.set_name(("slot", 1), "Zu lang für das Menü")
        with self.assertRaises(ef3image.EF3Error):
            ef3image.EF3Image(b"\xff" * ef3image.IMAGE_SIZE)


class SimulatorTests(unittest.TestCase):
    def run_sim(self, args, env):
        host = h.Host(name="sim", kind=h.LOCAL, picarttool=SIM, environment=env)
        conn = runner.make_connection(host)
        conn.connect()
        out = []
        code = conn.run(args, out.append, queue.Queue(), threading.Event())
        return code, "".join(out)

    def test_detect(self):
        code, out = self.run_sim(["--detect"], "PICARTSIM_SLOTS=gmod2,megabyter,ef3,empty,empty")
        self.assertEqual(code, 0, out)
        slots = detect.parse(out)
        self.assertEqual([detect.classify(slots[n]) for n in range(1, 6)], [o.GMOD2, o.MEGABYTER, o.EF3, o.EMPTY, o.EMPTY])

    def test_write_and_read_gmod2(self):
        with tempfile.TemporaryDirectory() as d:
            # A small image: the simulator writes a whole Gmod2 slowly. 1.5 banks, so the end of the file is in a bank
            image = os.path.join(d, "small.faf")
            with open(image, "wb") as f:
                f.write(bytes((i * 7 + i // 256) % 255 for i in range(12288)))
            read = os.path.join(d, "read.bin")
            # An erased Gmod2 (the erase takes long in the simulator), as sim/run_tests.sh does it
            args = o.PRESETS[o.GMOD2].split() + o.tokens(o.find_action("--write"), [image]) + \
                o.tokens(o.find_action("--read"), ["2", read])
            code, out = self.run_sim(args, "PICARTSIM_SLOTS=gmod2:blank:keep")
            self.assertEqual(code, 0, out[-2000:])
            data = open(read, "rb").read()
            src = open(image, "rb").read()
            self.assertEqual(data[:len(src)], src)
            self.assertEqual(set(data[len(src):]), {0xff})

    def test_stop(self):
        host = h.Host(name="sim", kind=h.LOCAL, picarttool=SIM, environment="PICARTSIM_SLOTS=gmod2")
        conn = runner.make_connection(host)
        conn.connect()
        stop = threading.Event()
        threading.Timer(0.5, stop.set).start()
        start = time.monotonic()
        # --waitbutton without PICARTSIM_BUTTON waits until it is stopped
        conn.run(["--waitbutton"], lambda _t: None, queue.Queue(), stop)
        self.assertLess(time.monotonic() - start, 10)


@unittest.skipUnless(os.path.exists(SIM), "sim/PiCartToolSim not built")
class WindowTests(unittest.TestCase):
    def test_detect_in_the_window(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from picartgui.app import MainWindow
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "hosts.json")
            h.save([h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM,
                           environment="PICARTSIM_SLOTS=ef3,ef3,ef3,empty,empty")], path)
            w = MainWindow(path)
            panel = next(iter(w.panels.values()))
            panel.connect()
            self._wait(app, lambda: panel.connected())
            panel.run_detect()
            self._wait(app, lambda: not panel.running and panel.cart_types)
            self.assertEqual(panel.cart.currentData(), o.EF3)
            self.assertEqual(panel.slots.value(), 3)
            flags = [panel.tree.topLevelItem(i).child(j).data(0, 0x0100)
                     for i in range(panel.tree.topLevelItemCount()) for j in range(panel.tree.topLevelItem(i).childCount())]
            self.assertIn("--readef3", flags)
            self.assertNotIn("--write", flags)
            self.assertNotIn("--showide64setup", flags)
            # The three columns are in a splitter, so their borders can be dragged
            self.assertEqual(panel.columns.count(), 3)
            panel.show_action(o.find_action("--readef3slot"))
            panel.add_step()
            self.assertIn("--slots 3 --readef3slot 1", panel.preview.toPlainText())
            self.assertIn(os.path.join(panel.workdir, "slot.crt"), panel.preview.toPlainText())
            w.close()

    def test_ef3_cpld_in_the_window(self):
        """CPLD check and Write CPLD firmware of an EF3 in the window, with the simulator (the button pressed), a fake
        lsusb and the simulated CPLD of ef3cpld.py (EF3CPLD_FAKE keeps its firmware): the jumper question, the
        confirm word, check 1.2.1, write 1.2.2, check 1.2.2; Cancel at the jumper question starts nothing."""
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox
        from picartgui.app import MainWindow
        app = QApplication.instance() or QApplication([])
        asked = []
        answer = [QMessageBox.Ok]
        saved = QMessageBox.information, QInputDialog.getText
        QMessageBox.information = staticmethod(lambda _p, _t, text, *r: asked.append(text) or answer[0])
        QInputDialog.getText = staticmethod(lambda _p, _t, text, *r: (asked.append(text), ("WRITE CPLD", True))[1])
        try:
            with tempfile.TemporaryDirectory() as d:
                bin_dir = os.path.join(d, "bin")
                os.mkdir(bin_dir)
                with open(os.path.join(bin_dir, "lsusb"), "w") as f:
                    f.write('#!/bin/bash\n[ "$2" = 0403:8738 ]\n')
                os.chmod(os.path.join(bin_dir, "lsusb"), 0o755)
                state = os.path.join(d, "cpld")
                with open(state, "w") as f:
                    f.write("1.2.1\n")
                env = ("PICARTSIM_SLOTS=ef3,empty,empty,empty,empty PICARTSIM_BUTTON=1 EF3CPLD_FAKE=%s PATH=%s:%s"
                       % (state, bin_dir, os.environ["PATH"]))
                path = os.path.join(d, "hosts.json")
                h.save([h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM, environment=env)], path)
                w = MainWindow(path)
                panel = next(iter(w.panels.values()))
                panel.connect()
                self._wait(app, lambda: panel.connected())
                panel.run_detect()
                self._wait(app, lambda: not panel.running and panel.cart_types)
                self.assertEqual(panel.cart.currentData(), o.EF3)

                seen = []
                shown = panel.cpld_progress

                def recorded(value):
                    shown(value)
                    seen.append(value + (panel.progress_bar.isHidden(), panel.progress_bar.value()))
                panel.cpld_progress = recorded

                def run(label, values=()):
                    del seen[:]
                    panel.show_action(o.find_action("--run:" + label))
                    for widget, value in zip(panel.arg_widgets, values):
                        widget.field.setCurrentText(value)
                    self.assertIn(o.JTAG_TEXT, panel.help.text())
                    panel.output.clear()
                    del asked[:]
                    panel.run_one()
                    self._wait(app, lambda: not panel.running, 120)
                    return panel.output.toPlainText()

                out = run("CPLD check (USB-JTAG)")
                self.assertTrue(any("JTAG/PROG position" in t for t in asked), asked)
                self.assertIn(o.EF3CPLD_FIRMWARE + "ef3-cpld-1.2.1.svf", out)
                self.assertLess(out.index(o.EF3CPLD_FIRMWARE), out.index("Waiting for button"))
                self.assertIn("Programmer slot 1: EasyFlash 3", out[out.index("Waiting for button"):])
                out = run("Write CPLD firmware (USB-JTAG)", ("1.2.2",))
                self.assertTrue(any("WRITE CPLD" in t for t in asked), asked)
                self.assertIn(o.EF3CPLD_WRITTEN + "ef3-cpld-1.2.2.svf", out)
                # The progress bar: writing, then checking, up to 100 %, hidden at the end; not in the output
                self.assertNotIn("@progress", out)
                phases = [s[0] for s in seen]
                self.assertEqual(sorted(set(phases), key=phases.index), ["start", "write", "check", "button"])
                percents = [s[1] for s in seen]
                self.assertEqual(percents, sorted(percents))
                self.assertEqual([s[1] for s in seen if s[0] == "check"][-1], 100)
                self.assertTrue(all(not s[2] and s[3] == s[1] for s in seen if s[0] in ("write", "check")), seen)
                self.assertTrue(panel.progress_bar.isHidden())
                # The simulated EF3 reads $de08 from EF3CPLD_FAKE too: --detect after the button shows the new version
                # (when this PiCartTool names the CPLD version in --detect)
                after = out[out.index("Waiting for button"):]
                if "CPLD firmware" in after:
                    self.assertIn("CPLD firmware 1.2.2 ($de08 reads $52)", after)
                self.assertIn(o.EF3CPLD_FIRMWARE + "ef3-cpld-1.2.2.svf", run("CPLD check (USB-JTAG)"))
                answer[0] = QMessageBox.Cancel
                self.assertEqual(run("CPLD check (USB-JTAG)").strip(), "")
                w.close()
        finally:
            QMessageBox.information, QInputDialog.getText = saved

    def test_script_in_the_window(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from picartgui.app import MainWindow
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "hosts.json")
            h.save([h.Host(name="pi", hostname="pi.invalid")], path)
            w = MainWindow(path)
            panel = next(iter(w.panels.values()))
            panel.apply_loaded(scripts.parse(open(repo_file("cartridges", "gmod2", "galencia.sh")).read()))
            g = "/home/soenke/git/cartridge/cartridges/gmod2/galencia/gggmod2"
            # The PiCartTool command of flash_game.sh gmod2: --slots 5 --cfwec --cfct 1 --erase --write ...
            self.assertEqual(panel.preview.toPlainText(),
                             "sudo -n " + h.DEFAULT_PICARTTOOL + " --cfwec --cfct 1 --latchpulse 8 "
                             "--slots 5 --erase --write %s.faf --eraseserial --writeserial %s.fae" % (g, g))
            panel.apply_loaded(scripts.parse(open(repo_file("cartridges", "megabyter", "steel_ranger2.sh")).read()))
            self.assertIn("--cfwcl --cfwdci 2 --crdms 0 --cfwec --cfub --latchpulse 8 --slots 5 --erase --write "
                          "/home/soenke/git/cartridge/cartridges/megabyter/steel_ranger2/sr2.faf", panel.preview.toPlainText())
            w.close()

    def test_connection_test_button(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QMessageBox
        from picartgui import app as gui
        app = QApplication.instance() or QApplication([])
        shown = []
        saved = QMessageBox.information, QMessageBox.warning
        QMessageBox.information = staticmethod(lambda _p, _t, text: shown.append(("info", text)))
        QMessageBox.warning = staticmethod(lambda _p, _t, text: shown.append(("warning", text)))
        try:
            host = h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM)
            dlg = gui.HostDialog(None, host)
            dlg.test_button.click()
            self._wait(app, lambda: shown)
            self.assertEqual(shown[-1][0], "info", shown)
            self.assertIn("found", shown[-1][1])
            # The test takes the fields as they are now, the host stays unchanged
            dlg.picarttool.setText(SIM + ".missing")
            dlg.test_button.click()
            self._wait(app, lambda: len(shown) == 2)
            self.assertEqual(shown[-1][0], "warning", shown)
            self.assertEqual(host.picarttool, SIM)
            # An SSH host whose name is not found
            dlg.kind.setCurrentIndex(0)
            dlg.hostname.setText("pi.invalid")
            dlg.test_button.click()
            self._wait(app, lambda: len(shown) == 3)
            self.assertIn("is not found", shown[-1][1])
            dlg.close()
        finally:
            QMessageBox.information, QMessageBox.warning = saved

    def test_read_flash_offers_crt(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QFileDialog
        from picartgui.app import MainWindow
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "hosts.json")
            h.save([h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM, environment="PICARTSIM_SLOTS=megabyter")], path)
            w = MainWindow(path)
            panel = next(iter(w.panels.values()))
            panel.cart.setCurrentIndex(o.ALL.index(o.MEGABYTER))
            panel.show_action(o.find_action("--read"))
            self.assertEqual(panel.arg_widgets[0].value(), "128")
            self.assertTrue(panel.arg_widgets[1].download.isChecked())
            # The save dialog: the user chooses the CRT filter
            raw = os.path.join(d, "read.bin")
            with open(raw, "wb") as f:
                f.write(b"\x42" * crt.BANK * 2)
            target = os.path.join(d, "game")
            saved = QFileDialog.getSaveFileName
            QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (target, "CRT file (*.crt)"))
            try:
                panel.save_file(raw, o.find_action("--read"), o.MEGABYTER, d)
            finally:
                QFileDialog.getSaveFileName = saved
            with open(target + ".crt", "rb") as f:
                result = crt.parse(f.read())
            self.assertEqual((result.hardware, sorted(result.roml)), (86, [0, 1]))
            # Write image: a CRT file becomes the raw image before the upload, a wrong one is refused
            panel.cart.setCurrentIndex(o.ALL.index(o.GMOD2))
            panel.show_action(o.find_action("--write"))
            widget = panel.arg_widgets[0]
            self.assertTrue(widget.needs_raw())
            with open(repo_file(*CrtTests.GMOD2_CRT), "rb") as f:
                data = f.read()
            converted = widget.convert(data, "Grid_Pix_GMod2.crt")
            self.assertTrue(converted.endswith("Grid_Pix_GMod2.bin"))
            self.assertEqual(os.path.getsize(converted), 64 * crt.BANK)
            from PySide6.QtWidgets import QMessageBox
            warned = []
            saved = QMessageBox.warning
            QMessageBox.warning = staticmethod(lambda _p, _t, text: warned.append(text))
            try:
                panel.cart.setCurrentIndex(o.ALL.index(o.MEGABYTER))
                panel.show_action(o.find_action("--write"))
                self.assertIsNone(panel.arg_widgets[0].convert(data, "Grid_Pix_GMod2.crt"))
            finally:
                QMessageBox.warning = saved
            self.assertIn("not for Megabyter", warned[0])
            w.close()

    def test_default_pi_and_gpioslow(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from picartgui.app import MainWindow
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "hosts.json")
            first = h.Host(name="pi", hostname="pi.invalid")
            second = h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM, environment="PICARTSIM_SLOTS=gmod2",
                            default=True, gpioslow=True)
            h.save([first, second], path)
            w = MainWindow(path)
            # The default Pi is selected and connects at the start, the other one does not
            self.assertEqual(w.host_list.currentRow(), 1)
            panel = w.panels[second.id]
            self._wait(app, lambda: panel.connected())
            self.assertFalse(w.panels[first.id].connected())
            self.assertIn("★", w.host_list.item(1).text())
            # --gpioslow (the setting of the Pi) comes first in the command
            panel.cart.setCurrentIndex(o.ALL.index(o.GMOD2))
            panel.show_action(o.find_action("--read"))
            panel.add_step()
            self.assertIn("PiCartToolSim --gpioslow --cfwec", panel.preview.toPlainText())
            # Only one default: making the first one the default takes it from the second
            w.hosts[0].default = True
            w.take_default(w.hosts[0])
            self.assertEqual([x.default for x in w.hosts], [True, False])
            w.close()
        self.assertIsNone(h.default_host([h.Host(), h.Host()]))

    def test_estimate_in_the_window(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from picartgui.app import MainWindow, Step
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "hosts.json")
            h.save([h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM, environment="PICARTSIM_SLOTS=gmod2")], path)
            w = MainWindow(path)
            panel = next(iter(w.panels.values()))
            panel.connect()
            self._wait(app, lambda: panel.connected())
            panel.cart.setCurrentIndex(o.ALL.index(o.GMOD2))
            image = repo_file("cartridges", "gmod2", "galencia", "gggmod2.faf")
            panel.steps = [Step(o.find_action("--erase"), [], []), Step(o.find_action("--write"), [image], [False])]
            panel.update_preview()
            # The bytes of the image are counted in the background
            self._wait(app, lambda: "about" in panel.estimate_label.text())
            self.assertRegex(panel.estimate_label.text(), r"Estimated time: about \d+ s")
            panel.steps = []
            panel.run_detect()
            self._wait(app, lambda: not panel.running and "Last run: took" in panel.estimate_label.text())
            w.close()

    def test_file_dialog_shows_usable_files(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from picartgui.app import RemoteFileDialog
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as d:
            for name in ("game.faf", "game.FAE", "Game.CRT", "flash.sh", "notes.txt"):
                open(os.path.join(d, name), "wb").close()
            os.mkdir(os.path.join(d, "sub"))
            conn = runner.LocalConnection(h.Host(kind=h.LOCAL))

            def names(dlg):
                return [dlg.list.item(i).data(0x0100)[0] for i in range(dlg.list.count())]

            write = o.file_types(o.find_action("--write"), o.find_action("--write").args[0])
            dlg = RemoteFileDialog(None, conn, d, save=False, folder=False, places={}, extensions=write)
            self.assertEqual(names(dlg), ["sub", "Game.CRT", "game.faf"])
            dlg.filter.setCurrentIndex(1)   # All files
            self.assertEqual(len(names(dlg)), 6)
            eeprom = o.file_types(o.find_action("--writeserial"), o.find_action("--writeserial").args[0])
            self.assertEqual(names(RemoteFileDialog(None, conn, d, False, False, {}, eeprom)), ["sub", "game.FAE"])
            # A folder dialog shows only folders
            self.assertEqual(names(RemoteFileDialog(None, conn, d, False, True, {})), ["sub"])
        # Every function that reads a file has its endings
        for a in o.ACTIONS:
            for arg in a.args:
                if arg.kind == o.INFILE:
                    self.assertTrue(o.file_types(a, arg), a.flag)

    def test_read_names_the_rom(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QFileDialog
        from picartgui.app import MainWindow, Step
        app = QApplication.instance() or QApplication([])
        game = repo_file("detect", "gmod2", "oneload64", "Grid_Pix_GMod2.crt")
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "hosts.json")
            h.save([h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM, environment="PICARTSIM_SLOTS=crt:keep=" + game)], path)
            w = MainWindow(path)
            panel = next(iter(w.panels.values()))
            panel.connect()
            self._wait(app, lambda: panel.connected())
            panel.cart.setCurrentIndex(o.ALL.index(o.GMOD2))
            # Without "Save here": the file is fetched for the database only
            panel.run([Step(o.find_action("--read"), ["64", "read.bin"], [False, False])])
            self._wait(app, lambda: "ROM database, read.bin: known" in panel.output.toPlainText(), timeout=60)
            self.assertIn("Grid_Pix_GMod2", panel.output.toPlainText())
            # With "Save here": the dialog offers the name of the ROM
            offered = []
            saved = QFileDialog.getSaveFileName
            QFileDialog.getSaveFileName = staticmethod(lambda _p, title, default, _f: (offered.append((title, default)),
                                                                                       ("", ""))[1])
            try:
                panel.run([Step(o.find_action("--read"), ["64", "read.bin"], [False, True])])
                self._wait(app, lambda: offered, timeout=60)
            finally:
                QFileDialog.getSaveFileName = saved
            self.assertTrue(offered[0][1].endswith("Grid_Pix_GMod2.crt"), offered)
            self.assertIn("known", offered[0][0])
            w.close()

    def test_identify_the_slots(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from picartgui.app import MainWindow
        app = QApplication.instance() or QApplication([])
        g = lambda name: repo_file(name)
        slots = "megabyter:keep=%s,gmod2:keep=%s,gmod2:keep=%s,gmod2:blank:keep,empty" % (
            g("cartridges/megabyter/a_pig_quest/apq.faf"), g("cartridges/gmod2/hunters_moon/hm.faf"), g("cartridges/gmod2/wormhole/wh.faf"))
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "hosts.json")
            h.save([h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM, environment="PICARTSIM_SLOTS=" + slots)], path)
            w = MainWindow(path)
            panel = next(iter(w.panels.values()))
            panel.connect()
            self._wait(app, lambda: panel.connected())
            panel.run_detect()
            self._wait(app, lambda: not panel.running and panel.cart_types)
            self.assertTrue(panel.identify_button.isEnabled())
            panel.identify_slots()
            rom = lambda n: (panel.slot_table.item(n - 1, 2) or None) and panel.slot_table.item(n - 1, 2).text()
            self._wait(app, lambda: not panel.running and all(rom(n) not in ("…", None) for n in (1, 2, 3, 4)), 60)
            self.assertEqual([rom(n) for n in (1, 2, 3, 4)], ["a_pig_quest", "hunters_moon", "wormhole", "empty (erased)"])
            # Wormhole needed the whole flash: two versions start with the same 16 banks
            self.assertIn("reading more banks", panel.output.toPlainText())
            w.close()

    @unittest.skipUnless(identify.available(), "no ROM database")
    def test_search_and_slot_columns(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QHeaderView
        from picartgui.app import MainWindow, SearchDialog
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "hosts.json")
            h.save([h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM)], path)
            w = MainWindow(path)
            panel = next(iter(w.panels.values()))
            header = panel.slot_table.horizontalHeader()
            self.assertEqual([header.sectionResizeMode(i) for i in range(2)], [QHeaderView.Interactive] * 2)
            self.assertEqual(panel.slot_table.horizontalHeaderItem(2).text(), "ROM")
            dlg = SearchDialog(w)
            self.assertEqual(dlg.table.rowCount(), min(len(identify.entries()), SearchDialog.LIMIT))
            dlg.field.setText("galencia")
            names = [dlg.table.item(r, 0).text() for r in range(dlg.table.rowCount())]
            self.assertTrue(any(n.startswith("galencia/gggmod2") for n in names), names)
            self.assertTrue(all("alencia" in n for n in names), names)
            # Every word: an Action Replay 6 named first
            dlg.field.setText("action replay 6")
            self.assertIn("6", dlg.table.item(0, 0).text())
            dlg.field.setText("no such rom xyz")
            self.assertEqual(dlg.table.rowCount(), 0)
            dlg.close()
            w.close()

    def test_add_slot_to_database(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QDialog, QMessageBox
        from picartgui import app as gui
        app = QApplication.instance() or QApplication([])
        added, shown = [], []
        saved = (QMessageBox.question, QMessageBox.information, QMessageBox.warning, gui.AddDialog.exec, identify.add_dump)
        QMessageBox.question = staticmethod(lambda *a: QMessageBox.Yes)
        QMessageBox.information = staticmethod(lambda _p, _t, text: shown.append(text))
        QMessageBox.warning = staticmethod(lambda _p, _t, text: shown.append("warning: " + text))
        gui.AddDialog.exec = lambda self: (self.name.setText("sim game"), QDialog.Accepted)[1]
        identify.add_dump = lambda path, cart_type, name, source, repo=None: (
            added.append((os.path.getsize(path), cart_type, name, source)), os.path.join(REPO, "detect", "x.bin"))[1]
        try:
            with tempfile.TemporaryDirectory() as d:
                path = os.path.join(d, "hosts.json")
                # Generated data of the simulator: not in the database
                h.save([h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM, environment="PICARTSIM_SLOTS=gmod2:keep")], path)
                w = gui.MainWindow(path)
                panel = next(iter(w.panels.values()))
                panel.connect()
                self._wait(app, lambda: panel.connected())
                panel.run_detect()
                self._wait(app, lambda: not panel.running and panel.cart_types)
                panel.add_slot_to_database()
                self._wait(app, lambda: added or shown, 60)
                self.assertEqual(added, [(64 * 8192, o.GMOD2, "sim game", "own dump, " + time.strftime("%Y-%m-%d"))],
                                 shown)
                w.close()
        finally:
            (QMessageBox.question, QMessageBox.information, QMessageBox.warning, gui.AddDialog.exec,
             identify.add_dump) = saved

    def test_write_without_erase(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from picartgui import identify as idf
        from picartgui.app import MainWindow, Step
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "hosts.json")
            h.save([h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM)], path)
            w = MainWindow(path)
            panel = next(iter(w.panels.values()))
            panel.slots.setValue(5)
            write = Step(o.find_action("--write"), ["/x.faf"], [False])
            asked = []
            panel.ask_erase = lambda known: (asked.append(known), answer[0])[1]
            answer = ["erase"]
            panel.steps = [write]
            out = panel.check_erase(panel.steps)
            self.assertEqual([s.action.flag for s in out], ["--erase", "--write"])
            answer = ["anyway"]
            self.assertEqual(panel.check_erase([write]), [write])
            answer = ["cancel"]
            self.assertIsNone(panel.check_erase([write]))
            # An erase before it, or every slot erased after Identify: no question
            asked.clear()
            erase = Step(o.find_action("--erase"), [], [])
            self.assertEqual(panel.check_erase([erase, write]), [erase, write])
            panel.slot_roms = {n: idf.SlotRom("empty", "empty (erased)") for n in range(1, 6)}
            self.assertEqual(panel.check_erase([write]), [write])
            self.assertEqual(asked, [])
            # What Identify found is named in the question
            panel.slot_roms[3] = idf.SlotRom("known", "steel_ranger2")
            answer = ["cancel"]
            panel.check_erase([write])
            self.assertEqual(asked, [["steel_ranger2"]])
            # A command of raw arguments (a game script) as well
            self.assertIsNone(panel.check_erase([Step(None, [], [], raw=["--slots", "5", "--write", "/x.faf"])]))
            w.close()

    def test_detect_and_identify_after_connect(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from picartgui.app import MainWindow
        app = QApplication.instance() or QApplication([])
        slots = "gmod2:keep=%s,empty,empty,empty,empty" % repo_file("cartridges", "gmod2", "hunters_moon", "hm.faf")
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "hosts.json")
            h.save([h.Host(name="sim", kind=h.LOCAL, picarttool=SIM, environment="PICARTSIM_SLOTS=" + slots,
                           default=True)], path)
            w = MainWindow(path)   # the default Pi connects at the start, then Detect and Identify
            panel = next(iter(w.panels.values()))
            rom = lambda: panel.slot_table.item(0, 2) and panel.slot_table.item(0, 2).text()
            self._wait(app, lambda: not panel.running and rom() == "hunters_moon", 60)
            self.assertEqual(panel.cart_types.get(1), o.GMOD2)
            w.close()
        # A PiCartTool that runs already: no Detect
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "hosts.json")
            h.save([h.Host(name="sim", kind=h.LOCAL, picarttool=SIM, environment="PICARTSIM_SLOTS=gmod2",
                           detect_on_connect=False)], path)
            w = MainWindow(path)
            panel = next(iter(w.panels.values()))
            panel.connect()
            self._wait(app, lambda: panel.connected())
            panel.conn.picarttool_running = lambda: True
            panel.detect_after_connect()
            self._wait(app, lambda: "PiCartTool runs on the Pi already" in panel.output.toPlainText())
            self.assertEqual(panel.cart_types, {})
            w.close()

    def test_no_programmer(self):
        """--detect without the programmer at the GPIO pins: a warning, no slots; with D3 open a warning and the slots, read wrongly."""
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from picartgui.app import MainWindow
        app = QApplication.instance() or QApplication([])
        for floating, slots in (("0xff", set()), ("0x08", {1})):
            with tempfile.TemporaryDirectory() as d:
                path = os.path.join(d, "hosts.json")
                h.save([h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM,
                               environment="PICARTSIM_SLOTS=gmod2 PICARTSIM_FLOATING=" + floating)], path)
                w = MainWindow(path)
                panel = next(iter(w.panels.values()))
                panel.connect()
                self._wait(app, lambda: panel.connected())
                panel.run_detect()
                self._wait(app, lambda: not panel.running and "Warning: " in panel.output.toPlainText())
                text = panel.output.toPlainText()
                self.assertIn("No programmer at the GPIO pins" if floating == "0xff" else "does not drive D3", text)
                self.assertNotIn("No slot found", text)
                # With D3 open the slot is still read (wrongly: bit 3 is always 1), without the programmer no slot
                self.assertEqual({n for n, t in panel.cart_types.items() if t != o.EMPTY}, slots)
                w.close()

    def test_script_without_executable_bit(self):
        """A script runs with bash: flash_game.sh of a checkout from Windows (mode 100644) works too."""
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        import shutil
        from PySide6.QtWidgets import QApplication
        from picartgui import app as gui
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as d:
            script = os.path.join(d, "flash_game.sh")
            shutil.copy(layout.LOCAL.flash_game(), script)
            os.chmod(script, 0o644)
            image = os.path.join(d, "game.faf")
            with open(image, "wb") as f:
                f.write(bytes(range(256)) * 32)
            path = os.path.join(d, "hosts.json")
            h.save([h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM,
                           environment="PICARTSIM_SLOTS=megabyter:blank:keep PICARTTOOL=" + SIM)], path)
            w = gui.MainWindow(path)
            panel = next(iter(w.panels.values()))
            if not panel.connected():
                panel.connect()
            self._wait(app, lambda: panel.connected())
            codes = []
            panel.run([], program=script, program_args=["megabyter", image, "--once", "--slots", "1", "--noverify"],
                      then=lambda code, _out: codes.append(code))
            self._wait(app, lambda: codes, 60)
            self.assertIn("$ bash %s megabyter" % script, panel.output.toPlainText())
            self.assertNotIn("Permission denied", panel.output.toPlainText())
            self.assertEqual(codes, [0], panel.output.toPlainText()[-2000:])
            w.close()

    def test_detect_waits_for_the_info_window(self):
        """At the start the Detect after connecting waits until the Info window is closed."""
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from picartgui import app as gui
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "hosts.json")
            h.save([h.Host(name="sim", kind=h.LOCAL, picarttool=SIM, environment="PICARTSIM_SLOTS=gmod2",
                           identify_on_connect=False, default=True)], path)
            w = gui.MainWindow(path)
            w.info_pending = True
            panel = next(iter(w.panels.values()))
            self._wait(app, lambda: panel.connected())
            end = time.monotonic() + 1
            while time.monotonic() < end:
                app.processEvents()
                time.sleep(0.01)
            self.assertTrue(panel.detect_waiting)
            self.assertFalse(panel.running)
            self.assertEqual(panel.cart_types, {})
            # Closing the Info window starts it
            original = gui.MainWindow.show_info
            gui.MainWindow.show_info = lambda self: None
            try:
                w.startup_info()
            finally:
                gui.MainWindow.show_info = original
            self.assertFalse(w.info_pending)
            self._wait(app, lambda: not panel.running and panel.cart_types.get(1) == o.GMOD2, 30)
            w.close()

    def test_identify_after_write(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from picartgui.app import MainWindow, Step
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as d:
            # A small known ROM (8 KB) written into an erased Gmod2
            game = sorted(os.listdir(repo_file("detect", "normal", "elysium8k")))[0]
            image = os.path.join(d, "small.bin")
            with open(image, "wb") as f, open(repo_file("detect", "normal", "elysium8k", game), "rb") as g:
                data = g.read()
                f.write(data[-8192:])
            path = os.path.join(d, "hosts.json")
            h.save([h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, verify_after_write=False,
                           picarttool=SIM, environment="PICARTSIM_SLOTS=gmod2:blank:keep")], path)
            w = MainWindow(path)
            panel = next(iter(w.panels.values()))
            panel.connect()
            self._wait(app, lambda: panel.connected())
            panel.run_detect()
            self._wait(app, lambda: not panel.running and panel.cart_types)
            panel.slot_table.setItem(0, 2, __import__("PySide6.QtWidgets", fromlist=["x"]).QTableWidgetItem("old"))
            panel.ask_erase = lambda known: "anyway"
            panel.run([Step(o.find_action("--write"), [image], [False])])
            rom = lambda: panel.slot_table.item(0, 2).text()
            self._wait(app, lambda: not panel.running and rom() not in ("old", "…"), 60)
            self.assertIn("The flash was changed: Identify again", panel.output.toPlainText())
            self.assertNotEqual(rom(), "new (not in the ROM database)")
            w.close()

    def test_double_click_adds_the_function(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from picartgui.app import MainWindow
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "hosts.json")
            h.save([h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM)], path)
            w = MainWindow(path)
            panel = next(iter(w.panels.values()))
            panel.cart.setCurrentIndex(o.ALL.index(o.MEGABYTER))
            item = lambda flag: next(panel.tree.topLevelItem(i).child(j) for i in range(panel.tree.topLevelItemCount())
                                     for j in range(panel.tree.topLevelItem(i).childCount())
                                     if panel.tree.topLevelItem(i).child(j).data(0, 0x0100) == flag)
            # Every function has a tooltip: its text, its option, the warning
            for i in range(panel.tree.topLevelItemCount()):
                for j in range(panel.tree.topLevelItem(i).childCount()):
                    self.assertIn("<tt>--", panel.tree.topLevelItem(i).child(j).toolTip(0))
            self.assertIn("⚠ The whole flash", item("--erase").toolTip(0))
            self.assertIn("&lt;Image (.faf, .bin)&gt;", item("--write").toolTip(0))
            panel.action_double_clicked(item("--erase"))
            self.assertEqual([s.action.flag for s in panel.steps], ["--erase"])
            # Write image without a file: not added, the cursor goes to the field
            panel.action_double_clicked(item("--write"))
            self.assertEqual(len(panel.steps), 1)
            self.assertIn("fill in the fields", panel.output.toPlainText())
            panel.arg_widgets[0].field.setText("/x/lykia.faf")
            panel.action_double_clicked(item("--write"))
            self.assertEqual([s.action.flag for s in panel.steps], ["--erase", "--write"])
            self.assertIn("--erase --write /x/lykia.faf", panel.preview.toPlainText())
            # Keys of the command list: Ctrl+Up moves the selected line, Del removes it
            from PySide6.QtTest import QTest
            from PySide6.QtCore import Qt as QtCore
            panel.step_list.setCurrentRow(1)
            QTest.keyClick(panel.step_list, QtCore.Key_Up, QtCore.ControlModifier)
            self.assertEqual([s.action.flag for s in panel.steps], ["--write", "--erase"])
            panel.step_list.setCurrentRow(0)
            QTest.keyClick(panel.step_list, QtCore.Key_Delete)
            self.assertEqual([s.action.flag for s in panel.steps], ["--erase"])
            # A run stopped while it waited for the button keeps the column ROM
            from PySide6.QtWidgets import QTableWidgetItem
            panel.cart_types = {1: o.MEGABYTER}
            panel.slot_table.setItem(0, 2, QTableWidgetItem("lykia"))
            panel.flash_changed(-1, "Waiting for button...\n[stopping]")
            self.assertEqual(panel.slot_table.item(0, 2).text(), "lykia")
            panel.flash_changed(1, "Writing...\nThere seems to be a problem")
            self.assertEqual(panel.slot_table.item(0, 2).text(), "?")
            w.close()

    def test_loop_without_waitbutton(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from picartgui.app import MainWindow, Step
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "hosts.json")
            h.save([h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM)], path)
            w = MainWindow(path)
            panel = next(iter(w.panels.values()))
            step = lambda flag: Step(o.find_action(flag), [], [])
            asked = []
            answer = ["wait"]
            panel.ask_loop = lambda: (asked.append(1), answer[0])[1]
            out = panel.check_loop([step("--erase"), step("--loop")])
            self.assertEqual([s.action.flag for s in out], ["--waitbutton", "--erase", "--loop"])
            answer = ["anyway"]
            self.assertEqual(len(panel.check_loop([step("--erase"), step("--loop")])), 2)
            answer = ["cancel"]
            self.assertIsNone(panel.check_loop([step("--loop")]))
            self.assertIsNone(panel.check_loop([Step(None, [], [], raw=["--erase", "--loop"])]))
            # With the button before it, or without a loop: no question
            asked.clear()
            ok = [step("--waitbutton"), step("--erase"), step("--loop")]
            self.assertIs(panel.check_loop(ok), ok)
            self.assertEqual(len(panel.check_loop([step("--erase")])), 1)
            self.assertEqual(asked, [])
            w.close()

    def test_mass_flashing(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication, QMessageBox
        from picartgui.app import MainWindow
        app = QApplication.instance() or QApplication([])
        from picartgui import app as gui
        saved = QMessageBox.question, gui.notify
        QMessageBox.question = staticmethod(lambda *a: QMessageBox.Yes)
        notified = []
        gui.notify = lambda title, text, urgent=False: notified.append(title)
        try:
            with tempfile.TemporaryDirectory() as d:
                image = os.path.join(d, "small.faf")
                with open(image, "wb") as f:
                    f.write(bytes((i * 11 + i // 300) % 251 for i in range(2 * 8192)))
                env = "PICARTSIM_SLOTS=megabyter:blank:keep,megabyter:blank:keep PICARTSIM_BUTTON=1 PICARTTOOL=" + SIM
                path = os.path.join(d, "hosts.json")
                h.save([h.Host(name="sim1", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM, environment=env),
                        h.Host(name="sim2", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM, environment=env)],
                       path)
                w = MainWindow(path)
                w.mass_flashing()
                dlg = w.mass_dialog
                self.assertEqual(dlg.table.rowCount(), 2)
                for row in range(2):
                    dlg.table.item(row, 0).setCheckState(Qt.Checked)
                dlg.connect_all()
                self._wait(app, lambda: all(p.connected() for p in dlg.panels()))
                dlg.check()
                self._wait(app, lambda: len(dlg.versions) == 2)
                self.assertTrue(all(v.startswith("C64MegaCart") for v in dlg.versions.values()), dlg.versions)
                dlg.mode.setCurrentIndex(dlg.mode.findData("image"))
                dlg.image.setText(image)
                dlg.slots.setValue(2)
                csv_path = os.path.join(d, "production.csv")
                dlg.log_file.setText(csv_path)
                # Without the read back here (test_mass_flashing_read_back has it)
                dlg.verify.setChecked(False)
                dlg.start_all()
                progs = lambda: list(dlg.programmers.values())
                self._wait(app, lambda: all(p.rounds_done >= 2 for p in progs()), 120)
                for p in progs():
                    self.assertEqual(p.bad, 0)
                    self.assertGreaterEqual(p.unverified, 4)
                    self.assertIsNotNone(p.last_round)
                self.assertIn("written without a read back", dlg.total.text())
                # The production log: a line per slot and round; the messages: waiting and round done
                import csv
                with open(csv_path) as f:
                    rows = list(csv.reader(f))
                self.assertEqual(rows[0], ["time", "pi", "round", "slot", "game", "result", "round seconds"])
                self.assertEqual({(r[3], r[4], r[5]) for r in rows[1:5]}, {("1", "small.faf", "written, not read back"),
                                                                          ("2", "small.faf", "written, not read back")})
                self.assertTrue(any("put the cartridges in" in n for n in notified), notified)
                self.assertTrue(any("round 1 done" in n for n in notified), notified)
                dlg.stop_all()
                self._wait(app, lambda: not any(p.running for p in dlg.panels()), 30)
                # Stop ends the script and the PiCartTool it started, nothing runs on
                time.sleep(0.5)
                left = subprocess.run(["pgrep", "-f", "flash_game.sh megabyter " + d], capture_output=True, text=True)
                self.assertEqual(left.stdout.strip(), "")
                dlg.refresh()
                self.assertEqual({p.state for p in progs()}, {batch.STOPPED})
                w.close()
        finally:
            QMessageBox.question, gui.notify = saved

    def test_mass_flashing_read_back(self):
        """A round with the read back: flash_game.sh compares in the run of PiCartTool that wrote (--verify), so the
        simulator, which forgets the flash when PiCartTool ends, reads it back right. With "no erase when all are empty"."""
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication, QMessageBox
        from picartgui.app import MainWindow
        app = QApplication.instance() or QApplication([])
        from picartgui import app as gui
        saved = QMessageBox.question, gui.notify
        QMessageBox.question = staticmethod(lambda *a: QMessageBox.Yes)
        gui.notify = lambda title, text, urgent=False: None
        try:
            with tempfile.TemporaryDirectory() as d:
                image = os.path.join(d, "small.faf")
                with open(image, "wb") as f:
                    f.write(bytes((i * 11 + i // 300) % 251 for i in range(2 * 8192)))
                env = "PICARTSIM_SLOTS=megabyter:blank:keep,megabyter:blank:keep PICARTSIM_BUTTON=1 PICARTTOOL=" + SIM
                path = os.path.join(d, "hosts.json")
                h.save([h.Host(name="sim1", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM, environment=env)], path)
                w = MainWindow(path)
                w.mass_flashing()
                dlg = w.mass_dialog
                dlg.table.item(0, 0).setCheckState(Qt.Checked)
                dlg.connect_all()
                self._wait(app, lambda: all(p.connected() for p in dlg.panels()))
                dlg.mode.setCurrentIndex(dlg.mode.findData("image"))
                dlg.image.setText(image)
                dlg.slots.setValue(2)
                self.assertTrue(dlg.verify.isChecked())
                self.assertFalse(dlg.erase_if_needed.isChecked())
                dlg.erase_if_needed.setChecked(True)
                csv_path = os.path.join(d, "production.csv")
                dlg.log_file.setText(csv_path)
                dlg.start_all()
                prog = lambda: list(dlg.programmers.values())[0]
                self._wait(app, lambda: prog().rounds_done >= 2, 120)
                self.assertEqual((prog().bad, prog().unverified), (0, 0))
                self.assertGreaterEqual(prog().good, 4)
                panel = dlg.panels()[0]
                text = panel.output.toPlainText()
                self.assertIn("Empty: 128 banks read $ff in every slot, no erase", text)
                self.assertIn("    Slot 2: flash OK", text)
                self.assertNotIn("Verify slot", text)     # the lines of PiCartTool become the Slot lines
                import csv
                with open(csv_path) as f:
                    rows = list(csv.reader(f))
                self.assertEqual({(r[3], r[5]) for r in rows[1:5]}, {("1", "flash OK"), ("2", "flash OK")})
                dlg.stop_all()
                self._wait(app, lambda: not any(p.running for p in dlg.panels()), 30)
                w.close()
        finally:
            QMessageBox.question, gui.notify = saved

    def test_one_button_for_all(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication, QMessageBox
        from picartgui import app as gui
        app = QApplication.instance() or QApplication([])
        saved = QMessageBox.question, gui.notify
        QMessageBox.question = staticmethod(lambda *a: QMessageBox.Yes)
        notified = []
        gui.notify = lambda title, text, urgent=False: notified.append(title)
        try:
            with tempfile.TemporaryDirectory() as d:
                image = os.path.join(d, "small.faf")
                with open(image, "wb") as f:
                    f.write(bytes((i * 11 + i // 300) % 251 for i in range(8192)))
                # No PICARTSIM_BUTTON: the button of sim1 is never pressed, Next round starts each round
                env = "PICARTSIM_SLOTS=megabyter:blank:keep,megabyter:blank:keep PICARTTOOL=" + SIM
                path = os.path.join(d, "hosts.json")
                hosts = [h.Host(name="sim%d" % i, kind=h.LOCAL, detect_on_connect=False, picarttool=SIM,
                                environment=env) for i in (1, 2)]
                h.save(hosts, path)
                w = gui.MainWindow(path)
                w.mass_flashing()
                dlg = w.mass_dialog
                for row in range(2):
                    dlg.table.item(row, 0).setCheckState(Qt.Checked)
                dlg.connect_all()
                self._wait(app, lambda: all(p.connected() for p in dlg.panels()))
                dlg.mode.setCurrentIndex(dlg.mode.findData("image"))
                dlg.image.setText(image)
                dlg.slots.setValue(2)
                dlg.verify.setChecked(False)
                dlg.log_file.setText(os.path.join(d, "production.csv"))
                dlg.button_mode.setCurrentIndex(dlg.button_mode.findData(hosts[0].id))
                dlg.start_all()
                progs = lambda: [dlg.programmers[x.id] for x in hosts]
                self._wait(app, lambda: dlg.shared is not None and dlg.shared.get("waiting"), 30)
                self.assertTrue(all(p.state == batch.WAITING for p in progs()))
                self.assertIn("waiting for the button of sim1", dlg.table.item(0, 3).text())
                for n in (1, 2):
                    self._wait(app, lambda: dlg.shared.get("waiting") and dlg.window.panels[hosts[0].id].running, 30)
                    dlg.next_round()
                    self._wait(app, lambda: all(p.rounds_done >= n for p in progs()), 60)
                self.assertEqual([p.round for p in progs()], [2, 2])
                self.assertEqual([p.unverified for p in progs()], [4, 4])
                self.assertTrue(sum("change the cartridges" in m for m in notified) >= 2, notified)
                self.assertFalse(any("round 1 done" in m for m in notified), notified)
                self._wait(app, lambda: dlg.shared.get("waiting"), 30)
                dlg.stop_all()
                self._wait(app, lambda: not any(p.running for p in dlg.panels()), 30)
                self.assertEqual({p.state for p in progs()}, {batch.STOPPED})
                w.close()
        finally:
            QMessageBox.question, gui.notify = saved

    def test_jobs(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog
        from picartgui import app as gui
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "hosts.json")
            h.save([h.Host(name="pi", hostname="pi.invalid")], path)
            w = gui.MainWindow(path)
            panel = next(iter(w.panels.values()))
            panel.cart.setCurrentIndex(o.ALL.index(o.MEGABYTER))
            panel.slots.setUsed([1, 3, 5])
            panel.steps = [gui.Step(o.find_action("--erase"), [], []),
                           gui.Step(o.find_action("--write"), ["/home/pi/lykia.faf"], [False]),
                           gui.Step(None, [], [], raw=["--waitbutton"])]
            saved = QInputDialog.getText, QFileDialog.getSaveFileName
            QInputDialog.getText = staticmethod(lambda *a, **k: ("Lykia on 3", True))
            script = os.path.join(d, "lykia.sh")
            QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (script, ""))
            try:
                panel.save_job()
                self.assertIn("Lykia on 3", jobs.names())
                panel.export_job()
            finally:
                QInputDialog.getText, QFileDialog.getSaveFileName = saved
            with open(script) as f:
                text = f.read()
            self.assertIn("exec sudo -n %s --cfwcl" % h.DEFAULT_PICARTTOOL, text)
            self.assertIn("--slotlist 1,3,5 --erase --write /home/pi/lykia.faf --waitbutton", text)
            self.assertTrue(os.access(script, os.X_OK))
            # Load it into an empty command, as another type
            panel.steps = []
            panel.cart.setCurrentIndex(o.ALL.index(o.GMOD2))
            panel.slots.setValue(1)
            panel.load_job("Lykia on 3")
            self.assertEqual(panel.cart.currentData(), o.MEGABYTER)
            self.assertEqual(panel.slots.used(), [1, 3, 5])
            self.assertEqual([s.action.flag if s.action else s.raw for s in panel.steps],
                             ["--erase", "--write", ["--waitbutton"]])
            jobs.delete("Lykia on 3")
            self.assertNotIn("Lykia on 3", jobs.names())
            w.close()

    def test_update_pi_runs_without_sudo(self):
        conn = runner.SshConnection(h.Host(hostname="pi.invalid"))
        self.assertTrue(conn.command_line(["x"]).startswith("sudo -n "))
        self.assertEqual(conn.command_line(["-c", "git pull"], "bash", sudo=False), "bash -c 'git pull'")
        from picartgui.app import HostPanel
        script = HostPanel.UPDATE % {"repo": "/home/pi/git/cartridge"}
        self.assertIn("git pull --ff-only", script)
        self.assertIn("./build_picarttool.sh", script)
        self.assertIn('git log -1 --format="%h %cs %s"', script)

    def test_slot_details(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from picartgui import app as gui
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as d:
            # Hunter's Moon with 8 bytes changed in bank 5
            with open(repo_file("cartridges", "gmod2", "hunters_moon", "hm.faf"), "rb") as f:
                data = bytearray(f.read())
            data[5 * 8192 + 0x100:5 * 8192 + 0x108] = b"CHANGED!"
            hacked = os.path.join(d, "hacked.faf")
            with open(hacked, "wb") as f:
                f.write(data)
            path = os.path.join(d, "hosts.json")
            h.save([h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM,
                           environment="PICARTSIM_SLOTS=gmod2:keep=" + hacked)], path)
            w = gui.MainWindow(path)
            panel = next(iter(w.panels.values()))
            panel.connect()
            self._wait(app, lambda: panel.connected())
            panel.run_detect()
            self._wait(app, lambda: not panel.running and panel.cart_types)
            dlg = gui.SlotDialog(panel, 1)
            self.assertTrue(dlg.read_button.isEnabled())
            dlg.read_and_compare()
            self._wait(app, lambda: dlg.banks.count() > 0, 60)
            self.assertIn("partly known", dlg.answer.text())
            self.assertIn("hunters_moon/hm", dlg.answer.text())
            self.assertEqual(dlg.banks.item(0).text(), "bank 5")
            text = dlg.hex.toPlainText()
            self.assertIn("8 bytes differ", text)
            self.assertIn("$0100 image", text)
            self.assertIn("43 48 41 4e 47 45 44 21", text)   # CHANGED! in the dump
            self.assertIn("^^", text)
            dlg.close()
            self._wait(app, lambda: not panel.running)
            w.close()

    def test_upload_of_a_file_that_is_there(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from picartgui.app import MainWindow
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "hosts.json")
            h.save([h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM)], path)
            w = MainWindow(path)
            panel = next(iter(w.panels.values()))
            panel.connect()
            self._wait(app, lambda: panel.connected())
            panel.show_action(o.find_action("--write"))
            widget = panel.arg_widgets[0]
            local = os.path.join(d, "game.bin")
            remote = os.path.join(panel.workdir, "game.bin")

            def send(data, answer=None):
                with open(local, "wb") as f:
                    f.write(data)
                widget.field.setText("")
                widget.ask_overwrite = lambda _r: answer
                widget.send(local)
                self._wait(app, lambda: widget.field.text() or answer == "cancel", 10)
                end = time.monotonic() + 0.5
                while time.monotonic() < end:
                    app.processEvents()
                return widget.field.text()

            self.assertEqual(send(b"one"), remote)                       # not there: uploaded
            self.assertEqual(send(b"one"), remote)                       # the same: used as it is
            self.assertIn("same content, not uploaded again", panel.output.toPlainText())
            self.assertEqual(send(b"two", "cancel"), "")                 # another content, Cancel
            with open(remote, "rb") as f:
                self.assertEqual(f.read(), b"one")
            self.assertEqual(send(b"two", "both"), os.path.join(panel.workdir, "game_2.bin"))
            with open(remote, "rb") as f:
                self.assertEqual(f.read(), b"one")
            self.assertEqual(send(b"three", "overwrite"), remote)
            with open(remote, "rb") as f:
                self.assertEqual(f.read(), b"three")
            w.close()

    def test_read_back_after_write(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QMessageBox
        from picartgui import app as gui
        app = QApplication.instance() or QApplication([])
        self.assertEqual(gui.compare_text(b"ab", b"ab\xff\xff"), "OK")
        self.assertEqual(gui.compare_text(b"ab", b"ax\xff\x00"), "FAIL, 2 bytes wrong, first at $1")
        warned = []
        saved = QMessageBox.warning
        QMessageBox.warning = staticmethod(lambda _p, _t, text: warned.append(text))
        try:
            with tempfile.TemporaryDirectory() as d:
                path = os.path.join(d, "hosts.json")
                h.save([h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM,
                               environment="PICARTSIM_SLOTS=gmod2:blank:keep,gmod2:blank:keep")], path)
                w = gui.MainWindow(path)
                panel = next(iter(w.panels.values()))
                panel.connect()
                self._wait(app, lambda: panel.connected())
                panel.run_detect()
                self._wait(app, lambda: not panel.running and panel.cart_types)
                panel.slots.setValue(2)
                panel.ask_erase = lambda known: "anyway"

                def write(data, name):
                    image = os.path.join(d, name)
                    with open(image, "wb") as f:
                        f.write(data)
                    self._wait(app, lambda: not panel.running, 30)
                    before = panel.output.toPlainText().count("slots right")
                    panel.run([gui.Step(o.find_action("--write"), [image], [False])])
                    self._wait(app, lambda: panel.output.toPlainText().count("slots right") > before, 60)

                # An image of $ff: the same as the erased flash of the simulator, so it reads back right
                write(b"\xff" * 2 * 8192, "ff.bin")
                self.assertIn("Read back: 2 banks of slot 1, 2", panel.output.toPlainText())
                self.assertIn("Read back: 2 of 2 slots right", panel.output.toPlainText())
                self.assertEqual(warned, [])
                # The simulator forgets what it wrote when PiCartTool ends: the read back finds it wrong
                write(bytes(range(256)) * 32, "data.bin")
                self.assertIn("Read back: 0 of 2 slots right", panel.output.toPlainText())
                self.assertIn("slot 1, 2 differs from the image", warned[0])
                self._wait(app, lambda: not panel.running and "…" not in panel.slot_table.item(0, 2).text(), 60)
                w.close()
        finally:
            QMessageBox.warning = saved

    def test_keys_and_version(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from picartgui import about
        from picartgui.app import MainWindow
        app = QApplication.instance() or QApplication([])
        # 0.1.<commits of gui/> (<commit>, <date>[, changed])
        # Without commits of the GUI folder yet (just copied into C64MegaCart) only 0.1
        self.assertRegex(about.gui_version(), r"^0\.1(\.\d+ \([0-9a-f]{7,}, \d{4}-\d\d-\d\d(, changed)?\))?$")
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "hosts.json")
            h.save([h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM,
                           environment="PICARTSIM_SLOTS=gmod2")], path)
            w = MainWindow(path)
            keys = {a.shortcut().toString() for a in w.actions()}
            self.assertTrue({"F5", "F6", "Ctrl+Return", "Esc"} <= keys, keys)
            panel = next(iter(w.panels.values()))
            panel.connect()
            self._wait(app, lambda: panel.connected())
            w.panel_key("run_detect")                        # F5
            self._wait(app, lambda: not panel.running and panel.cart_types)
            self.assertEqual(panel.cart_types.get(1), o.GMOD2)
            w.close()
            # Alt+1 … Alt+0 select the Pis of the list
            h.save([h.Host(name="pi%d" % n, kind=h.LOCAL, detect_on_connect=False, picarttool=SIM)
                    for n in range(1, 12)], path)
            w = MainWindow(path)
            actions = {a.shortcut().toString(): a for a in w.actions()}
            self.assertTrue({"Alt+%d" % n for n in range(10)} <= set(actions), actions)
            actions["Alt+3"].trigger()
            self.assertEqual(w.host_list.currentRow(), 2)
            actions["Alt+0"].trigger()
            self.assertEqual(w.host_list.currentRow(), 9)
            self.assertIs(w.stack.currentWidget(), w.panels[w.hosts[9].id])
            w.select_host(20)                                # no Pi in this row: nothing changes
            self.assertEqual(w.host_list.currentRow(), 9)
            w.close()

    def test_detectset(self):
        """Detect and set (--detectset, patch 0024): the GUI takes the type and the slots PiCartTool set."""
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from picartgui import app as gui
        from picartgui import detect
        app = QApplication.instance() or QApplication([])
        self.assertEqual(detect.parse_detectset("--detectset: Gmod2 DIY in programmer slot 2: --slotlist 2 --cfwec"),
                         (o.GMOD2DIY, [2]))
        self.assertIsNone(detect.parse_detectset("--detectset: no cartridge found, nothing is set"))
        g = "gmod2:blank:keep"
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "hosts.json")
            h.save([h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM,
                           environment="PICARTSIM_SLOTS=empty,%s,empty,%s,empty" % (g, g))], path)
            w = gui.MainWindow(path)
            panel = next(iter(w.panels.values()))
            panel.connect()
            self._wait(app, lambda: panel.connected())
            self.assertEqual(panel.slots.used(), [1])
            panel.run([gui.Step(o.find_action("--detectset"), [], [])])
            self._wait(app, lambda: not panel.running and panel.cart_types, 60)
            self.assertIn("--detectset: Gmod2 in programmer slots 2,4: --slotlist 2,4 --cfwec --cfct 1 --latchpulse 8",
                          panel.output.toPlainText())
            self.assertEqual(panel.slots.used(), [2, 4])
            self.assertEqual(panel.cart.currentData(), o.GMOD2)
            self.assertEqual(panel.config.text(), o.PRESETS[o.GMOD2])
            self.assertEqual(panel.active.currentIndex(), 1)
            self.assertEqual(panel.cart_types.get(2), o.GMOD2)
            w.close()

    def test_image_types(self):
        """The types a raw image can be for: folder, EEPROM, size (for the check before --detectset writes)."""
        self.assertEqual(o.image_types("/home/x/git/cartridge/cartridges/megabyter/rat/rat.faf"), (o.MEGABYTER,))
        self.assertEqual(o.image_types("/r/cartridges/gmod2/galencia/gggmod2.faf"), (o.GMOD2, o.GMOD2DIY))
        self.assertEqual(o.image_types("/r/cartridges/gmod2diy/backup/flash_original.bin"), (o.GMOD2, o.GMOD2DIY))
        self.assertEqual(o.image_types("/tmp/game.bin"), o.FLASH)
        self.assertEqual(o.image_types("/tmp/game.bin", eeprom=True), (o.GMOD2, o.GMOD2DIY))
        self.assertEqual(o.image_types("/tmp/game.bin", 0x80001), (o.C64MEGACART, o.MEGABYTER))
        self.assertEqual(o.image_types("/tmp/game.bin", 0x100001), (o.C64MEGACART,))
        self.assertEqual(o.image_types("/r/cartridges/megabyter/x.faf", eeprom=True), ())
        self.assertEqual(o.image_types("/r/cartridges/gmod2/x.faf", 0x100000), ())

    def test_detectset_checks(self):
        """A command with --detectset that erases or writes: --detectset runs alone first, and the command only when the
        cartridges fit the image; Detect and set after an erase is moved; a PiCartTool without --detectset."""
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QMessageBox
        from picartgui import app as gui
        app = QApplication.instance() or QApplication([])
        g = "gmod2:blank:keep"
        warned = []
        saved = (QMessageBox.question, QMessageBox.warning)
        QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
        QMessageBox.warning = staticmethod(lambda _p, _t, text: warned.append(text))
        try:
            with tempfile.TemporaryDirectory() as d:
                for folder in ("megabyter", "gmod2"):
                    os.makedirs(os.path.join(d, "cartridges", folder))
                    with open(os.path.join(d, "cartridges", folder, "ff.faf"), "wb") as f:
                        f.write(b"\xff" * 8192)
                mb_image = os.path.join(d, "cartridges", "megabyter", "ff.faf")
                g_image = os.path.join(d, "cartridges", "gmod2", "ff.faf")
                path = os.path.join(d, "hosts.json")
                h.save([h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM,
                               environment="PICARTSIM_SLOTS=empty,%s,empty,%s,empty" % (g, g))], path)
                w = gui.MainWindow(path)
                panel = next(iter(w.panels.values()))
                panel.connect()
                self._wait(app, lambda: panel.connected())
                detectset, erase = o.find_action("--detectset"), o.find_action("--erase")
                write = o.find_action("--write")
                # A Megabyter image on two Gmod2: only --detectset ran, nothing erased
                panel.run([gui.Step(detectset, [], []), gui.Step(erase, [], []), gui.Step(write, [mb_image], [False])])
                self._wait(app, lambda: warned and not panel.running, 60)
                self.assertIn("are Gmod2, but %s is an image for Megabyter" % mb_image, warned[0])
                self.assertNotIn("Erasing", panel.output.toPlainText())
                self.assertEqual(panel.slots.used(), [2, 4])
                # A Gmod2 image: the command runs after the check, with the slots of --detectset, no question about
                # unused slots (the GUI had only slot 1 ticked)
                panel.slots.setUsed([1])
                panel.ask_unused = lambda names: self.fail("asked about unused slots: %s" % names)
                panel.run([gui.Step(detectset, [], []), gui.Step(erase, [], []), gui.Step(write, [g_image], [False])])
                status = lambda n: panel.slot_status.get(n, ("", ""))
                self._wait(app, lambda: status(4)[1] == "ok" and not panel.running, 90)
                self.assertEqual(len(warned), 1)
                self.assertEqual([status(n)[1] for n in (2, 4)], ["ok"] * 2)
                self.assertIn("--slotlist 2,4", panel.output.toPlainText())
                # Detect and set after the erase: moved before it, or nothing runs
                answers = ["cancel"]
                panel.ask_detectset_order = lambda: answers[0]
                steps = [gui.Step(erase, [], []), gui.Step(detectset, [], [])]
                self.assertIsNone(panel.check_detectset_order(steps))
                answers[0] = "move"
                self.assertEqual([s.action.flag for s in panel.check_detectset_order(steps)], ["--detectset", "--erase"])
                self.assertIs(panel.check_detectset_order(list(reversed(steps)))[0].action, detectset)
                w.close()
                # A PiCartTool without --detectset: nothing runs after the check
                old = os.path.join(d, "old_picarttool")
                with open(old, "w") as f:
                    f.write('#!/bin/sh\nfor a in "$@"; do echo "Unknown argument: $a (PiCartTool --help shows the '
                            'options)"; done\n')
                os.chmod(old, 0o755)
                h.save([h.Host(name="old", kind=h.LOCAL, detect_on_connect=False, picarttool=old)], path)
                w = gui.MainWindow(path)
                panel = next(iter(w.panels.values()))
                panel.connect()
                self._wait(app, lambda: panel.connected())
                panel.run([gui.Step(detectset, [], []), gui.Step(erase, [], [])])
                self._wait(app, lambda: len(warned) == 2 and not panel.running, 30)
                self.assertIn("has no --detectset (patch 0024)", warned[1])
                self.assertNotIn("Unknown argument: --erase", panel.output.toPlainText())
                w.close()
                # No cartridge found right after a swap: two more tries; found in the 3rd, then the command runs
                fake, calls = os.path.join(d, "fake_picarttool"), os.path.join(d, "calls")
                with open(fake, "w") as f:
                    f.write('#!/bin/sh\n[ "$*" = "--version" ] && exit 0\necho "$*" >> "%s"\nn=$(wc -l < "%s")\n'
                            'if [ "$*" = "--detectset" ] && [ "$n" -lt 3 ]; then\n'
                            '  echo "Programmer slot 1: empty"; echo "--detectset: no cartridge found, nothing is set"; '
                            'exit 1\nfi\n'
                            'echo "Programmer slot 1: Megabyter (flash ID 01 7e)"\n'
                            'echo "--detectset: Megabyter in programmer slot 1: --slotlist 1 --cfwcl"\n' % (calls, calls))
                os.chmod(fake, 0o755)
                h.save([h.Host(name="fake", kind=h.LOCAL, detect_on_connect=False, picarttool=fake)], path)
                w = gui.MainWindow(path)
                panel = next(iter(w.panels.values()))
                panel.DETECTSET_RETRIES = (10, 10)
                panel.connect()
                self._wait(app, lambda: panel.connected())
                done = []
                panel.run([gui.Step(detectset, [], []), gui.Step(erase, [], [])], then=lambda c, out: done.append(out))
                self._wait(app, lambda: done and not panel.running, 30)
                with open(calls) as f:
                    lines = f.read().splitlines()
                self.assertEqual(len(lines), 4, lines)
                self.assertEqual(lines[:3], ["--detectset"] * 3)
                self.assertIn("--erase", lines[3])
                self.assertEqual(panel.output.toPlainText().count("found no cartridge, again in"), 2)
                self.assertEqual(len(warned), 2)
                # Found in none of the 3 tries: a message, the command does not run
                os.remove(calls)
                with open(fake) as f:
                    script = f.read()
                with open(fake, "w") as f:
                    f.write(script.replace('[ "$n" -lt 3 ]', 'true'))
                panel.run([gui.Step(detectset, [], []), gui.Step(erase, [], [])])
                self._wait(app, lambda: len(warned) == 3 and not panel.running, 30)
                self.assertIn("no cartridge found", warned[2])
                with open(calls) as f:
                    self.assertEqual(f.read().splitlines(), ["--detectset"] * 3)
                w.close()
        finally:
            QMessageBox.question, QMessageBox.warning = saved

    def test_slots_with_gaps(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from picartgui import app as gui
        app = QApplication.instance() or QApplication([])
        mb = "megabyter:blank:keep"
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "hosts.json")
            h.save([h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM,
                           environment="PICARTSIM_SLOTS=%s,empty,%s,empty,%s" % (mb, mb, mb))], path)
            w = gui.MainWindow(path)
            panel = next(iter(w.panels.values()))
            panel.connect()
            self._wait(app, lambda: panel.connected())
            panel.run_detect()
            self._wait(app, lambda: not panel.running and panel.cart_types)
            # Detect ticks the slots with a Megabyter: 1, 3 and 5, so --slotlist
            self.assertEqual(panel.slots.used(), [1, 3, 5])
            self.assertEqual(panel.slots.args(), ["--slotlist", "1,3,5"])
            panel.slots.setValue(3)
            self.assertEqual(panel.slots.args(), ["--slots", "3"])
            panel.slots.setUsed([1, 3, 5])
            # Write and read back: the column Last write of slots 1, 3 and 5 (the simulator forgets the flash, so the
            # read back of real data is wrong; an image of $ff reads back right)
            image = os.path.join(d, "ff.bin")
            with open(image, "wb") as f:
                f.write(b"\xff" * 8192)
            panel.ask_erase = lambda known: "anyway"
            panel.run([gui.Step(o.find_action("--write"), [image], [False])])
            status = lambda n: panel.slot_status.get(n, ("", ""))
            self._wait(app, lambda: status(5)[1] == "ok" and not panel.running, 60)
            self.assertIn("--slotlist 1,3,5", panel.output.toPlainText())
            self.assertEqual([status(n)[1] for n in (1, 3, 5)], ["ok"] * 3)
            self.assertNotIn(2, panel.slot_status)
            self.assertIn("✓", panel.slot_table.item(2, 3).text())
            # A cartridge in a slot that is not used: asked before writing
            panel.slots.setUsed([1, 3])
            asked = []
            panel.ask_unused = lambda names: (asked.append(names), "use")[1]
            self.assertTrue(panel.check_unused([gui.Step(o.find_action("--write"), [image], [False])]))
            self.assertEqual(asked, [["slot 5 (Megabyter)"]])
            self.assertEqual(panel.slots.used(), [1, 3, 5])
            # A failed write: red for the slot of the message
            panel.write_statuses(1, "Writing...\nThere seems to be a problem verifying the byte at address $0002 slot 3")
            self.assertEqual(status(3), ("write failed at $0002", "fail"))
            w.close()

    def test_info(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QLabel
        from picartgui import about
        from picartgui.app import InfoDialog, MainWindow
        app = QApplication.instance() or QApplication([])
        info = about.local_picarttool()
        self.assertEqual(len(info["date"]), 10)
        self.assertIn("C64MegaCart " + info["commit"], about.describe(info))
        # The same command as on a Pi, run here
        conn = runner.make_connection(h.Host(kind=h.LOCAL, picarttool=SIM))
        self.assertEqual(about._parse(conn.run_shell(about.command(layout.LOCAL)))["commit"], info["commit"])
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "hosts.json")
            h.save([h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM)], path)
            w = MainWindow(path)
            self.assertIn("Info", [a.text() for a in w.menuBar().actions()])
            dlg = InfoDialog(w, w.current_panel())
            texts = " ".join(label.text() for label in dlg.findChildren(QLabel))
            self.assertIn(about.AUTHOR, texts)
            self.assertIn(about.gui_version(), texts)
            self.assertIn("not connected", texts)
            if identify.available():
                self.assertRegex(texts, r"\d+ ROMs from \d+ files, \d+ banks")
            # Opened at its minimum height (as with the main window on Wayland and X11), it grows to what the rows need
            dlg.resize(dlg.minimumSizeHint())
            dlg.fit()
            self.assertGreaterEqual(dlg.height(), dlg.sizeHint().height())
            dlg.show_remote(RuntimeError("timeout"))
            self.assertEqual(dlg.remote.text(), "unknown (timeout)")
            dlg.close()
            w.close()

    def test_ef3_menu_editor(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from picartgui import app as gui
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "hosts.json")
            h.save([h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM,
                           environment="PICARTSIM_SLOTS=ef3=" + repo_file("cartridges", "easyflash3", "slot_1", "ef3.bin"))], path)
            w = gui.MainWindow(path)
            panel = next(iter(w.panels.values()))
            panel.connect()
            self._wait(app, lambda: panel.connected())
            panel.run_detect()
            self._wait(app, lambda: not panel.running and panel.cart_types)
            dlg = gui.EF3Dialog(panel, panel=panel)
            dlg.show()
            self._wait(app, lambda: dlg.names, 30)
            self.assertEqual(dlg.names[("slot", 1)], ("Prince of Persia", False))
            self.assertEqual(dlg.names[("slot", 3)][1], True)
            self.assertEqual(dlg.table.item(gui.EF3_PARTS.index(("KERNAL", 8)), 1).text(), "Turbo Tape")
            self.assertEqual(dlg.table.item(gui.EF3_PARTS.index(("freezer", 4)), 1).text(), "FC3 Slot")
            self.assertIn("empty", dlg.status.text())
            # Identify KERNALs and freezers: read with PiCartTool, named by the database
            dlg.identify_parts()
            self._wait(app, lambda: "named by the ROM database" in dlg.status.text() or "failed" in dlg.status.text(), 60)
            self.assertIn("exos v3", dlg.table.item(gui.EF3_PARTS.index(("KERNAL", 3)), 3).text())
            # Retro Replay 3.8p: only raw files of it in the NAS archive, so partly the 3.8b of the repository
            self.assertIn("Retro_Replay_ROM_v3.8b_PAL", dlg.table.item(gui.EF3_PARTS.index(("freezer", 1)), 3).text())
            self.assertEqual(dlg.table.item(gui.EF3_PARTS.index(("KERNAL", 6)), 3).text(), "empty")
            self.assertNotIn("⚠", dlg.table.item(gui.EF3_PARTS.index(("KERNAL", 3)), 2).text())   # black, black, yellow
            # Rename: --ef3slotname 2 <name>, then the menu is read again
            panel.confirm = lambda steps: True
            dlg.table.selectRow(1)
            get_text = gui.QInputDialog.getText
            gui.QInputDialog.getText = staticmethod(lambda *a, **k: ("New name", True))
            self.addCleanup(setattr, gui.QInputDialog, "getText", get_text)
            seen = []
            real = panel.run
            panel.run = lambda steps, **k: (seen.extend(steps[0].tokens(panel)), real(steps, **k))
            dlg.rename()
            self._wait(app, lambda: not panel.running and len(seen) > 3, 30)
            self.assertEqual(seen[:3], ["--ef3slotname", "2", "New name"])
            self.assertIn("--ef3noconfirm", panel.base_args([gui.Step(o.find_action("--ef3slotname"), ["2", "x"], [])]))
            # Write a CRT into slot 3, then its name into the menu
            seen.clear()
            question = gui.QMessageBox.question
            gui.QMessageBox.question = staticmethod(lambda *a, **k: gui.QMessageBox.Yes)
            self.addCleanup(setattr, gui.QMessageBox, "question", question)
            dlg.write_file(repo_file("cartridges", "easyflash3", "slot_1", "slot2_eye_beholder.crt"), ("slot", 3))
            self._wait(app, lambda: "--ef3slotname" in seen and "--ef3dir" in seen and not panel.running, 60)
            self.assertEqual(seen[:2], ["--writeef3slot", "3"])
            i = seen.index("--ef3slotname")
            self.assertEqual(seen[i + 1], "3")
            self.assertTrue(seen[i + 2])
            dlg.close()
            self._wait(app, lambda: not panel.running)
            w.close()

    def test_ef3_image_editor(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from picartgui import app as gui, ef3image
        app = QApplication.instance() or QApplication([])
        ef3 = repo_file("cartridges", "easyflash3", "slot_1")
        with tempfile.TemporaryDirectory() as d:
            image = os.path.join(d, "ef3.bin")
            with open(os.path.join(ef3, "ef3.bin"), "rb") as f, open(image, "wb") as g:
                g.write(f.read())
            path = os.path.join(d, "hosts.json")
            h.save([h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM,
                           environment="PICARTSIM_SLOTS=ef3=" + image)], path)
            w = gui.MainWindow(path)
            # Tools → EasyFlash 3 menu… without a connected EF3: the image file at once
            opened = []
            real_open = gui.open_ef3_image
            gui.open_ef3_image = lambda parent, path=None: opened.append(parent)
            self.addCleanup(setattr, gui, "open_ef3_image", real_open)
            w.ef3_menu()
            self.assertEqual(opened, [w])
            gui.open_ef3_image = real_open
            dlg = gui.open_ef3_image(w, image)
            self.assertEqual(dlg.table.item(0, 1).text(), "Prince of Persia")
            kernal1 = gui.EF3_PARTS.index(("KERNAL", 1))
            self.assertEqual(dlg.table.item(kernal1, 2).text(), "8 KB")
            self.assertIn("jiffydos6.01", dlg.table.item(kernal1, 3).text())
            self.assertIn("partly known: turrican_1-2", dlg.table.item(4, 3).text())
            self.assertIn("Retro_Replay_ROM_v3.8b_PAL", dlg.table.item(gui.EF3_PARTS.index(("freezer", 1)), 3).text())
            # The same changes as with PiCartTool on the cartridge
            get_text, question = gui.QInputDialog.getText, gui.QMessageBox.question
            self.addCleanup(setattr, gui.QInputDialog, "getText", get_text)
            self.addCleanup(setattr, gui.QMessageBox, "question", question)
            gui.QInputDialog.getText = staticmethod(lambda *a, **k: ("Hello Wörld", True))
            gui.QMessageBox.question = staticmethod(lambda *a, **k: gui.QMessageBox.Yes)
            dlg.table.selectRow(1)
            dlg.rename()
            self.assertEqual(dlg.table.item(1, 1).text(), "Hello Woerld")
            self.assertIn("*", dlg.windowTitle())
            dlg.table.selectRow(gui.EF3_PARTS.index(("slot", 5)))
            dlg.erase()
            self.assertEqual(dlg.table.item(4, 1).text(), "Slot 5")
            self.assertEqual(dlg.table.item(4, 2).text(), "empty")
            dlg.write_file(os.path.join(ef3, "slot2_eye_beholder.crt"), ("slot", 6))
            self.assertEqual(dlg.table.item(5, 1).text(), "EYE BEHOLDER")
            self.assertTrue(dlg.save())
            self.assertNotIn("*", dlg.windowTitle())
            mine = ef3image.EF3Image.load(image)
            self.assertEqual(mine.name(("slot", 2)), "Hello Woerld")
            self.assertTrue(mine.is_empty(("slot", 5)))
            with open(os.path.join(ef3, "slot2_eye_beholder.crt"), "rb") as f:
                self.assertEqual(mine.part_data(("slot", 6)), ef3image.load_slot_file(f.read()))
            # A backup in easyflash3/ of the repository is not overwritten by Save
            backup = gui.open_ef3_image(w, os.path.join(ef3, "ef3.bin"))
            box_exec = gui.QMessageBox.exec
            self.addCleanup(setattr, gui.QMessageBox, "exec", box_exec)
            asked = []
            gui.QMessageBox.exec = lambda box: asked.append(box.text())   # no button clicked: cancelled
            backup.change(lambda: backup.image.set_name(("slot", 1), "Changed"))
            self.assertFalse(backup.save())
            self.assertIn("is a backup of a cartridge in cartridges/easyflash3/", asked[0])
            gui.QMessageBox.exec = box_exec
            backup.image.modified = False
            backup.close()
            self.assertEqual(ef3image.EF3Image.load(os.path.join(ef3, "ef3.bin")).name(("slot", 1)), "Prince of Persia")
            # Open image file…: another backup in the same window
            other = gui.open_ef3_image(w, image)
            self.assertTrue(other.open_other(repo_file("cartridges", "easyflash3", "slot_2", "ef3.bin")))
            self.assertEqual(other.path, repo_file("cartridges", "easyflash3", "slot_2", "ef3.bin"))
            other.close()
            # Write to the EF3: --writeef3 into the cartridge of the simulator
            panel = next(iter(w.panels.values()))
            panel.connect()
            self._wait(app, lambda: panel.connected())
            panel.confirm = lambda steps: True
            seen = []
            real = panel.run
            panel.run = lambda steps, **k: (seen.extend(steps[0].tokens(panel)), real(steps, **k))
            dlg.write_to_ef3()
            self._wait(app, lambda: "Written to the EF3" in dlg.status.text() or "failed" in dlg.status.text(), 120)
            self.assertIn("Written to the EF3", dlg.status.text())
            self.assertEqual(seen[0], "--writeef3")
            dlg.close()
            self._wait(app, lambda: not panel.running)
            w.close()

    def test_compare_dialog(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from picartgui import app as gui
        QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as d:
            a, b = os.path.join(d, "a.bin"), os.path.join(d, "b.bin")
            data = bytearray(range(256)) * 128
            with open(a, "wb") as f:
                f.write(data)
            data[3 * 8192 + 5] ^= 0xff
            with open(b, "wb") as f:
                f.write(data)
            dlg = gui.CompareDialog(None, a, b)
            self.assertIn("1 of 4 banks", dlg.summary.text())
            self.assertEqual(dlg.banks.item(0).text(), "bank 3: 1 bytes")
            dlg = gui.CompareDialog(None, a, a)
            self.assertIn("The same ROM data", dlg.summary.text())
            info = gui.CrtInfoDialog(None, repo_file("cartridges", "gmod2", "hunters_moon", "hm.faf"))
            self.assertTrue(info.text.toPlainText())
            self.assertNotIn("CRT check", info.text.toPlainText())       # a raw image: no CRT check
            # A CRT file: the check as cartconv of VICE does it (without VICE), also when it is broken
            good = repo_file("detect", "actionreplay", "AR6_PAL", "ar60pal.crt")
            info = gui.CrtInfoDialog(None, good)
            self.assertIn("CRT check (as cartconv of VICE): warning: game in crt image set incorrectly",
                          info.text.toPlainText())
            broken = os.path.join(d, "broken.crt")
            with open(good, "rb") as f, open(broken, "wb") as g:
                g.write(f.read()[:20000])
            info = gui.CrtInfoDialog(None, broken)
            self.assertIn("CRT check (as cartconv of VICE): broken: could not read data from file", info.text.toPlainText())

    def test_teensyrom_after_detect(self):
        """A slot that needs a PHI2 clock: Detect looks for a Teensy over USB (with --run) and checks the udev rule and
        teensy_loader_cli. Here lsusb and the check are replaced, the Pi is a local one, so the GUI shows the commands."""
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QMessageBox
        from picartgui import app as gui, teensy
        app = QApplication.instance() or QApplication([])
        shown = []
        saved = (QMessageBox.information, teensy.PROBE_RUN, teensy.CHECK)
        QMessageBox.information = staticmethod(lambda _p, _t, text: shown.append(text))
        teensy.PROBE_RUN = "echo 'Bus 001 Device 003: ID 16c0:0489 Van Ooijen Technische Informatica TeensyROM'"
        teensy.CHECK = "echo udev no; echo loader /usr/bin/teensy_loader_cli 2.2"
        try:
            with tempfile.TemporaryDirectory() as d:
                path = os.path.join(d, "hosts.json")
                h.save([h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM,
                               environment="PICARTSIM_SLOTS=kungfuflash,empty,empty,empty,empty")], path)
                w = gui.MainWindow(path)
                panel = next(iter(w.panels.values()))
                if not panel.connected():
                    panel.connect()
                self._wait(app, panel.connected)
                panel.run_detect()
                self._wait(app, lambda: len(shown) == 2, 30)
                self.assertTrue(teensy.has_hint(panel.descriptions[1]), panel.descriptions[1])
                self.assertEqual(panel.cart_types[1], o.TEENSYROM)
                self.assertEqual(panel.slot_table.item(0, 0).text(), "TeensyROM (USB)")
                self.assertEqual(panel.cart.currentData(), o.TEENSYROM)
                # A local Pi: the rule as commands; then the hint for teensy_loader_cli 2.3 (2.2 is too old)
                self.assertIn("udev rule", shown[0])
                self.assertIn(teensy.RULE_URL, shown[0])
                self.assertIn("2.3 or newer", shown[1])
                self.assertIn(teensy.loader_build(panel.place().local()), shown[1])
                log = panel.output.toPlainText()
                self.assertIn("16c0:0489, TeensyROM", log)
                self.assertIn("--run", log)
                # With a second slot that drives no data (a cartridge next to the TeensyROM reads nothing): no type,
                # a message that the TeensyROM must be alone
                self._wait(app, lambda: not panel.running)
                n_shown = len(shown)
                panel.set_detected({1: panel.descriptions[1], 2: panel.descriptions[1], 3: "empty", 4: "empty",
                                    5: "empty"})
                panel.teensy_declined = True
                panel.teensy_check()
                self._wait(app, lambda: len(shown) > n_shown, 30)
                self.assertIn("disturbs the bus of the programmer", shown[n_shown])
                self.assertNotEqual(panel.cart_types[1], o.TEENSYROM)
                self._wait(app, lambda: not panel.running)
                shown[n_shown:] = []
                panel.set_detected({1: panel.descriptions[1], 2: "empty", 3: "empty", 4: "empty", 5: "empty"})
                # Tools → TeensyROM check… with everything there
                teensy.CHECK = "echo udev yes; echo loader /usr/local/bin/teensy_loader_cli 2.3"
                self._wait(app, lambda: not panel.running)
                w.teensy_check()
                self._wait(app, lambda: len(shown) == 3, 30)
                self.assertIn("has the udev rule and teensy_loader_cli 2.3", shown[2])
                w.close()
        finally:
            QMessageBox.information, teensy.PROBE_RUN, teensy.CHECK = saved

    def test_empty_easyflash1_message(self):
        """Read EasyFlash 1 of an empty cartridge: a message that no file was written (the simulator EF1 is blank)."""
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QMessageBox
        from picartgui import app as gui
        app = QApplication.instance() or QApplication([])
        shown = []
        saved = QMessageBox.information
        QMessageBox.information = staticmethod(lambda _p, _t, text, *a: shown.append(text))
        try:
            with tempfile.TemporaryDirectory() as d:
                path = os.path.join(d, "hosts.json")
                h.save([h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM,
                               environment="PICARTSIM_SLOTS=easyflash1:blank,empty,empty,empty,empty")], path)
                w = gui.MainWindow(path)
                panel = next(iter(w.panels.values()))
                if not panel.connected():
                    panel.connect()
                self._wait(app, panel.connected)
                panel.cart.setCurrentIndex(o.ALL.index(o.EF1))
                panel.run([gui.Step(o.find_action("--readef1"), [os.path.join(d, "ef1.crt")], [False])], plain=True)
                self._wait(app, lambda: shown, 30)
                self.assertIn("is empty", shown[0])
                self.assertIn("no .crt file was written", shown[0])
                self.assertFalse(os.path.exists(os.path.join(d, "ef1.crt")))
                w.close()
        finally:
            QMessageBox.information = saved

    def test_run_script_uses_the_slots(self):
        """Run script…: the game script gets --slotlist 1,3,5 when the GUI uses slots 1, 3 and 5 (before it got no slot
        option and wrote all 5 slots, the empty ones stopped the write)."""
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QDialog, QMessageBox
        from picartgui import app as gui
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as d:
            script = os.path.join(d, "gp_cars.sh")
            with open(script, "w") as f:
                f.write("#!/bin/bash\nexec /x/flash_game.sh megabyter /x/megabyter/gp_cars/gp.faf \"$@\"\n")
            path = os.path.join(d, "hosts.json")
            h.save([h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM)], path)
            w = gui.MainWindow(path)
            panel = next(iter(w.panels.values()))
            if not panel.connected():
                panel.connect()
            self._wait(app, panel.connected)
            panel.set_detected({1: "Megabyter (flash ID $c2 $58, MX29F800)", 2: "empty",
                                3: "Megabyter (flash ID $c2 $58, MX29F800)", 4: "empty",
                                5: "Megabyter (flash ID $c2 $58, MX29F800)"})
            self.assertEqual(panel.slots.used(), [1, 3, 5])
            calls, texts = [], []
            saved = gui.RemoteFileDialog.exec, gui.RemoteFileDialog.__init__, QMessageBox.exec, panel.run

            def fake_init(dlg, *a, **k):
                QDialog.__init__(dlg)
                dlg.result_path = script
            gui.RemoteFileDialog.__init__ = fake_init
            gui.RemoteFileDialog.exec = lambda dlg: QDialog.Accepted

            def click_once(box):
                texts.append(box.text())
                box._clicked = [b for b in box.buttons() if b.text() == "One round now"][0]
                return 0
            QMessageBox.exec = click_once
            saved_clicked = QMessageBox.clickedButton
            QMessageBox.clickedButton = lambda box: getattr(box, "_clicked", None)
            panel.run = lambda steps, **k: calls.append(k)
            try:
                panel.run_script()
            finally:
                (gui.RemoteFileDialog.exec, gui.RemoteFileDialog.__init__, QMessageBox.exec, panel.run) = saved
                QMessageBox.clickedButton = saved_clicked
            self.assertEqual(calls[0]["program_args"], ["--slotlist", "1,3,5", "--once"])
            self.assertIn("programmer slots 1, 3, 5", texts[0])
            w.close()

    def test_picarttool_version_and_help(self):
        """--version into the output after connecting, the Info window and Tools → PiCartTool help (the simulator)."""
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from picartgui import app as gui, about
        app = QApplication.instance() or QApplication([])
        self.assertEqual(about.parse_version("PiCartTool C64MegaCart 0c751e7 + patches 0001-0012 (cartridge x), built y"),
                         "C64MegaCart 0c751e7 + patches 0001-0012 (cartridge x), built y")
        self.assertIsNone(about.parse_version("Before reset\n_GAME=1\nUnknown argument: --version\n"))
        if layout.CARTRIDGE:    # picarttool_version.sh of the cartridge repository
            self.assertTrue(about.source_version().startswith("C64MegaCart "))
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "hosts.json")
            h.save([h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM)], path)
            w = gui.MainWindow(path)
            panel = next(iter(w.panels.values()))
            if not panel.connected():
                panel.connect()
            self._wait(app, lambda: "PiCartTool: C64MegaCart" in panel.output.toPlainText())
            self.assertIn("simulator", panel.picarttool_version)
            info = gui.InfoDialog(w, panel)
            self._wait(app, lambda: info.remote.text().startswith("C64MegaCart"))
            w.picarttool_help()
            dlg = [c for c in w.findChildren(gui.TextDialog)][-1]
            self._wait(app, lambda: "--testefram" in dlg.text.toPlainText())
            self.assertIn("Advanced configuration options", dlg.text.toPlainText())
            dlg.close()
            info.close()
            w.close()

    def test_identify_the_aztec_module(self):
        """The Aztec module (an 8K ROM seen at ROML and ROMH, detect/normal/aztec_module): Detect gives the type ROM
        cartridge, Identify reads it with --read16 and names it from the 8K."""
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from picartgui import app as gui, identify
        if not identify.available():
            self.skipTest("no ROM database")
        app = QApplication.instance() or QApplication([])
        image = repo_file("detect", "normal", "aztec_module", "aztec_module_16k.bin")
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "hosts.json")
            h.save([h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM,
                           environment="PICARTSIM_SLOTS=normal16k=%s,empty,empty,empty,empty" % image)], path)
            w = gui.MainWindow(path)
            panel = next(iter(w.panels.values()))
            if not panel.connected():
                panel.connect()
            self._wait(app, panel.connected)
            panel.run_detect()
            self._wait(app, lambda: panel.cart_types.get(1) == o.ROMCART and not panel.running, 30)
            panel.identify_slots()
            self._wait(app, lambda: panel.slot_table.item(0, 2).text() not in ("", "…") and not panel.running, 60)
            self.assertIn("--read16 1", panel.output.toPlainText())
            self.assertIn("aztec", panel.slot_table.item(0, 2).text().lower())
            w.close()

    def test_identify_a_magic_desk(self):
        """Identify reads a Magic Desk too, with the banks of its --detect line (the simulator: 4 banks)."""
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from picartgui import app as gui, identify
        if not identify.available():
            self.skipTest("no ROM database")
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "hosts.json")
            h.save([h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM,
                           environment="PICARTSIM_SLOTS=magicdesk:4,empty,empty,empty,empty")], path)
            w = gui.MainWindow(path)
            panel = next(iter(w.panels.values()))
            if not panel.connected():
                panel.connect()
            self._wait(app, panel.connected)
            panel.run_detect()
            self._wait(app, lambda: panel.cart_types.get(1) == o.MAGICDESK and not panel.running, 30)
            self.assertIn("4 banks", panel.descriptions[1])
            self.assertTrue(panel.identify_button.isEnabled())
            panel.identify_slots()
            self._wait(app, lambda: panel.slot_table.item(0, 2).text() not in ("", "…") and not panel.running, 60)
            log = panel.output.toPlainText()
            self.assertIn("Identify, Magic Desk: 2 banks of slot 1", log)
            self.assertNotIn("Identify, Magic Desk: 16 banks", log)
            self.assertTrue(panel.slot_table.item(0, 2).text())
            # The slot dialog reads the 4 banks of the --detect line
            dlg = gui.SlotDialog(panel, 1)
            self.assertTrue(dlg.read_button.isEnabled())
            dlg.read_and_compare()
            self._wait(app, lambda: dlg.answer.text() and not dlg.answer.text().startswith("Reading")
                       and not panel.running, 60)
            self.assertIn("--read 4", panel.output.toPlainText())
            dlg.close()
            w.close()

    def test_teensy_progress_window(self):
        """Flash firmware: the window asks for the program button, follows the output and shows the version."""
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QMessageBox
        from picartgui import app as gui
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "hosts.json")
            h.save([h.Host(name="sim", kind=h.LOCAL, detect_on_connect=False, picarttool=SIM)], path)
            w = gui.MainWindow(path)
            panel = next(iter(w.panels.values()))
            # Before the start only the question, with the text about the button in it
            asked = []
            saved = QMessageBox.question, QMessageBox.information
            QMessageBox.question = staticmethod(lambda _p, _t, text, *a: asked.append(text) or QMessageBox.Yes)
            QMessageBox.information = staticmethod(lambda *a: asked.append("information") or QMessageBox.Ok)
            try:
                flash = o.find_action("--run:Flash firmware (.hex)")
                self.assertTrue(panel.confirm([gui.Step(flash, ["x.hex"], [False])]))
            finally:
                QMessageBox.question, QMessageBox.information = saved
            self.assertEqual(len(asked), 1)
            self.assertIn("program button", asked[0])
            output = ("Teensy: press the white program button on the Teensy module now\n"
                      "Teensy bootloader found, writing (about 20 s, leave the power on)\n"
                      "Programming.......\nBooting\nWritten. The firmware of the TeensyROM now:\n"
                      "FW: TeensyROM v0.9\n      Oct 15 2026, 00:58:56\nThe command exited with 0\n")
            panel.teensy_progress_start()
            box = panel.teensy_box
            self.assertIn("Press the white program button", box.text())
            panel.bridge.output.emit(output.split("Programming")[0])
            app.processEvents()
            self.assertIn("Bootloader found", box.text())
            panel.teensy_progress_end(0, output)
            self.assertIn("The firmware is written", box.text())
            self.assertIn("FW: TeensyROM v0.9\nOct 15 2026, 00:58:56", box.text())
            # Without the button
            panel.teensy_progress_start()
            box = panel.teensy_box
            panel.teensy_progress_end(1, "No Teensy bootloader after 5 minutes: the program button was not pressed\n")
            self.assertIn("Nothing was written", box.text())
            box.close()
            w.close()

    @staticmethod
    def _wait(app, condition, timeout=20):
        end = time.monotonic() + timeout
        while not condition():
            if time.monotonic() > end:
                raise AssertionError("timeout")
            app.processEvents()
            time.sleep(0.01)


class CrtChipsTests(unittest.TestCase):
    @unittest.skipUnless(identify.available(), "no ROM database")
    def test_the_same_as_romdb(self):
        """crt.chips (Compare and CRT info without the ROM database) gives what romdb.load_bytes gives."""
        r = identify._romdb()
        for name in (("detect", "gmod2", "oneload64", "Grid_Pix_GMod2.crt"), ("detect", "actionreplay", "AR6_PAL", "ar60pal.crt"),
                     ("detect", "easyflash", "Fahrenheit451_1024k", "fahrenheit451.crt")):
            data = open(repo_file(*name), "rb").read()
            self.assertEqual(crt.chips(data), r.load_bytes(data).data, name)
        with self.assertRaises(ValueError):
            crt.chips(b"\xff" * 100)


class LayoutTests(unittest.TestCase):
    def test_places(self):
        """The GUI in the cartridge repository or in C64MegaCart alone, on this computer and on a Pi."""
        cart = layout.Place("/home/pi/git/cartridge", True)
        self.assertEqual(cart.sources(), "/home/pi/git/cartridge/C64MegaCart")
        self.assertEqual(cart.flash_game(), "/home/pi/git/cartridge/flash_game.sh")
        self.assertEqual(cart.work(), "/home/pi/git/cartridge/local/picartgui")
        self.assertEqual(cart.patches(), "/home/pi/git/cartridge/patches")
        alone = layout.Place("/home/pi/C64MegaCart", False)
        self.assertEqual(alone.sources(), "/home/pi/C64MegaCart")
        gui = "/home/pi/C64MegaCart/" + layout.GUI_NAME
        self.assertEqual(alone.flash_game(), gui + "/flash_game.sh")
        self.assertEqual(alone.work(), gui + "/local/picartgui")
        self.assertIsNone(alone.patches())
        # A Pi: the probe decides, before it the layout of this computer
        path = "/home/x/git/cartridge/C64MegaCart/PiCartTool/PiCartTool"
        self.assertEqual(layout.remote(path).cartridge, layout.CARTRIDGE)
        layout.remember(path, "cartridge\n")
        self.assertEqual(layout.remote(path), cart.__class__("/home/x/git/cartridge", True))
        layout.remember(path, "")
        self.assertEqual(layout.remote(path), layout.Place("/home/x/git/cartridge/C64MegaCart", False))
        self.assertEqual(layout.remote("/opt/PiCartTool/PiCartTool"), layout.Place("/opt", False))
        self.assertEqual(layout.remote("/usr/local/bin/PiCartTool"), layout.Place("/usr/local/bin", False))
        self.assertEqual(layout.probe_command("/opt/PiCartTool/PiCartTool"), "true")
        with tempfile.TemporaryDirectory() as d:
            repo = os.path.join(d, "repo with space")
            os.makedirs(os.path.join(repo, "C64MegaCart", "PiCartTool"))
            tool = os.path.join(repo, "C64MegaCart", "PiCartTool", "PiCartTool")
            run = lambda: subprocess.run(["bash", "-c", layout.probe_command(tool)], capture_output=True, text=True).stdout
            self.assertEqual(run(), "")
            open(os.path.join(repo, "flash_game.sh"), "w").close()
            self.assertEqual(run(), "cartridge\n")
        # This computer: the sources of PiCartTool are there
        self.assertTrue(os.path.isfile(os.path.join(layout.SOURCES, "PiCartTool", "main.cpp")))
        self.assertTrue(os.path.isfile(layout.LOCAL.flash_game()))


if __name__ == "__main__":
    unittest.main()
