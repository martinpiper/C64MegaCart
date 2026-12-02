"""Where the GUI and PiCartTool are. The GUI works in two layouts, on this computer and on each Pi:

- in the cartridge repository: the GUI is PiCartToolGUI/ of its C64MegaCart submodule (before: gui/ of the repository);
  flash_game.sh, build_picarttool.sh, romdb/, the game scripts in cartridges/ and the Turbo Chameleon tools are in the
  repository; files of the GUI go to local/picartgui/ of that repository
- in its own folder (PiCartToolGUI/) of C64MegaCart (https://github.com/martinpiper/C64MegaCart): PiCartTool/ is next to
  it, flash_game.sh and sim/ are in the GUI folder, files of the GUI go to local/picartgui/ of the GUI folder (local/ is
  in its .gitignore); what only the cartridge repository has (ROM database, game scripts, Turbo Chameleon) is left out

On a Pi the layout comes from the path of PiCartTool: .../C64MegaCart/PiCartTool/PiCartTool is in the cartridge
repository when the folder above C64MegaCart holds flash_game.sh and C64MegaCart/ (probe_command(), asked once after
connecting), otherwise C64MegaCart itself. No Qt in here."""
import os
import posixpath
import shlex
from dataclasses import dataclass
from typing import Dict, Optional

GUI = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GUI_NAME = os.path.basename(GUI)
ROOT = os.path.dirname(GUI)

# The GUI on this computer is in gui/ of the cartridge repository (flash_game.sh and C64MegaCart/ next to it)
_IN_REPOSITORY = os.path.isfile(os.path.join(ROOT, "flash_game.sh")) and os.path.isdir(os.path.join(ROOT, "C64MegaCart"))
# or in PiCartToolGUI/ of the C64MegaCart submodule of the cartridge repository (flash_game.sh above C64MegaCart/)
_IN_SUBMODULE = (os.path.basename(ROOT) == "C64MegaCart" and
                 os.path.isfile(os.path.join(os.path.dirname(ROOT), "flash_game.sh")))
CARTRIDGE = _IN_REPOSITORY or _IN_SUBMODULE

# The cartridge repository, or C64MegaCart when the GUI is in it alone
REPO = os.path.dirname(ROOT) if _IN_SUBMODULE else ROOT
# C64MegaCart on this computer (PiCartTool/ is in it): the submodule, or the folder the GUI is in
SOURCES = os.path.join(REPO, "C64MegaCart") if CARTRIDGE else ROOT
# The programmer simulator (sim/build.sh)
SIM = os.path.join(ROOT if _IN_REPOSITORY else GUI, "sim", "PiCartToolSim")

DEFAULT_PICARTTOOL = ("/home/soenke/git/cartridge/C64MegaCart/PiCartTool/PiCartTool" if CARTRIDGE else
                      "/home/pi/C64MegaCart/PiCartTool/PiCartTool")


@dataclass(frozen=True)
class Place:
    """The layout of one computer: repo is the cartridge repository (cartridge True) or the C64MegaCart clone."""
    repo: str
    cartridge: bool

    def join(self, *parts: str) -> str:
        return posixpath.join(self.repo, *parts)

    def sources(self) -> str:
        """C64MegaCart, with PiCartTool/ in it."""
        return self.join("C64MegaCart") if self.cartridge else self.repo

    def gui(self) -> str:
        if self.cartridge:
            return self.join("gui") if _IN_REPOSITORY else self.join("C64MegaCart", GUI_NAME)
        return self.join(GUI_NAME)

    def flash_game(self) -> str:
        return posixpath.join(self.repo if self.cartridge else self.gui(), "flash_game.sh")

    def local(self) -> str:
        """For files that are not in git (local/ is in .gitignore), so the home folder of the Pi stays clean."""
        return posixpath.join(self.repo if self.cartridge else self.gui(), "local")

    def work(self) -> str:
        """Uploads and output files of the GUI."""
        return posixpath.join(self.local(), "picartgui")

    def patches(self) -> Optional[str]:
        """The patches for C64MegaCart that are not merged yet (only the cartridge repository has them)."""
        return self.join("patches") if self.cartridge else None


LOCAL = Place(REPO.replace("\\", "/"), CARTRIDGE)

# PiCartTool path on a Pi -> it is in the cartridge repository (probe_command() after connecting)
_known: Dict[str, bool] = {}


def _split(picarttool: str):
    """(the C64MegaCart clone, the folder that may be the cartridge repository or None) of a PiCartTool path."""
    path = picarttool.replace("\\", "/").rstrip("/")
    folder = posixpath.dirname(path)
    clone = posixpath.dirname(folder) if posixpath.basename(folder) == "PiCartTool" else folder
    parent = posixpath.dirname(clone) if posixpath.basename(clone) == "C64MegaCart" else None
    return clone or ".", parent


def remote(picarttool: str) -> Place:
    """The layout on a Pi; before probe_command() was answered, the one of this computer."""
    clone, parent = _split(picarttool)
    if parent is not None and _known.get(picarttool.replace("\\", "/"), CARTRIDGE):
        return Place(parent or "/", True)
    return Place(clone, False)


def probe_command(picarttool: str) -> str:
    """Prints "cartridge" when PiCartTool is in the C64MegaCart submodule of a cartridge repository."""
    _, parent = _split(picarttool)
    if parent is None:
        return "true"
    p = shlex.quote(parent or "/")
    return '[ -f %s/flash_game.sh ] && [ -d %s/C64MegaCart ] && echo cartridge || true' % (p, p)


def remember(picarttool: str, output: str):
    _known[picarttool.replace("\\", "/")] = output.strip() == "cartridge"
