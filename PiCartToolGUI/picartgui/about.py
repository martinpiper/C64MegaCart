"""What the Info window shows: the version of the GUI and of PiCartTool. PiCartTool prints its version with --version
since patch 0012 (the C64MegaCart commit, the patches and the commit of this repository, given by
picarttool_version.sh at the build); an older build has none, then the commit of the C64MegaCart submodule and the
patches tell it. No Qt in here."""
import os
import platform
import shlex
import subprocess
from typing import List, Optional

from . import __version__, layout

AUTHOR = "Sönke Raufeisen"
PICARTTOOL_AUTHOR = "Martin Piper"
PICARTTOOL_URL = "https://github.com/martinpiper/C64MegaCart"

# The folder the GUI folder is in: the cartridge repository, or C64MegaCart (layout.py)
REPO = layout.ROOT

# git log format: short hash, date of the commit, subject
_FORMAT = "%h %cs %s"


_GUI = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_version = None


def gui_version() -> str:
    """0.1.<number of commits of gui/> (<last commit>, <its date>), and ", changed" with changes not committed yet.
    Without git (a GUI built alone): only the first two parts."""
    global _version
    if _version is None:
        def git(*args):
            return subprocess.run(["git", "-C", _GUI] + list(args), capture_output=True, text=True,
                                  timeout=10).stdout.strip()
        try:
            count = git("rev-list", "--count", "HEAD", "--", ".")
            last = git("log", "-1", "--format=%h %cs", "--", ".").split()
            changed = git("status", "--porcelain", "--", ".")
            changed = any(not line.startswith("??") for line in changed.splitlines())
            if count.isdigit() and len(last) == 2:
                _version = "%s.%s (%s, %s%s)" % (__version__, count, last[0], last[1], ", changed" if changed else "")
        except Exception:
            pass
        if _version is None:
            _version = __version__
    return _version


def python_and_qt() -> str:
    try:
        import PySide6
        from PySide6.QtCore import qVersion
        qt = "PySide6 %s, Qt %s" % (PySide6.__version__, qVersion())
    except Exception:
        qt = "no Qt"
    return "Python %s, %s, %s" % (platform.python_version(), qt, platform.system())


def _parse(output: str) -> Optional[dict]:
    lines = [line for line in output.splitlines() if line.strip()]
    if not lines or " " not in lines[0]:
        return None
    first = lines[0].split(" ", 2)
    if len(first) < 2 or len(first[1]) != 10:
        return None
    patches = [line for line in lines[1:] if line.endswith(".patch")]
    return {"commit": first[0], "date": first[1], "subject": first[2] if len(first) > 2 else "", "patches": patches}


def command(place: "layout.Place") -> str:
    """The shell command that prints the commit of C64MegaCart and the patch files of the cartridge repository."""
    q = shlex.quote
    text = "git -C %s log -1 --format=%s 2>/dev/null" % (q(place.sources()), q(_FORMAT))
    if place.patches():
        text += "; ls %s 2>/dev/null" % q(place.patches())
    return text


def local_picarttool() -> Optional[dict]:
    """The C64MegaCart commit of this computer's repository, or None (for example without git)."""
    try:
        out = subprocess.run(["git", "-C", layout.SOURCES, "log", "-1", "--format=" + _FORMAT],
                             capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return None
    patches_dir = os.path.join(REPO, "patches")
    patches: List[str] = sorted(p for p in os.listdir(patches_dir) if p.endswith(".patch")) \
        if layout.CARTRIDGE and os.path.isdir(patches_dir) else []
    return _parse(out + "\n" + "\n".join(patches))


def remote_picarttool(conn) -> Optional[dict]:
    """The C64MegaCart commit on a connected Pi (of its PiCartTool path), or None."""
    return _parse(conn.run_shell(command(conn.host.place())))


def describe(info: Optional[dict]) -> str:
    if not info:
        return "unknown"
    text = "C64MegaCart %s (%s)" % (info["commit"], info["date"])
    if info["patches"]:
        text += " + %d patch%s: %s" % (len(info["patches"]), "" if len(info["patches"]) == 1 else "es",
                                       ", ".join(p[:-len(".patch")] for p in info["patches"]))
    return text


def version_command(picarttool: str) -> str:
    """--version of PiCartTool needs no sudo and no access of the cartridges (patch 0012)."""
    return "%s --version 2>&1 | head -3" % shlex.quote(picarttool)


def parse_version(output: str) -> Optional[str]:
    """"C64MegaCart 0c751e7 + patches 0001-0012 (cartridge 1d7d032), built Nov 25 2026 10:51:07" from the output of
    --version, or None for an older PiCartTool (it does not know --version)."""
    for line in output.splitlines():
        if line.startswith("PiCartTool "):
            return line[len("PiCartTool "):].strip()
    return None


def remote_version(conn) -> Optional[str]:
    return parse_version(conn.run_shell(version_command(conn.host.picarttool)))


def help_command(picarttool: str) -> str:
    return "%s --help 2>&1" % shlex.quote(picarttool)


def source_version() -> Optional[str]:
    """What picarttool_version.sh says for the sources of this computer (the version a build here would get)."""
    script = os.path.join(REPO, "picarttool_version.sh")
    if not layout.CARTRIDGE or not os.path.exists(script):
        return None
    try:
        out = subprocess.run(["bash", script], capture_output=True, text=True, timeout=10).stdout.strip()
    except Exception:
        return None
    return out or None
