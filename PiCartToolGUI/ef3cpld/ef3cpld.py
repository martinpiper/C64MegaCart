#!/usr/bin/env python3
"""The CPLD firmware of an EasyFlash 3 over its USB-JTAG connection: find out which one it is, or write a new one.

The EF3 has a FT245R (USB 0403:8738). With the 4 jumpers in the JTAG/PROG position (P2 to P1, see README.md) its data
lines D3, D2, D1 and D0 are TDI, TMS, TCK and TDO of the XC95144XL. The cartridge port must power the EF3 (a C64, or
a programmer slot that is on: PiCartTool --run); the CPLD gets no power from USB.

Each file in svf/ is the programming SVF of a release (erase, program, verify).

Identify (default): of each SVF only the verify part is played: IDCODE, the protection check, ISPEN, FVFY with the
expected data, then CONLD. Before an instruction is shifted it must be on a fixed list of reading instructions; erase
and program instructions are left out with their data, anything else stops the script. The firmware whose verify
matches every bit is the one in the CPLD.

Write (--write <svf>): the whole SVF is played (erase, program, verify), stopping at the first value that differs.
Then the CPLD is identified as above. While the CPLD is in ISP mode or empty the EF3 does not work; a write that
failed can be repeated, the JTAG port works with an empty CPLD too.

Usage: ef3cpld.py [--write <svf>] [--fake <svf>|blank] [--dump <file>] [--list] [svf files...]
  without svf files: all files in the svf/ folder next to this script
  --write <svf>: writes this SVF (a path, or the name of a file in svf/)
  --fake <svf>|blank: no hardware, a simulated CPLD that holds the firmware of this SVF (or none), for tests
  EF3CPLD_FAKE=<file> in the environment: the same, the firmware (a file name in svf/ or blank) is read from the file
  and a write is kept in it, so a run of the GUI with the programmer simulator can check, write and check again
  --dump <file>: writes the data read by the first verify (the TDO bits, as hex lines)
  --list: only shows the instructions each file would send, nothing is sent
Exit: 0 identified (or written and identified), 1 none of the files matches or the write failed, 2 no XC95144XL
or protected, 3 an error in a file or the arguments.
"""

import os
import sys
import time
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
SVF_FOLDER = os.path.join(HERE, "svf")

# XC9500XL instructions that only read (or enter and leave ISP mode). Only these are shifted when identifying.
READ_IR = {
    0xE8: "ISPEN",
    0xE9: "ISPENC",
    0xEE: "FVFY",
    0xEF: "FVFYI",
    0xF0: "CONLD",
    0xFD: "USERCODE",
    0xFE: "IDCODE",
    0xFF: "BYPASS",
}
# Instructions that erase or program the flash of the CPLD: only with --write
WRITE_IR = {0xEA: "FPGM", 0xEB: "FPGMI", 0xEC: "FERASE", 0xED: "FBULK", 0xE5: "FBLANK"}
ALL_IR = {**READ_IR, **WRITE_IR}

XC95144XL_IDCODE = 0x09608093
IDCODE_MASK = 0x0FFFFFFF

# Lines the GUI looks for
FIRMWARE_LINE = "CPLD firmware: "
WRITTEN_LINE = "CPLD written and verified: "
WRITE_FAILED_LINE = "Writing the CPLD failed"
NO_CPLD_LINE = "No XC95144XL answers"


class SvfError(Exception):
    pass


def parse_svf(text):
    """The statements of an SVF file as lists of tokens, comments removed; parentheses keep their hex as one token."""
    lines = []
    for line in text.splitlines():
        for marker in ("//", "!"):
            pos = line.find(marker)
            if pos >= 0:
                line = line[:pos]
        lines.append(line)
    statements = []
    for statement in " ".join(lines).split(";"):
        statement = statement.replace("(", " ( ").replace(")", " ) ")
        tokens = statement.split()
        if not tokens:
            continue
        merged = []
        i = 0
        while i < len(tokens):
            if tokens[i] == "(":
                end = tokens.index(")", i)
                merged.append("".join(tokens[i + 1:end]))
                i = end + 1
            else:
                merged.append(tokens[i].upper())
                i += 1
        statements.append(merged)
    return statements


def scan_args(tokens):
    """SIR/SDR: length and the fields TDI, TDO, MASK, SMASK as integers."""
    length = int(tokens[1])
    fields = {}
    i = 2
    while i < len(tokens):
        fields[tokens[i]] = int(tokens[i + 1], 16)
        i += 2
    return length, fields


def check_statements(statements, write):
    """The statements to play: all of them for write, else without the erase and program parts. Raises SvfError on
    anything not understood or not allowed."""
    allowed = ALL_IR if write else READ_IR
    result = []
    skipping = False
    for tokens in statements:
        command = tokens[0]
        if command == "SIR":
            length, fields = scan_args(tokens)
            if length != 8 or "TDI" not in fields:
                raise SvfError("SIR with an unexpected form: %s" % " ".join(tokens))
            ir = fields["TDI"]
            if not write and ir in WRITE_IR:
                skipping = True
                continue
            if ir not in allowed:
                raise SvfError("instruction $%02x is not on the list of %s instructions" % (ir, "XC9500XL" if write else "reading"))
            skipping = False
        elif skipping and command in ("SDR", "RUNTEST"):
            continue
        elif command in ("HIR", "TIR", "HDR", "TDR"):
            if int(tokens[1]) != 0:
                raise SvfError("%s with a length other than 0 (more than one device in the chain)" % command)
        elif command == "SDR":
            scan_args(tokens)
        elif command == "RUNTEST":
            if len(tokens) != 3 or tokens[2] != "TCK":
                raise SvfError("RUNTEST without a TCK count: %s" % " ".join(tokens))
        elif command in ("STATE", "ENDIR", "ENDDR"):
            if tokens[-1] not in ("IDLE", "RESET"):
                raise SvfError("%s not supported" % " ".join(tokens))
        elif command not in ("FREQUENCY", "TRST"):
            raise SvfError("unknown SVF command %s" % command)
        result.append(tokens)
    return result


def is_xc95144xl_svf(statements):
    """The SVF checks the IDCODE of an XC95144XL and has a verify part."""
    idcode = False
    fvfy = False
    for tokens in statements:
        if tokens[0] == "SDR":
            length, fields = scan_args(tokens)
            if length == 32 and fields.get("TDO", 0) & IDCODE_MASK == XC95144XL_IDCODE & IDCODE_MASK:
                idcode = True
        elif tokens[0] == "SIR" and scan_args(tokens)[1].get("TDI") == 0xEE:
            fvfy = True
    return idcode and fvfy


# ---------------------------------------------------------------------------------------------------------------------
# JTAG over the FT245R in synchronous bit bang mode

TDI_BIT = 0x01  # D0
TMS_BIT = 0x02  # D1
TCK_BIT = 0x04  # D2
TDO_BIT = 0x08  # D3


class FtdiJtag:
    """Clocks TMS/TDI and samples TDO. In synchronous bit bang mode the FT245R reads the pins when it puts out a
    byte, before the new value, so the byte with TCK high returns TDO of the falling edge before it."""

    def __init__(self, frequency):
        from pyftdi.ftdi import Ftdi
        from pyftdi.usbtools import UsbTools
        import time
        import usb.core
        import usb.util
        try:
            Ftdi.add_custom_product(Ftdi.DEFAULT_VENDOR, 0x8738, "ef3")
        except ValueError:
            pass
        devices = UsbTools.find_all([(0x0403, 0x8738)])
        if not devices:
            raise SvfError("no EasyFlash 3 over USB (0403:8738): is its USB cable on the Pi?")
        if len(devices) > 1:
            raise SvfError("%d EasyFlash 3 over USB (0403:8738): connect only the one to use" % len(devices))
        # Without a USB reset the first packet is often lost when the FT245R was opened before
        device = usb.core.find(idVendor=0x0403, idProduct=0x8738)
        if device is not None:
            device.reset()
            usb.util.dispose_resources(device)
            UsbTools.flush_cache()
            time.sleep(0.5)
        self.ftdi = Ftdi()
        self.ftdi.open_from_url("ftdi://0x0403:0x8738/1")
        self.ftdi.set_bitmode(TCK_BIT | TMS_BIT | TDI_BIT, Ftdi.BitMode.SYNCBB)
        self.ftdi.set_baudrate(frequency)
        self.ftdi.purge_buffers()

    def clock(self, tms_bits, tdi_bits):
        """Clocks len(tms_bits) times, returns the TDO bits sampled before each rising edge."""
        out = bytearray()
        for tms, tdi in zip(tms_bits, tdi_bits):
            value = (TMS_BIT if tms else 0) | (TDI_BIT if tdi else 0)
            out.append(value)
            out.append(value | TCK_BIT)
        out.append(out[-1] & ~TCK_BIT)
        # The FT245R has a 256 byte receive FIFO: in synchronous bit bang mode it stops when the FIFO is full, so
        # the bytes go out in blocks that fit into it, each block read back before the next
        chunk = 128
        data = bytearray()
        for start in range(0, len(out), chunk):
            part = bytes(out[start:start + chunk])
            self.ftdi.write_data(part)
            data += self.ftdi.read_data_bytes(len(part), attempt=100)
        if len(data) != len(out):
            raise SvfError("the FT245R returned %d of %d bytes" % (len(data), len(out)))
        return [1 if data[2 * i + 1] & TDO_BIT else 0 for i in range(len(tms_bits))]

    def close(self):
        self.ftdi.set_bitmode(0, self.ftdi.BitMode.RESET)
        self.ftdi.close()


def fpgm_words(statements):
    """The TDI of the SDRs after FPGM: the data an SVF programs."""
    words = []
    current = None
    for tokens in statements:
        if tokens[0] == "SIR":
            current = scan_args(tokens)[1]["TDI"]
        elif tokens[0] == "SDR" and current == 0xEA:
            words.append(scan_args(tokens)[1].get("TDI"))
    return words


def fvfy_data(statements):
    """The expected TDO of the SDRs after FVFY (None where the SVF expects nothing)."""
    data = []
    current = None
    for tokens in statements:
        if tokens[0] == "SIR":
            current = scan_args(tokens)[1]["TDI"]
        elif tokens[0] == "SDR" and current == 0xEE:
            length, fields = scan_args(tokens)
            data.append((length, fields.get("TDO")))
    return data


class FakeCpld:
    """A simulated XC95144XL TAP for tests without hardware. It holds the firmware of one of the SVFs in library
    (name -> statements) or none (blank). FBULK empties it; the words of FPGM make it the firmware of the SVF that
    programs the same words. FVFY returns the verify data of that SVF, or zeros when it is empty.
    Erase and program instructions stop the test unless allow_write."""

    NEXT = {
        "RESET": ("IDLE", "RESET"), "IDLE": ("IDLE", "SELECTDR"), "SELECTDR": ("CAPTUREDR", "SELECTIR"),
        "CAPTUREDR": ("SHIFTDR", "EXIT1DR"), "SHIFTDR": ("SHIFTDR", "EXIT1DR"), "EXIT1DR": ("PAUSEDR", "UPDATEDR"),
        "PAUSEDR": ("PAUSEDR", "EXIT2DR"), "EXIT2DR": ("SHIFTDR", "UPDATEDR"), "UPDATEDR": ("IDLE", "SELECTDR"),
        "SELECTIR": ("CAPTUREIR", "RESET"), "CAPTUREIR": ("SHIFTIR", "EXIT1IR"), "SHIFTIR": ("SHIFTIR", "EXIT1IR"),
        "EXIT1IR": ("PAUSEIR", "UPDATEIR"), "PAUSEIR": ("PAUSEIR", "EXIT2IR"), "EXIT2IR": ("SHIFTIR", "UPDATEIR"),
        "UPDATEIR": ("IDLE", "SELECTDR"),
    }

    def __init__(self, library, firmware, allow_write=False):
        self.library = {name: (fpgm_words(st), fvfy_data(st)) for name, st in library.items()}
        self.firmware = firmware
        self.allow_write = allow_write
        self.state = "RESET"
        self.ir = 0xFE
        self.ir_shift = 0
        self.dr_shift = []
        self.index = 0
        self.programmed = []
        self.writes = 0

    def captured_dr(self):
        if self.ir == 0xFE:
            value, length = XC95144XL_IDCODE, 32
        elif self.ir == 0xEE:
            data = self.library[self.firmware][1] if self.firmware else []
            length, value = data[self.index] if self.index < len(data) else (82, 0)
            value = value or 0
            self.index += 1
        elif self.ir in (0xEA, 0xED, 0xEC):
            # The status bits of erase and program: done, no error
            value, length = 1, 82
        else:
            value, length = 0, 6
        return [(value >> i) & 1 for i in range(length)]

    def update_dr(self):
        if self.ir == 0xED:
            self.firmware = None
            self.programmed = []
        elif self.ir == 0xEA:
            self.programmed.append(sum(bit << i for i, bit in enumerate(self.dr_shift)))

    def finish_program(self):
        if self.programmed:
            for name, (words, _) in self.library.items():
                if [w & ((1 << 82) - 1) for w in words] == self.programmed:
                    self.firmware = name
            self.programmed = []

    def clock(self, tms_bits, tdi_bits):
        tdo = []
        for tms, tdi in zip(tms_bits, tdi_bits):
            if self.state == "SHIFTDR":
                tdo.append(self.dr_shift[0] if self.dr_shift else 0)
                self.dr_shift = self.dr_shift[1:] + [tdi]
            elif self.state == "SHIFTIR":
                tdo.append(self.ir_shift & 1)
                self.ir_shift = (self.ir_shift >> 1) | (tdi << 7)
            else:
                tdo.append(0)
            new = self.NEXT[self.state][1 if tms else 0]
            if new == "CAPTUREDR":
                self.dr_shift = self.captured_dr()
            elif new == "UPDATEDR":
                self.update_dr()
            elif new == "CAPTUREIR":
                self.ir_shift = 0x01
            elif new == "UPDATEIR":
                if self.ir == 0xEA:
                    self.finish_program()
                self.ir = self.ir_shift
                if self.ir in WRITE_IR:
                    if not self.allow_write:
                        raise SvfError("fake CPLD: write instruction $%02x reached the device" % self.ir)
                    self.writes += 1
                elif self.ir not in READ_IR:
                    raise SvfError("fake CPLD: unknown instruction $%02x reached the device" % self.ir)
                if self.ir == 0xEE:
                    self.index = 0
            elif new == "RESET":
                self.ir = 0xFE
            self.state = new
        return tdo

    def close(self):
        pass


# ---------------------------------------------------------------------------------------------------------------------
# SVF player

PATH_TO = {
    ("IDLE", "SHIFTDR"): [1, 0, 0], ("IDLE", "SHIFTIR"): [1, 1, 0, 0],
    ("EXIT1DR", "IDLE"): [1, 0], ("EXIT1IR", "IDLE"): [1, 0],
}


def cost(tokens):
    """The time of an SVF statement, about: the USB transfers of up to 64 clocks."""
    if tokens[0] == "RUNTEST":
        return 1 + int(float(tokens[1])) // 64
    return 2 if tokens[0] in ("SIR", "SDR") else 0


class Work:
    """The progress of everything to do (write and check together) as lines "@progress <phase> <percent>", one for each
    percent, for the progress bar of the GUI. Only with EF3CPLD_PROGRESS=1 in the environment."""

    def __init__(self, programs=()):
        self.total = sum(cost(tokens) for program in programs for tokens in program)
        self.done = 0
        self.phase = ""
        self.last = None

    def add(self, tokens):
        if not self.total or os.environ.get("EF3CPLD_PROGRESS") != "1":
            return
        self.done += cost(tokens)
        now = (self.phase, min(100, self.done * 100 // self.total))
        if now != self.last:
            self.last = now
            print("@progress %s %d" % now)
            sys.stdout.flush()


class Mismatch(Exception):
    pass


class Player:
    def __init__(self, jtag, write=False, stop_on_mismatch=False, work=None):
        self.work = work or Work()
        self.jtag = jtag
        self.write = write
        self.stop_on_mismatch = stop_on_mismatch
        self.state = None
        self.last = {"SIR": {}, "SDR": {}}
        self.mismatched_bits = 0
        self.compared = 0
        self.captured = []
        self.first_failure = None

    def reset(self):
        self.jtag.clock([1] * 5 + [0], [0] * 6)
        self.state = "IDLE"

    def move_idle(self):
        if self.state == "RESET":
            self.jtag.clock([0], [0])
            self.state = "IDLE"
        elif self.state != "IDLE":
            self.reset()

    def scan(self, command, length, fields, record=False, where=""):
        last = self.last[command]
        if last.get("length") != length:
            last.clear()
            last["length"] = length
        for key in ("TDI", "MASK", "SMASK"):
            if key in fields:
                last[key] = fields[key]
        tdi = last.get("TDI", 0)
        mask = last.get("MASK", (1 << length) - 1)
        if command == "SIR":
            allowed = ALL_IR if self.write else READ_IR
            if tdi not in allowed:
                raise SvfError("refusing instruction $%02x" % tdi)
        self.move_idle()
        tms = list(PATH_TO[("IDLE", "SHIFTIR" if command == "SIR" else "SHIFTDR")])
        tdi_bits = [0] * len(tms)
        start = len(tms)
        for i in range(length):
            tms.append(1 if i == length - 1 else 0)
            tdi_bits.append((tdi >> i) & 1)
        tms += PATH_TO[("EXIT1IR" if command == "SIR" else "EXIT1DR", "IDLE")]
        tdi_bits += [0, 0]
        sampled = self.jtag.clock(tms, tdi_bits)
        value = sum(bit << i for i, bit in enumerate(sampled[start:start + length]))
        if record:
            self.captured.append((length, value))
        if "TDO" in fields:
            difference = (value ^ fields["TDO"]) & mask
            self.compared += 1
            if difference:
                self.mismatched_bits += bin(difference).count("1")
                if self.first_failure is None:
                    self.first_failure = "%s %d: expected $%x, read $%x (mask $%x)%s" % (
                        command, length, fields["TDO"], value, mask, where)
                if self.stop_on_mismatch:
                    raise Mismatch(self.first_failure)
        return value

    def run(self, statements, progress=None):
        current_ir = None
        total = len(statements)
        for number, tokens in enumerate(statements):
            command = tokens[0]
            if progress and number % 10 == 0:
                progress(number, total)
            self.work.add(tokens)
            if command in ("SIR", "SDR"):
                length, fields = scan_args(tokens)
                if command == "SIR":
                    current_ir = fields["TDI"]
                self.scan(command, length, fields, record=command == "SDR" and current_ir == 0xEE,
                          where=" in statement %d" % (number + 1))
            elif command == "RUNTEST":
                self.move_idle()
                count = int(float(tokens[1]))
                while count > 0:
                    step = min(count, 4096)
                    self.jtag.clock([0] * step, [0] * step)
                    count -= step
            elif command == "STATE":
                if tokens[-1] == "RESET":
                    self.jtag.clock([1] * 5, [0] * 5)
                    self.state = "RESET"
                else:
                    self.move_idle()
        if progress:
            progress(total, total)


def read_idcode(jtag):
    player = Player(jtag)
    player.reset()
    player.scan("SIR", 8, {"TDI": 0xFE})
    idcode = player.scan("SDR", 32, {"TDI": 0})
    status = player.scan("SIR", 8, {"TDI": 0xFF})
    return idcode, status


def resolve(name):
    """A path, or the name of a file in svf/ (also without .svf, or only the version: 1.2.1)."""
    for candidate in (name, os.path.join(SVF_FOLDER, name), os.path.join(SVF_FOLDER, name + ".svf"),
                      os.path.join(SVF_FOLDER, "ef3-cpld-%s.svf" % name)):
        if os.path.isfile(candidate):
            return candidate
    raise SvfError("no SVF file %s (the files in %s: %s)" % (name, SVF_FOLDER, ", ".join(sorted(os.listdir(SVF_FOLDER)))))


def load(path):
    with open(path) as f:
        return parse_svf(f.read())


def identify(jtag, programs, dump=None, work=None):
    """Plays the verify part of each program; returns the names that match."""
    matches = []
    for index, (name, statements) in enumerate(programs):
        player = Player(jtag, work=work)
        player.run(statements)
        if index == 0:
            if dump:
                with open(dump, "w") as f:
                    for length, value in player.captured:
                        f.write("%d %0*x\n" % (length, (length + 3) // 4, value))
            crc = zlib.crc32("".join("%d:%x;" % c for c in player.captured).encode())
            print("Read back %d words, CRC32 of the data as read with %s: %08x" % (len(player.captured), name, crc))
        if player.mismatched_bits == 0 and player.compared > 0:
            print("%s: MATCH (%d words compared)" % (name, player.compared))
            matches.append(name)
        else:
            print("%s: no match, %d bits differ" % (name, player.mismatched_bits))
        sys.stdout.flush()
    if len(matches) == 1:
        print(FIRMWARE_LINE + matches[0])
    elif not matches:
        print(FIRMWARE_LINE + "none of the known files")
    else:
        print(FIRMWARE_LINE + "more than one file matches: " + ", ".join(matches))
    return matches


def main(argv):
    fake = None
    dump = None
    write = None
    only_list = False
    files = []
    i = 0
    while i < len(argv):
        if argv[i] in ("--fake", "--dump", "--write") and i + 1 >= len(argv):
            raise SvfError("%s needs a value" % argv[i])
        if argv[i] == "--fake":
            fake = argv[i + 1]
            i += 2
        elif argv[i] == "--dump":
            dump = argv[i + 1]
            i += 2
        elif argv[i] == "--write":
            write = resolve(argv[i + 1])
            i += 2
        elif argv[i] == "--list":
            only_list = True
            i += 1
        else:
            files.append(resolve(argv[i]))
            i += 1
    if not files:
        files = sorted(os.path.join(SVF_FOLDER, f) for f in os.listdir(SVF_FOLDER) if f.endswith(".svf"))

    programs = []
    library = {}
    for path in files:
        statements = load(path)
        library[os.path.basename(path)] = statements
        programs.append((os.path.basename(path), check_statements(statements, False)))
    write_statements = None
    if write:
        statements = load(write)
        library.setdefault(os.path.basename(write), statements)
        if not is_xc95144xl_svf(statements):
            raise SvfError("%s is not an SVF for the XC95144XL with a verify part" % write)
        write_statements = check_statements(statements, True)

    if only_list:
        for name, statements in programs:
            print("%s: %d statements, %d SDR; instructions: %s" % (
                name, len(statements), sum(1 for t in statements if t[0] == "SDR"),
                " ".join(READ_IR[scan_args(t)[1]["TDI"]] for t in statements if t[0] == "SIR")))
        if write_statements:
            print("--write %s: %d statements; instructions: %s" % (
                os.path.basename(write), len(write_statements),
                " ".join(ALL_IR[scan_args(t)[1]["TDI"]] for t in write_statements if t[0] == "SIR")))
        return 0

    state = os.environ.get("EF3CPLD_FAKE") if not fake else None
    if state:
        with open(state) as f:
            fake = f.read().strip() or "blank"
    if fake:
        firmware = None if fake == "blank" else os.path.basename(resolve(fake))
        if firmware and firmware not in library:
            library[firmware] = load(resolve(fake))
        jtag = FakeCpld(library, firmware, allow_write=write is not None)
    else:
        jtag = FtdiJtag(100000)
    try:
        idcode, status = read_idcode(jtag)
        print("IDCODE $%08x (%s), instruction register status $%02x" % (
            idcode, "XC95144XL" if idcode & IDCODE_MASK == XC95144XL_IDCODE & IDCODE_MASK else "not an XC95144XL",
            status))
        if idcode & IDCODE_MASK != XC95144XL_IDCODE & IDCODE_MASK:
            print(NO_CPLD_LINE + ": are the 4 jumpers in the JTAG/PROG position and is the EF3 powered (in a "
                  "programmer slot that is on)?")
            return 2
        # The check of the SVF files: bit 0 set, bits 1 and 5-7 clear, else the CPLD is read or write protected
        if status & 0xE3 != 0x01:
            print("The CPLD is read or write protected (status $%02x): its data can not be compared or written" % status)
            return 2
        work = Work(([write_statements] if write_statements else []) + [statements for _, statements in programs])
        if write_statements:
            name = os.path.basename(write)
            work.phase = "write"
            print("Writing %s: erase, program and verify (takes a few minutes; the EF3 does not work meanwhile)" % name)
            sys.stdout.flush()
            started = time.time()
            player = Player(jtag, write=True, stop_on_mismatch=True, work=work)
            last = [-1]

            def progress(done, total):
                if os.environ.get("EF3CPLD_PROGRESS") == "1":
                    return
                percent = done * 100 // total
                if percent // 10 != last[0]:
                    last[0] = percent // 10
                    print("  %d %%" % percent)
                    sys.stdout.flush()
            try:
                player.run(write_statements, progress)
            except Mismatch as e:
                print("%s: %s. The CPLD may be empty now: the EF3 does not start until it is written again. Leave the "
                      "jumpers in the JTAG position and write it again." % (WRITE_FAILED_LINE, e))
                return 1
            print(WRITTEN_LINE + "%s (%d values compared, %.0f s)" % (name, player.compared, time.time() - started))
            if state:
                with open(state, "w") as f:
                    f.write((jtag.firmware or "blank") + "\n")
            print("Identifying it again:")
        work.phase = "check"
        matches = identify(jtag, programs, dump, work)
        if write_statements:
            return 0 if matches == [os.path.basename(write)] or os.path.basename(write) not in dict(programs) else 1
        return 0 if len(matches) == 1 else 1
    finally:
        jtag.close()


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except SvfError as e:
        print("Error: %s" % e)
        sys.exit(3)
