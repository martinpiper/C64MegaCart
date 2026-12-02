"""The list of Raspberry Pis, saved as JSON in the configuration folder of the user. Passwords are never saved there,
only in the keyring of the system (macOS Keychain, Windows Credential Manager, Secret Service on Linux)."""
import json
import os
import uuid
from dataclasses import asdict, dataclass, field
from typing import List, Optional

from . import layout

KEYRING_SERVICE = "PiCartTool GUI"

DEFAULT_PICARTTOOL = layout.DEFAULT_PICARTTOOL

SSH = "ssh"
LOCAL = "local"   # runs a program on this computer, for example the simulator sim/PiCartToolSim


@dataclass
class Host:
    name: str = "New Pi"
    kind: str = SSH
    hostname: str = ""
    port: int = 22
    username: str = ""
    key_file: str = ""            # empty: the keys of ~/.ssh and the ssh-agent
    use_agent: bool = True
    save_password: bool = False   # the password (or key passphrase) is in the keyring
    auto_connect: bool = False
    picarttool: str = DEFAULT_PICARTTOOL
    use_sudo: bool = True         # PiCartTool needs root for the GPIO
    sudo_password: bool = False   # sudo -S with the login password instead of sudo -n
    environment: str = ""         # local only: NAME=value pairs, for example PICARTSIM_SLOTS=gmod2,ef3
    gpioslow: bool = False        # --gpioslow: D0-D7 and the output byte with single calls (--gpiofast is the default of PiCartTool since patch 0010)
    default: bool = False         # the default Pi: selected and connected when the GUI starts (only one has it)
    detect_on_connect: bool = True     # Detect right after connecting
    identify_on_connect: bool = True   # and then Identify (the ROM in each flash cartridge)
    verify_after_write: bool = True    # read every slot back after Write image and compare it with the image
    id: str = field(default_factory=lambda: uuid.uuid4().hex)

    def label(self) -> str:
        if self.kind == LOCAL:
            return "%s (local)" % self.name
        return "%s (%s)" % (self.name, self.hostname or "?")

    def place(self) -> "layout.Place":
        """The layout on the Pi: the cartridge repository with PiCartTool in <repository>/C64MegaCart/PiCartTool/, or
        C64MegaCart itself (layout.py)."""
        return layout.remote(self.picarttool)

    def repository(self) -> str:
        return self.place().repo


def config_dir() -> str:
    if os.name == "nt":
        base = os.environ.get("APPDATA", os.path.expanduser("~"))
    elif os.uname().sysname == "Darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config"))
    path = os.path.join(base, "picartgui")
    os.makedirs(path, exist_ok=True)
    return path


def hosts_file() -> str:
    return os.path.join(config_dir(), "hosts.json")


def known_hosts_file() -> str:
    """Host keys the user accepted in the GUI (the system ~/.ssh/known_hosts is read as well)."""
    return os.path.join(config_dir(), "known_hosts")


def load(path: Optional[str] = None) -> List[Host]:
    path = path or hosts_file()
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    known = set(Host.__dataclass_fields__)
    return [Host(**{k: v for k, v in item.items() if k in known}) for item in data.get("hosts", [])]


def save(hosts: List[Host], path: Optional[str] = None) -> None:
    path = path or hosts_file()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"hosts": [asdict(h) for h in hosts]}, f, indent=2)
    os.replace(tmp, path)


def set_default(hosts: List[Host], host: Optional[Host]) -> None:
    """Makes host the only default Pi (None: no default)."""
    for x in hosts:
        x.default = x is host


def default_host(hosts: List[Host]) -> Optional[Host]:
    return next((x for x in hosts if x.default), None)


def get_password(host: Host) -> Optional[str]:
    try:
        import keyring
        return keyring.get_password(KEYRING_SERVICE, host.id)
    except Exception:
        return None


def set_password(host: Host, password: Optional[str]) -> Optional[str]:
    """Saves or (with None) deletes the password. Returns an error text when the keyring does not work."""
    try:
        import keyring
        if password:
            keyring.set_password(KEYRING_SERVICE, host.id, password)
        else:
            try:
                keyring.delete_password(KEYRING_SERVICE, host.id)
            except Exception:
                pass
        return None
    except Exception as e:
        return str(e)
