# EF3 CPLD over USB-JTAG

`ef3cpld.py` reads the CPLD (Xilinx XC95144XL) of an EasyFlash 3 back over the USB port of the EF3 and finds out
which CPLD firmware it has, or writes a new one. The GUI has both as **EasyFlash 3: CPLD** (CPLD check, Write CPLD
firmware); `ef3cpld.sh` runs it with pyftdi.

The register `$de08` (shown by `PiCartTool --detect`) gives the number the firmware reports. The check over JTAG
compares the real content, so it also tells a modified build with a known number apart. It can only name the
versions whose SVF is here; 0.9.x, 1.0.0 and 1.1.0 are no longer available (skoe.de returns 404), for them only `$de08`
is left.

| `$de08` | Firmware              | SVF here             | Source                                                                    |
| ------- | --------------------- | -------------------- | ------------------------------------------------------------------------- |
| `$a1`   | 0.9.0, 0.9.1 or 0.9.2 | -                    | skoe                                                                      |
| `$40`   | 1.0.0                 | -                    | skoe                                                                      |
| `$48`   | 1.1.0                 | -                    | skoe                                                                      |
| `$49`   | 1.1.1                 | `ef3-cpld-1.1.1.svf` | skoe, https://skoe.de/easyflash/downloads/ (`ef3-cpld-1.1.1.zip`)         |
| `$4a`   | 1.1.2                 | `ef3-cpld-1.1.2.svf` | adrianglz64, https://github.com/adrianglz64/easyflash3-cpld release v1.1.2 |
| `$50`   | 1.2.0                 | `ef3-cpld-1.2.0.svf` | Kim Jørgensen, https://github.com/KimJorgensen/easyflash release EF3-FC3  |
| `$51`   | 1.2.1                 | `ef3-cpld-1.2.1.svf` | Kim Jørgensen, https://github.com/KimJorgensen/easyflash release EF3-FC3+ |
| `$52`   | 1.2.2                 | `ef3-cpld-1.2.2.svf` | adrianglz64, https://github.com/adrianglz64/easyflash3-fc3 release v1.2.2 |

1.1.1 is the last official firmware of skoe. 1.2.0 adds the Final Cartridge III, 1.2.1 also FC3+; they need the EF3
menu 1.3.x (`ef3-menu-init-1.3.x` of the same release). 1.1.2 and 1.2.2 are 1.1.1 and 1.2.1 with 128 KB Super
Snapshot 5 ROMs. The EF3 menu in the flash must fit the firmware, else the C64 shows a black screen after the change
(the button Special starts BASIC, from there EasyProg writes the menu).

The SVF files are those of the zips (in git with LF line endings). Each is erase, program and verify
(`program -e -v`).

## What is sent

- Check (default): of each SVF only IDCODE, the protection check, ISPEN, FVFY with the expected data and CONLD.
  Before an instruction is shifted it must be on a fixed list of reading instructions (ISPEN, ISPENC, FVFY, FVFYI,
  CONLD, USERCODE, IDCODE, BYPASS); FERASE, FBULK, FBLANK, FPGM and FPGMI are left out with the data after them,
  anything else stops the script. The firmware whose verify matches every bit is the one in the CPLD; a CRC32 of the
  data read back is printed as well.
- Write (`--write <version or file>`): first the IDCODE must be the one of an XC95144XL and the SVF must check that
  IDCODE and have a verify part. Then the whole SVF is played (bulk erase, program, verify) and it stops at the first
  value that differs; after it the CPLD is checked as above. While the CPLD is empty or in ISP mode the EF3 does not
  work. A write that failed can be repeated: the JTAG port works with an empty CPLD too.

With `EF3CPLD_PROGRESS=1` in the environment it prints `@progress <write|check> <percent>` for every percent of the
whole run (the GUI shows a progress bar from it and leaves the lines out of the output).

`--list` shows the instructions each file would send, `--fake <version>|blank` runs against a simulated CPLD (the
tests of the GUI use it), `--dump <file>` writes the data read back. `EF3CPLD_FAKE=<file>` in the environment does the
same with the firmware in that file and keeps a write in it: so the GUI runs check, write and check again with the
programmer simulator (with a fake `lsusb` that finds `0403:8738`, as the window test does).

## Hardware

The FT245R of the EF3 (USB `0403:8738`) drives the JTAG pins in bit bang mode when the 4 jumpers connect P2
("USB-JTAG", the FT245R data lines through R50) with P1 ("JTAG"), as in the update guide of skoe
(https://skoe.de/easyflash/ef3update/: "the 4 jumpers in the JTAG/PROG position"). From `Hardware/ef3-kicad` of
https://github.com/KimJorgensen/easyflash (pad positions in `ef3.brd`, nets in `ef3.net`) each jumper connects the
pin of P2 with the pin of P1 next to it:

| P2 pin | FT245R | P1 pin | CPLD |
| ------ | ------ | ------ | ---- |
| 1      | D0     | 3      | TDI  |
| 2      | D1     | 4      | TMS  |
| 3      | D2     | 5      | TCK  |
| 4      | D3     | 6      | TDO  |

In this position the USB transfer of the EF3 does not work; put the jumpers back afterwards. The CPLD gets its power
from the expansion port, so the EF3 must be in a programmer slot that is on (`PiCartTool --run`). Only one EF3 may be
on USB. The cable: mini USB B on the EF3, on a Pi Zero its micro USB port "USB" (a micro-to-mini cable, or an OTG
adapter and a USB A to mini B cable).

## Usage on a Pi

`ef3cpld.sh` makes a virtual environment with pyftdi in `.venv/` next to it at the first run (needs python3-venv and
the internet; it belongs to the user of the folder also under sudo). In the cartridge repository:

```
sudo C64MegaCart/PiCartTool/PiCartTool --run "C64MegaCart/PiCartToolGUI/ef3cpld/ef3cpld.sh" --waitbutton --detect
sudo C64MegaCart/PiCartTool/PiCartTool --run "C64MegaCart/PiCartToolGUI/ef3cpld/ef3cpld.sh --write 1.2.1" --waitbutton --detect
```

At `--waitbutton` the power is off: put the jumpers back, press the button, and `--detect` shows `$de08` again.
Exit codes: 0 identified (or written and identified), 1 no file matches or the write failed, 2 no XC95144XL answers
(jumpers, power) or the CPLD is protected, 3 an error in a file or the arguments.

Status: the check is tested on a real EF3 (2026-12-07, Pi Zero 2 W: IDCODE `$59608093`, firmware 1.2.1 matches in three
runs, 90 to 110 seconds each). The write too: 1.2.1 over 1.2.1, verified,
283 seconds and the check after it.
