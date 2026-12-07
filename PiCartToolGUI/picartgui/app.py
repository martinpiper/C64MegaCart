"""The main window: a list of Raspberry Pis on the left, a page for each one on the right."""
import collections
import hashlib
import os
import posixpath
import queue
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import QEvent, QObject, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QBrush, QColor, QFont, QIcon, QKeySequence, QPalette, QTextCursor
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QGroupBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMainWindow, QMenu, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea,
                               QSpinBox, QSplitter, QStackedWidget, QTableWidget, QTableWidgetItem, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)

from . import about
from . import batch
from . import crt
from . import detect
from . import ef3image
from . import estimate
from . import health
from . import identify
from . import jobs
from . import layout
from . import chameleon
from . import kungfu
from . import hosts as h
from . import options as o
from . import progress
from . import runner
from . import scripts
from . import services as sv
from . import teensy
from . import ucmenu
from . import verify

APP_NAME = "PiCartTool GUI"
# The folder gui/ of the repository
GUI_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MONO = QFont("Monospace")
MONO.setStyleHint(QFont.TypeWriter)


class Bridge(QObject):
    """Signals from worker threads to the GUI thread."""
    output = Signal(str)
    finished = Signal(int, object)     # exit code, callback data
    connected = Signal(object)         # error or None
    done = Signal(object, object)      # callback, result (an exception or a value)


def in_thread(bridge: Bridge, work: Callable, then: Callable) -> None:
    """Runs work() in a thread, then then(result) in the GUI thread (result is the exception if one was raised)."""
    def body():
        try:
            result = work()
        except Exception as e:  # noqa: BLE001 - shown to the user
            result = e
        bridge.done.emit(then, result)
    threading.Thread(target=body, daemon=True).start()


def connection_error(error: Exception, host: h.Host) -> str:
    """A readable text for the usual reasons a connection fails."""
    import socket
    if isinstance(error, socket.gaierror):
        return "the host name %s is not found (is the Pi on, is the name right?)" % host.hostname
    if isinstance(error, (socket.timeout, TimeoutError)):
        return "%s does not answer (timeout)" % host.hostname
    if isinstance(error, ConnectionRefusedError):
        return "%s refuses the connection on port %d (is SSH on?)" % (host.hostname, host.port)
    if isinstance(error, FileNotFoundError) and host.kind == h.LOCAL:
        return "the program %s does not exist" % host.picarttool
    return str(error) or type(error).__name__


def action_tooltip(action: o.Action) -> str:
    """The tooltip of a function: what it does, its PiCartTool option with the arguments, the warning. Rich text, so a
    long text wraps."""
    import html
    args = " ".join("<%s>" % a.name if not a.optional else "[%s]" % a.name for a in action.args)
    shown = "--run \"%s\"" % action.run.format(*["<%s>" % a.name for a in action.args], repo="<repository>",
                                         gui="<GUI folder>") \
        if action.run else \
        (action.flag + " " + args).strip()
    parts = ["<b>%s</b>" % html.escape(action.label), "<tt>%s</tt>" % html.escape(shown)]
    if action.help:
        parts.append(html.escape(action.help))
    if action.pgm:
        parts.append(html.escape(o.PGM_TEXT))
    if action.rr:
        parts.append(html.escape(o.RR_TEXT))
    if action.teensy:
        parts.append(html.escape(o.TEENSY_TEXT))
    if action.kff:
        parts.append(html.escape(o.KFF_STEPS[action.kff]).replace("\n", "<br>"))
    if action.jtag:
        parts.append(html.escape(o.JTAG_TEXT).replace("\n", "<br>"))
    if action.danger:
        parts.append("⚠ " + html.escape(action.danger))
    parts.append("<i>Double click: into the command</i>")
    return "<qt>%s</qt>" % "<br><br>".join(parts)


def danger_color(widget: QWidget) -> QColor:
    """Red for functions that erase or write, readable on the background: a light red on a dark theme, a dark red on a
    light one."""
    dark = widget.palette().color(QPalette.Base).lightness() < 128
    return QColor("#ff7b72") if dark else QColor("#b00020")


class SlotChooser(QWidget):
    """The programmer slots used, as 5 check boxes: --slots n when they are 1 to n, --slotlist 1,3,5 otherwise (for
    cartridges in a case that do not fit next to each other)."""
    changed = Signal()

    def __init__(self, tooltip: str = ""):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.boxes = []
        for n in range(1, 6):
            box = QCheckBox(str(n))
            box.setToolTip(tooltip)
            box.toggled.connect(self.toggled)
            lay.addWidget(box)
            self.boxes.append(box)
        lay.addStretch(1)
        self.boxes[0].setChecked(True)

    def toggled(self, _on=None):
        # At least one slot
        if not any(b.isChecked() for b in self.boxes):
            self.boxes[0].setChecked(True)
            return
        self.changed.emit()

    def used(self) -> List[int]:
        return [n for n, b in enumerate(self.boxes, 1) if b.isChecked()]

    def setUsed(self, slots) -> None:
        slots = set(slots) or {1}
        for n, b in enumerate(self.boxes, 1):
            b.blockSignals(True)
            b.setChecked(n in slots)
            b.blockSignals(False)
        self.changed.emit()

    def value(self) -> int:
        """The number of slots used."""
        return len(self.used())

    def setValue(self, count: int) -> None:
        """Slots 1 to count."""
        self.setUsed(range(1, max(1, count) + 1))

    def contiguous(self) -> bool:
        used = self.used()
        return used == list(range(1, len(used) + 1))

    def args(self) -> List[str]:
        """For PiCartTool: nothing for slot 1 alone, --slots n, or --slotlist 1,3,5."""
        used = self.used()
        if used == [1]:
            return []
        if self.contiguous():
            return ["--slots", str(len(used))]
        return ["--slotlist", ",".join(str(n) for n in used)]

    def script_args(self) -> List[str]:
        """For flash_game.sh: --slots n or --slotlist 1,3,5."""
        if self.contiguous():
            return ["--slots", str(self.value())]
        return ["--slotlist", ",".join(str(n) for n in self.used())]

    def text(self) -> str:
        used = self.used()
        if len(used) == 1:
            return "slot %d" % used[0]
        if self.contiguous():
            return "slots 1 to %d" % len(used)
        return "slots " + ", ".join(str(n) for n in used)


def compare_text(wanted: bytes, read: bytes) -> str:
    """A read of the cartridge against the image followed by $ff: "OK" or "FAIL, 12 bytes wrong, first at $1f00"."""
    padded = wanted + b"\xff" * max(0, len(read) - len(wanted))
    if len(read) < len(wanted):
        return "FAIL, the read is shorter than the image"
    bad = [i for i in range(len(read)) if read[i] != padded[i]]
    return "OK" if not bad else "FAIL, %d bytes wrong, first at $%x" % (len(bad), bad[0])


# ----------------------------------------------------------------------------------------------------------------------
class HostDialog(QDialog):
    def __init__(self, parent, host: h.Host, panel: Optional["HostPanel"] = None):
        super().__init__(parent)
        self.setWindowTitle("Raspberry Pi")
        self.host = host
        self.panel = panel   # the panel of a Pi that is in the list already (for Services…)
        form = QFormLayout(self)
        self.name = QLineEdit(host.name)
        self.kind = QComboBox()
        self.kind.addItem("SSH (Raspberry Pi)", h.SSH)
        self.kind.addItem("Local program (simulator)", h.LOCAL)
        self.kind.setCurrentIndex(0 if host.kind == h.SSH else 1)
        self.hostname = QLineEdit(host.hostname)
        self.hostname.setPlaceholderText("piper1.fritz.box or 192.168.1.20")
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(host.port)
        self.username = QLineEdit(host.username)
        self.username.setPlaceholderText("empty: from ~/.ssh/config or your user name")
        key_row = QHBoxLayout()
        self.key_file = QLineEdit(host.key_file)
        self.key_file.setPlaceholderText("empty: ssh-agent and the keys in ~/.ssh")
        browse = QPushButton("…")
        browse.clicked.connect(self.browse_key)
        key_row.addWidget(self.key_file)
        key_row.addWidget(browse)
        self.use_agent = QCheckBox("Use the ssh-agent")
        self.use_agent.setChecked(host.use_agent)
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.Password)
        self.password.setPlaceholderText("only if no key works (or the passphrase of the key)")
        if host.save_password and h.get_password(host):
            self.password.setPlaceholderText("saved in the keyring (type a new one to change it)")
        self.save_password = QCheckBox("Save the password in the keyring of the system")
        self.save_password.setChecked(host.save_password)
        self.auto_connect = QCheckBox("Connect when the GUI starts")
        self.auto_connect.setChecked(host.auto_connect)
        self.default = QCheckBox("Default Pi: selected and connected when the GUI starts")
        self.default.setToolTip("Only one Pi is the default, setting it here takes it from the others")
        self.default.setChecked(host.default)
        self.detect_on_connect = QCheckBox("After connecting: Detect")
        self.detect_on_connect.setChecked(host.detect_on_connect)
        self.identify_on_connect = QCheckBox("… and Identify (the ROM in each flash cartridge)")
        self.identify_on_connect.setChecked(host.identify_on_connect)
        self.detect_on_connect.toggled.connect(self.identify_on_connect.setEnabled)
        self.identify_on_connect.setEnabled(host.detect_on_connect)
        self.verify_after_write = QCheckBox("Read every slot back after Write image and compare it")
        self.verify_after_write.setChecked(host.verify_after_write)
        self.gpioslow = QCheckBox("Slow GPIO access (--gpioslow)")
        self.gpioslow.setToolTip("D0-D7 and the output byte with 8 calls of digitalRead()/digitalWrite() each, as "
                                 "before. PiCartTool uses the GPIO registers by default since patch 0010 (--gpiofast: "
                                 "reads about twice as fast); this is only the way back.")
        self.gpioslow.setChecked(host.gpioslow)
        path_row = QHBoxLayout()
        self.picarttool = QLineEdit(host.picarttool)
        self.picarttool_browse = QPushButton("…")
        self.picarttool_browse.clicked.connect(self.browse_program)
        path_row.addWidget(self.picarttool)
        path_row.addWidget(self.picarttool_browse)
        self.use_sudo = QCheckBox("Run PiCartTool with sudo (needed for the GPIO)")
        self.use_sudo.setChecked(host.use_sudo)
        self.sudo_password = QCheckBox("sudo asks for the password (sudo -S with the login password)")
        self.sudo_password.setChecked(host.sudo_password)
        self.environment = QLineEdit(host.environment)
        self.environment.setPlaceholderText("PICARTSIM_SLOTS=gmod2,megabyter,ef3,empty,empty PICARTSIM_BUTTON=1")

        form.addRow("Name", self.name)
        form.addRow("Connection", self.kind)
        form.addRow("Host name", self.hostname)
        form.addRow("Port", self.port)
        form.addRow("User", self.username)
        form.addRow("Key file", key_row)
        form.addRow("", self.use_agent)
        form.addRow("Password", self.password)
        form.addRow("", self.save_password)
        form.addRow("", self.auto_connect)
        form.addRow("", self.default)
        form.addRow("", self.detect_on_connect)
        form.addRow("", self.identify_on_connect)
        form.addRow("", self.verify_after_write)
        form.addRow("PiCartTool", path_row)
        form.addRow("", self.use_sudo)
        form.addRow("", self.sudo_password)
        form.addRow("", self.gpioslow)
        form.addRow("Environment", self.environment)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.test_button = buttons.addButton("Test connection", QDialogButtonBox.ActionRole)
        self.test_button.clicked.connect(self.test_connection)
        self.services_button = buttons.addButton("Services…", QDialogButtonBox.ActionRole)
        self.services_button.clicked.connect(self.services)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self.bridge = Bridge()
        self.bridge.done.connect(lambda then, result: then(result))
        self.kind.currentIndexChanged.connect(self.update_enabled)
        self.update_enabled()

    def services(self):
        """The services and timers of this Pi (ServicesDialog), over the connection of its panel."""
        if self.panel is None or not self.panel.connected():
            QMessageBox.information(self, APP_NAME, "Connect to the Pi first (Connect in its panel), then Services….")
            return
        ServicesDialog(self.panel, self).exec()

    def update_enabled(self):
        ssh = self.kind.currentData() == h.SSH
        connected = self.panel is not None and self.panel.connected() and self.panel.host.kind == h.SSH
        self.services_button.setEnabled(ssh and connected)
        self.services_button.setToolTip("The services and timers of the Pi: switch them on or off (SSH and the network "
                                        "stay on)" if connected else "Connect to the Pi first")
        for w in (self.hostname, self.port, self.username, self.key_file, self.use_agent, self.password,
                  self.save_password, self.use_sudo, self.sudo_password):
            w.setEnabled(ssh)
        self.environment.setEnabled(not ssh)
        self.picarttool_browse.setEnabled(not ssh)

    def browse_key(self):
        path, _ = QFileDialog.getOpenFileName(self, "SSH key", os.path.expanduser("~/.ssh"))
        if path:
            self.key_file.setText(path)

    def browse_program(self):
        path, _ = QFileDialog.getOpenFileName(self, "Program")
        if path:
            self.picarttool.setText(path)

    def fill(self, x: h.Host) -> None:
        """Writes the fields into x, without the password."""
        x.name = self.name.text().strip() or "Pi"
        x.kind = self.kind.currentData()
        x.hostname = self.hostname.text().strip()
        x.port = self.port.value()
        x.username = self.username.text().strip()
        x.key_file = self.key_file.text().strip()
        x.use_agent = self.use_agent.isChecked()
        x.auto_connect = self.auto_connect.isChecked()
        x.picarttool = self.picarttool.text().strip() or h.DEFAULT_PICARTTOOL
        x.use_sudo = self.use_sudo.isChecked()
        x.sudo_password = self.sudo_password.isChecked()
        x.environment = self.environment.text().strip()
        x.save_password = self.save_password.isChecked()
        x.gpioslow = self.gpioslow.isChecked()
        x.default = self.default.isChecked()
        x.detect_on_connect = self.detect_on_connect.isChecked()
        x.verify_after_write = self.verify_after_write.isChecked()
        x.identify_on_connect = self.identify_on_connect.isChecked()

    def apply(self) -> Optional[str]:
        """Writes the fields into the host. Returns an error of the keyring or None."""
        x = self.host
        self.fill(x)
        if not x.save_password:
            return h.set_password(x, None)
        if self.password.text():
            return h.set_password(x, self.password.text())
        return None

    def typed_password(self) -> str:
        return self.password.text()

    def test_connection(self):
        """Connects with the fields as they are now (nothing is saved), then shows the checks of runner.self_test()."""
        host = h.Host(**dict(self.host.__dict__))
        self.fill(host)
        password = self.password.text() or (h.get_password(self.host) if self.host.save_password else None)
        conn = runner.make_connection(host, password)
        self.test_button.setEnabled(False)
        self.test_button.setText("Testing…")

        def work():
            conn.connect()
            try:
                return runner.self_test(conn)
            finally:
                conn.close()

        def done(result):
            self.test_button.setEnabled(True)
            self.test_button.setText("Test connection")
            if isinstance(result, runner.UnknownHostKey):
                answer = QMessageBox.question(
                    self, APP_NAME, "%s is not known yet.\n\n%s key fingerprint:\n%s\n\nTrust it and test again?"
                    % (result.hostname, result.key_type, result.fingerprint))
                if answer == QMessageBox.Yes:
                    runner.SshConnection.accept_key(result)
                    self.test_connection()
                return
            if isinstance(result, runner.NeedPassword):
                QMessageBox.warning(self, APP_NAME, "Login failed: %s\n\nNo key works%s. Enter the password (or the "
                                    "passphrase of the key) and test again." % (result, " and the password is wrong"
                                                                                 if password else ""))
                return
            if isinstance(result, Exception):
                QMessageBox.warning(self, APP_NAME, "No connection: %s" % connection_error(result, host))
                return
            marks = {True: "✔", False: "✘", None: "•"}
            text = "\n".join("%s  %s" % (marks[ok], line) for ok, line in result)
            if all(ok is not False for ok, _ in result):
                QMessageBox.information(self, APP_NAME, "Connection test passed.\n\n" + text)
            else:
                QMessageBox.warning(self, APP_NAME, "Connection test found problems.\n\n" + text)

        in_thread(self.bridge, work, done)


# ----------------------------------------------------------------------------------------------------------------------
class AddDialog(QDialog):
    """Name, source and type of a dump that goes into the ROM database."""

    def __init__(self, parent, text: str, cart_type: Optional[str], default_source: str):
        super().__init__(parent)
        self.setWindowTitle("Add to the ROM database")
        form = QFormLayout(self)
        note = QLabel(text)
        note.setWordWrap(True)
        form.addRow(note)
        self.name = QLineEdit()
        self.name.setPlaceholderText("for example: steel_ranger2_v1.1 (the file name in detect/)")
        self.source = QLineEdit(default_source)
        self.cart = QComboBox()
        for key in identify.IDENTIFY_TYPES:
            self.cart.addItem(o.TYPE_NAMES[key], key)
        if cart_type in identify.IDENTIFY_TYPES:
            self.cart.setCurrentIndex(identify.IDENTIFY_TYPES.index(cart_type))
        self.cart.setEnabled(cart_type is None)
        form.addRow("Name", self.name)
        form.addRow("Source", self.source)
        form.addRow("Cartridge", self.cart)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self.setMinimumWidth(520)


def add_to_database(parent, panel: Optional["HostPanel"], local: str, cart_type: Optional[str], text: str) -> None:
    """Asks for name and source and puts the dump into the database (identify.add_dump)."""
    dlg = AddDialog(parent, text, cart_type, "own dump, %s" % time.strftime("%Y-%m-%d"))
    if dlg.exec() != QDialog.Accepted:
        return
    try:
        target = identify.add_dump(local, dlg.cart.currentData(), dlg.name.text(), dlg.source.text())
    except ValueError as e:
        QMessageBox.warning(parent, APP_NAME, "Not added: %s" % e)
        return
    relative = os.path.relpath(target, about.REPO)
    message = ("Added as %s (without the erased banks at its end), roms.tsv built again.\n\nIn git: %s, "
               "romdb/sources.tsv and romdb/roms.tsv. Commit them to keep the ROM." % (relative, relative))
    if panel is not None:
        panel.log("ROM database: added %s\n" % relative)
    QMessageBox.information(parent, APP_NAME, message)


# ----------------------------------------------------------------------------------------------------------------------
class MassDialog(QDialog):
    """Mass flashing: the same game on several Pis at once, each programmer round after round with its button
    (flash_game.sh), with an overview of all of them."""
    COLUMNS = ("Use", "Pi", "PiCartTool", "Status", "Round", "Right", "Wrong", "Slots of this round", "Last round")
    STATE_COLORS = {batch.WAITING: "#d4a72c", batch.CHECKING: "#d4a72c", batch.ERASING: "#2f81f7",
                    batch.WRITING: "#2f81f7", batch.VERIFYING: "#2f81f7", batch.DONE: "#2da44e",
                    batch.WRONG: "#cf222e", batch.ERROR: "#cf222e"}

    def __init__(self, window: "MainWindow"):
        super().__init__(window)
        self.window = window
        self.setWindowTitle("Mass flashing")
        self.resize(1100, 520)
        self.programmers: Dict[str, batch.Programmer] = {}
        self.active: Dict[str, bool] = {}
        self.versions: Dict[str, str] = {}
        lay = QVBoxLayout(self)

        game = QGroupBox("Game")
        gl = QFormLayout(game)
        self.script = QComboBox()
        for sub in ("cartridges/megabyter", "cartridges/gmod2") if layout.CARTRIDGE else ():
            folder = os.path.join(about.REPO, sub)
            for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
                if name.endswith(".sh"):
                    self.script.addItem("%s/%s" % (sub, name), "%s/%s" % (sub, name))
        self.mode = QComboBox()
        if self.script.count():     # the game scripts of the cartridge repository
            self.mode.addItem("Game script of the repository on each Pi", "script")
        self.mode.addItem("Image from this computer (uploaded to each Pi)", "image")
        self.mode.currentIndexChanged.connect(self.mode_changed)
        gl.addRow("Write", self.mode)
        index = self.script.findData("cartridges/megabyter/steel_ranger2.sh")
        if index >= 0:
            self.script.setCurrentIndex(index)
        gl.addRow("Script", self.script)
        self.cart = QComboBox()
        self.cart.addItem("Megabyter", "megabyter")
        self.cart.addItem("Gmod2", "gmod2")
        self.cart.currentIndexChanged.connect(self.mode_changed)
        gl.addRow("Cartridge", self.cart)
        self.image = self.file_row(gl, "Image (.faf, .bin)")
        self.eeprom = self.file_row(gl, "EEPROM (.fae, Gmod2)")
        options = QHBoxLayout()
        self.slots = SlotChooser("The programmer slots used on every Pi (with gaps: --slotlist 1,3,5)")
        self.slots.setValue(5)
        self.verify = QCheckBox("Read every slot back after writing")
        self.verify.setChecked(True)
        self.erase_if_needed = QCheckBox("New Megabyters: no erase when all are empty")
        self.erase_if_needed.setToolTip("flash_game.sh --eraseifneeded: reads every slot first (3.4 s for 5 Megabyters) "
                                        "and leaves the erase (6 s) out when all of them are empty. Only for new "
                                        "cartridges: a flash whose erase was interrupted can read empty and still not "
                                        "be erased properly. The Gmod2 does not need it, its EEPROM is written while "
                                        "the flash erases.")
        options.addWidget(QLabel("Slots used"))
        options.addWidget(self.slots)
        options.addWidget(self.verify)
        options.addWidget(self.erase_if_needed)
        options.addStretch(1)
        gl.addRow(options)
        # Production log and notifications
        log_row = QHBoxLayout()
        self.log_file = QLineEdit(os.path.join(h.config_dir(), "production.csv"))
        self.log_file.setToolTip("Each round adds a line per slot: date and time, Pi, round, slot, game, result, seconds")
        pick = QPushButton("…")
        pick.clicked.connect(lambda: self.log_file.setText(
            QFileDialog.getSaveFileName(self, "Production log", self.log_file.text(), "CSV (*.csv)")[0]
            or self.log_file.text()))
        self.log_on = QCheckBox("Production log")
        self.log_on.setChecked(True)
        log_row.addWidget(self.log_on)
        log_row.addWidget(self.log_file, 1)
        log_row.addWidget(pick)
        gl.addRow(log_row)
        self.notify_on = QCheckBox("Sound and desktop message when a programmer waits for its button, is done or has "
                                   "an error")
        self.notify_on.setChecked(True)
        gl.addRow(self.notify_on)
        self.button_mode = QComboBox()
        self.button_mode.setToolTip("Each programmer its own button: every Pi runs its rounds on its own.\n"
                                    "One button for all: change all cartridges, press the button of that Pi (or Next "
                                    "round), and every Pi does one round; then all wait for it again.")
        gl.addRow("Button", self.button_mode)
        self.game = ""
        self.launch: Dict[str, tuple] = {}     # host id -> (program, arguments) of flash_game.sh
        self.shared: Optional[dict] = None     # one button for all: master, round, running, next, stopping
        lay.addWidget(game)

        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        for i, width in enumerate((40, 180, 170, 330, 55, 55, 55, 160)):
            self.table.setColumnWidth(i, width)
        lay.addWidget(self.table, 1)
        self.total = QLabel()
        self.total.setStyleSheet("font-weight: bold")
        lay.addWidget(self.total)
        buttons = QHBoxLayout()
        for label, slot in (("Connect all", self.connect_all), ("Check", self.check), ("Update all", self.update_all),
                            ("Start all", self.start_all), ("Next round", self.next_round), ("Stop all", self.stop_all)):
            b = QPushButton(label)
            b.clicked.connect(slot)
            buttons.addWidget(b)
            setattr(self, label.lower().replace(" ", "_") + "_button", b)
        buttons.addStretch(1)
        close = QPushButton("Close")
        close.clicked.connect(self.hide)
        buttons.addWidget(close)
        lay.addLayout(buttons)

        self.bridge = Bridge()
        self.bridge.done.connect(lambda then, result: then(result))
        self.fed = set()
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()
        self.fill_rows()
        self.mode_changed()

    def file_row(self, form: QFormLayout, label: str) -> QLineEdit:
        row = QHBoxLayout()
        field = QLineEdit()
        pick = QPushButton("…")
        pick.clicked.connect(lambda: field.setText(QFileDialog.getOpenFileName(self, label)[0] or field.text()))
        row.addWidget(field, 1)
        row.addWidget(pick)
        form.addRow(label, row)
        return field

    def mode_changed(self):
        script = self.mode.currentData() == "script"
        self.script.setEnabled(script)
        self.cart.setEnabled(not script)
        self.image.setEnabled(not script)
        self.eeprom.setEnabled(not script and self.cart.currentData() == "gmod2")

    # --- the Pis ---------------------------------------------------------------------------------------------------
    def panels(self) -> List["HostPanel"]:
        return [self.window.panels[h.id] for h in self.window.hosts]

    def fill_rows(self):
        self.table.setRowCount(len(self.window.hosts))
        for row, panel in enumerate(self.panels()):
            hid = panel.host.id
            if hid not in self.programmers:
                self.programmers[hid] = batch.Programmer(panel.host.label())
            if hid not in self.fed:
                # The output of the Pi goes into its row as well
                panel.bridge.output.connect(lambda text, hid=hid: self.output(hid, text))
                self.fed.add(hid)
            use = QTableWidgetItem()
            use.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            use.setCheckState(Qt.Checked if panel.host.kind == h.SSH or len(self.window.hosts) == 1 else Qt.Unchecked)
            self.table.setItem(row, 0, use)
            for col in range(1, len(self.COLUMNS)):
                self.table.setItem(row, col, QTableWidgetItem(""))
        current = self.button_mode.currentData()
        self.button_mode.clear()
        self.button_mode.addItem("Each programmer its own button", "own")
        for panel in self.panels():
            self.button_mode.addItem("One button for all: the button of %s" % panel.host.name, panel.host.id)
        index = self.button_mode.findData(current)
        self.button_mode.setCurrentIndex(max(0, index))
        self.refresh()

    def selected(self) -> List["HostPanel"]:
        out = []
        for row, panel in enumerate(self.panels()):
            item = self.table.item(row, 0)
            if item is not None and item.checkState() == Qt.Checked:
                out.append(panel)
        return out

    def output(self, hid: str, text: str):
        if not self.active.get(hid):
            return
        p = self.programmers[hid]
        before_rounds, before_state = p.rounds_done, p.state
        if p.feed(text):
            if p.rounds_done > before_rounds:
                self.log_round(p)
            if p.state != before_state:
                self.state_changed(p)
            self.refresh()

    def log_round(self, p: "batch.Programmer"):
        """A line per slot of the round that just ended, in the production log (CSV)."""
        if not self.log_on.isChecked() or not self.log_file.text().strip():
            return
        import csv
        path = self.log_file.text().strip()
        new = not os.path.exists(path)
        try:
            with open(path, "a", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                if new:
                    w.writerow(["time", "pi", "round", "slot", "game", "result", "round seconds"])
                stamp = time.strftime("%Y-%m-%d %H:%M:%S")
                seconds = "%.1f" % p.last_round if p.last_round else ""
                results = p.results or {n: "written, not read back" for n in p.slots_used}
                for slot, result in sorted(results.items()):
                    w.writerow([stamp, p.name, p.round, slot, self.game, result, seconds])
        except OSError as e:
            self.total.setText("The production log can not be written: %s" % e)

    def state_changed(self, p: "batch.Programmer"):
        """A sound and a desktop message when a programmer needs someone."""
        if not self.notify_on.isChecked():
            return
        if self.shared is not None and p.state in (batch.WAITING, batch.DONE):
            return   # one button for all: one message for all of them (wait_button)
        if p.state == batch.WAITING:
            notify("%s: put the cartridges in" % p.name, "Round %d: then press the button" % p.round)
        elif p.state == batch.DONE:
            notify("%s: round %d done" % (p.name, p.round), "Take the cartridges out (%d right, %d wrong so far)"
                   % (p.good, p.bad))
        elif p.state in (batch.ERROR, batch.WRONG):
            notify("%s: %s" % (p.name, p.state), p.message or p.status_text(), urgent=True)

    @staticmethod
    def place(panel: "HostPanel") -> layout.Place:
        """The layout on the Pi; for the simulator (a program on this computer) the one of the GUI."""
        return layout.LOCAL if panel.host.kind == h.LOCAL else panel.place()

    # --- buttons ---------------------------------------------------------------------------------------------------
    def connect_all(self):
        for panel in self.selected():
            if not panel.connected():
                panel.connect()

    def check(self):
        """The PiCartTool version of each Pi (the same everywhere?) and whether the script is there."""
        for panel in self.selected():
            if not panel.connected():
                self.versions[panel.host.id] = "not connected"
                continue
            conn, place, hid = panel.conn, self.place(panel), panel.host.id
            script = place.join(self.script.currentData() or "") if self.mode.currentData() == "script" \
                else place.flash_game()

            def work(conn=conn, place=place, script=script):
                info = about._parse(conn.run_shell(about.command(place)))
                there = conn.run_shell("[ -f %s ] && echo yes" % shlex.quote(script)).strip() == "yes"
                return about.describe(info), there, script

            def done(result, hid=hid):
                if isinstance(result, Exception):
                    self.versions[hid] = "error: %s" % result
                else:
                    version, there, script = result
                    self.versions[hid] = version if there else "%s; %s is missing" % (version, script)
                self.refresh()
                values = {v.split(";")[0] for v in self.versions.values() if not v.startswith(("error", "not"))}
                if len(values) > 1:
                    self.total.setText("The Pis have different PiCartTool versions: " + " | ".join(sorted(values)))

            in_thread(self.bridge, work, done)

    def update_all(self):
        """Update Pi on every selected Pi (git pull and build), then Check again."""
        panels = [p for p in self.selected() if p.connected() and not p.running and p.host.kind == h.SSH]
        if not panels:
            QMessageBox.information(self, APP_NAME, "No connected Pi over SSH is selected.")
            return
        if QMessageBox.question(self, APP_NAME, "git pull and build PiCartTool on %s?"
                                % ", ".join(p.host.name for p in panels)) != QMessageBox.Yes:
            return
        left = [len(panels)]

        def one_done(_code):
            left[0] -= 1
            if left[0] == 0:
                self.check()

        for panel in panels:
            self.versions[panel.host.id] = "updating…"
            panel.update_pi(ask=False, then=one_done)
        self.refresh()

    def start_all(self):
        panels = [p for p in self.selected() if p.connected() and not p.running]
        if not panels:
            QMessageBox.information(self, APP_NAME, "No connected Pi is selected (Connect all first).")
            return
        args = self.slots.script_args() + ([] if self.verify.isChecked() else ["--noverify"]) + \
            (["--eraseifneeded"] if self.erase_if_needed.isChecked() else [])
        if self.mode.currentData() == "script":
            if not self.script.currentData():
                return
            what = self.script.currentData()
        else:
            image, eeprom = self.image.text().strip(), self.eeprom.text().strip()
            gmod2 = self.cart.currentData() == "gmod2"
            if not os.path.isfile(image) or (gmod2 and not os.path.isfile(eeprom)):
                QMessageBox.warning(self, APP_NAME, "Choose the image%s on this computer." % (" and the EEPROM" if gmod2
                                                                                              else ""))
                return
            what = os.path.basename(image)
        self.game = what
        master = self.button_mode.currentData()
        if master != "own" and master not in [p.host.id for p in panels]:
            QMessageBox.warning(self, APP_NAME, "The Pi of the button is not selected or not connected.")
            return
        how = "each round with the button of each programmer" if master == "own" else \
            "all of them one round after each press of the button of %s (or Next round)" % \
            self.window.panels[master].host.name
        if QMessageBox.question(self, APP_NAME, "Erase and write %s on %s (%s each), %s?"
                                % (what, ", ".join(p.host.name for p in panels), self.slots.text(), how)) \
                != QMessageBox.Yes:
            return
        self.launch = {}
        self.shared = None
        waiting = set(p.host.id for p in panels)

        def ready(panel, program, program_args):
            hid = panel.host.id
            self.launch[hid] = (program, program_args)
            waiting.discard(hid)
            if master == "own":
                panel.run([], program=program, program_args=program_args)
            elif not waiting:
                self.shared_start(master)

        for panel in panels:
            hid, place = panel.host.id, self.place(panel)
            self.programmers[hid] = batch.Programmer(panel.host.label())
            self.active[hid] = True
            if self.mode.currentData() == "script":
                ready(panel, place.join(self.script.currentData()), args)
                continue
            files = [image] + ([eeprom] if gmod2 else [])
            conn = panel.conn

            def upload(conn=conn, panel=panel, files=files):
                """The same image on every Pi: a file of the same content is used as it is, another one overwritten."""
                remote = []
                for f in files:
                    target = posixpath.join(panel.workdir, os.path.basename(f))
                    with open(f, "rb") as fp:
                        mine = hashlib.sha1(fp.read()).hexdigest()
                    there = conn.file_sha1(target)
                    if there != mine:
                        conn.upload(f, target)
                    panel.bridge.output.emit("%s: %s\n" % (target, "the same file is there already" if there == mine else
                                                            "overwritten" if there else "uploaded"))
                    remote.append(target)
                return remote

            def uploaded(result, panel=panel, place=place):
                if isinstance(result, Exception):
                    self.programmers[panel.host.id].state = batch.ERROR
                    self.programmers[panel.host.id].message = "upload failed: %s" % result
                    waiting.discard(panel.host.id)
                    self.active[panel.host.id] = False
                    self.refresh()
                    if master != "own" and not waiting and self.launch:
                        self.shared_start(master)
                    return
                ready(panel, place.flash_game(), [self.cart.currentData()] + result + args)

            in_thread(self.bridge, upload, uploaded)
        self.refresh()

    # --- one button for all -------------------------------------------------------------------------------------------
    def shared_start(self, master: str):
        if master not in self.launch:
            QMessageBox.warning(self, APP_NAME, "The Pi of the button could not be started.")
            return
        self.shared = {"master": master, "round": 1, "running": set(), "next": False, "stopping": False}
        self.wait_button()

    def wait_button(self):
        """All wait for the button of the master Pi (PiCartTool --waitbutton there), or for Next round."""
        s = self.shared
        master = self.window.panels[s["master"]]
        s["waiting"] = True
        for hid in self.launch:
            p = self.programmers[hid]
            p.state, p.results, p.bank = batch.WAITING, {}, -1
            p.message = ""
        self.refresh()
        if self.notify_on.isChecked():
            notify("Round %d: change the cartridges" % s["round"],
                   "Then press the button of %s (or Next round)" % master.host.name)
        master.run([Step(None, [], [], raw=["--waitbutton"])], plain=True, then=self.button_pressed)

    def button_pressed(self, code: int, _output: str):
        s = self.shared
        if s is None or s["stopping"]:
            return
        s["waiting"] = False
        if code != 0 and not s["next"]:
            # The wait ended otherwise (Stop on the page of the Pi): the shared rounds end
            self.stop_all()
            return
        s["next"] = False
        self.start_round()

    def next_round(self):
        """Starts the round as the button of the master Pi would."""
        s = self.shared
        if s is None or not s.get("waiting"):
            return
        master = self.window.panels[s["master"]]
        if master.running:
            s["next"] = True
            master.stop()

    def start_round(self):
        s = self.shared
        n = s["round"]
        s["running"] = set(self.launch)
        for hid, (program, args) in self.launch.items():
            panel = self.window.panels[hid]
            panel.run([], program=program, program_args=args + ["--round", "--roundno", str(n)],
                      then=lambda code, _out, hid=hid: self.round_done(hid, code))
        self.refresh()

    def round_done(self, hid: str, code: int):
        s = self.shared
        if s is None:
            return
        s["running"].discard(hid)
        p = self.programmers[hid]
        if code not in (0, 1, 2) and p.state not in (batch.ERROR, batch.WRONG):
            p.state, p.message = batch.ERROR, "the round ended with exit code %d" % code
        if s["running"]:
            self.refresh()
            return
        if s["stopping"]:
            return
        s["round"] += 1
        self.wait_button()

    def stop_all(self):
        if self.shared is not None:
            self.shared["stopping"] = True
        for panel in self.panels():
            if self.active.get(panel.host.id) and panel.running:
                panel.stop()
        if self.shared is not None:
            for hid in self.launch:
                self.programmers[hid].state = batch.STOPPED
                self.active[hid] = False
            self.shared = None
            self.refresh()

    # --- the overview ----------------------------------------------------------------------------------------------
    def refresh(self):
        if self.table.rowCount() != len(self.window.hosts):
            self.fill_rows()
            return
        for row, panel in enumerate(self.panels()):
            hid = panel.host.id
            p = self.programmers[hid]
            between_rounds = self.shared is not None and hid in self.launch
            if self.active.get(hid) and not panel.running and not between_rounds and p.state not in (batch.IDLE,):
                if p.state not in (batch.STOPPED,):
                    p.state = batch.STOPPED if p.state != batch.ERROR else p.state
                    self.active[hid] = False
            connected = panel.connected()
            status = p.status_text() if (self.active.get(hid) or p.state != batch.IDLE) else \
                ("connected" if connected else "not connected")
            if self.shared is not None and hid in self.launch and p.state == batch.WAITING:
                status = "waiting for the button of %s (or Next round)" % \
                    self.window.panels[self.shared["master"]].host.name
            if self.active.get(hid) and p.state == batch.WRITING and p.round_started is not None:
                status += ", %d s" % (time.monotonic() - p.round_started)
            values = [panel.host.label(), self.versions.get(hid, ""), status, str(p.round or ""), str(p.good),
                      str(p.bad), p.results_text(), estimate.duration(p.last_round) if p.last_round else ""]
            color = self.STATE_COLORS.get(p.state)
            for col, value in enumerate(values, start=1):
                item = self.table.item(row, col)
                if item.text() != value:
                    item.setText(value)
                item.setBackground(QBrush(QColor(color + "55")) if color else QBrush())
        if not self.total.text().startswith("The Pis have different"):
            self.total.setText("Total: " + batch.totals(list(self.programmers.values())))


def notify(title: str, text: str, urgent: bool = False) -> None:
    """A sound and a desktop message (notify-send on Linux, otherwise only the sound)."""
    QApplication.beep()
    import shutil
    import subprocess
    if shutil.which("notify-send"):
        try:
            subprocess.Popen(["notify-send", "-a", APP_NAME, "-u", "critical" if urgent else "normal", title, text],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass


# ----------------------------------------------------------------------------------------------------------------------
class SlotDialog(QDialog):
    """Details of a programmer slot: the cartridge, its ROM, the last write; Read and compare reads the whole flash and
    names it with the ROM database, for "partly known" with the bytes that differ in each bank."""

    def __init__(self, panel: "HostPanel", n: int):
        super().__init__(panel)
        self.panel, self.n = panel, n
        self.setWindowTitle("Programmer slot %d" % n)
        self.resize(900, 620)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        cart = panel.cart_types.get(n)
        rom = panel.slot_roms.get(n)
        status = panel.slot_status.get(n)
        for label, value in (("Cartridge", o.TYPE_NAMES.get(cart, "not detected yet") if cart else "not detected yet"),
                             ("Detected as", panel.descriptions.get(n, "")),
                             ("ROM (Identify)", rom.text if rom else "not identified yet"),
                             ("Last write", status[0] if status else ""),
                             ("Used", "yes" if n in panel.slots.used() else "no")):
            v = QLabel(value)
            v.setWordWrap(True)
            v.setTextInteractionFlags(Qt.TextSelectableByMouse)
            form.addRow(label, v)
        lay.addLayout(form)
        self.read_button = QPushButton("Read the whole cartridge and compare it with the ROM database")
        self.read_button.clicked.connect(self.read_and_compare)
        self.read_button.setEnabled(cart in identify.IDENTIFY_TYPES and panel.connected() and not panel.running
                                    and identify.available())
        lay.addWidget(self.read_button)
        self.answer = QLabel()
        self.answer.setWordWrap(True)
        self.answer.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self.answer)
        split = QSplitter(Qt.Horizontal)
        self.banks = QListWidget()
        self.banks.currentItemChanged.connect(self.show_bank)
        self.hex = QPlainTextEdit()
        self.hex.setReadOnly(True)
        self.hex.setFont(MONO)
        self.hex.setLineWrapMode(QPlainTextEdit.NoWrap)
        split.addWidget(self.banks)
        split.addWidget(self.hex)
        split.setSizes([160, 740])
        lay.addWidget(split, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self.dump = b""
        self.places = {}
        self.image_data = b""

    def read_and_compare(self):
        panel, n = self.panel, self.n
        cart = panel.cart_types.get(n)
        banks = identify.full_banks(cart, panel.descriptions.get(n, ""))
        remote = posixpath.join(panel.workdir, "slot%d_details.bin" % n)
        tokens = panel.gpio_tokens() + o.PRESETS[cart].split() + \
            ["--activeslot", str(n - 1), identify.read_flag(cart), str(banks), remote]
        self.read_button.setEnabled(False)
        self.answer.setText("Reading %d banks of slot %d…" % (banks, n))
        conn = panel.conn

        def ran(code, _output):
            if code != 0:
                self.answer.setText("The read failed, see the output.")
                return

            def fetch():
                local = os.path.join(tempfile.mkdtemp(prefix="picartgui-"), "slot%d.bin" % n)
                conn.download(remote, local)
                if cart == o.ROMCART:
                    identify.strip_mirror(local)
                return local

            in_thread(panel.bridge, fetch, self.compare)

        panel.run([Step(None, [], [], raw=tokens)], plain=True, then=ran)

    def compare(self, local):
        if isinstance(local, Exception):
            self.answer.setText("Download failed: %s" % local)
            return
        with open(local, "rb") as f:
            self.dump = f.read()
        r = identify._romdb()
        results = identify.database().match(r.load(local))
        self.answer.setText("\n".join([results[0].text] + ["or " + x.text for x in results[1:]]))
        self.banks.clear()
        first = results[0]
        if first.verdict in ("partly known", "part of") and first.entry is not None:
            path = identify.find_image(first.entry.sha1)
            if path is None:
                self.hex.setPlainText("The image of %s is not in this repository." % first.entry.names[0])
                return
            self.places, self.image_data = identify.bank_places(path)
            for label in first.missing:
                if label in self.places:
                    item = QListWidgetItem("bank %s" % label)
                    item.setData(Qt.UserRole, label)
                    self.banks.addItem(item)
            self.hex.setPlainText("Image: %s\nChoose a bank on the left for the bytes that differ." % path)
            if self.banks.count():
                self.banks.setCurrentRow(0)
        else:
            self.hex.setPlainText("" if first.verdict != "known" else "The dump is the known ROM, nothing differs.")

    def show_bank(self, item, _previous=None):
        if item is None:
            return
        label = item.data(Qt.UserRole)
        offset, size = self.places[label]
        theirs = self.image_data[offset:offset + size]
        ours = self.dump[offset:offset + size]
        diff = sum(1 for a, b in zip(theirs, ours) if a != b) + abs(len(theirs) - len(ours))
        self.hex.setPlainText("Bank %s at $%x of the ROM data: %d bytes differ\n\n%s"
                              % (label, offset, diff, identify.hex_diff(theirs, ours, 0)))


# ----------------------------------------------------------------------------------------------------------------------
def describe_image(data: bytes) -> List[str]:
    """Lines about a CRT file or a raw image: the header, the chips, the banks."""
    r = identify._romdb() if identify.available() else None
    lines = []
    if data[:16] in (b"C64 CARTRIDGE   ", b"C128 CARTRIDGE  "):
        hardware = int.from_bytes(data[0x16:0x18], "big")
        name = r.CRT_TYPES.get(hardware, "?") if r else "?"
        title = data[0x20:0x40].split(b"\0")[0].decode("latin-1").strip()
        lines.append("CRT file (%s), hardware type %d: %s" % (data[:16].decode().strip().split()[0], hardware, name))
        lines.append("Title: \"%s\", version %d.%d, EXROM %d, GAME %d" % (title, data[0x14], data[0x15], data[0x18],
                                                                       data[0x19]))
        pos = int.from_bytes(data[0x10:0x14], "big")
        chips, banks, loads, types, total = 0, set(), collections.Counter(), collections.Counter(), 0
        while pos + 16 <= len(data) and data[pos:pos + 4] == b"CHIP":
            length = int.from_bytes(data[pos + 4:pos + 8], "big")
            if length < 16:
                break
            types[{0: "ROM", 1: "RAM", 2: "flash", 3: "EEPROM"}.get(int.from_bytes(data[pos + 8:pos + 10], "big"), "?")] += 1
            banks.add(int.from_bytes(data[pos + 10:pos + 12], "big"))
            loads["$%04x" % int.from_bytes(data[pos + 12:pos + 14], "big")] += 1
            total += int.from_bytes(data[pos + 14:pos + 16], "big")
            chips += 1
            pos += length
        lines.append("%d chips (%s), banks %s, at %s, %s of ROM data" % (
            chips, ", ".join("%d %s" % (n, k) for k, n in types.items()),
            "%d to %d" % (min(banks), max(banks)) if banks else "-",
            ", ".join("%s %d×" % (k, n) for k, n in sorted(loads.items())), estimate_size(total)))
    else:
        lines.append("Raw image: %s, %d banks of 8 KB%s" % (estimate_size(len(data)), (len(data) + 8191) // 8192,
                                                           " (2 bytes more: maybe a start address)"
                                                           if len(data) % 8192 == 2 else ""))
        lines += identify.kernal_lines(data)
    lines.append("SHA-1 of the file: %s" % hashlib.sha1(data).hexdigest())
    return lines


def estimate_size(n: int) -> str:
    return "%d KB" % (n // 1024) if n % 1024 == 0 else "%d bytes" % n


class CrtInfoDialog(QDialog):
    """A CRT file or raw image of this computer: its header and chips, what the ROM database says, and converting it
    (CRT -> raw .bin; raw -> CRT of a Gmod2 or Megabyter)."""

    def __init__(self, parent, path: str):
        super().__init__(parent)
        self.path = path
        with open(path, "rb") as f:
            self.data = f.read()
        self.is_crt = self.data[:16] in (b"C64 CARTRIDGE   ", b"C128 CARTRIDGE  ")
        self.setWindowTitle("CRT info: %s" % os.path.basename(path))
        self.resize(760, 360)
        lay = QVBoxLayout(self)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setFont(MONO)
        lines = [os.path.basename(path)] + describe_image(self.data)
        answer = identify.identify(path) if identify.available() else None
        if answer:
            lines.append("ROM database: " + "\n    ".join(answer.lines))
        check = identify.crt_check(path) if self.is_crt else None
        if check:
            lines.append(check)
        self.text.setPlainText("\n".join(lines))
        lay.addWidget(self.text, 1)
        row = QHBoxLayout()
        if self.is_crt:
            b = QPushButton("Save as raw .bin…")
            b.clicked.connect(self.save_raw)
        else:
            b = QPushButton("Save as CRT (Gmod2 or Megabyter)…")
            b.clicked.connect(self.save_crt)
        row.addWidget(b)
        row.addStretch(1)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        row.addWidget(close)
        lay.addLayout(row)

    def save_raw(self):
        """A Gmod2 or Megabyter CRT gets its banks at their places (crt.to_raw), any other the chips one after the other."""
        hardware = int.from_bytes(self.data[0x16:0x18], "big")
        kinds = {v: k for k, v in crt.HARDWARE.items()}
        try:
            raw = crt.to_raw(self.data, kinds[hardware]) if hardware in kinds else crt.chips(self.data)
        except ValueError as e:
            QMessageBox.warning(self, APP_NAME, str(e))
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save as raw", os.path.splitext(self.path)[0] + ".bin",
                                              "Raw image (*.bin)")
        if path:
            with open(path, "wb") as f:
                f.write(raw)
            self.text.appendPlainText("Saved %s (%s)" % (path, estimate_size(len(raw))))

    def save_crt(self):
        names = [o.TYPE_NAMES[o.GMOD2], o.TYPE_NAMES[o.MEGABYTER]]
        choice, ok = QInputDialog.getItem(self, APP_NAME, "CRT for which cartridge?", names, 0, False)
        if not ok:
            return
        kind = o.GMOD2 if choice == names[0] else o.MEGABYTER
        if len(self.data) > crt.BANKS[kind] * crt.BANK:
            QMessageBox.warning(self, APP_NAME, "The image is bigger than the flash of the %s." % choice)
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save as CRT", os.path.splitext(self.path)[0] + ".crt", "CRT (*.crt)")
        if path:
            data = crt.from_raw(self.data, kind, os.path.splitext(os.path.basename(self.path))[0])
            with open(path, "wb") as f:
                f.write(data)
            self.text.appendPlainText("Saved %s (CRT of a %s)" % (path, choice))


class CompareDialog(QDialog):
    """Two files of this computer side by side: equal or not, the 8 KB banks that differ, and the bytes of a bank."""

    def __init__(self, parent, first: str = "", second: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Compare two files")
        self.resize(940, 640)
        lay = QVBoxLayout(self)
        self.fields = []
        for label in ("First file", "Second file"):
            row = QHBoxLayout()
            field = QLineEdit()
            pick = QPushButton("…")
            pick.clicked.connect(lambda _c=False, field=field: self.pick(field))
            row.addWidget(QLabel(label))
            row.addWidget(field, 1)
            row.addWidget(pick)
            lay.addLayout(row)
            self.fields.append(field)
        self.fields[0].setText(first)
        self.fields[1].setText(second)
        go = QPushButton("Compare")
        go.clicked.connect(self.compare)
        lay.addWidget(go)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self.summary)
        split = QSplitter(Qt.Horizontal)
        self.banks = QListWidget()
        self.banks.currentItemChanged.connect(self.show_bank)
        self.hex = QPlainTextEdit()
        self.hex.setReadOnly(True)
        self.hex.setFont(MONO)
        self.hex.setLineWrapMode(QPlainTextEdit.NoWrap)
        split.addWidget(self.banks)
        split.addWidget(self.hex)
        split.setSizes([180, 760])
        lay.addWidget(split, 1)
        self.a = self.b = b""
        if first and second:
            self.compare()

    def pick(self, field):
        path, _ = QFileDialog.getOpenFileName(self, "File", field.text(), "Images (*.bin *.crt *.faf *.rom);;All files (*)")
        if path:
            field.setText(path)

    def compare(self):
        """The ROM data are compared (a CRT file without its header and chip headers), bank by bank at their places."""
        paths = [f.text().strip() for f in self.fields]
        try:
            raw = []
            for p in paths:
                with open(p, "rb") as f:
                    raw.append(f.read())
        except OSError as e:
            self.summary.setText(str(e))
            return
        self.a, self.b = (crt.chips(x) if x[:16] in (b"C64 CARTRIDGE   ", b"C128 CARTRIDGE  ") else x for x in raw)
        size = max(len(self.a), len(self.b))
        differ = []
        for offset in range(0, size, 8192):
            x, y = self.a[offset:offset + 8192], self.b[offset:offset + 8192]
            if x != y:
                n = sum(1 for i, j in zip(x, y) if i != j) + abs(len(x) - len(y))
                differ.append((offset, n))
        self.banks.clear()
        for offset, n in differ:
            item = QListWidgetItem("bank %d: %d bytes" % (offset // 8192, n))
            item.setData(Qt.UserRole, offset)
            self.banks.addItem(item)
        if not differ:
            self.summary.setText("The same ROM data (%s)." % estimate_size(len(self.a)))
            self.hex.setPlainText("")
        else:
            self.summary.setText("%d of %d banks of 8 KB differ, %d bytes in all (%s and %s)." % (
                len(differ), (size + 8191) // 8192, sum(n for _, n in differ), estimate_size(len(self.a)),
                estimate_size(len(self.b))))
            self.banks.setCurrentRow(0)

    def show_bank(self, item, _previous=None):
        if item is None:
            return
        offset = item.data(Qt.UserRole)
        self.hex.setPlainText(identify.hex_diff(self.a[offset:offset + 8192], self.b[offset:offset + 8192], 0)
                              .replace(" image ", " first ").replace("      dump  ", "      second"))


# ----------------------------------------------------------------------------------------------------------------------
EF3_PARTS = ef3image.PARTS
# The PiCartTool options of each part: write, name, erase, read
EF3_FLAGS = {"slot": ("--writeef3slot", "--ef3slotname", "--eraseef3slot", "--readef3slot"),
             "KERNAL": ("--writeef3kernal", "--ef3kernalname", "--eraseef3kernal", "--readef3kernal"),
             "freezer": ("--writeef3freezer", "--ef3freezername", "--eraseef3freezer", "--readef3freezer")}
_EF3_LINE = re.compile(r"^EF3 (slot|KERNAL|freezer) (\d+): (.*?)( \(empty\))?$")


def parse_ef3dir(output: str) -> Dict[tuple, tuple]:
    """(part, number) -> (name, empty) from the output of --ef3dir."""
    out = {}
    for line in output.replace("\r", "").split("\n"):
        m = _EF3_LINE.match(line.strip())
        if m:
            out[(m.group(1), int(m.group(2)))] = (m.group(3), bool(m.group(4)))
    return out


class EF3Dialog(QDialog):
    """The EasyFlash 3 menu: the names of slots 1 to 7, KERNAL 1 to 8 and the freezers, and for the selected line:
    write a file (also by dropping it on the line), rename, erase, read.

    Of the cartridge (panel, no path): in the selected programmer slot with --ef3dir and the EF3 options of PiCartTool.
    Of an image file (path, from --readef3 or Backup and edit): the changes are made in the image on this computer
    (ef3image.py, the same bytes as PiCartTool writes), then Save, Save as or Write to the EF3 (--writeef3, which
    skips the unchanged sectors)."""

    def __init__(self, parent, panel: Optional["HostPanel"] = None, path: Optional[str] = None):
        super().__init__(parent)
        self.panel = panel
        self.path = path
        self.image: Optional[ef3image.EF3Image] = None
        if path:
            self.image = ef3image.EF3Image.load(path)
        self.resize(980, 680)
        lay = QVBoxLayout(self)
        self.table = QTableWidget(len(EF3_PARTS), 4)
        self.table.setHorizontalHeaderLabels(["Part", "Name in the menu", "State", "ROM database"])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.table.setColumnWidth(0, 90)
        self.table.setColumnWidth(1, 170)
        self.table.setColumnWidth(2, 230)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.setToolTip("Drop a .crt (slot) or .bin (KERNAL, freezer) on a line to write it there; "
                              "a double click renames")
        for row, (part, n) in enumerate(EF3_PARTS):
            self.table.setItem(row, 0, QTableWidgetItem("%s %d" % (part, n)))
            self.table.setItem(row, 1, QTableWidgetItem("…"))
            self.table.setItem(row, 2, QTableWidgetItem(""))
            self.table.setItem(row, 3, QTableWidgetItem(""))
        self.table.itemDoubleClicked.connect(lambda _item: self.rename())
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.context_menu)
        self.table.viewport().setAcceptDrops(True)
        self.table.viewport().installEventFilter(self)
        lay.addWidget(self.table, 1)
        hint = QLabel("Select a line, then <b>Replace with file…</b> (or drop a .crt or .bin on the line): the old "
                      "content is erased and the file written in its place; for a CRT the name in the menu can be "
                      "taken from it. Right click or double click (rename) also work.")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        buttons = QHBoxLayout()
        line = [("Replace with file…", self.write_file), ("Rename…", self.rename), ("Erase…", self.erase),
                ("Read to this computer…" if self.image is None else "Save part as…", self.read)]
        line += [("Reload", self.load), ("Identify KERNALs and freezers", self.identify_parts),
                 ("Backup and edit…", self.backup)] if self.image is None else []
        self.buttons: Dict[str, QPushButton] = {}
        for label, slot in line:
            b = QPushButton(label)
            b.clicked.connect(slot)
            buttons.addWidget(b)
            self.buttons[label] = b
        buttons.addStretch(1)
        lay.addLayout(buttons)
        if self.image is not None:
            second = QHBoxLayout()
            for label, slot, tip in (
                    ("Save", self.save, "Saves the image into its file"),
                    ("Save as…", self.save_as, "Saves the image into another file"),
                    ("Write to the EF3…", self.write_to_ef3,
                     "Uploads the image and writes it with --writeef3 into the EF3 in the selected programmer slot of "
                     "the selected Pi: slots 1 to 7, KERNALs, freezers and the menu directory, not the EF3 menu and "
                     "EasyProg; unchanged sectors are skipped")):
                b = QPushButton(label)
                b.setToolTip(tip)
                b.clicked.connect(slot)
                second.addWidget(b)
                self.buttons[label] = b
            second.addStretch(1)
            lay.addLayout(second)
        close = QPushButton("Close")
        close.clicked.connect(self.close)
        bottom = QHBoxLayout()
        open_button = QPushButton("Open image file…")
        open_button.setToolTip("Opens another EF3 image (a backup of --readef3)" +
                               (" in this window" if self.image is not None else " in a window of its own"))
        open_button.clicked.connect(lambda: self.open_other())
        bottom.addWidget(open_button)
        self.status = QLabel()
        self.status.setWordWrap(True)
        bottom.addWidget(self.status, 1)
        bottom.addWidget(close)
        lay.addLayout(bottom)
        self.names: Dict[tuple, tuple] = {}
        self.update_title()
        self.load()

    def context_menu(self, pos):
        row = self.table.rowAt(pos.y())
        if row < 0:
            return
        self.table.selectRow(row)
        menu = QMenu(self)
        for label, slot in (("Replace with file…", self.write_file), ("Rename…", self.rename), ("Erase…", self.erase),
                            ("Read to this computer…" if self.image is None else "Save part as…", self.read)):
            menu.addAction(label, lambda slot=slot: slot())
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def update_title(self):
        if self.image is None:
            self.setWindowTitle("EasyFlash 3 menu (%s, programmer slot %d)"
                                % (self.panel.host.label(), self.panel.active.currentIndex() + 1))
        else:
            self.setWindowTitle("EasyFlash 3 image %s%s" % (os.path.basename(self.path), " *" if self.image.modified else ""))

    # --- reading the menu ----------------------------------------------------------------------------------------------
    def load(self):
        if self.image is not None:
            self.show_names(self.image.names())
            return
        if self.panel.running:
            # Also right after an action: its run ends just after its then()
            self.status.setText("Waiting for PiCartTool…")
            QTimer.singleShot(300, lambda: self.isVisible() and self.load())
            return
        self.status.setText("Reading the EF3 menu…")
        self.panel.run([Step(o.find_action("--ef3dir"), [], [])], then=self.loaded)

    def loaded(self, code: int, output: str):
        names = parse_ef3dir(output)
        if code != 0 or not names:
            self.status.setText("The EF3 menu could not be read, see the output.")
            return
        self.show_names(names)

    def show_names(self, names: Dict[tuple, tuple]):
        self.names = names
        for row, key in enumerate(EF3_PARTS):
            name, empty = names.get(key, ("–", False))
            self.table.item(row, 1).setText(name)
            if key not in names:
                state = "not in this EF3 menu (older than 1.3.0)"
            elif key[0] == "slot":
                state = "empty" if empty else "used"
            elif self.image is not None:
                empty = self.image.is_empty(key)
                data = self.image.part_data(key)
                state = "empty" if empty else "%d KB" % (len(data) // 1024)
                if key[0] == "KERNAL" and not empty:
                    # Its colours (the name is in the column ROM database)
                    colours = identify.kernal_colours(data)
                    if colours is not None and colours != EF3_KERNAL_COLOURS:
                        state += "; ⚠ " + identify.colours_text(colours)
                        empty = None
            else:
                state = ""
            item = QTableWidgetItem(state)
            if empty is None:
                item.setForeground(QBrush(QColor("#d4a017")))
                item.setToolTip("Not the colours of the other KERNALs (%s)" % identify.colours_text(EF3_KERNAL_COLOURS))
            elif state:
                item.setForeground(QBrush(QColor("gray" if empty or key not in names else "#2da44e")))
            self.table.setItem(row, 2, item)
            if self.image is not None:
                if key in names and not self.image.is_empty(key):
                    data = self.image.slot_crt(key[1]) if key[0] == "slot" else self.image.part_data(key)
                    self.show_answer(row, *identify.part_answer(data))
                else:
                    self.show_answer(row, "", "")
        text = "%d slots used, %d empty" % (sum(1 for k, v in names.items() if k[0] == "slot" and not v[1]),
                                            sum(1 for k, v in names.items() if k[0] == "slot" and v[1]))
        if self.image is not None and self.image.modified:
            text += "; changed, not saved yet"
        self.status.setText(text)
        self.update_title()

    def show_answer(self, row: int, kind: str, text: str):
        """The column ROM database of a line: green known, yellow partly known or named by the KERNAL checksum, grey
        unknown."""
        item = QTableWidgetItem(text)
        colour = {"known": "#2da44e", "partly": "#d4a017", "checksum": "#d4a017", "backup": "gray",
                  "unknown": "gray"}.get(kind)
        if colour:
            item.setForeground(QBrush(QColor(colour)))
        item.setToolTip({"known": "The same ROM is in the database (romdb/roms*.tsv)",
                         "partly": "Some banks are those of a ROM of the database",
                         "checksum": "Named by the KERNAL checksum of worldofjani.com (24 bits: a hint, not a proof)",
                         "backup": "Only known from the EF3 backups of this repository (cartridges/easyflash3/), from no other source",
                         "unknown": "Not in the database"}.get(kind, ""))
        self.table.setItem(row, 3, item)

    def identify_parts(self):
        """The cartridge: reads KERNAL 1 to 8 and the freezers (--readef3kernal/--readef3freezer, one PiCartTool run,
        a few seconds) and names them with the ROM database. The slots are not read (1 MB each)."""
        if self.panel.running or not identify.available():
            return
        parts = [k for k in EF3_PARTS if k[0] != "slot" and k in self.names]
        folder = posixpath.join(self.panel.workdir, "ef3_identify")
        remote = {k: posixpath.join(folder, "%s%d.bin" % (k[0].lower(), k[1])) for k in parts}
        conn = self.panel.conn
        steps = [Step(o.find_action(EF3_FLAGS[k[0]][3]), [str(k[1]), remote[k]], [False, False]) for k in parts]
        self.status.setText("Reading the KERNALs and freezers…")

        def read(code, _out):
            self.status.setText("Fetching them…")
            in_thread(self.panel.bridge, fetch, fetched)

        def fetch():
            local = tempfile.mkdtemp(prefix="picartgui-ef3-")
            out = {}
            for k in parts:
                target = os.path.join(local, os.path.basename(remote[k]))
                try:
                    conn.download(remote[k], target)
                    with open(target, "rb") as f:
                        out[k] = f.read()
                except (OSError, IOError, Exception):   # an empty KERNAL or freezer gives no file
                    out[k] = b""
            conn.run_shell("rm -rf %s" % shlex.quote(folder))
            return out

        def fetched(result):
            if isinstance(result, Exception):
                self.status.setText("Fetching failed: %s" % result)
                return
            known = 0
            for k, data in result.items():
                row = EF3_PARTS.index(k)
                kind, text = identify.part_answer(data) if data.strip(b"\xff") else ("", "")
                self.show_answer(row, kind, text or ("empty" if not data.strip(b"\xff") else ""))
                known += kind in ("known", "checksum")
                colours = identify.kernal_colours(data) if k[0] == "KERNAL" and len(data) == 0x2000 else None
                if colours is not None and colours != EF3_KERNAL_COLOURS:
                    item = self.table.item(row, 2)
                    item.setText("⚠ " + identify.colours_text(colours))
                    item.setForeground(QBrush(QColor("#d4a017")))
            self.status.setText("%d of %d KERNALs and freezers named by the ROM database." % (known, len(result)))

        conn_mkdir = "mkdir -p %s" % shlex.quote(folder)
        in_thread(self.panel.bridge, lambda: conn.run_shell(conn_mkdir),
                  lambda _r: self.panel.run(steps, then=read))

    def selected(self) -> Optional[tuple]:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            QMessageBox.information(self, APP_NAME, "Select a line first.")
            return None
        key = EF3_PARTS[rows[0].row()]
        if self.names and key not in self.names:
            QMessageBox.information(self, APP_NAME, "%s %d is not in this EF3 menu (it is older than 1.3.0)." % key)
            return None
        return key

    def run(self, flag: str, values: List[str], downloads: Optional[List[bool]] = None):
        action = o.find_action(flag)
        self.panel.run([Step(action, values, downloads or [False] * len(values))],
                       then=lambda code, _out: self.load())

    def run_when_free(self, flag: str, values: List[str]):
        if self.panel.running:
            QTimer.singleShot(300, lambda: self.run_when_free(flag, values))
        else:
            self.run(flag, values)

    def change(self, work: Callable) -> bool:
        """A change of the image; an error is shown."""
        try:
            work()
        except (ef3image.EF3Error, OSError) as e:
            QMessageBox.warning(self, APP_NAME, str(e))
            return False
        self.load()
        return True

    # --- the functions of a line -----------------------------------------------------------------------------------------
    def write_file(self, local: Optional[str] = None, key: Optional[tuple] = None):
        key = key or self.selected()
        if key is None:
            return
        if not local:
            filters = "EasyFlash CRT (*.crt);;Raw (*.bin);;All files (*)" if key[0] == "slot" else \
                "Binary (*.bin *.rom);;All files (*)"
            local, _ = QFileDialog.getOpenFileName(self, "File for %s %d" % key, "", filters)
            if not local:
                return
        head = b""
        if key[0] == "slot":
            with open(local, "rb") as f:
                head = f.read(0x40)
            if head[:16] == b"C64 CARTRIDGE   " and int.from_bytes(head[0x16:0x18], "big") != 32:
                QMessageBox.warning(self, APP_NAME, "%s is no EasyFlash CRT file (hardware type %d)."
                                    % (os.path.basename(local), int.from_bytes(head[0x16:0x18], "big")))
                return
        # The name of a CRT file for the menu (writing a slot does not change its name there)
        menu_name = ef3image.crt_name(head)
        if key[0] == "KERNAL":
            local = self.kernal_in_colours(local)
            if local is None:
                return

        def ask_name() -> bool:
            old = self.names.get(key, ("", False))[0]
            return bool(menu_name) and menu_name != old and QMessageBox.question(
                self, APP_NAME, "Also set the name of %s %d in the menu from \"%s\" to \"%s\"?"
                % (key[0], key[1], old, menu_name)) == QMessageBox.Yes

        if self.image is not None:
            with open(local, "rb") as f:
                data = f.read()
            if self.change(lambda: self.image.put(key, data, os.path.basename(local))) and ask_name():
                self.change(lambda: self.image.set_name(key, ef3_menu_name(menu_name)))
            return
        conn, remote = self.panel.conn, posixpath.join(self.panel.workdir, "ef3_" + os.path.basename(local))
        self.status.setText("Uploading %s…" % os.path.basename(local))

        def uploaded(result):
            if isinstance(result, Exception):
                QMessageBox.warning(self, APP_NAME, "Upload failed: %s" % result)
                return
            self.panel.run([Step(o.find_action(EF3_FLAGS[key[0]][0]), [str(key[1]), remote], [False, False])],
                           then=lambda code, _out: written(code))

        def written(code):
            if code == 0 and ask_name():
                QTimer.singleShot(300, lambda: self.run_when_free(EF3_FLAGS[key[0]][1],
                                                                  [str(key[1]), ef3_menu_name(menu_name)]))
            else:
                self.load()

        in_thread(self.panel.bridge, lambda: conn.upload(local, remote), uploaded)

    def kernal_in_colours(self, local: str) -> Optional[str]:
        """A KERNAL file with other colours than EF3_KERNAL_COLOURS: asks to change them; the file to write (a copy
        with the colours changed, or the file itself), or None to cancel."""
        with open(local, "rb") as f:
            data = f.read()
        colours = identify.kernal_colours(data)
        if colours is None or colours == EF3_KERNAL_COLOURS:
            return local
        answer = QMessageBox.question(
            self, APP_NAME, "%s sets %s.\n\nThe other KERNALs have %s. Change the colours of the copy that is "
            "written (the file stays as it is)?" % (os.path.basename(local), identify.colours_text(colours),
                                                     identify.colours_text(EF3_KERNAL_COLOURS)),
            QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel)
        if answer == QMessageBox.Cancel:
            return None
        if answer == QMessageBox.No:
            return local
        copy = os.path.join(tempfile.mkdtemp(prefix="picartgui-kernal-"), os.path.basename(local))
        with open(copy, "wb") as f:
            f.write(identify.set_kernal_colours(data, EF3_KERNAL_COLOURS))
        return copy

    def rename(self):
        key = self.selected()
        if key is None:
            return
        name, ok = QInputDialog.getText(self, APP_NAME, "Name of %s %d (1 to 16 characters):" % key,
                                        text=self.names.get(key, ("", False))[0])
        if not ok or not name.strip():
            return
        name = ef3_menu_name(name.strip())
        if self.image is not None:
            self.change(lambda: self.image.set_name(key, name))
        else:
            self.run(EF3_FLAGS[key[0]][1], [str(key[1]), name])

    def erase(self):
        key = self.selected()
        if key is None:
            return
        if self.image is not None:
            if QMessageBox.question(self, APP_NAME, "Erase %s %d \"%s\" in the image (its name gets \"%s\")?" % (
                    key[0], key[1], self.names.get(key, ("", False))[0],
                    ef3image.default_name(ef3image.directory_index(key)))) == QMessageBox.Yes:
                self.change(lambda: self.image.erase(key))
            return
        self.run(EF3_FLAGS[key[0]][2], [str(key[1])])

    def part_file_name(self, key: tuple) -> str:
        ending = ".crt" if key[0] == "slot" else ".bin"
        name = re.sub(r"[^A-Za-z0-9._+-]+", "_", self.names.get(key, ("", False))[0]).strip("_") or "%s%d" % key
        return "%s%d_%s%s" % (key[0].lower(), key[1], name.lower(), ending)

    def read(self):
        key = self.selected()
        if key is None:
            return
        if self.image is None:
            self.run(EF3_FLAGS[key[0]][3], [str(key[1]), self.part_file_name(key)], [False, True])
            return
        if self.image.is_empty(key):
            QMessageBox.information(self, APP_NAME, "%s %d is empty." % key)
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save %s %d as" % key, os.path.join(
            os.path.dirname(self.path), self.part_file_name(key)),
            "EasyFlash CRT (*.crt)" if key[0] == "slot" else "Binary (*.bin)")
        if path:
            data = self.image.slot_crt(key[1]) if key[0] == "slot" else self.image.part_data(key)
            with open(path, "wb") as f:
                f.write(data)
            self.status.setText("%s: %d bytes" % (os.path.basename(path), len(data)))

    # --- the cartridge: a backup to edit -------------------------------------------------------------------------------
    def backup(self):
        """--readef3 (8 MB, a few minutes) into a file of this computer, then the editor of that file."""
        if self.panel.running:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Backup of the EF3", "ef3_%s.bin" % time.strftime("%Y%m%d-%H%M"),
                                              "EF3 image (*.bin)")
        if not path:
            return
        remote = posixpath.join(self.panel.workdir, "ef3_backup.bin")
        conn = self.panel.conn

        def read(code, _out):
            if code != 0:
                self.status.setText("The EF3 could not be read, see the output.")
                return
            self.status.setText("Fetching the backup…")
            in_thread(self.panel.bridge, lambda: conn.download(remote, path), fetched)

        def fetched(result):
            if isinstance(result, Exception):
                QMessageBox.warning(self, APP_NAME, "Download failed: %s" % result)
                return
            self.status.setText("Backup saved: %s" % path)
            try:
                EF3Dialog(self.parent(), path=path).show()
            except (ef3image.EF3Error, OSError) as e:
                QMessageBox.warning(self, APP_NAME, "%s: %s" % (os.path.basename(path), e))

        self.status.setText("Reading the whole EF3 (8 MB)…")
        self.panel.run([Step(o.find_action("--readef3"), [remote], [False])], then=read)

    # --- the image: save, write ----------------------------------------------------------------------------------------
    def write_image(self) -> bool:
        try:
            self.image.save(self.path)
        except OSError as e:
            QMessageBox.warning(self, APP_NAME, "Save failed: %s" % e)
            return False
        self.load()
        self.status.setText("Saved: %s" % self.path)
        return True

    def save(self) -> bool:
        # A backup of a cartridge in cartridges/easyflash3/ of the repository: overwriting it is asked first (git keeps the old one, and
        # the tests of the simulator use cartridges/easyflash3/slot_1/ef3.bin)
        backups = os.path.join(about.REPO, "cartridges", "easyflash3") + os.sep
        if os.path.abspath(self.path).startswith(backups):
            box = QMessageBox(self)
            box.setWindowTitle(APP_NAME)
            box.setIcon(QMessageBox.Question)
            box.setText("%s is a backup of a cartridge in cartridges/easyflash3/ of the repository." %
                        os.path.relpath(self.path, about.REPO))
            box.setInformativeText("Overwrite it with the changes, or save them into another file? (git still has the "
                                   "old backup until the change is committed.)")
            overwrite = box.addButton("Overwrite", QMessageBox.AcceptRole)
            other = box.addButton("Save as…", QMessageBox.AcceptRole)
            box.addButton(QMessageBox.Cancel)
            box.exec()
            if box.clickedButton() is other:
                return self.save_as()
            if box.clickedButton() is not overwrite:
                return False
        return self.write_image()

    def save_as(self) -> bool:
        path, _ = QFileDialog.getSaveFileName(self, "Save the EF3 image as", self.path, "EF3 image (*.bin)")
        if not path:
            return False
        self.path = path
        if os.path.abspath(path).startswith(os.path.join(about.REPO, "cartridges", "easyflash3") + os.sep):
            return self.save()
        return self.write_image()

    def target_panel(self) -> Optional["HostPanel"]:
        window = self.parent()
        while window is not None and not isinstance(window, MainWindow):
            window = window.parent()
        panel = window.current_panel() if window is not None else None
        if panel is None or not panel.connected():
            QMessageBox.information(self, APP_NAME, "Select and connect the Pi with the EF3 first.")
            return None
        n = panel.active.currentIndex() + 1
        if panel.cart_types.get(n) not in (o.EF3, None):
            QMessageBox.information(self, APP_NAME, "Programmer slot %d of %s holds no EasyFlash 3 (Detect first, "
                                    "then select its slot)." % (n, panel.host.label()))
            return None
        if panel.running:
            QMessageBox.information(self, APP_NAME, "PiCartTool runs on %s." % panel.host.label())
            return None
        return panel

    def write_to_ef3(self):
        panel = self.target_panel()
        if panel is None:
            return
        local = os.path.join(tempfile.mkdtemp(prefix="picartgui-ef3-"), os.path.basename(self.path))
        with open(local, "wb") as f:
            f.write(self.image.data)
        remote = posixpath.join(panel.workdir, "ef3_write.bin")
        self.status.setText("Uploading the image to %s…" % panel.host.label())
        conn = panel.conn

        def uploaded(result):
            os.remove(local)
            if isinstance(result, Exception):
                QMessageBox.warning(self, APP_NAME, "Upload failed: %s" % result)
                return
            panel.run([Step(o.find_action("--writeef3"), [remote], [False])], then=lambda code, _out: written(code))

        def written(code):
            self.status.setText("Written to the EF3 of %s, programmer slot %d." % (
                panel.host.label(), panel.active.currentIndex() + 1) if code == 0 else
                "Writing to the EF3 failed, see the output of %s." % panel.host.label())

        in_thread(panel.bridge, lambda: conn.upload(local, remote), uploaded)

    def ask_to_save(self) -> bool:
        """A changed image: Save, Discard or Cancel; False when cancelled."""
        if self.image is None or not self.image.modified:
            return True
        answer = QMessageBox.question(self, APP_NAME, "The image %s is changed. Save it?" % os.path.basename(self.path),
                                      QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
        return answer == QMessageBox.Discard or (answer == QMessageBox.Save and self.save())

    def open_other(self, path: Optional[str] = None) -> bool:
        """Another image: in this window for an image, in a new one for the cartridge."""
        if self.image is None:
            return open_ef3_image(self.parent(), path) is not None
        if not self.ask_to_save():
            return False
        if not path:
            path, _ = QFileDialog.getOpenFileName(self, "EasyFlash 3 image (of --readef3)", os.path.dirname(self.path),
                                                  "EF3 image (*.bin);;All files (*)")
            if not path:
                return False
        try:
            image = ef3image.EF3Image.load(path)
        except (ef3image.EF3Error, OSError) as e:
            QMessageBox.warning(self, APP_NAME, "%s: %s" % (os.path.basename(path), e))
            return False
        self.image, self.path = image, path
        self.table.clearSelection()
        self.load()
        return True

    def closeEvent(self, event):
        if not self.ask_to_save():
            event.ignore()
            return
        super().closeEvent(event)

    # --- dropping a file on a line ------------------------------------------------------------------------------------
    def eventFilter(self, watched, event):
        if watched is self.table.viewport():
            if event.type() in (QEvent.DragEnter, QEvent.DragMove) and event.mimeData().hasUrls():
                event.acceptProposedAction()
                return True
            if event.type() == QEvent.Drop and event.mimeData().hasUrls():
                row = self.table.rowAt(int(event.position().y()))
                files = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
                if 0 <= row < len(EF3_PARTS) and files:
                    self.table.selectRow(row)
                    self.write_file(files[0], EF3_PARTS[row])
                event.acceptProposedAction()
                return True
        return super().eventFilter(watched, event)


# The colours of all KERNALs in the EasyFlash 3s of this repository: border and background black, the cursor yellow
EF3_KERNAL_COLOURS = (7, 0, 0)   # cursor, border, background


def ef3_menu_name(name: str) -> str:
    """A name the EF3 menu takes: at most 16 characters, without umlauts and other characters out of ASCII."""
    name = name.replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("Ä", "Ae").replace("Ö", "Oe") \
        .replace("Ü", "Ue").replace("ß", "ss")
    return "".join(c if 0x20 <= ord(c) <= 0x7e else "_" for c in name)[:16] or "?"


def open_ef3_image(parent, path: Optional[str] = None):
    """Tools → EasyFlash 3 image file…: an image of --readef3 (8 MB) in the EF3 editor."""
    if not path:
        path, _ = QFileDialog.getOpenFileName(parent, "EasyFlash 3 image (of --readef3)", "",
                                              "EF3 image (*.bin);;All files (*)")
        if not path:
            return None
    try:
        dlg = EF3Dialog(parent, path=path)
    except (ef3image.EF3Error, OSError) as e:
        QMessageBox.warning(parent, APP_NAME, "%s: %s" % (os.path.basename(path), e))
        return None
    dlg.show()
    return dlg


class UCMenuDialog(QDialog):
    """Tools → Megabyter menu (UC-Builder)…: a menu of PRGs for the Megabyter, built with UC-Builder (ucmenu.py).

    The programs lie one after the other in the 1 MB of the flash, so every change builds the whole image again; it is
    then saved, tried in VICE or written into the Megabyters of the selected Pi (erase, write, the read back of the
    GUI). An image (a saved one, or read from a Megabyter) is taken apart into its programs again."""

    COLUMNS = ["Key", "Name in the menu", "Start", "Size", "File"]

    def __init__(self, parent, path: Optional[str] = None):
        super().__init__(parent)
        self.entries: List[ucmenu.Entry] = []
        self.path: Optional[str] = None
        self.modified = False
        self.busy = False
        self.bridge = Bridge()
        self.bridge.done.connect(lambda then, result: then(result))
        self.resize(860, 560)
        lay = QVBoxLayout(self)
        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setColumnWidth(0, 50)
        self.table.setColumnWidth(1, 190)
        self.table.setColumnWidth(2, 70)
        self.table.setColumnWidth(3, 80)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.setToolTip("Drop PRG files here to add them; a double click renames")
        self.table.itemDoubleClicked.connect(lambda _item: self.rename())
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.context_menu)
        self.table.viewport().setAcceptDrops(True)
        self.table.viewport().installEventFilter(self)
        lay.addWidget(self.table, 1)
        hint = QLabel("PRGs that load to $0801 (the start of BASIC), started with RUN or left at READY. The menu shows "
                      "%d characters of a name. UC-Builder runs %s." % (
                          ucmenu.NAME_LENGTH, "directly" if sys.platform.startswith("win") else "with wine"))
        hint.setWordWrap(True)
        lay.addWidget(hint)
        self.buttons: Dict[str, QPushButton] = {}

        def row_of(items):
            line = QHBoxLayout()
            for label, slot, tip in items:
                b = QPushButton(label)
                b.setToolTip(tip)
                b.clicked.connect(lambda _checked=False, slot=slot: slot())
                line.addWidget(b)
                self.buttons[label] = b
            line.addStretch(1)
            lay.addLayout(line)

        row_of([("Add PRG…", self.add, "Adds PRG files at the end of the menu"),
                ("Rename…", self.rename, "The name in the menu"),
                ("RUN / READY", self.toggle_start, "Start the program with RUN, or load it and stay at READY"),
                ("Up", lambda: self.move(-1), "Moves the program up in the menu"),
                ("Down", lambda: self.move(1), "Moves the program down in the menu"),
                ("Remove", self.remove, "Takes the program out of the menu"),
                ("Save PRG as…", self.save_prg, "Saves the program as a PRG file")])
        row_of([("New", self.new, "An empty menu"),
                ("Open image…", self.open_image, "Opens a menu image of UC-Builder (.faf, .bin or a Megabyter .crt)"),
                ("Read from the Megabyter…", self.read_cartridge,
                 "Reads the Megabyter in the selected programmer slot of the selected Pi and opens its menu"),
                ("Save image…", self.save_image, "Builds the image and saves it (.faf or .bin raw, .crt for VICE)"),
                ("Write to the Megabyters…", self.write_cartridges,
                 "Builds the image and writes it into the Megabyters of the selected Pi: erase, write and the read back "
                 "of the GUI, in every used slot"),
                ("Try in VICE", self.try_vice, "Builds the image and starts it as a Megabyter in VICE (x64sc)")])
        bottom = QHBoxLayout()
        self.status = QLabel()
        self.status.setWordWrap(True)
        bottom.addWidget(self.status, 1)
        close = QPushButton("Close")
        close.clicked.connect(self.close)
        bottom.addWidget(close)
        lay.addLayout(bottom)
        self.show_entries()
        problem = ucmenu.unavailable()
        if problem:
            self.status.setText(problem)
        if path:
            self.open_image(path)

    # --- the list ------------------------------------------------------------------------------------------------------
    def update_title(self):
        name = os.path.basename(self.path) if self.path else "new"
        self.setWindowTitle("Megabyter menu (UC-Builder): %s%s" % (name, " *" if self.modified else ""))

    def show_entries(self, select: Optional[int] = None):
        self.table.setRowCount(len(self.entries))
        for row, e in enumerate(self.entries):
            page, n = divmod(row, len(ucmenu.KEYS))
            key = ucmenu.KEYS[n] if len(self.entries) <= len(ucmenu.KEYS) else "%d:%s" % (page + 1, ucmenu.KEYS[n])
            name = ucmenu.menu_name(e.name)
            cells = [key, name, e.start, "%.1f KB" % ((len(e.data) - 2) / 1024), os.path.basename(e.source)]
            for col, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if col == 1 and name != e.name:
                    item.setToolTip("Given as \"%s\"" % e.name)
                if col == 4:
                    item.setToolTip(e.source)
                if col == 3:
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.table.setItem(row, col, item)
        if select is not None and 0 <= select < len(self.entries):
            self.table.selectRow(select)
        self.update_title()
        if not self.busy:
            self.status.setText(self.usage_text())

    def usage_text(self) -> str:
        used = ucmenu.used_bytes(self.entries) if self.entries else 0
        text = "%d programs, about %d KB of %d KB used" % (len(self.entries), (used + 1023) // 1024,
                                                           ucmenu.SIZE // 1024)
        if used > ucmenu.SIZE:
            text += " – too much for the Megabyter"
        if self.modified:
            text += "; changed, not saved yet"
        return text

    def changed(self, select: Optional[int] = None):
        self.modified = True
        self.show_entries(select)

    def selected_row(self, quiet: bool = False) -> Optional[int]:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            if not quiet:
                QMessageBox.information(self, APP_NAME, "Select a program first.")
            return None
        return rows[0].row()

    def context_menu(self, pos):
        row = self.table.rowAt(pos.y())
        if row < 0:
            return
        self.table.selectRow(row)
        menu = QMenu(self)
        for label in ("Rename…", "RUN / READY", "Up", "Down", "Remove", "Save PRG as…"):
            menu.addAction(label, self.buttons[label].click)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def add(self, files: Optional[List[str]] = None, row: Optional[int] = None):
        if not files:
            files, _ = QFileDialog.getOpenFileNames(self, "Add PRG files", "", "C64 programs (*.prg);;All files (*)")
            if not files:
                return
        errors = []
        at = len(self.entries) if row is None else row
        added = 0
        for path in files:
            try:
                entry = ucmenu.entry_from_file(path)
            except (ucmenu.UCError, OSError) as e:
                errors.append(str(e))
                continue
            self.entries.insert(at + added, entry)
            added += 1
        if added:
            self.changed(at + added - 1)
        if errors:
            QMessageBox.warning(self, APP_NAME, "Not added:\n\n" + "\n".join(errors))

    def rename(self):
        row = self.selected_row()
        if row is None:
            return
        name, ok = QInputDialog.getText(self, APP_NAME, "Name in the menu (up to %d characters):" % ucmenu.NAME_LENGTH,
                                        text=ucmenu.menu_name(self.entries[row].name))
        if ok and name.strip():
            self.entries[row].name = ucmenu.menu_name(name)
            self.changed(row)

    def toggle_start(self):
        row = self.selected_row()
        if row is not None:
            e = self.entries[row]
            e.start = "READY" if e.start == "RUN" else "RUN"
            self.changed(row)

    def move(self, step: int):
        row = self.selected_row()
        if row is None or not 0 <= row + step < len(self.entries):
            return
        self.entries[row], self.entries[row + step] = self.entries[row + step], self.entries[row]
        self.changed(row + step)

    def remove(self):
        row = self.selected_row()
        if row is None:
            return
        if QMessageBox.question(self, APP_NAME, "Take \"%s\" out of the menu?" % self.entries[row].name) == \
                QMessageBox.Yes:
            del self.entries[row]
            self.changed(min(row, len(self.entries) - 1))

    def save_prg(self):
        row = self.selected_row()
        if row is None:
            return
        e = self.entries[row]
        name = re.sub(r"[^A-Za-z0-9._+-]+", "_", e.name.lower()).strip("_") or "program"
        path, _ = QFileDialog.getSaveFileName(self, "Save the program as", name + ".prg", "C64 program (*.prg)")
        if path:
            with open(path, "wb") as f:
                f.write(e.data)
            self.status.setText("%s: %d bytes" % (os.path.basename(path), len(e.data)))

    # --- images --------------------------------------------------------------------------------------------------------
    def ask_to_save(self, then: Callable):
        """then() when the menu is not changed, after Discard, or after Save when the image is saved (the build runs
        in a thread, so then() comes later); nothing after Cancel or a save that was cancelled or failed."""
        if not self.modified or not self.entries:
            then()
            return
        answer = QMessageBox.question(self, APP_NAME, "The menu is changed. Save the image?",
                                      QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
        if answer == QMessageBox.Save:
            self.save_image(then)
        elif answer == QMessageBox.Discard:
            self.modified = False
            then()

    def new(self):
        if self.busy:
            return

        def clear():
            self.entries, self.path, self.modified = [], None, False
            self.show_entries()

        self.ask_to_save(clear)

    def set_busy(self, text: str):
        self.busy = bool(text)
        for b in self.buttons.values():
            b.setEnabled(not self.busy)
        self.status.setText(text if text else self.usage_text())

    def open_image(self, path: Optional[str] = None, data: Optional[bytes] = None, source: str = ""):
        """A menu image of a file (.faf, .bin, a Megabyter .crt) or the bytes read from a Megabyter (read_cartridge()
        asked to save the old one before it read)."""
        if self.busy:
            return
        if data is None and self.modified and self.entries:
            self.ask_to_save(lambda: self.open_image(path))
            return
        if data is None:
            if not path:
                path, _ = QFileDialog.getOpenFileName(self, "Megabyter menu image", "",
                                                      "Images (*.faf *.bin *.crt);;All files (*)")
                if not path:
                    return
            try:
                with open(path, "rb") as f:
                    data = f.read()
                if crt.is_crt(data):
                    # A Megabyter CRT, or one of UC-Builder for a Magic Desk
                    cart = crt.parse(data)
                    if cart.hardware not in (crt.HARDWARE[o.MEGABYTER], 19) or cart.romh:
                        raise ValueError("a CRT file for %s, not for a Megabyter or Magic Desk"
                                         % crt.hardware_name(cart.hardware))
                    data = b"".join(cart.roml.get(b, b"\xff" * crt.BANK) for b in range(max(cart.roml) + 1))
            except (OSError, ValueError) as e:
                QMessageBox.warning(self, APP_NAME, "%s: %s" % (os.path.basename(path), e))
                return
            source = os.path.basename(path)
        try:
            entries = ucmenu.parse_menu(data, source)
        except ucmenu.UCError as e:
            QMessageBox.warning(self, APP_NAME, "%s: %s" % (source, e))
            return
        self.entries = entries
        self.path = path if path and os.path.splitext(path)[1].lower() in (".faf", ".bin") else None
        self.modified = False
        self.show_entries(0)
        if not ucmenu.is_megabyter_patched(data):
            self.status.setText(self.usage_text() + "; the image was made for a Magic Desk, saving builds it for the "
                                                     "Megabyter")

    def build_then(self, then: Callable):
        """Builds the image in a thread, then then(image, used)."""
        if self.busy:
            return
        if not self.entries:
            QMessageBox.information(self, APP_NAME, "Add programs first.")
            return
        entries = [ucmenu.Entry(e.name, e.data, e.start, e.source) for e in self.entries]
        self.set_busy("Building the image with UC-Builder…")

        def done(result):
            self.set_busy("")
            if isinstance(result, Exception):
                QMessageBox.warning(self, APP_NAME, "The image could not be built:\n\n%s" % result)
                return
            then(*result)

        in_thread(self.bridge, lambda: ucmenu.build(entries), done)

    def save_image(self, then: Optional[Callable] = None):
        """Builds the image and asks for the file; then() after it is saved."""
        def built(image, used):
            path, chosen = QFileDialog.getSaveFileName(self, "Save the Megabyter image as", self.path or "menu.faf",
                                                       "Megabyter image (*.faf);;Raw image (*.bin);;"
                                                       "Megabyter CRT for VICE (*.crt)")
            if path and self.save_built(path, image, used, "crt" in chosen) and then:
                then()

        self.build_then(built)

    def save_built(self, path: str, image: bytes, used: int, as_crt: bool = False) -> bool:
        """Saves a built image: raw without the erased banks at the end, or as a Megabyter CRT (.crt)."""
        if path.lower().endswith(".crt") or as_crt and not os.path.splitext(path)[1]:
            path = path if path.lower().endswith(".crt") else path + ".crt"
            out = crt.from_raw(ucmenu.trimmed(image), o.MEGABYTER, "UC MENU")
            raw = False
        else:
            out, raw = ucmenu.trimmed(image), True
        try:
            with open(path, "wb") as f:
                f.write(out)
        except OSError as e:
            QMessageBox.warning(self, APP_NAME, "Save failed: %s" % e)
            return False
        # A .crt holds the menu as well (Open image reads it), so it counts as saved; only a raw image becomes the file
        # of the menu
        self.modified = False
        if raw:
            self.path = path
        self.show_entries(self.selected_row(quiet=True))
        self.status.setText("Saved %s: %d programs, %d of %d KB used" % (
            os.path.basename(path), len(self.entries), (used + 1023) // 1024, ucmenu.SIZE // 1024))
        return True

    def try_vice(self):
        vice = shutil.which("x64sc")
        if vice is None:
            QMessageBox.information(self, APP_NAME, "VICE (x64sc) is not found in the PATH of this computer.")
            return

        def built(image, _used):
            path = os.path.join(tempfile.mkdtemp(prefix="picartgui-ucmenu-"), "ucmenu.crt")
            with open(path, "wb") as f:
                f.write(crt.from_raw(ucmenu.trimmed(image), o.MEGABYTER, "UC MENU"))
            try:
                subprocess.Popen([vice, "-cartcrt", path], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
            except OSError as e:
                QMessageBox.warning(self, APP_NAME, "VICE could not be started: %s" % e)
                return
            self.status.setText("VICE started with %s" % path)

        self.build_then(built)

    # --- the Megabyters of the selected Pi -----------------------------------------------------------------------------
    def target_panel(self, what: str) -> Optional["HostPanel"]:
        window = self.parent()
        while window is not None and not isinstance(window, MainWindow):
            window = window.parent()
        panel = window.current_panel() if window is not None else None
        if panel is None or not panel.connected():
            QMessageBox.information(self, APP_NAME, "Select and connect the Pi with the Megabyters first.")
            return None
        if panel.running:
            QMessageBox.information(self, APP_NAME, "PiCartTool runs on %s." % panel.host.label())
            return None
        if panel.cart.currentData() != o.MEGABYTER:
            QMessageBox.information(self, APP_NAME, "The type of %s is %s: Detect first, or choose Megabyter, to %s."
                                    % (panel.host.label(), o.TYPE_NAMES.get(panel.cart.currentData(), "?"), what))
            return None
        others = sorted(n for n, t in panel.cart_types.items() if t not in (o.MEGABYTER, o.EMPTY, None))
        if others:
            QMessageBox.information(self, APP_NAME, "Programmer slot %s of %s holds no Megabyter."
                                    % (", ".join(str(n) for n in others), panel.host.label()))
            return None
        return panel

    def write_cartridges(self):
        panel = self.target_panel("write the menu")
        if panel is None:
            return

        def built(image, used):
            local = os.path.join(tempfile.mkdtemp(prefix="picartgui-ucmenu-"), "ucmenu.faf")
            with open(local, "wb") as f:
                f.write(ucmenu.trimmed(image))
            remote = posixpath.join(panel.workdir, "ucmenu.faf")
            conn = panel.conn
            self.set_busy("Uploading the image to %s…" % panel.host.label())

            def uploaded(result):
                self.set_busy("")
                shutil.rmtree(os.path.dirname(local), ignore_errors=True)
                if isinstance(result, Exception):
                    QMessageBox.warning(self, APP_NAME, "Upload failed: %s" % result)
                    return
                # The normal run of the panel: its questions, then the read back and Identify of Write image
                panel.run([Step(o.find_action("--erase"), [], []),
                           Step(o.find_action("--write"), [remote], [False])])
                if panel.running:
                    self.status.setText("Writing on %s (%d KB), see its output." % (panel.host.label(),
                                                                                     (used + 1023) // 1024))

            in_thread(panel.bridge, lambda: conn.upload(local, remote), uploaded)

        self.build_then(built)

    def read_cartridge(self):
        if not self.busy:
            self.ask_to_save(self.read_cartridge_now)

    def read_cartridge_now(self):
        panel = self.target_panel("read it")
        if panel is None:
            return
        n = panel.active.currentIndex() + 1
        remote = posixpath.join(panel.workdir, "ucmenu_read.bin")
        conn = panel.conn
        source = "%s, slot %d" % (panel.host.label(), n)

        def read_banks(banks: int):
            """--read of the first banks; first bank 0 with the menu table, then the banks of its programs."""
            self.set_busy("Reading %d bank%s of the Megabyter in programmer slot %d of %s…"
                          % (banks, "" if banks == 1 else "s", n, panel.host.label()))
            panel.run([Step(o.find_action("--read"), [str(banks), remote], [False, False])],
                      then=lambda code, _out: read(code, banks))
            if not panel.running:
                self.set_busy("")

        def read(code, banks):
            if code != 0:
                self.set_busy("")
                self.status.setText("The Megabyter could not be read, see the output of %s." % panel.host.label())
                return
            self.set_busy("Fetching it…")
            in_thread(panel.bridge, fetch, lambda result: fetched(result, banks))

        def fetch():
            folder = tempfile.mkdtemp(prefix="picartgui-ucmenu-")
            try:
                conn.download(remote, os.path.join(folder, "read.bin"))
                with open(os.path.join(folder, "read.bin"), "rb") as f:
                    return f.read()
            finally:
                shutil.rmtree(folder, ignore_errors=True)

        def fetched(result, banks):
            self.set_busy("")
            if isinstance(result, Exception):
                QMessageBox.warning(self, APP_NAME, "Download failed: %s" % result)
                return
            if not ucmenu.is_uc_image(result):
                QMessageBox.information(self, APP_NAME, "The Megabyter in programmer slot %d holds no menu of "
                                        "UC-Builder." % n)
                return
            full = crt.BANKS[o.MEGABYTER]
            try:
                needed = ucmenu.banks_used(result)
            except ucmenu.UCError:
                needed = full       # the table goes on beyond what was read
            if banks < min(needed, full):
                QTimer.singleShot(0, lambda: read_banks(min(needed, full)))
                return
            self.open_image(data=result, source=source)

        read_banks(1)

    # --- closing, dropping files ---------------------------------------------------------------------------------------
    def closeEvent(self, event):
        """A changed menu: the question to save; after Save the window closes when the image is saved."""
        if self.busy:
            event.ignore()
            return
        if self.modified and self.entries:
            # The question after this event: a close() inside it (after Discard) would not close the window
            event.ignore()
            QTimer.singleShot(0, lambda: self.ask_to_save(self.close))
            return
        super().closeEvent(event)

    def eventFilter(self, watched, event):
        if watched is self.table.viewport():
            if event.type() in (QEvent.DragEnter, QEvent.DragMove) and event.mimeData().hasUrls():
                event.acceptProposedAction()
                return True
            if event.type() == QEvent.Drop and event.mimeData().hasUrls():
                files = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
                row = self.table.rowAt(int(event.position().y()))
                if files and not self.busy:
                    self.add(files, row if row >= 0 else None)
                event.acceptProposedAction()
                return True
        return super().eventFilter(watched, event)


# ----------------------------------------------------------------------------------------------------------------------
class SearchDialog(QDialog):
    """Searches the ROM database: every word of the field must be in the names, the type, the CRT type or the sources."""
    COLUMNS = ("Name", "Type", "CRT type", "Size", "Banks", "Source", "Where (scanned archives)")
    LIMIT = 2000

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Search ROM database")
        self.resize(1000, 600)
        lay = QVBoxLayout(self)
        self.field = QLineEdit()
        self.field.setPlaceholderText("words of the name, the type or the source, for example: action replay 6")
        self.field.textChanged.connect(self.refresh)
        lay.addWidget(self.field)
        self.count = QLabel()
        lay.addWidget(self.count)
        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        # No sorting until a column header is clicked: the best matches first
        self.table.horizontalHeader().setSortIndicator(-1, Qt.AscendingOrder)
        self.table.setSortingEnabled(True)
        self.table.verticalHeader().setVisible(False)
        lay.addWidget(self.table, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self.refresh()
        for i, width in enumerate((330, 110, 130, 80, 60, 220)):
            self.table.setColumnWidth(i, width)

    def refresh(self):
        found = identify.search(self.field.text())
        total = len(identify.entries())
        shown = found[:self.LIMIT]
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(shown))
        for row, e in enumerate(shown):
            size = QTableWidgetItem()
            size.setData(Qt.DisplayRole, e.size // 1024 if e.size % 1024 == 0 else e.size)
            size.setToolTip("%d bytes" % e.size)
            banks = QTableWidgetItem()
            banks.setData(Qt.DisplayRole, len(e.banks))
            cells = [QTableWidgetItem(" / ".join(e.names)), QTableWidgetItem(e.kind),
                     QTableWidgetItem(identify.kind_text(e)), size, banks, QTableWidgetItem("; ".join(e.sources)),
                     QTableWidgetItem(" | ".join(e.where))]
            for col, item in enumerate(cells):
                item.setToolTip(item.toolTip() or "SHA-1 %s" % e.sha1)
                self.table.setItem(row, col, item)
        self.table.setSortingEnabled(True)
        self.count.setText("%d of %d ROMs%s (size in KB)" % (len(found), total, ", the first %d shown" % self.LIMIT
                                                            if len(found) > self.LIMIT else ""))


# ----------------------------------------------------------------------------------------------------------------------
class TextDialog(QDialog):
    """A text in a window, in a fixed width font (the tab separated columns of PiCartTool --help)."""

    def __init__(self, parent, title: str, text: str):
        super().__init__(parent)
        self.setWindowTitle(title)
        lay = QVBoxLayout(self)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setLineWrapMode(QPlainTextEdit.NoWrap)
        font = QFont("monospace")
        font.setStyleHint(QFont.Monospace)
        self.text.setFont(font)
        self.text.setTabStopDistance(self.text.fontMetrics().horizontalAdvance(" ") * 4)
        lay.addWidget(self.text)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self.resize(1100, 700)
        self.set_text(text)

    def set_text(self, text: str):
        self.text.setPlainText(text)


class ServicesDialog(QDialog):
    """The services and timers of the Pi: a check box each, checked = switched on (starts at boot). Apply switches the
    changed ones on (enable --now) or off (disable --now). SSH and what the network needs can not be switched off."""

    def __init__(self, panel: "HostPanel", parent=None):
        super().__init__(parent or panel)
        self.panel = panel
        self.units: List[sv.Unit] = []
        self.setWindowTitle("Services of %s" % panel.host.name)
        lay = QVBoxLayout(self)
        self.status = QLabel("Reading the services…")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["On", "Service", "Now", "Description"])
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.itemChanged.connect(lambda _item: self.update_buttons())
        lay.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.reload_button = QPushButton("Reload")
        self.reload_button.clicked.connect(self.load)
        self.not_needed_button = QPushButton("Uncheck the ones the programmer does not need")
        self.not_needed_button.setToolTip(", ".join(sorted(sv.NOT_NEEDED)) + " (see TODO.md)")
        self.not_needed_button.clicked.connect(self.uncheck_not_needed)
        self.apply_button = QPushButton("Apply…")
        self.apply_button.clicked.connect(self.apply)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        for b in (self.reload_button, self.not_needed_button):
            row.addWidget(b)
        row.addStretch(1)
        row.addWidget(self.apply_button)
        row.addWidget(close)
        lay.addLayout(row)
        self.resize(900, 650)
        self.load()

    def load(self):
        self.status.setText("Reading the services…")
        self.set_busy(True)
        conn = self.panel.conn

        def done(result):
            self.set_busy(False)
            if isinstance(result, Exception):
                self.status.setText("Reading the services failed: %s" % result)
                return
            self.units = sv.parse(result)
            self.fill()

        in_thread(self.panel.bridge, lambda: conn.run_shell(sv.COMMAND), done)

    def fill(self):
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.units))
        for i, u in enumerate(self.units):
            box = QTableWidgetItem()
            flags = Qt.ItemIsUserCheckable | Qt.ItemIsEnabled
            if u.protected and u.enabled:
                flags = Qt.ItemIsUserCheckable   # shown checked, can not be unchecked
                box.setToolTip("Can not be switched off: the Pi must stay reachable over SSH")
            box.setFlags(flags)
            box.setCheckState(Qt.Checked if u.enabled else Qt.Unchecked)
            self.table.setItem(i, 0, box)
            name = QTableWidgetItem(u.name + ("  (protected)" if u.protected else ""))
            self.table.setItem(i, 1, name)
            self.table.setItem(i, 2, QTableWidgetItem("%s (%s)" % (u.active, u.sub)))
            text = u.description + ("  -  not needed: " + u.hint if u.hint else "")
            item = QTableWidgetItem(text)
            if u.hint and u.enabled:
                item.setForeground(QColor("#b36b00"))
            self.table.setItem(i, 3, item)
        self.table.resizeColumnsToContents()
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.table.blockSignals(False)
        on = sum(u.enabled for u in self.units)
        self.status.setText("%d services and timers that can be switched, %d of them on. Checked: on, starts at boot. "
                            "SSH and what the network needs can not be switched off." % (len(self.units), on))
        self.update_buttons()

    def wanted(self) -> Dict[str, bool]:
        return {u.name: self.table.item(i, 0).checkState() == Qt.Checked for i, u in enumerate(self.units)
                if self.table.item(i, 0) is not None}

    def update_buttons(self):
        busy = not self.reload_button.isEnabled()
        self.apply_button.setEnabled(not busy and bool(sv.changes(self.units, self.wanted())))

    def set_busy(self, busy: bool):
        for b in (self.reload_button, self.not_needed_button, self.apply_button):
            b.setEnabled(not busy)
        if not busy:
            self.update_buttons()

    def uncheck_not_needed(self):
        for i, u in enumerate(self.units):
            if u.hint and not u.protected:
                self.table.item(i, 0).setCheckState(Qt.Unchecked)

    def apply(self):
        todo = sv.changes(self.units, self.wanted())
        if not todo:
            return
        text = "\n".join(("switch on: " if on else "switch off: ") + name for name, on in todo)
        if QMessageBox.question(self, APP_NAME, "On %s (for good, also after a reboot):\n\n%s" % (self.panel.host.name, text)) \
                != QMessageBox.Yes:
            return
        conn = self.panel.conn
        commands = [sv.change_command(name, on) for name, on in todo]

        def work():
            return [(c, conn.run_shell(c + " 2>&1; echo exit=$?")) for c in commands]

        def done(result):
            if isinstance(result, Exception):
                self.status.setText("Failed: %s" % result)
                self.set_busy(False)
                return
            for command, output in result:
                self.panel.log("%s: %s\n" % (command, output.strip().replace("\n", " / ")))
            failed = [c for c, out in result if "exit=0" not in out]
            if failed:
                QMessageBox.warning(self, APP_NAME, "Failed (see the output of the Pi):\n\n" + "\n".join(failed))
            self.load()

        self.set_busy(True)
        self.status.setText("Switching %d services…" % len(commands))
        in_thread(self.panel.bridge, work, done)


class InfoDialog(QDialog):
    """Info: the version of the GUI and of PiCartTool (here and on the selected Pi), the authors. Opens in the middle of
    the main window."""

    def __init__(self, parent, panel: Optional["HostPanel"]):
        super().__init__(parent)
        self.setWindowTitle("Info")
        lay = QVBoxLayout(self)
        title = QLabel(APP_NAME)
        title.setStyleSheet("font-weight: bold; font-size: 16pt")
        lay.addWidget(title)
        local = about.local_picarttool()
        rows = [
            ("GUI version", about.gui_version()),
            ("Author", about.AUTHOR),
            ("Runs on", about.python_and_qt()),
            ("PiCartTool", 'by %s, <a href="%s">%s</a>' % (about.PICARTTOOL_AUTHOR, about.PICARTTOOL_URL,
                                                           about.PICARTTOOL_URL)),
            ("PiCartTool here", about.source_version() or about.describe(local)),
        ]
        if layout.CARTRIDGE:    # the ROM database is in the cartridge repository only
            rows.append(("ROM database", identify.summary()))
        form = QFormLayout()
        for label, value in rows:
            v = QLabel(value)
            v.setTextFormat(Qt.RichText if "<a " in value else Qt.PlainText)
            v.setOpenExternalLinks(True)
            v.setTextInteractionFlags(Qt.TextBrowserInteraction)
            v.setWordWrap(True)
            form.addRow(label, v)
        self.remote = QLabel()
        self.remote.setWordWrap(True)
        self.remote.setTextInteractionFlags(Qt.TextSelectableByMouse)
        if panel is not None:
            form.addRow("PiCartTool on %s" % panel.host.label(), self.remote)
            if panel.connected():
                self.remote.setText("asking…")
                self.bridge = Bridge()
                self.bridge.done.connect(lambda then, result: then(result))
                conn = panel.conn
                def ask():
                    # --version since patch 0012, else the commit of the submodule and the patches
                    return about.remote_version(conn) or about.describe(about.remote_picarttool(conn)) + \
                        " (an older build without --version)"
                in_thread(self.bridge, ask, self.show_remote)
            else:
                self.remote.setText("not connected")
        lay.addLayout(form)
        note = QLabel("The version of PiCartTool is what its build gave to --version: in the cartridge repository the "
                      "commit of the C64MegaCart submodule, the patches on top of it and the commit of the repository "
                      "(picarttool_version.sh), in C64MegaCart alone git describe (Update Pi). Tools → PiCartTool help "
                      "shows its options.")
        note.setWordWrap(True)
        note.setStyleSheet("color: gray")
        lay.addWidget(note)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok)
        buttons.accepted.connect(self.accept)
        lay.addWidget(buttons)
        self.setMinimumWidth(560)

    def show_remote(self, result):
        self.remote.setText("unknown (%s)" % result if isinstance(result, Exception) else result)
        self.fit()

    def fit(self):
        """At least the size the rows need: with the main window as parent the dialog opened at its minimum height
        (the labels that wrap allow a small one), and the rows lay over each other (2026-11-30, Wayland and X11)."""
        self.resize(self.size().expandedTo(self.sizeHint()))

    def showEvent(self, event):
        super().showEvent(event)
        self.fit()
        # In the middle of the main window
        parent = self.parentWidget()
        if parent is not None:
            center = parent.frameGeometry().center()
            self.move(center.x() - self.width() // 2, center.y() - self.height() // 2)


# ----------------------------------------------------------------------------------------------------------------------
class RemoteFileDialog(QDialog):
    """Chooses a file or folder on the Pi (over SFTP)."""

    def __init__(self, parent, conn: runner.Connection, start: str, save: bool, folder: bool, places: Dict[str, str],
                 extensions: tuple = ()):
        super().__init__(parent)
        self.extensions = tuple(x.lower() for x in extensions)
        self.setWindowTitle("Folder on the Pi" if folder else ("Save on the Pi" if save else "File on the Pi"))
        self.resize(640, 480)
        self.conn, self.save, self.folder = conn, save, folder
        self.result_path = ""
        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        self.places = QComboBox()
        for label, path in places.items():
            self.places.addItem(label, path)
        self.places.activated.connect(lambda: self.go(self.places.currentData()))
        up = QPushButton("Up")
        up.clicked.connect(lambda: self.go(posixpath.dirname(self.path.text().rstrip("/")) or "/"))
        self.path = QLineEdit()
        self.path.returnPressed.connect(lambda: self.go(self.path.text()))
        top.addWidget(self.places)
        top.addWidget(up)
        top.addWidget(self.path, 1)
        lay.addLayout(top)
        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(self.activated)
        self.list.itemClicked.connect(self.clicked)
        lay.addWidget(self.list, 1)
        self.name = QLineEdit()
        self.name.setPlaceholderText("file name")
        self.name.setVisible(save)
        lay.addWidget(self.name)
        # Only the files the function can use (folders are always shown), or all files
        self.filter = QComboBox()
        if self.extensions and not folder:
            self.filter.addItem("Usable files (%s)" % " ".join("*" + x for x in self.extensions), True)
        self.filter.addItem("All files", False)
        self.filter.setVisible(not folder)
        self.filter.currentIndexChanged.connect(lambda: self.go(self.path.text()))
        lay.addWidget(self.filter)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.ok)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self.go(start)

    def go(self, path: str):
        try:
            entries = self.conn.listdir(path)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, APP_NAME, "%s: %s" % (path, e))
            return
        self.path.setText(path)
        self.list.clear()
        only_usable = bool(self.filter.currentData()) and not self.folder
        for e in sorted(entries, key=lambda e: (not e.is_dir, e.name.lower())):
            if e.name.startswith("."):
                continue
            if self.folder and not e.is_dir:
                continue
            if only_usable and not e.is_dir and not e.name.lower().endswith(self.extensions):
                continue
            item = QListWidgetItem(("📁 " + e.name) if e.is_dir else "%s   (%s)" % (e.name, _size(e.size)))
            item.setData(Qt.UserRole, (e.name, e.is_dir))
            self.list.addItem(item)

    def clicked(self, item):
        name, is_dir = item.data(Qt.UserRole)
        if not is_dir and self.save:
            self.name.setText(name)

    def activated(self, item):
        name, is_dir = item.data(Qt.UserRole)
        full = posixpath.join(self.path.text(), name)
        if is_dir:
            self.go(full)
        elif not self.folder:
            self.result_path = full
            self.accept()

    def ok(self):
        if self.folder:
            item = self.list.currentItem()
            if item and item.data(Qt.UserRole)[1]:
                self.result_path = posixpath.join(self.path.text(), item.data(Qt.UserRole)[0])
            else:
                self.result_path = self.path.text()
        elif self.save:
            if not self.name.text().strip():
                return
            self.result_path = posixpath.join(self.path.text(), self.name.text().strip())
        else:
            item = self.list.currentItem()
            if not item or item.data(Qt.UserRole)[1]:
                return
            self.result_path = posixpath.join(self.path.text(), item.data(Qt.UserRole)[0])
        self.accept()


def _size(n: int) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%d %s" if unit == "bytes" else "%.1f %s") % (n, unit)
        n /= 1024.0
    return str(n)


# ----------------------------------------------------------------------------------------------------------------------
class ArgWidget(QWidget):
    """One argument of an action: a field, and for files the buttons to choose, upload or download."""

    def __init__(self, panel: "HostPanel", arg: o.Arg):
        super().__init__()
        self.panel, self.arg = panel, arg
        self.action = panel.current_action
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.download = None
        if arg.kind == o.CHOICE:
            self.field = QComboBox()
            self.field.addItems(list(arg.choices))
            self.field.setCurrentText(arg.default)
            lay.addWidget(self.field, 1)
            return
        self.field = QLineEdit(arg.default)
        # Read flash: the whole flash of the type (8 KB banks)
        if self.action and self.action.flag in ("--read", "--verify", "--eraseifneeded") and arg.name == "Banks":
            banks = {o.C64MEGACART: 256, **crt.BANKS}.get(panel.cart.currentData())
            if banks:
                self.field.setText(str(banks))
        lay.addWidget(self.field, 1)
        if arg.kind == o.INT:
            self.field.setPlaceholderText("decimal, 0x or $ hex")
        if arg.kind == o.DATETIME:
            self.field.setPlaceholderText('now or YYYY-MM-DD HH:MM:SS')
        if arg.kind == o.RRNETMAC:
            self.field.setPlaceholderText("28:CD:4C:FF:xx:xx or xx:xx")
        if arg.kind == o.RRNETFWMAC:
            self.field.setPlaceholderText("empty: the MAC of the cartridge; filemac; or 28:CD:4C:FF:xx:xx")
        if arg.kind == o.IPV4:
            self.field.setPlaceholderText("a.b.c.d, empty: unchanged")
        if arg.kind in (o.INFILE, o.OUTFILE, o.OUTDIR):
            if arg.kind == o.OUTFILE and arg.default:
                self.field.setText(arg.default)
            pick = QPushButton("Pi…")
            pick.setToolTip("Choose on the Pi")
            pick.clicked.connect(self.pick)
            lay.addWidget(pick)
        if arg.kind == o.INFILE:
            up = QPushButton("Upload…")
            up.setToolTip("Copy a file from this computer to the Pi and use it" +
                          (" (a .crt of a Gmod2 or Megabyter becomes the raw image first)" if self.needs_raw() else ""))
            up.clicked.connect(self.upload)
            lay.addWidget(up)
        if arg.kind in (o.OUTFILE, o.OUTDIR):
            self.download = QCheckBox("Save here")
            self.download.setToolTip("After the run: copy it to this computer" +
                                     (", a dialog asks where" if arg.kind == o.OUTFILE else ", into the download folder") +
                                     (" (Read flash of a Gmod2 or Megabyter: also as .crt)"
                                      if self.action and self.action.flag == "--read" else ""))
            self.download.setChecked(arg.kind == o.OUTFILE)
            lay.addWidget(self.download)

    def value(self) -> str:
        return self.field.currentText() if isinstance(self.field, QComboBox) else self.field.text()

    def needs_raw(self) -> bool:
        """--write takes a raw image: a .crt is converted on the way to the Pi."""
        return bool(self.action and self.action.flag == "--write" and self.arg.kind == o.INFILE)

    def convert(self, data: bytes, name: str) -> Optional[str]:
        """Writes the raw image of a CRT file into a temporary file. Returns its path, or None after an error."""
        cart_type = self.panel.cart.currentData()
        try:
            raw = crt.to_raw(data, cart_type)
        except ValueError as e:
            QMessageBox.warning(self, APP_NAME, "%s can not be written: %s." % (name, e))
            return None
        folder = tempfile.mkdtemp(prefix="picartgui-")
        path = os.path.join(folder, os.path.splitext(name)[0] + ".bin")
        with open(path, "wb") as f:
            f.write(raw)
        self.panel.log("%s: CRT file converted to a raw image of %d banks (%d bytes) for the %s\n"
                       % (name, len(raw) // crt.BANK, len(raw), o.TYPE_NAMES[cart_type]))
        return path

    def pick(self):
        conn = self.panel.conn
        if not conn or not conn.is_connected():
            QMessageBox.information(self, APP_NAME, "Connect first.")
            return
        current = self.value().strip()
        start = posixpath.dirname(current) if current.startswith("/") else self.panel.default_dir(self.arg)
        dlg = RemoteFileDialog(self, conn, start or self.panel.repository(), save=self.arg.kind == o.OUTFILE,
                               folder=self.arg.kind == o.OUTDIR, places=self.panel.places(),
                               extensions=o.file_types(self.action, self.arg))
        if self.arg.kind == o.OUTFILE and current:
            dlg.name.setText(posixpath.basename(current))
        if dlg.exec() == QDialog.Accepted and dlg.result_path:
            path = dlg.result_path
            if self.needs_raw() and path.lower().endswith(".crt"):
                self.convert_on_pi(path)
                return
            self.field.setText(path)

    def convert_on_pi(self, remote: str):
        """A .crt on the Pi for --write: fetched, converted here and the raw image put into the work folder."""
        conn = self.panel.conn
        folder = tempfile.mkdtemp(prefix="picartgui-")
        local = os.path.join(folder, posixpath.basename(remote))

        def fetched(result):
            if isinstance(result, Exception):
                QMessageBox.warning(self, APP_NAME, "Could not read %s: %s" % (remote, result))
                return
            with open(local, "rb") as f:
                data = f.read()
            if not crt.is_crt(data):
                self.field.setText(remote)
                return
            raw = self.convert(data, posixpath.basename(remote))
            if raw:
                self.send(raw)

        in_thread(self.panel.bridge, lambda: conn.download(remote, local), fetched)

    def upload(self):
        conn = self.panel.conn
        if not conn or not conn.is_connected():
            QMessageBox.information(self, APP_NAME, "Connect first.")
            return
        filters = "Images (*.crt *.faf *.bin);;All files (*)" if self.needs_raw() else "All files (*)"
        local, _ = QFileDialog.getOpenFileName(self, "File to upload", "", filters)
        if not local:
            return
        if self.needs_raw():
            with open(local, "rb") as f:
                head = f.read(16)
            if crt.is_crt(head):
                with open(local, "rb") as f:
                    local = self.convert(f.read(), os.path.basename(local))
                if not local:
                    return
        self.send(local)

    def send(self, local: str):
        """Uploads a file of this computer into the work folder on the Pi and puts its path into the field. A file of
        the same name that is there already: the same content is used as it is, another content asks first."""
        conn = self.panel.conn
        remote = posixpath.join(self.panel.workdir, os.path.basename(local))
        with open(local, "rb") as f:
            mine = hashlib.sha1(f.read()).hexdigest()

        def checked(result):
            if isinstance(result, Exception):
                QMessageBox.warning(self, APP_NAME, "Upload failed: %s" % result)
                return
            if result is None:
                self.upload_to(local, remote)
            elif result == mine:
                self.field.setText(remote)
                self.panel.log("%s is on the Pi already with the same content, not uploaded again.\n" % remote)
            else:
                answer = self.ask_overwrite(remote)
                if answer == "overwrite":
                    self.upload_to(local, remote)
                elif answer == "both":
                    in_thread(self.panel.bridge, lambda: conn.free_name(remote),
                              lambda name: QMessageBox.warning(self, APP_NAME, "Upload failed: %s" % name)
                              if isinstance(name, Exception) else self.upload_to(local, name))

        in_thread(self.panel.bridge, lambda: conn.file_sha1(remote), checked)

    def ask_overwrite(self, remote: str) -> str:
        """A file of the same name with another content is on the Pi: "overwrite", "both" or "cancel"."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle(APP_NAME)
        box.setText("%s is on the Pi already, with another content." % posixpath.basename(remote))
        box.setInformativeText("Overwrite it, or keep both (the new one gets a number: %s)?"
                               % posixpath.basename(posixpath.splitext(remote)[0] + "_2" + posixpath.splitext(remote)[1]))
        overwrite = box.addButton("Overwrite", QMessageBox.DestructiveRole)
        both = box.addButton("Keep both", QMessageBox.AcceptRole)
        box.addButton(QMessageBox.Cancel)
        box.setDefaultButton(both)
        box.exec()
        return "overwrite" if box.clickedButton() is overwrite else ("both" if box.clickedButton() is both else "cancel")

    def upload_to(self, local: str, remote: str):
        conn = self.panel.conn
        self.panel.log("Uploading %s to %s\n" % (local, remote))

        def done(result):
            if isinstance(result, Exception):
                QMessageBox.warning(self, APP_NAME, "Upload failed: %s" % result)
            else:
                self.panel.byte_counts.pop(remote, None)
                self.field.setText(remote)
                self.panel.log("Uploaded.\n")

        in_thread(self.panel.bridge, lambda: conn.upload(local, remote), done)


# ----------------------------------------------------------------------------------------------------------------------
def script_slot_args(used: List[int]) -> List[str]:
    """The options of flash_game.sh for the programmer slots used: none for 1 to 5 (its default), --slots n for 1 to n,
    --slotlist for slots with gaps."""
    used = sorted(used)
    if used == [1, 2, 3, 4, 5]:
        return []
    if used == list(range(1, len(used) + 1)):
        return ["--slots", str(len(used))]
    return ["--slotlist", ",".join(map(str, used))]


def teensy_version_text(output: str) -> str:
    """The lines of the firmware version after "Written. The firmware of the TeensyROM now:" in the output."""
    lines = output.replace("\r", "").split("\n")
    for i, line in enumerate(lines):
        if line.startswith("Written. The firmware of the TeensyROM now:"):
            out = []
            for rest in lines[i + 1:]:
                if rest.startswith(("The command exited", "Elapsed time", "teensy_loader_cli failed", "If lsusb")):
                    break
                if rest.strip():
                    out.append(rest.strip())
            return "\n".join(out)
    return ""


# The folder of cartridges/ where the file dialog of a file to write starts, by cartridge type. Each Kung Fu Flash has
# its own firmware folder, so the firmware of the other model is not chosen (v1.xx and v2.xx are not interchangeable).
CARTRIDGE_FOLDERS = {o.MEGABYTER: "megabyter", o.GMOD2: "gmod2", o.GMOD2DIY: "gmod2", o.EF3: "easyflash3",
                     o.EF1: "easyflash1", o.RETROREPLAY: "retroreplay", o.IDE64: "ide64", o.RRNETMK3: "rrnet",
                     o.TEENSYROM: "teensyrom", o.KUNGFU: "kungfuflash/firmware", o.KUNGFU2: "kungfuflash2/firmware"}


class Step:
    """One entry of the command list: an action with its values, or raw arguments."""

    def __init__(self, action: Optional[o.Action], values: List[str], downloads: List[bool], raw: List[str] = None):
        self.action, self.values, self.downloads, self.raw = action, values, downloads, raw or []

    def tokens(self, panel: "HostPanel") -> List[str]:
        if self.action is None:
            return list(self.raw)
        values = [panel.absolute(arg, v) for arg, v in zip(self.action.args, self.values)]
        return o.tokens(self.action, values, panel.repository(), panel.gui_folder())

    def text(self, panel: "HostPanel") -> str:
        return " ".join(shlex.quote(t) for t in self.tokens(panel))


class HostPanel(QWidget):
    changed = Signal()

    def __init__(self, host: h.Host, window: "MainWindow"):
        super().__init__()
        self.host, self.window = host, window
        self.detect_waiting = False   # Detect after connecting waits until the Info window of the start is closed
        self.conn: Optional[runner.Connection] = None
        self.session_password: Optional[str] = None   # typed in this session, not saved
        self.workdir = ""
        self.home = ""
        self.bridge = Bridge()
        self.bridge.output.connect(self.log)
        self.bridge.done.connect(lambda then, result: then(result))
        self.running = False
        self.byte_counts: Dict[str, Optional[tuple]] = {}   # path on the Pi -> (size, bytes not $ff)
        self.counting = set()
        self.run_started: Optional[float] = None
        self.run_expected: Optional[float] = None
        self.slot_roms: Dict[int, "identify.SlotRom"] = {}   # what Identify found in each slot
        self.slot_status: Dict[int, tuple] = {}              # slot -> (text, kind) of the column Last write
        self.last_took = ""   # "Took 26.8 s (estimated about 27 s)" of the last run, shown after the estimate
        self.health: Optional["health.Health"] = None
        self.health_timer = QTimer(self)
        self.health_timer.setInterval(30000)
        self.health_timer.timeout.connect(self.check_health)
        self.run_timer = QTimer(self)
        self.run_timer.setInterval(1000)
        self.run_timer.timeout.connect(self.show_progress)
        self.stop_event = threading.Event()
        self.stdin: "queue.Queue[str]" = queue.Queue()
        self.cart_types: Dict[int, str] = {}
        self.descriptions: Dict[int, str] = {}
        self.steps: List[Step] = []
        self.arg_widgets: List[ArgWidget] = []
        self.current_action: Optional[o.Action] = None
        self.build()
        self.update_state()

    # --- layout --------------------------------------------------------------------------------------------------------
    def build(self):
        outer = QVBoxLayout(self)
        top = QHBoxLayout()
        self.title = QLabel()
        self.title.setStyleSheet("font-weight: bold; font-size: 14pt")
        self.status = QLabel("not connected")
        self.connect_button = QPushButton("Connect")
        self.connect_button.clicked.connect(self.toggle_connection)
        self.detect_button = QPushButton("Detect")
        self.detect_button.setToolTip("PiCartTool --detect: names the cartridge in each slot, writes nothing (F5)")
        self.detect_button.clicked.connect(self.run_detect)
        self.identify_button = QPushButton("Identify")
        self.identify_button.setToolTip("Reads the first banks of each flash cartridge (Megabyter, Gmod2, C64MegaCart) and "
                                        "names its ROM with the ROM database; writes nothing (F6)")
        self.identify_button.clicked.connect(self.identify_slots)
        self.add_button_db = QPushButton("Add to database…")
        self.add_button_db.setToolTip("Reads the whole flash of the selected slot twice and puts it into the ROM database "
                                      "when both reads are the same and it is not known yet")
        self.add_button_db.clicked.connect(self.add_slot_to_database)
        self.health_label = QLabel()
        self.health_label.setToolTip("The Pi: temperature, core voltage and throttling (vcgencmd get_throttled), every "
                                     "30 s. An under-voltage is a usual reason for writes that fail now and then.")
        top.addWidget(self.title)
        top.addWidget(self.status)
        top.addWidget(self.health_label, 1)
        top.addWidget(self.connect_button)
        top.addWidget(self.detect_button)
        top.addWidget(self.identify_button)
        top.addWidget(self.add_button_db)
        outer.addLayout(top)

        split = QSplitter(Qt.Vertical)
        outer.addWidget(split, 1)
        # The three columns (slots, functions, function and command): their borders can be dragged
        self.columns = QSplitter(Qt.Horizontal)
        self.columns.setChildrenCollapsible(False)
        split.addWidget(self.columns)

        # Slots and settings
        left = QVBoxLayout()
        slots_box = QGroupBox("Programmer slots")
        sl = QVBoxLayout(slots_box)
        self.slot_table = QTableWidget(5, 4)
        self.slot_table.setHorizontalHeaderLabels(["Cartridge", "Detected as", "ROM", "Last write"])
        self.slot_table.horizontalHeaderItem(3).setToolTip(
            "What the last erase or write did in each slot: read back OK (green), written but not checked (yellow), "
            "an error (red), not used (grey)")
        self.slot_table.setVerticalHeaderLabels(["Slot 1", "Slot 2", "Slot 3", "Slot 4", "Slot 5"])
        # The widths of the columns Cartridge, Detected as and ROM can be dragged and stay after a new start
        header = self.slot_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Interactive)
        header.setStretchLastSection(True)
        widths = QSettings("picartgui", "picartgui").value("slot_columns")
        for i, width in enumerate(((widths or []) + [110, 260, 130][len(widths or []):])[:3]):
            self.slot_table.setColumnWidth(i, int(width))
        header.sectionResized.connect(lambda *_: QSettings("picartgui", "picartgui").setValue(
            "slot_columns", [self.slot_table.columnWidth(i) for i in range(3)]))
        self.slot_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.slot_table.setSelectionMode(QTableWidget.SingleSelection)
        self.slot_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.slot_table.itemSelectionChanged.connect(self.slot_selected)
        self.slot_table.itemDoubleClicked.connect(self.slot_double_clicked)
        self.slot_table.setToolTip("Double click: details of the slot, read it and compare it with the ROM database")
        sl.addWidget(self.slot_table)
        settings = QFormLayout()
        self.slots = SlotChooser("The programmer slots used (--slots 1 to n, or --slotlist 1,3,5 with gaps). Every write "
                                 "goes to all slots; erasing, writing and the checks wait for these. Detect sets them.")
        self.active = QComboBox()
        self.active.addItems(["Slot 1", "Slot 2", "Slot 3", "Slot 4", "Slot 5"])
        self.active.setToolTip("--activeslot: the slot of single slot operations (reading)")
        self.active.currentIndexChanged.connect(self.active_changed)
        self.cart = QComboBox()
        for key in o.ALL:
            if key != o.CHAMELEON or layout.CARTRIDGE:
                self.cart.addItem(o.TYPE_NAMES[key], key)
        self.cart.setToolTip("The cartridge type: chooses the options below. --detect sets it.")
        self.cart.currentIndexChanged.connect(self.cart_changed)
        self.config = QLineEdit()
        self.config.setToolTip("Cartridge type options, before the first access:\n" +
                               "\n".join("%s  %s" % (k, v) for k, v in o.CONFIG_FLAGS.items()))
        self.config.textChanged.connect(self.update_preview)
        self.slots.changed.connect(self.update_preview)
        settings.addRow("Slots used", self.slots)
        settings.addRow("Active slot", self.active)
        settings.addRow("Cartridge", self.cart)
        settings.addRow("Type options", self.config)
        sl.addLayout(settings)
        left.addWidget(slots_box)
        left_widget = QWidget()
        left_widget.setLayout(left)
        left.setContentsMargins(0, 0, 0, 0)
        self.columns.addWidget(left_widget)

        # Actions of the cartridge type
        mid = QGroupBox("Functions")
        ml = QVBoxLayout(mid)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.currentItemChanged.connect(self.action_selected)
        self.tree.itemDoubleClicked.connect(self.action_double_clicked)
        self.tree.setToolTip("Double click: into the command (Add to the command)")
        ml.addWidget(self.tree, 1)
        self.columns.addWidget(mid)

        # Form of the chosen action and the command list
        right = QVBoxLayout()
        self.form_box = QGroupBox("Function")
        fl = QVBoxLayout(self.form_box)
        # The help of a function can be longer than the box (the steps of the Kung Fu Flash and the EF3 CPLD): it scrolls
        self.help = QLabel()
        self.help.setWordWrap(True)
        self.help.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.help.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.help_scroll = QScrollArea()
        self.help_scroll.setWidget(self.help)
        self.help_scroll.setWidgetResizable(True)
        self.help_scroll.setFrameShape(QScrollArea.NoFrame)
        self.help_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.help_scroll.setMinimumHeight(self.help.fontMetrics().lineSpacing() * 6)
        fl.addWidget(self.help_scroll, 1)
        self.form = QFormLayout()
        fl.addLayout(self.form)
        fb = QHBoxLayout()
        self.add_button = QPushButton("Add to the command")
        self.add_button.clicked.connect(self.add_step)
        self.run_one_button = QPushButton("Run now")
        self.run_one_button.setToolTip("Runs only this function, with the type options above")
        self.run_one_button.clicked.connect(self.run_one)
        fb.addWidget(self.add_button)
        fb.addWidget(self.run_one_button)
        fl.addLayout(fb)
        right.addWidget(self.form_box, 3)

        cmd_box = QGroupBox("Command")
        cl = QVBoxLayout(cmd_box)
        self.step_list = QListWidget()
        self.step_list.setFont(MONO)
        self.step_list.setToolTip("Del: remove the selected line, Ctrl+Up/Down: move it")
        self.step_list.installEventFilter(self)
        cl.addWidget(self.step_list, 1)
        sb = QHBoxLayout()
        for label, slot in (("Up", lambda: self.move_step(-1)), ("Down", lambda: self.move_step(1)),
                            ("Remove", self.remove_step), ("Clear", self.clear_steps),
                            ("Arguments…", self.add_raw), ("From script…", self.load_script),
                            ("Run script…", self.run_script)):
            b = QPushButton(label)
            b.clicked.connect(slot)
            sb.addWidget(b)
        # Saved commands: save, load, delete, export as a script for the Pi
        self.jobs_button = QPushButton("Jobs ▾")
        self.jobs_button.setToolTip("Save the command under a name, load or delete one, export it as .sh")
        self.jobs_menu = QMenu(self.jobs_button)
        self.jobs_menu.aboutToShow.connect(self.fill_jobs_menu)
        self.jobs_button.setMenu(self.jobs_menu)
        sb.addWidget(self.jobs_button)
        cl.addLayout(sb)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setFont(MONO)
        self.preview.setToolTip("The command that runs on the Pi")
        self.preview.setFixedHeight(self.preview.fontMetrics().lineSpacing() * 4 + 12)
        cl.addWidget(self.preview)
        self.estimate_label = QLabel()
        self.estimate_label.setStyleSheet("color: gray")
        self.estimate_label.setToolTip("A rough estimate from measurements of a Pi Zero 2W, corrected for this Pi after "
                                       "every run without an error")
        cl.addWidget(self.estimate_label)
        self.progress_bar = QProgressBar()
        self.progress_bar.setToolTip("EasyFlash 3: the progress of the CPLD check or write, the check after the write included")
        self.progress_bar.hide()
        cl.addWidget(self.progress_bar)
        rb = QHBoxLayout()
        self.run_button = QPushButton("Run command")
        self.run_button.setToolTip("Ctrl+Enter")
        self.run_button.clicked.connect(self.run_steps)
        self.stop_button = QPushButton("Stop")
        self.stop_button.setToolTip("Esc")
        self.stop_button.clicked.connect(self.stop)
        rb.addWidget(self.run_button)
        rb.addWidget(self.stop_button)
        cl.addLayout(rb)
        right.addWidget(cmd_box, 2)
        right_widget = QWidget()
        right_widget.setLayout(right)
        right.setContentsMargins(0, 0, 0, 0)
        self.columns.addWidget(right_widget)
        for i, stretch in enumerate((2, 2, 3)):
            self.columns.setStretchFactor(i, stretch)
        # The widths of the columns stay as they were dragged, also after a new start
        state = QSettings("picartgui", "picartgui").value("columns")
        if state is not None:
            self.columns.restoreState(state)
        self.columns.splitterMoved.connect(
            lambda *_: QSettings("picartgui", "picartgui").setValue("columns", self.columns.saveState()))

        # Output
        lower = QWidget()
        ll = QVBoxLayout(lower)
        ll.setContentsMargins(0, 0, 0, 0)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setFont(MONO)
        self.output.setMaximumBlockCount(20000)
        ll.addWidget(self.output, 1)
        ib = QHBoxLayout()
        self.input = QLineEdit()
        self.input.setPlaceholderText("Answer for PiCartTool (Enter sends it)")
        self.input.returnPressed.connect(self.send_input)
        send = QPushButton("Send")
        send.clicked.connect(self.send_input)
        clear = QPushButton("Clear output")
        clear.clicked.connect(self.output.clear)
        savelog = QPushButton("Save output…")
        savelog.clicked.connect(self.save_output)
        self.download_dir = QLineEdit(os.path.join(os.path.expanduser("~"), "Downloads", "picartgui"))
        self.download_dir.setToolTip("Downloads go into this folder of this computer")
        ddir = QPushButton("…")
        ddir.clicked.connect(self.choose_download_dir)
        ib.addWidget(QLabel("Input"))
        ib.addWidget(self.input, 2)
        ib.addWidget(send)
        ib.addWidget(clear)
        ib.addWidget(savelog)
        ib.addWidget(QLabel("Downloads"))
        ib.addWidget(self.download_dir, 1)
        ib.addWidget(ddir)
        ll.addLayout(ib)
        split.addWidget(lower)
        split.setSizes([520, 300])

        self.cart_changed()
        self.refresh_title()

    def refresh_title(self):
        self.title.setText(self.host.label())

    # --- state ---------------------------------------------------------------------------------------------------------
    def connected(self) -> bool:
        return bool(self.conn and self.conn.is_connected())

    def update_state(self):
        on = self.connected()
        self.status.setText(("running…" if self.running else "connected") if on else "not connected")
        self.connect_button.setText("Disconnect" if on else "Connect")
        self.connect_button.setEnabled(not self.running)
        for w in (self.detect_button, self.run_button, self.run_one_button):
            w.setEnabled(on and not self.running)
        self.identify_button.setEnabled(on and not self.running and identify.available() and
                                        any(t in identify.IDENTIFY_TYPES for t in self.cart_types.values()))
        self.add_button_db.setEnabled(on and not self.running and identify.available())
        self.stop_button.setEnabled(self.running)
        self.window.host_state_changed(self)

    def log(self, text: str):
        cursor = self.output.textCursor()
        cursor.movePosition(QTextCursor.End)
        cursor.insertText(text.replace("\r\n", "\n"))
        self.output.setTextCursor(cursor)
        self.output.ensureCursorVisible()

    def place(self) -> layout.Place:
        return self.host.place()

    def repository(self) -> str:
        return self.host.repository()

    def gui_folder(self) -> str:
        """The GUI folder on the host (ef3cpld/ is in it): this one for a program on this computer (the simulator)."""
        return layout.GUI.replace("\\", "/") if self.host.kind == h.LOCAL else self.place().gui()

    def places(self) -> Dict[str, str]:
        repo = self.repository()
        p = {"Repository": repo}
        for sub in ("megabyter", "gmod2", "easyflash1", "easyflash3", "ide64") if self.place().cartridge else ():
            p[sub] = posixpath.join(repo, "cartridges", sub)
        if self.workdir:
            p["GUI folder"] = self.workdir
        if self.home:
            p["Home"] = self.home
        return p

    def default_dir(self, arg: o.Arg) -> str:
        if arg.kind == o.INFILE:
            key = self.cart.currentData()
            sub = CARTRIDGE_FOLDERS.get(key)
            if sub and self.place().cartridge:
                return posixpath.join(self.repository(), "cartridges", sub)
            return self.repository()
        return self.workdir or self.repository()

    def absolute(self, arg: o.Arg, value: str) -> str:
        """Output files without a folder go into the GUI folder on the Pi (PiCartTool runs in the home folder)."""
        v = value.strip()
        if arg.kind in (o.INFILE, o.OUTFILE, o.OUTDIR) and v and not v.startswith("/") and self.workdir:
            local = self.host.kind == h.LOCAL
            return os.path.join(self.workdir, v) if local else posixpath.join(self.workdir, v)
        return v

    # --- connection ----------------------------------------------------------------------------------------------------
    def toggle_connection(self):
        if self.connected():
            self.conn.close()
            self.conn = None
            self.log("Disconnected.\n")
            self.update_state()
        else:
            self.connect()

    def connect(self, password: Optional[str] = None):
        if password is None:
            password = self.session_password
        if password is None and self.host.save_password:
            password = h.get_password(self.host)
        conn = runner.make_connection(self.host, password)
        self.status.setText("connecting…")
        self.connect_button.setEnabled(False)
        self.log("Connecting to %s…\n" % self.host.label())

        def work():
            conn.connect()
            if self.host.kind == h.LOCAL:
                home = h.config_dir()
                work_dir = os.path.join(home, "work")
                os.makedirs(work_dir, exist_ok=True)
                return home, work_dir
            home = conn.run_shell("echo $HOME").strip()
            layout.remember(self.host.picarttool, conn.run_shell(layout.probe_command(self.host.picarttool)))
            # In local/ of the repository or of the GUI folder (in .gitignore), so the home folder of the Pi stays clean
            work_dir = self.place().work()
            conn.run_shell("mkdir -p %s" % shlex.quote(work_dir))
            return home, work_dir

        def done(result):
            self.connect_button.setEnabled(True)
            if isinstance(result, runner.UnknownHostKey):
                answer = QMessageBox.question(
                    self, APP_NAME, "%s is not known yet.\n\n%s key fingerprint:\n%s\n\nTrust it and connect?"
                    % (result.hostname, result.key_type, result.fingerprint))
                if answer == QMessageBox.Yes:
                    runner.SshConnection.accept_key(result)
                    self.connect(password)
                else:
                    self.update_state()
                return
            if isinstance(result, runner.NeedPassword):
                text, ok = QInputDialog.getText(self, APP_NAME, "Password (or key passphrase) for %s:" % self.host.label(),
                                                QLineEdit.Password)
                if ok and text:
                    if self.host.save_password:
                        h.set_password(self.host, text)
                    self.session_password = text
                    self.connect(text)
                else:
                    self.log("Not connected: %s\n" % result)
                    self.update_state()
                return
            if isinstance(result, Exception):
                self.log("Not connected: %s\n" % result)
                self.update_state()
                return
            self.conn = conn
            self.home, self.workdir = result
            self.log("Connected. Files of the GUI go to %s\n" % self.workdir)
            self.update_state()
            self.check_health()
            self.log_picarttool_version()
            self.health_timer.start()
            if self.host.detect_on_connect:
                self.detect_after_connect()

        in_thread(self.bridge, work, done)

    # --- cartridge type and actions ------------------------------------------------------------------------------------
    def set_detected(self, slots: Dict[int, str]):
        self.descriptions = slots
        self.slot_roms = {}
        self.cart_types = {n: detect.classify(d) for n, d in slots.items()}
        for n in range(1, 6):
            key = self.cart_types.get(n, o.UNKNOWN)
            self.slot_table.setItem(n - 1, 0, QTableWidgetItem(o.TYPE_NAMES[key]))
            self.slot_table.setItem(n - 1, 1, QTableWidgetItem(slots.get(n, "")))
            self.slot_table.setItem(n - 1, 2, QTableWidgetItem(""))
            self.slot_table.setItem(n - 1, 3, QTableWidgetItem(""))
        # Slots used: every slot with the type of the first slot that holds a cartridge (with gaps: --slotlist)
        first = next((self.cart_types.get(n) for n in range(1, 6)
                      if self.cart_types.get(n) not in (o.EMPTY, o.UNKNOWN, None)), None)
        self.slots.setUsed([n for n in range(1, 6) if first is not None and self.cart_types.get(n) == first] or [1])
        self.slot_status = {}
        self.slot_table.selectRow(0)
        self.slot_selected()

    def slot_selected(self):
        rows = self.slot_table.selectionModel().selectedRows()
        if not rows:
            return
        n = rows[0].row() + 1
        self.active.blockSignals(True)
        self.active.setCurrentIndex(n - 1)
        self.active.blockSignals(False)
        key = self.cart_types.get(n, o.UNKNOWN)
        self.cart.setCurrentIndex(self.cart.findData(key))
        self.update_preview()

    def active_changed(self):
        self.slot_table.selectRow(self.active.currentIndex())
        self.update_preview()

    def cart_changed(self):
        key = self.cart.currentData()
        self.config.setText(o.PRESETS.get(key, ""))
        self.tree.clear()
        groups: Dict[str, QTreeWidgetItem] = {}
        for action in o.actions_for(key):
            if action.group not in groups:
                g = QTreeWidgetItem([action.group])
                g.setFlags(g.flags() & ~Qt.ItemIsSelectable)
                self.tree.addTopLevelItem(g)
                groups[action.group] = g
            item = QTreeWidgetItem(["%s%s   %s" % ("⚠ " if action.danger else "", action.label, action.flag)])
            item.setData(0, Qt.UserRole, action.key)
            item.setToolTip(0, action_tooltip(action))
            if action.danger:
                item.setForeground(0, QBrush(danger_color(self.tree)))
            groups[action.group].addChild(item)
        self.tree.expandAll()
        self.show_action(None)
        self.update_preview()

    # --- jobs ---------------------------------------------------------------------------------------------------------
    def job_data(self) -> dict:
        steps = []
        for s in self.steps:
            if s.action is None:
                steps.append({"raw": list(s.raw)})
            else:
                steps.append({"flag": s.action.key, "values": list(s.values), "downloads": list(s.downloads)})
        return {"cart": self.cart.currentData(), "config": self.config.text(), "slots": self.slots.used(),
                "steps": steps}

    def apply_job(self, job: dict) -> List[str]:
        """Puts a saved job into the command list. Returns the options that this GUI does not know any more."""
        unknown = []
        steps = []
        for s in job.get("steps", []):
            if "raw" in s:
                steps.append(Step(None, [], [], raw=list(s["raw"])))
                continue
            action = o.find_action(s.get("flag", ""))
            if action is None:
                unknown.append(s.get("flag", "?"))
                continue
            values = list(s.get("values", []))[:len(action.args)]
            values += [a.default for a in action.args[len(values):]]
            downloads = list(s.get("downloads", []))[:len(action.args)]
            downloads += [False] * (len(action.args) - len(downloads))
            steps.append(Step(action, values, downloads))
        if self.cart.findData(job.get("cart")) >= 0:
            self.cart.setCurrentIndex(self.cart.findData(job["cart"]))
        self.config.setText(job.get("config", self.config.text()))
        self.slots.setUsed(job.get("slots") or [1])
        self.steps = steps
        self.refresh_steps()
        return unknown

    def fill_jobs_menu(self):
        menu = self.jobs_menu
        menu.clear()
        menu.addAction("Save the command as a job…", self.save_job)
        names = jobs.names()
        load = menu.addMenu("Load job")
        delete = menu.addMenu("Delete job")
        for name in names:
            load.addAction(name, lambda name=name: self.load_job(name))
            delete.addAction(name, lambda name=name: self.delete_job(name))
        load.setEnabled(bool(names))
        delete.setEnabled(bool(names))
        menu.addSeparator()
        menu.addAction("Export the command as .sh for the Pi…", self.export_job)

    def save_job(self):
        if not self.steps:
            QMessageBox.information(self, APP_NAME, "The command is empty: add functions first.")
            return
        name, ok = QInputDialog.getText(self, APP_NAME, "Name of the job (for example: Lykia on 3 Megabyters):")
        name = name.strip()
        if not ok or not name:
            return
        if name in jobs.load_all() and QMessageBox.question(
                self, APP_NAME, "A job \"%s\" exists already. Replace it?" % name) != QMessageBox.Yes:
            return
        jobs.save(name, self.job_data())
        self.log("Job saved: %s\n" % name)

    def load_job(self, name: str):
        job = jobs.load_all().get(name)
        if job is None:
            return
        unknown = self.apply_job(job)
        self.log("Job loaded: %s (%s, %s)\n" % (name, o.TYPE_NAMES.get(job.get("cart"), "?"), self.slots.text()))
        if unknown:
            QMessageBox.warning(self, APP_NAME, "The job has functions this GUI does not know: %s. They were left out."
                                % ", ".join(unknown))

    def delete_job(self, name: str):
        if QMessageBox.question(self, APP_NAME, "Delete the job \"%s\"?" % name) == QMessageBox.Yes:
            jobs.delete(name)

    def export_job(self):
        if not self.steps:
            QMessageBox.information(self, APP_NAME, "The command is empty: add functions first.")
            return
        conn = self.conn or runner.make_connection(self.host)
        command = conn.command_line(self.full_args(self.steps))
        path, _ = QFileDialog.getSaveFileName(self, "Export as .sh", os.path.join(os.path.expanduser("~"), "job.sh"),
                                              "Shell script (*.sh)")
        if not path:
            return
        with open(path, "w", encoding="utf-8") as f:
            f.write(jobs.script(os.path.splitext(os.path.basename(path))[0], command, about.gui_version()))
        os.chmod(path, 0o755)
        self.log("Exported %s (copy it to the Pi and run it there)\n" % path)

    def eventFilter(self, watched, event):
        """Keys of the command list: Del (and Backspace) removes the selected line, Ctrl+Up/Down moves it."""
        if watched is getattr(self, "step_list", None) and event.type() == QEvent.KeyPress:
            key, ctrl = event.key(), bool(event.modifiers() & Qt.ControlModifier)
            if key in (Qt.Key_Delete, Qt.Key_Backspace) and not ctrl:
                self.remove_step()
                return True
            if ctrl and key in (Qt.Key_Up, Qt.Key_Down):
                self.move_step(-1 if key == Qt.Key_Up else 1)
                return True
        return super().eventFilter(watched, event)

    def action_double_clicked(self, item, _column=0):
        """A double click adds the function to the command. When a field must be filled first (the file of Write image),
        the cursor goes there instead of an error message."""
        flag = item.data(0, Qt.UserRole) if item else None
        if not flag:
            return
        if self.current_action is None or self.current_action.key != flag:
            self.show_action(o.find_action(flag))
        values = [w.value() for w in self.arg_widgets]
        if o.validate(self.current_action, values):
            for w, arg, value in zip(self.arg_widgets, self.current_action.args, values):
                if not value.strip() and not arg.optional:
                    w.field.setFocus()
                    break
            self.log("%s: fill in the fields under Function, then Add to the command (or double click again)\n"
                     % self.current_action.label)
            return
        self.add_step()

    def action_selected(self, item, _previous=None):
        flag = item.data(0, Qt.UserRole) if item else None
        self.show_action(o.find_action(flag) if flag else None)

    def show_action(self, action: Optional[o.Action]):
        self.current_action = action
        while self.form.rowCount():
            self.form.removeRow(0)
        self.arg_widgets = []
        self.add_button.setEnabled(action is not None)
        self.run_one_button.setEnabled(action is not None and self.connected() and not self.running)
        if action is None:
            self.form_box.setTitle("Function")
            self.help.setText("Choose a function on the left. Detect sets the cartridge type of the selected slot.")
            return
        self.form_box.setTitle("%s  (%s)" % (action.label, action.flag))
        text = action.help
        if action.pgm:
            text += "\n\n" + o.PGM_TEXT
        if action.rr:
            text += "\n\n" + o.RR_TEXT
        if action.teensy:
            text += "\n\n" + o.TEENSY_TEXT
        if action.kff:
            text += "\n\n" + o.KFF_STEPS[action.kff]
        if action.jtag:
            text += "\n\n" + o.JTAG_TEXT
        if action.danger:
            text += "\n\n⚠ " + action.danger
        self.help.setText(text)
        self.help_scroll.verticalScrollBar().setValue(0)
        for arg in action.args:
            w = ArgWidget(self, arg)
            self.arg_widgets.append(w)
            self.form.addRow(arg.name + (" (optional)" if arg.optional else ""), w)

    def current_step(self) -> Optional[Step]:
        action = self.current_action
        if action is None:
            return None
        values = [w.value() for w in self.arg_widgets]
        error = o.validate(action, values)
        if error:
            QMessageBox.warning(self, APP_NAME, error)
            return None
        downloads = [bool(w.download and w.download.isChecked()) for w in self.arg_widgets]
        return Step(action, values, downloads)

    # --- command list --------------------------------------------------------------------------------------------------
    def add_step(self):
        step = self.current_step()
        if step:
            self.steps.append(step)
            self.refresh_steps()

    def add_raw(self):
        text, ok = QInputDialog.getText(self, APP_NAME, "PiCartTool arguments (as on the command line):")
        if ok and text.strip():
            try:
                self.steps.append(Step(None, [], [], shlex.split(text)))
            except ValueError as e:
                QMessageBox.warning(self, APP_NAME, str(e))
            self.refresh_steps()

    def load_script(self):
        """Takes the command of a game script on the Pi, for example cartridges/megabyter/rat.sh (flash_game.sh or PiCartTool)."""
        if not self.connected():
            return
        dlg = RemoteFileDialog(self, self.conn, self.default_dir(o.Arg("", o.INFILE)), save=False, folder=False,
                               places=self.places())
        if dlg.exec() != QDialog.Accepted or not dlg.result_path:
            return
        try:
            text = self.conn.run_shell("cat %s" % shlex.quote(dlg.result_path))
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, APP_NAME, str(e))
            return
        loaded = scripts.parse(text)
        if loaded is None:
            QMessageBox.information(self, APP_NAME, "No flash_game.sh or PiCartTool command found in %s" % dlg.result_path)
            return
        self.apply_loaded(loaded)
        self.log("Loaded %s (%s)\n" % (dlg.result_path, loaded.note))

    def apply_loaded(self, loaded: "scripts.Loaded"):
        """Takes a command read from a script: cartridge type, slots, type options and the steps."""
        if loaded.cart is not None:
            self.cart.setCurrentIndex(self.cart.findData(loaded.cart))   # sets the preset of the type
        if loaded.config is not None:
            self.config.setText(loaded.config)
        if loaded.slots is not None:
            self.slots.setValue(loaded.slots)
        if loaded.active is not None:
            self.active.setCurrentIndex(loaded.active)
        self.steps = []
        for flag, values in loaded.steps:
            action = o.find_action(flag) if flag else None
            if action is not None and len(values) == len(action.args):
                self.steps.append(Step(action, values, [False] * len(values)))
            else:
                self.steps.append(Step(None, [], [], ([flag] if flag else []) + values))
        self.refresh_steps()

    def move_step(self, delta: int):
        i = self.step_list.currentRow()
        j = i + delta
        if 0 <= i < len(self.steps) and 0 <= j < len(self.steps):
            self.steps[i], self.steps[j] = self.steps[j], self.steps[i]
            self.refresh_steps()
            self.step_list.setCurrentRow(j)

    def remove_step(self):
        i = self.step_list.currentRow()
        if 0 <= i < len(self.steps):
            del self.steps[i]
            self.refresh_steps()
            if self.steps:
                self.step_list.setCurrentRow(min(i, len(self.steps) - 1))

    def clear_steps(self):
        self.steps = []
        self.refresh_steps()

    def refresh_steps(self):
        self.step_list.clear()
        for s in self.steps:
            self.step_list.addItem(s.text(self))
        self.update_preview()

    def base_args(self, steps: List[Step]) -> List[str]:
        try:
            args = shlex.split(self.config.text())
        except ValueError:
            args = self.config.text().split()
        if self.host.gpioslow and "--gpioslow" not in args:
            args.insert(0, "--gpioslow")
        args += self.slots.args()
        if self.active.currentIndex() > 0:
            args += ["--activeslot", str(self.active.currentIndex())]
        if any(s.action and s.action.ef3_confirm for s in steps):
            args.append("--ef3noconfirm")
        return args

    def full_args(self, steps: List[Step]) -> List[str]:
        args = self.base_args(steps)
        for s in steps:
            args += s.tokens(self)
        return args

    def update_preview(self):
        if not hasattr(self, "preview"):
            return
        args = self.full_args(self.steps)
        conn = self.conn or runner.make_connection(self.host)
        self.preview.setPlainText(conn.command_line(args))
        if not self.running:
            self.update_estimate()

    # --- estimated time ------------------------------------------------------------------------------------------------
    def gpiofast(self) -> bool:
        """PiCartTool uses the GPIO registers unless --gpioslow is set (patch 0010)."""
        return not (self.host.gpioslow or "--gpioslow" in self.config.text().split())

    def gpio_tokens(self) -> List[str]:
        return [] if self.gpiofast() else ["--gpioslow"]

    def estimate_for(self, steps: List[Step]) -> estimate.Estimate:
        spec = []
        for s in steps:
            if s.action is None:
                spec += [(t, []) for t in s.raw if t.startswith("--")][:1] or [("--raw", [])]
            elif s.action.jtag:
                spec += [("cpldwrite" if s.action.args else "cpldcheck", [])] + [(f, []) for f in s.action.after]
            else:
                spec.append((s.action.flag, [self.absolute(arg, v) for arg, v in zip(s.action.args, s.values)]))
        return estimate.estimate(spec, self.cart.currentData(), self.slots.value(), self.gpiofast(), self.count_of)

    def count_of(self, path: str) -> Optional[tuple]:
        """The bytes of a file on the Pi, from the cache; an unknown file is counted in the background."""
        if path in self.byte_counts:
            return self.byte_counts[path] or (0, 0)
        if self.connected() and path not in self.counting:
            self.counting.add(path)
            conn = self.conn

            def counted(result, path=path):
                self.counting.discard(path)
                self.byte_counts[path] = None if isinstance(result, Exception) else result
                if not self.running:
                    self.update_estimate()

            in_thread(self.bridge, lambda: conn.count_bytes(path), counted)
        return None if self.connected() else (0, 0)

    def update_estimate(self):
        e = self.estimate_for(self.steps)
        text = estimate.text(e, estimate.load_factors(self.host.id))
        # A loop without the button runs without a pause: in the warning colour, before the start asks
        self.estimate_label.setStyleSheet("color: %s" % (danger_color(self).name() if e.endless else "gray"))
        if self.last_took:
            text = (text + "   ·   " if text else "") + "Last run: " + self.last_took[0].lower() + self.last_took[1:]
        self.estimate_label.setText(text)

    def cpld_progress(self, value: tuple):
        """The progress bar of the EF3 CPLD: (phase, percent) of ef3cpld.py, or ("button", 100)."""
        phase, percent = value
        if not self.running:
            return
        self.progress_bar.setValue(percent)
        self.progress_bar.setFormat({"start": "Starting…", "write": "Writing the CPLD: %p %",
                                     "check": "Checking the CPLD: %p %",
                                     "button": "Done: jumpers back, then press the button"}.get(phase, "%p %"))

    def show_progress(self):
        if not self.running or self.run_started is None:
            return
        elapsed = time.monotonic() - self.run_started
        text = "Running: %s" % estimate.duration(elapsed)
        if self.run_expected:
            text += " of about %s" % estimate.duration(self.run_expected)
            if elapsed > self.run_expected * 1.5 + 5:
                text += " (longer than estimated)"
        self.estimate_label.setText(text)

    # --- running -------------------------------------------------------------------------------------------------------
    # The options that erase the whole flash (--erasestart with --erasewait, --eraseifneeded unless it is empty)
    ERASES = ("--erase", "--erasechips", "--erasestart", "--eraseifneeded")

    def check_erase(self, steps: List[Step]) -> Optional[List[Step]]:
        """A Write image (--write) without an erase before it only works on an erased flash: asks first. Returns the
        steps (with an erase before the first write when chosen), or None to cancel. No question when Identify found
        every slot used erased."""
        def flags(s: Step) -> List[str]:
            return [s.action.flag] if s.action else [x for x in s.raw if x.startswith("--")]

        erased = False
        for i, s in enumerate(steps):
            f = flags(s)
            if any(x in f for x in self.ERASES):
                erased = True
            if "--write" in f and not erased:
                break
        else:
            return steps
        used = self.slots.used()
        if all(self.slot_roms.get(n) is not None and self.slot_roms[n].state == "empty" for n in used):
            return steps
        known = sorted({self.slot_roms[n].text for n in used if n in self.slot_roms and self.slot_roms[n].state == "known"})
        answer = self.ask_erase(known)
        if answer == "erase":
            out = list(steps)
            out.insert(i, Step(o.find_action("--erase"), [], []))
            self.log("Erase added before the write.\n")
            return out
        return steps if answer == "anyway" else None

    def check_unused(self, steps: List[Step]) -> bool:
        """Every write goes to all programmer slots: a cartridge in a slot that is not ticked would be erased and
        written too, but not checked. Asks first; "use" ticks those slots."""
        if not self.changes_flash(steps, None):
            return True
        others = [n for n in range(1, 6) if n not in self.slots.used() and self.cartridge_in(n)]
        if not others:
            return True
        answer = self.ask_unused(["slot %d (%s)" % (n, o.TYPE_NAMES[self.cart_types[n]]) for n in others])
        if answer == "use":
            self.slots.setUsed(self.slots.used() + others)
            self.log("Slot %s ticked as well.\n" % ", ".join(str(n) for n in others))
            return True
        return answer == "anyway"

    def ask_unused(self, names: List[str]) -> str:
        """The question of check_unused(): "use", "anyway" or "cancel"."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle(APP_NAME)
        box.setText("A cartridge in a slot that is not used: %s." % ", ".join(names))
        box.setInformativeText("Every write of the programmer goes to all slots: it would be erased and written too, "
                               "but not checked. Take it out, or use its slot as well.")
        use = box.addButton("Use these slots too", QMessageBox.AcceptRole)
        anyway = box.addButton("Write anyway", QMessageBox.DestructiveRole)
        box.addButton(QMessageBox.Cancel)
        box.setDefaultButton(use)
        box.exec()
        return "use" if box.clickedButton() is use else ("anyway" if box.clickedButton() is anyway else "cancel")

    def check_loop(self, steps: List[Step]) -> Optional[List[Step]]:
        """--loop jumps back to the first argument: without --waitbutton before it, the command runs again and again
        without a stop (erase and write over and over). Asks first. Returns the steps (with Wait for the button at the
        start when chosen), or None to cancel."""
        def flags(s: Step) -> List[str]:
            return [s.action.flag] if s.action else [x for x in s.raw if x.startswith("--")]

        waits = False
        for s in steps:
            f = flags(s)
            if "--waitbutton" in f:
                waits = True
            if "--loop" in f and not waits:
                break
        else:
            return steps
        answer = self.ask_loop()
        if answer == "wait":
            self.log("Wait for the button added at the start.\n")
            return [Step(o.find_action("--waitbutton"), [], [])] + list(steps)
        return steps if answer == "anyway" else None

    def ask_loop(self) -> str:
        """The question of check_loop(): "wait", "anyway" or "cancel"."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle(APP_NAME)
        box.setText("Loop without Wait for the button.")
        box.setInformativeText(
            "--loop jumps back to the first argument. Without --waitbutton before it the command runs again and again "
            "without a pause until Stop: every round erases and writes the cartridges again (each erase costs one of "
            "the about 100000 cycles of the flash), and no cartridge can be taken out safely.\n\n"
            "With Wait for the button at the start, each round waits for the button of the programmer: put the "
            "cartridges in, press the button, change them, press it again.")
        wait = box.addButton("Insert Wait for the button", QMessageBox.AcceptRole)
        anyway = box.addButton("Run anyway", QMessageBox.DestructiveRole)
        box.addButton(QMessageBox.Cancel)
        box.setDefaultButton(wait)
        box.exec()
        return "wait" if box.clickedButton() is wait else ("anyway" if box.clickedButton() is anyway else "cancel")

    def ask_erase(self, known: List[str]) -> str:
        """The question of check_erase(): "erase", "anyway" or "cancel"."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle(APP_NAME)
        box.setText("Write image without an erase before it.")
        box.setInformativeText(
            "A flash can only change bits from 1 to 0 when it is written; only an erase sets them back to 1 ($ff). "
            "Without an erase the write only works on an erased cartridge, otherwise the check of the first byte that "
            "differs fails and PiCartTool waits for the button." +
            ("\n\nIdentify found: %s." % ", ".join(known) if known else ""))
        first = box.addButton("Erase first", QMessageBox.AcceptRole)
        anyway = box.addButton("Write anyway", QMessageBox.DestructiveRole)
        box.addButton(QMessageBox.Cancel)
        box.setDefaultButton(first)
        box.exec()
        return "erase" if box.clickedButton() is first else ("anyway" if box.clickedButton() is anyway else "cancel")

    def confirm(self, steps: List[Step]) -> bool:
        for s in steps:
            a = s.action
            if a is None:
                continue
            if a.confirm_word:
                word, ok = QInputDialog.getText(self, APP_NAME, "%s\n\nType %s to go on:" % (a.danger, a.confirm_word))
                if not ok or word.strip() != a.confirm_word:
                    return False
            elif a.danger:
                where = self.slots.text()
                extra = "\n\n" + o.TEENSY_TEXT if a.teensy else ""
                if QMessageBox.question(self, APP_NAME, "%s\n\n%s on %s, programmer %s.%s\n\nGo on?"
                                        % (a.danger, a.label, self.host.name, where, extra)) != QMessageBox.Yes:
                    return False
            if a.rr:
                if QMessageBox.information(self, APP_NAME, o.RR_TEXT + "\n\nAre the flash jumper and the bank jumper set?",
                                           QMessageBox.Ok | QMessageBox.Cancel) != QMessageBox.Ok:
                    return False
            if a.pgm:
                if QMessageBox.information(self, APP_NAME, o.PGM_TEXT + "\n\nIs the PGM jumper set?",
                                           QMessageBox.Ok | QMessageBox.Cancel) != QMessageBox.Ok:
                    return False
            if a.jtag:
                if QMessageBox.information(self, APP_NAME, o.JTAG_TEXT + "\n\nAre the 4 jumpers of the EF3 in the "
                                           "JTAG/PROG position and is its USB cable on the Pi?",
                                           QMessageBox.Ok | QMessageBox.Cancel) != QMessageBox.Ok:
                    return False
            if a.kff:
                if QMessageBox.information(self, APP_NAME, o.KFF_STEPS[a.kff] + "\n\nIs the BOOT0 jumper set (%s)?"
                                           % ("J4" if a.kff == 1 else "J1"),
                                           QMessageBox.Ok | QMessageBox.Cancel) != QMessageBox.Ok:
                    return False
        if any(s.action is None for s in steps) and any(any(x in s.raw for x in self.ERASES + ("--write",))
                                                        for s in steps if not s.action):
            if QMessageBox.question(self, APP_NAME, "The command erases or writes the cartridge. Go on?") != QMessageBox.Yes:
                return False
        return True

    def run_one(self):
        step = self.current_step()
        if step:
            self.run([step])

    def run_steps(self):
        if not self.steps:
            QMessageBox.information(self, APP_NAME, "The command is empty: add functions with \"Add to the command\".")
            return
        self.run(list(self.steps))

    def run_script(self):
        """Runs a game script of the repository on the Pi (flash_game.sh: --detect check, write, read back)."""
        if not self.connected() or self.running:
            return
        dlg = RemoteFileDialog(self, self.conn, self.default_dir(o.Arg("", o.INFILE)), save=False, folder=False,
                               places=self.places())
        if dlg.exec() != QDialog.Accepted or not dlg.result_path:
            return
        path = dlg.result_path
        try:
            loaded = scripts.parse(self.conn.run_shell("cat %s" % shlex.quote(path)))
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, APP_NAME, str(e))
            return
        if loaded is None or loaded.source != "flash_game.sh":
            QMessageBox.information(self, APP_NAME, "%s does not call flash_game.sh. Use \"From script…\" for it." % path)
            return
        # The slots of the GUI (the check boxes, set by Detect), so a script writes only them: with gaps the empty
        # slots between would stop the write ("problem verifying the byte ... slot 2")
        used = self.slots.used()
        slot_args = script_slot_args(used)
        box = QMessageBox(self)
        box.setWindowTitle(APP_NAME)
        box.setText("%s erases and writes the cartridges in programmer slots %s (%s), then reads every slot back."
                    % (posixpath.basename(path), ", ".join(map(str, used)), o.TYPE_NAMES[loaded.cart]))
        box.setInformativeText("One round now: no button, no --detect check.\n"
                               "Rounds: each round waits for the button and checks the cartridges with --detect first; "
                               "Stop ends it.")
        once = box.addButton("One round now", QMessageBox.AcceptRole)
        rounds = box.addButton("Rounds with the button", QMessageBox.AcceptRole)
        box.addButton(QMessageBox.Cancel)
        box.exec()
        if box.clickedButton() not in (once, rounds):
            return
        self.run([], program=path, program_args=slot_args + (["--once"] if box.clickedButton() is once else []))

    def run_detect(self):
        self.run([Step(o.find_action("--detect"), [], [])], plain=True, then=self.detect_done)

    # --- Update Pi ----------------------------------------------------------------------------------------------------
    UPDATE = ('set -e; cd %(repo)s; echo "Before: $(git log -1 --format="%%h %%cs %%s" | cut -c1-90)"; '
              'git -C C64MegaCart checkout -q . ; git -C C64MegaCart clean -qf -- "*.cpp" "*.h"; '
              'git pull --ff-only --no-recurse-submodules; git submodule sync -q; git submodule update --init; ./build_picarttool.sh; '
              'echo "After: $(git log -1 --format="%%h %%cs %%s" | cut -c1-90)"')

    # C64MegaCart alone: git pull and the gcc of PiCartTool/ReadMe.md, with git describe as the version (--version)
    UPDATE_C64MEGACART = ('set -e; cd %(repo)s; echo "Before: $(git log -1 --format="%%h %%cs %%s" | cut -c1-90)"; '
                          'git pull --ff-only; cd PiCartTool; '
                          'gcc *.cpp -o PiCartTool -lstdc++ -lwiringPi -O3 '
                          '-DPICARTTOOL_VERSION="\\"C64MegaCart $(git describe --always --dirty)\\""; '
                          'echo "After: $(git log -1 --format="%%h %%cs %%s" | cut -c1-90)"')

    def update_pi(self, ask: bool = True, then: Callable = None):
        """git pull and build_picarttool.sh in the repository of the Pi (as the user, not with sudo), with the version
        before and after it; in C64MegaCart alone git pull and gcc."""
        if self.host.kind != h.SSH:
            QMessageBox.information(self, APP_NAME, "Update Pi is for a Raspberry Pi over SSH.")
            return
        if not self.connected() or self.running:
            return
        repo = self.repository()
        cartridge = self.place().cartridge
        build = ("build_picarttool.sh (WiringPi and PiCartTool with the patches; some minutes on a Pi Zero 2W)"
                 if cartridge else "gcc of PiCartTool (a few minutes on a Pi Zero 2W)")
        if ask and QMessageBox.question(
                self, APP_NAME, "Update %s: git pull of the branch in %s, then %s?" % (self.host.name, repo, build)) \
                != QMessageBox.Yes:
            return
        script = (self.UPDATE if cartridge else self.UPDATE_C64MEGACART) % {"repo": shlex.quote(repo)}

        def done(code, output):
            self.log("Update Pi: %s\n" % ("done" if code == 0 else "failed (exit %d), see above" % code))
            if then:
                then(code)

        self.run([], program="bash", program_args=["-c", script], sudo=False, then=done)

    def slot_double_clicked(self, item):
        """An EasyFlash 3: the menu editor; any other slot: its details."""
        n = item.row() + 1
        if self.cart_types.get(n) == o.EF3:
            self.active.setCurrentIndex(n - 1)
            self.ef3_editor()
        else:
            SlotDialog(self, n).exec()

    def ef3_editor(self):
        n = self.active.currentIndex() + 1
        if not self.connected():
            QMessageBox.information(self, APP_NAME, "Connect first.")
            return
        if self.cart_types.get(n) not in (o.EF3, None):
            QMessageBox.information(self, APP_NAME, "Slot %d holds no EasyFlash 3 (Detect first, then select its slot)."
                                    % n)
            return
        EF3Dialog(self, panel=self).exec()

    def log_picarttool_version(self):
        """The version of PiCartTool on the Pi into the output (--version, no sudo, no access of the cartridges)."""
        conn = self.conn

        def done(result):
            if isinstance(result, Exception):
                return
            self.picarttool_version = result
            self.log("PiCartTool: %s\n" % (result or "an older build without --version (Update Pi builds a new one)"))

        in_thread(self.bridge, lambda: about.remote_version(conn), done)

    def check_health(self):
        """Temperature, voltage and throttling of the Pi into the top line (not for a program on this computer)."""
        if not self.connected() or self.host.kind != h.SSH:
            self.health_label.setText("")
            return
        conn = self.conn

        def done(result):
            if isinstance(result, Exception):
                return
            self.health = health.parse(result)
            if self.health is None:
                self.health_label.setText("")
                return
            colors = {"bad": danger_color(self).name(), "warn": "#d4a72c", "ok": "gray"}
            self.health_label.setText(self.health.text())
            self.health_label.setStyleSheet("color: %s" % colors[self.health.level()])
            if self.health.level() == "bad" and not getattr(self, "health_warned", False):
                self.health_warned = True
                self.log("Warning: %s: %s. Writes can fail; use a stronger power supply.\n"
                         % (self.host.name, self.health.text()))

        in_thread(self.bridge, lambda: conn.run_shell(health.COMMAND), done)

    def detect_after_connect(self):
        """Detect (and Identify) right after connecting, unless a PiCartTool runs on the Pi already. While the Info window
        of the start is open, it waits until it is closed (MainWindow.startup_info())."""
        if getattr(self.window, "info_pending", False):
            self.detect_waiting = True
            return
        conn = self.conn

        def checked(result):
            if isinstance(result, Exception) or not self.connected() or self.running:
                return
            if result:
                self.log("PiCartTool runs on the Pi already (a script?): no Detect after connecting.\n")
                return
            then = (lambda code, output: self.detect_done(code, output, identify_after=True)) \
                if self.host.identify_on_connect else self.detect_done
            self.run([Step(o.find_action("--detect"), [], [])], plain=True, then=then)

        in_thread(self.bridge, conn.picarttool_running, checked)

    def detect_done(self, code: int, output: str, identify_after: bool = False):
        problem = detect.programmer_problem(output)
        if problem:
            self.log("Warning: %s\n" % problem)
            box = QMessageBox(QMessageBox.Warning, APP_NAME, "%s: %s" % (self.host.label(), problem), parent=self)
            box.setAttribute(Qt.WA_DeleteOnClose)
            box.open()
            if detect.NO_PROGRAMMER in problem:
                self.set_detected({})
                self.update_state()
                return
        slots = detect.parse(output)
        if slots:
            self.set_detected(slots)
        elif code == 0:
            self.log("No slot found in the output of --detect.\n")
        self.update_state()

        def identify_next():
            if identify_after and code == 0 and identify.available() and \
                    any(t in identify.IDENTIFY_TYPES for t in self.cart_types.values()):
                self.identify_slots()

        # A slot that drives no data and needs a PHI2 clock may be a TeensyROM: look for it over USB
        if code == 0 and any(teensy.has_hint(d) for d in slots.values()):
            self.teensy_check(then=identify_next)
        else:
            identify_next()

    # --- TeensyROM: USB, udev rule and teensy_loader_cli -------------------------------------------------------------
    def teensy_check(self, manual: bool = False, then: Callable = None, kff_only: bool = False):
        """With the power of the cartridges on (--run), lsusb shows whether a Teensy is in the programmer. With one, the
        Pi is checked for the PJRC udev rule and teensy_loader_cli, and what is missing is offered for installation.
        After Detect it asks once per session; Tools → TeensyROM check… always asks."""
        def finish():
            if then:
                then()

        if not self.connected() or self.running:
            finish()
            return
        hinted = [n for n, d in sorted(self.descriptions.items()) if teensy.has_hint(d)] \
            if getattr(self, "descriptions", None) else []
        self.log("\n%s: looking over USB with the power on%s\n" % ("Kung Fu Flash" if kff_only else "TeensyROM / Kung Fu Flash",
                 " (slot %s needs a PHI2 clock)" % ", ".join(map(str, hinted)) if hinted else ""))

        def probed(code, output):
            devices = teensy.parse_lsusb(output)
            kff = kungfu.parse_lsusb(output)
            if not devices and (kff or kff_only):
                self.kff_found(kff, hinted, manual, finish)
                return
            if not devices:
                self.log("TeensyROM: no Teensy over USB. Is the USB cable from the Pi to the Teensy connected?\n")
                if manual:
                    QMessageBox.information(self, APP_NAME, "No Teensy shows up over USB with the power on.\n\n"
                                            "Connect a data cable from the USB port of the Pi to the micro USB of the "
                                            "Teensy (Pi Zero: the port \"USB\", not \"PWR\").")
                finish()
                return
            for d in devices:
                self.log("TeensyROM: USB 16c0:%s, %s\n" % (d.product_id, d.name))
            # A TeensyROM loads the bus of the programmer: a Megabyter next to it read no flash ID and other data on
            # every read (piper1, 2026-11-24). So with other cartridges in the programmer Detect is not right.
            others = sorted(set(n for n, t in self.cart_types.items() if t not in (o.EMPTY, o.UNKNOWN)) - set(hinted))
            if len(hinted) > 1 or others:
                slots_text = ", ".join(map(str, sorted(set(hinted) | set(others))))
                self.log("TeensyROM: there are other cartridges in the programmer (slots %s). The TeensyROM disturbs "
                         "the other slots, take them out and Detect again\n" % slots_text)
                QMessageBox.information(
                    self, APP_NAME,
                    "A Teensy shows up over USB, but the programmer has more cartridges than one TeensyROM "
                    "(slots %s).\n\nA TeensyROM disturbs the bus of the programmer: the other cartridges read no "
                    "flash ID and wrong data while it is in, so Detect can not say which slot holds it.\n\n"
                    "Take the other cartridges out and Detect again (or choose the cartridge type of the TeensyROM "
                    "slot by hand). Do not read or write the other cartridges while the TeensyROM is in." % slots_text)
                for n in hinted:
                    self.slot_table.setItem(n - 1, 2, QTableWidgetItem("TeensyROM here? (USB: %s)"
                                                                       % ", ".join(d.name for d in devices)))
            elif len(hinted) == 1 and any(d.product_id in ("0489", "0483", "0478") for d in devices):
                n = hinted[0]
                self.cart_types[n] = o.TEENSYROM
                self.slot_table.setItem(n - 1, 0, QTableWidgetItem(o.TYPE_NAMES[o.TEENSYROM]))
                self.slot_table.setItem(n - 1, 2, QTableWidgetItem(", ".join(d.name for d in devices)))
                self.slots.setUsed([n])
                self.slot_table.selectRow(n - 1)
                self.slot_selected()
            self.teensy_tools(manual, finish)

        self.run([Step(o.find_action("--run"), [teensy.PROBE_RUN], [])], plain=True, then=probed)

    def teensy_tools(self, manual: bool, finish: Callable):
        """Checks the udev rule and teensy_loader_cli on the Pi: offers to install a missing rule, and names the commands
        to build teensy_loader_cli 2.3 when it is missing or older (the package has 2.2)."""
        conn = self.conn

        def checked(result):
            if isinstance(result, Exception):
                self.log("TeensyROM: check failed: %s\n" % result)
                finish()
                return
            status = teensy.parse_check(result)
            missing = status.missing()
            loader_text = ("%s %s" % (status.loader_path, status.loader_version or "(version unknown)")
                           if status.loader else "missing")
            self.log("TeensyROM: udev rule %s, teensy_loader_cli %s%s\n"
                     % ("installed" if status.udev else "missing", loader_text,
                        "" if status.loader_ok() else " (%d.%d or newer is needed)" % teensy.LOADER_MIN))
            if not missing:
                if manual:
                    QMessageBox.information(self, APP_NAME, "%s has the udev rule and teensy_loader_cli %s."
                                            % (self.host.name, status.loader_version))
                finish()
                return
            if not manual and getattr(self, "teensy_declined", False):
                finish()
                return

            def loader_hint():
                """teensy_loader_cli is only named, not installed: the package has 2.2."""
                if status.loader_ok():
                    finish()
                    return
                QMessageBox.information(
                    self, APP_NAME,
                    "For a firmware update of the TeensyROM %s needs teensy_loader_cli %d.%d or newer (%s).\n\n"
                    "The package teensy-loader-cli of Debian and Raspberry Pi OS is 2.2: it stops at the first block "
                    "of a Teensy 4.1 with \"error writing to Teensy\". Version 2.3 can be built on the Pi:\n\n%s"
                    % ((self.host.name,) + teensy.LOADER_MIN + (loader_text, teensy.loader_build(self.place().local()))))
                self.log("TeensyROM: teensy_loader_cli %d.%d can be built with:\n%s\n"
                         % (teensy.LOADER_MIN + (teensy.loader_build(self.place().local()),)))
                finish()

            if status.udev:
                loader_hint()
                return
            script = teensy.install_script(status)
            text = ("A TeensyROM is in the programmer of %s, but the udev rule of PJRC (%s) is missing.\n\n"
                    "Without it ModemManager and the echo of /dev/ttyACM0 send the output of the TeensyROM back to "
                    "it as commands (a single \"e\" resets its settings, the Pi may hang).\n\nInstall it now (as root)?"
                    % (self.host.name, teensy.RULE_FILE))
            if self.host.kind != h.SSH or not self.host.use_sudo:
                QMessageBox.information(self, APP_NAME, text.rsplit("\n\n", 1)[0] +
                                        "\n\nRun this as root on the Pi:\n\n" + script)
                loader_hint()
                return
            box = QMessageBox(QMessageBox.Question, APP_NAME, text, QMessageBox.Yes | QMessageBox.No, self)
            box.setDetailedText(script)
            if box.exec() != QMessageBox.Yes:
                self.teensy_declined = True
                loader_hint()
                return

            def installed(code, output):
                self.log("TeensyROM: installation %s\n" % ("done" if code == 0 else "failed (exit %d), see above" % code))
                if code == 0:
                    self.log("TeensyROM: the rule takes effect the next time the TeensyROM shows up over USB\n")
                loader_hint()

            self.run([], program="bash", program_args=["-c", script], sudo=True, then=installed)

        in_thread(self.bridge, lambda: conn.run_shell(teensy.CHECK), checked)

    # --- Kung Fu Flash: USB, dfu-util and the udev rule -----------------------------------------------------------------
    def kff_found(self, devices: List["kungfu.Device"], hinted: List[int], manual: bool, finish: Callable):
        """A Kung Fu Flash over USB (or Tools → Kung Fu Flash check… without one): the slot that needs a PHI2 clock is
        a Kung Fu Flash, then dfu-util and the udev rule are checked."""
        for d in devices:
            self.log("Kung Fu Flash: USB %s:%s, %s\n" % (kungfu.VENDOR, d.product_id, d.name))
            if d.product_id == "5740":
                name, firmware, jumper = kungfu.MODELS[d.model]
                self.log("Kung Fu Flash: a %s; its firmware is %s, for DFU mode: %s\n" % (name, firmware, jumper))
        if not devices:
            self.log("Kung Fu Flash: not over USB (the USB cable from the Pi, J1 open: the power comes from the slot)\n")
        # Like a TeensyROM it disturbs the bus of the programmer: an EasyFlash 1 next to it read as an Ultimax cartridge
        # with the flash ID $ff $ff / $21 $00 and the same 8 KB in every bank (piper1, 2026-11-26)
        others = sorted(set(n for n, t in self.cart_types.items() if t not in (o.EMPTY, o.UNKNOWN)) - set(hinted))
        if devices and others:
            slots_text = ", ".join(map(str, others))
            self.log("Kung Fu Flash: there are other cartridges in the programmer (slots %s). The Kung Fu Flash disturbs "
                     "the other slots, take them out and Detect again\n" % slots_text)
            QMessageBox.information(
                self, APP_NAME,
                "A Kung Fu Flash shows up over USB, and the programmer has other cartridges too (slots %s).\n\n"
                "A Kung Fu Flash disturbs the bus of the programmer: an EasyFlash 1 next to it read as an Ultimax "
                "cartridge with a wrong flash ID and the same data in every bank, so Detect is not right for the other "
                "slots.\n\nTake the other cartridges out and Detect again. Do not read or write the other cartridges "
                "while the Kung Fu Flash is in." % slots_text)
        if devices and len(hinted) == 1:
            n = hinted[0]
            kind = o.KUNGFU2 if max(d.model for d in devices) == 2 else o.KUNGFU
            self.cart_types[n] = kind
            self.slot_table.setItem(n - 1, 0, QTableWidgetItem(o.TYPE_NAMES[kind]))
            self.slot_table.setItem(n - 1, 2, QTableWidgetItem(", ".join(d.name for d in devices)))
            self.slots.setUsed([n])
            self.slot_table.selectRow(n - 1)
            self.slot_selected()
        if devices or manual:
            self.kff_tools(manual, finish)
        else:
            finish()

    def kff_tools(self, manual: bool, finish: Callable):
        """Checks dfu-util (for a firmware update in DFU mode) and the udev rule on the Pi, and offers to install what is
        missing."""
        conn = self.conn

        def checked(result):
            if isinstance(result, Exception):
                self.log("Kung Fu Flash: check failed: %s\n" % result)
                finish()
                return
            status = kungfu.parse_check(result)
            missing = status.missing()
            self.log("Kung Fu Flash: dfu-util %s, udev rule %s\n"
                     % ("%s %s" % (status.dfu_path, status.dfu_version) if status.dfu else "missing",
                        "installed" if status.rule else "missing"))
            if status.modemmanager:
                self.log("Kung Fu Flash: " + kungfu.MODEMMANAGER_TEXT % (self.host.name, kungfu.RULE_FILE) + "\n")
            if not missing:
                if manual:
                    QMessageBox.information(self, APP_NAME, "%s has dfu-util %s and the udev rule %s.%s"
                                            % (self.host.name, status.dfu_version, kungfu.RULE_FILE,
                                               "\n\n" + kungfu.MODEMMANAGER_TEXT % (self.host.name, kungfu.RULE_FILE)
                                               if status.modemmanager else ""))
                finish()
                return
            if not manual and getattr(self, "kff_declined", False):
                finish()
                return
            script = kungfu.install_script(status)
            text = ("For the Kung Fu Flash %s is missing %s.\n\n"
                    "dfu-util writes a firmware in DFU mode (BOOT0 to +3.3V on J4, J1 open: the power comes from the "
                    "slot). The udev rule keeps ModemManager away from its serial port /dev/ttyACM0 (it crashed piper1 "
                    "with a TeensyROM).%s\n\nInstall it now (as root)?"
                    % (self.host.name, " and ".join(missing),
                       "\n\n" + kungfu.MODEMMANAGER_TEXT % (self.host.name, kungfu.RULE_FILE) if status.modemmanager else ""))
            if self.host.kind != h.SSH or not self.host.use_sudo:
                QMessageBox.information(self, APP_NAME, text.rsplit("\n\n", 1)[0] +
                                        "\n\nRun this as root on the Pi:\n\n" + script)
                finish()
                return
            box = QMessageBox(QMessageBox.Question, APP_NAME, text, QMessageBox.Yes | QMessageBox.No, self)
            box.setDetailedText(script)
            if box.exec() != QMessageBox.Yes:
                self.kff_declined = True
                finish()
                return

            def installed(code, output):
                self.log("Kung Fu Flash: installation %s\n" % ("done" if code == 0 else "failed (exit %d), see above" % code))
                finish()

            self.run([], program="bash", program_args=["-c", script], sudo=True, then=installed)

        in_thread(self.bridge, lambda: conn.run_shell(kungfu.CHECK), checked)

    # --- Turbo Chameleon 64: USB and chacocmd -------------------------------------------------------------------------
    def chameleon_check(self):
        """Looks for a Turbo Chameleon over USB (it has its own power, so no PiCartTool is needed) and for chacocmd, the
        packages to build it and the udev rule; offers to install what is missing. With a Chameleon over USB the
        cartridge type becomes Turbo Chameleon 64 (USB), so its functions are shown."""
        conn = self.conn
        repo = self.repository()

        def checked(result):
            if isinstance(result, Exception):
                self.log("Turbo Chameleon: check failed: %s\n" % result)
                return
            status = chameleon.parse_check(result)
            self.log("Turbo Chameleon: USB %s %s, chacocmd %s, gcc/libusb %s, udev rule %s\n"
                     % (chameleon.USB_ID, "found" if status.usb else "not found",
                        "built" if status.chacocmd else "missing", "installed" if status.libusb else "missing",
                        "installed" if status.rule else "missing"))
            if status.usb:
                self.cart.setCurrentIndex(self.cart.findData(o.CHAMELEON))
            usb_text = ("A Turbo Chameleon shows up over USB (%s); its functions are under Cartridge: %s."
                        % (chameleon.USB_ID, o.TYPE_NAMES[o.CHAMELEON]) if status.usb else
                        "No Turbo Chameleon shows up over USB (%s). Connect it to a USB port of the Pi and give it its "
                        "own power. %s" % (chameleon.USB_ID, chameleon.NOT_IN_SLOT))
            missing = status.missing()
            if not missing:
                QMessageBox.information(self, APP_NAME, "%s\n\n%s has chacocmd (%s/%s) and the udev rule."
                                        % (usb_text, self.host.name, repo, chameleon.CHACOCMD))
                return
            script = chameleon.install_script(status, repo)
            text = ("%s\n\nFor the Turbo Chameleon %s is missing %s.\n\nInstall it now (as root; chacocmd is built "
                    "as your user)?" % (usb_text, self.host.name, " and ".join(missing)))
            if self.host.kind != h.SSH or not self.host.use_sudo:
                QMessageBox.information(self, APP_NAME, text.rsplit("\n\n", 1)[0] +
                                        "\n\nRun this as root on the Pi:\n\n" + script)
                return
            box = QMessageBox(QMessageBox.Question, APP_NAME, text, QMessageBox.Yes | QMessageBox.No, self)
            box.setDetailedText(script)
            if box.exec() != QMessageBox.Yes:
                return

            def installed(code, output):
                self.log("Turbo Chameleon: installation %s\n" % ("done" if code == 0 else "failed (exit %d), see above" % code))

            self.run([], program="bash", program_args=["-c", script], sudo=True, then=installed)

        self.log("\nTurbo Chameleon: looking over USB and for chacocmd\n")
        in_thread(self.bridge, lambda: conn.run_shell(chameleon.check_command(repo)), checked)

    # --- Identify: the ROM in each flash cartridge -----------------------------------------------------------------------
    def identify_slots(self):
        """Reads the first 2 banks of each flash cartridge (--activeslot n --read 2) and names the ROM; slots with
        several candidates are read again with 16 banks, then with the whole flash."""
        todo = {n: t for n, t in self.cart_types.items() if t in identify.IDENTIFY_TYPES}
        if not todo:
            QMessageBox.information(self, APP_NAME, "Detect first: Identify reads Megabyter, Gmod2, C64MegaCart, Magic "
                                    "Desk and normal 8K/16K/Ultimax ROM cartridges.")
            return
        for n in todo:
            self.slot_table.setItem(n - 1, 2, QTableWidgetItem("…"))
        self.identify_round(todo, 0)

    def identify_round(self, todo: Dict[int, str], round_index: int):
        # One PiCartTool run per cartridge type (the type options come before the first access)
        # A ROM cartridge has the number of banks of its --detect line: one run per type and number of banks
        by_type: Dict[tuple, List[int]] = {}
        for n, t in sorted(todo.items()):
            by_type.setdefault((t, identify.full_banks(t, self.descriptions.get(n, ""))), []).append(n)
        groups = list(by_type.items())
        results: Dict[int, "identify.SlotRom"] = {}

        def next_group(index: int):
            if index == len(groups):
                self.identify_finished(todo, round_index, results)
                return
            (cart_type, full), slots = groups[index]
            banks = identify.rounds(cart_type, self.descriptions.get(slots[0], ""))[round_index]
            files = {n: posixpath.join(self.workdir, "identify_slot%d.bin" % n) for n in slots}
            tokens = self.gpio_tokens() + o.PRESETS[cart_type].split()
            for n in slots:
                tokens += ["--activeslot", str(n - 1), identify.read_flag(cart_type), str(banks), files[n]]
            self.log("\nIdentify, %s: %d banks of slot %s\n" % (o.TYPE_NAMES[cart_type], banks,
                                                               ", ".join(str(n) for n in slots)))

            def ran(code, _output):
                if code != 0:
                    for n in slots:
                        results[n] = identify.SlotRom("error", "read failed")
                    next_group(index + 1)
                    return
                conn = self.conn
                last = banks == full

                def fetch():
                    out = {}
                    folder = tempfile.mkdtemp(prefix="picartgui-")
                    for n, remote in files.items():
                        local = os.path.join(folder, posixpath.basename(remote))
                        conn.download(remote, local)
                        if cart_type == o.ROMCART:
                            identify.strip_mirror(local)
                        out[n] = identify.slot_rom(local, last)
                    return out

                def fetched(result):
                    if isinstance(result, Exception):
                        self.log("Identify: %s\n" % result)
                        for n in slots:
                            results[n] = identify.SlotRom("error", str(result))
                    else:
                        results.update(result)
                    next_group(index + 1)

                in_thread(self.bridge, fetch, fetched)

            self.run([Step(None, [], [], raw=tokens)], plain=True, then=ran)

        next_group(0)

    def add_slot_to_database(self):
        """Reads the whole flash of the selected slot twice; when both are the same and the ROM is new, it goes into the
        database."""
        n = self.active.currentIndex() + 1
        cart_type = self.cart_types.get(n) or self.cart.currentData()
        if cart_type not in identify.IDENTIFY_TYPES:
            QMessageBox.information(self, APP_NAME, "Slot %d: only a Megabyter, Gmod2, C64MegaCart, Magic Desk or ROM "
                                    "cartridge can be added (Detect first, then select the slot)." % n)
            return
        banks = identify.full_banks(cart_type, self.descriptions.get(n, ""))
        if QMessageBox.question(self, APP_NAME, "Read the whole cartridge in slot %d (%s, %d banks) twice and add it to "
                                "the ROM database if it is new?" % (n, o.TYPE_NAMES[cart_type], banks)) != QMessageBox.Yes:
            return
        files = [posixpath.join(self.workdir, "add_slot%d_%s.bin" % (n, x)) for x in "ab"]
        tokens = self.gpio_tokens() + o.PRESETS[cart_type].split() + \
            ["--activeslot", str(n - 1), identify.read_flag(cart_type), str(banks), files[0],
             identify.read_flag(cart_type), str(banks), files[1]]
        conn = self.conn

        def ran(code, _output):
            if code != 0:
                self.log("Add to database: the read failed\n")
                return
            folder = tempfile.mkdtemp(prefix="picartgui-")
            local = [os.path.join(folder, posixpath.basename(f)) for f in files]

            def fetch():
                for remote, path in zip(files, local):
                    conn.download(remote, path)
                    if cart_type == o.ROMCART:
                        identify.strip_mirror(path)
                with open(local[0], "rb") as a, open(local[1], "rb") as b:
                    same = a.read() == b.read()
                return same, identify.identify(local[0])

            def fetched(result):
                if isinstance(result, Exception):
                    QMessageBox.warning(self, APP_NAME, "Add to database: %s" % result)
                    return
                same, answer = result
                if not same:
                    QMessageBox.warning(self, APP_NAME, "The two reads of slot %d differ: check the contacts and the "
                                        "type options, nothing was added." % n)
                    return
                if answer and answer.verdict in ("known", "contains"):
                    QMessageBox.information(self, APP_NAME, "Slot %d is known already:\n\n%s" % (n, answer.lines[0]))
                    return
                text = "Slot %d, %s: both reads are the same.\n%s" % (n, o.TYPE_NAMES[cart_type],
                                                                       answer.lines[0] if answer else "")
                add_to_database(self, self, local[0], cart_type, text)

            in_thread(self.bridge, fetch, fetched)

        self.log("\nAdd to database: slot %d, %d banks, read twice\n" % (n, banks))
        self.run([Step(None, [], [], raw=tokens)], plain=True, then=ran)

    def identify_finished(self, todo: Dict[int, str], round_index: int, results: Dict[int, "identify.SlotRom"]):
        # Again with more banks, unless this round read the whole cartridge already
        again = {n: todo[n] for n, r in results.items() if r.state == "ambiguous" and round_index + 1 < 3 and
                 identify.rounds(todo[n], self.descriptions.get(n, ""))[round_index] <
                 identify.full_banks(todo[n], self.descriptions.get(n, ""))}
        for n, r in sorted(results.items()):
            if n not in again:
                self.slot_roms[n] = r
                self.slot_table.setItem(n - 1, 2, QTableWidgetItem(r.text))
                self.log("Slot %d: %s\n" % (n, r.text))
        if again:
            self.log("Slot %s: several ROMs start like this, reading more banks\n" % ", ".join(str(n) for n in again))
            self.identify_round(again, round_index + 1)

    def run(self, steps: List[Step], plain: bool = False, then: Callable = None, program: Optional[str] = None,
            program_args: Optional[List[str]] = None, sudo: bool = True, prechecked: bool = False):
        """Runs PiCartTool with the steps, or with program another program (a game script) with program_args.
        prechecked: the cartridges were checked by detectset_precheck() already."""
        if self.running or not self.connected():
            return
        if program is None and not plain and not prechecked and self.uses_detectset(steps) and \
                self.changes_flash(steps, None):
            checked = self.check_detectset_order(steps)
            if checked is None:
                return
            if checked is not steps and [id(s) for s in steps] == [id(s) for s in self.steps]:
                self.steps = list(checked)
                self.refresh_steps()
            self.detectset_precheck(checked, then)
            return
        if program is None and not plain:
            checked = self.check_erase(steps)
            if checked is None:
                return
            checked = self.check_loop(checked)
            if checked is None:
                return
            # --detectset sets the slot list to every slot that holds a cartridge, so no slot is left out
            if not self.uses_detectset(checked) and not self.check_unused(checked):
                return
            if checked is not steps:
                # Erase first or Wait for the button: also into the command list, when the steps were the command
                if [id(s) for s in steps] == [id(s) for s in self.steps]:
                    self.steps = list(checked)
                    self.refresh_steps()
                steps = checked
            if not self.confirm(steps):
                return
        if program is not None:
            args = list(program_args or [])
            if program.endswith(".sh"):
                # A script (flash_game.sh, a game script) runs with bash, so it also works without the executable bit
                # (a checkout from Windows has mode 100644)
                program, args = "bash", [program] + args
        else:
            args = [t for s in steps for t in s.tokens(self)] if plain else self.full_args(steps)
        teensy_run = program is None and any(st.action is not None and st.action.teensy for st in steps)
        self.running = True
        self.stop_event.clear()
        self.stdin = queue.Queue()
        self.update_state()
        self.log("\n$ %s\n" % self.conn.command_line(args, program, sudo))
        collected: List[str] = []
        conn = self.conn
        run_estimate = self.estimate_for(steps) if program is None else None
        factors = estimate.load_factors(self.host.id)
        self.run_expected = run_estimate.corrected(factors) if run_estimate and run_estimate.parts and \
            not run_estimate.missing and not run_estimate.waiting else None
        self.run_started = time.monotonic()
        self.show_progress()
        self.run_timer.start()

        cpld_run = program is None and any(st.action is not None and st.action.jtag for st in steps)
        lines = progress.Filter()
        if cpld_run:
            self.cpld_progress(("start", 0))
            self.progress_bar.show()

        def on_output(text: str):
            if cpld_run:
                text, found = lines.feed(text)
                # The button text only after ef3cpld.py ran right
                if "Waiting for button" in text and "".join(collected + [text]).count(o.EF3CPLD_FIRMWARE + "ef3-cpld-"):
                    found.append(("button", 100))
                for value in found:
                    self.bridge.done.emit(self.cpld_progress, value)
                if not text:
                    return
            collected.append(text)
            self.bridge.output.emit(text)

        def work():
            return conn.run(args, on_output, self.stdin, self.stop_event, program, sudo)

        if teensy_run:
            self.teensy_progress_start()
        kff_run = next((st.action.kff for st in steps if program is None and st.action is not None and st.action.kff), 0)
        if kff_run:
            self.kff_progress_start(kff_run)

        def done(result):
            self.running = False
            self.progress_bar.hide()
            held = lines.flush()
            if held:
                collected.append(held)
                self.log(held)
            if teensy_run:
                self.teensy_progress_end(result if not isinstance(result, Exception) else -1, "".join(collected))
            if kff_run:
                self.kff_progress_end(result if not isinstance(result, Exception) else -1, "".join(collected))
            self.run_timer.stop()
            elapsed = time.monotonic() - self.run_started
            if isinstance(result, Exception):
                self.log("\nError: %s\n" % result)
                code = -1
            else:
                code = result
                self.log("\n[exit %d]\n" % code)
            took = "Took %s" % estimate.duration(elapsed)
            if self.run_expected:
                took += " (estimated about %s)" % estimate.duration(self.run_expected)
            if code == 0 and run_estimate is not None and not self.stop_event.is_set():
                estimate.learn(self.host.id, run_estimate, elapsed)
            self.last_took = took
            self.update_estimate()
            self.log("%s\n" % took)
            if program is None and any(s.action is not None and s.action.flag == "--detectset" for s in steps):
                self.detectset_done("".join(collected))
            self.update_state()
            if then:
                then(code, "".join(collected))
            if code == 0:
                self.download_results(steps)
            elif then is None and program is None:
                self.explain_empty_ef1(steps, "".join(collected))
            if then is None and self.changes_flash(steps, program):
                if code == 0 and program is None and self.host.verify_after_write and self.write_of(steps):
                    self.write_statuses(code, "".join(collected))
                    for n in self.slots.used():
                        self.set_status(n, "written, reading back…", "busy")
                    self.verify_write(steps)
                else:
                    self.flash_changed(code, "".join(collected))

        in_thread(self.bridge, work, done)

    # --- Detect and set (--detectset, patch 0024) ------------------------------------------------------------------
    @staticmethod
    def step_flags(s: Step) -> List[str]:
        return [s.action.flag] if s.action else [x for x in s.raw if x.startswith("--")]

    def uses_detectset(self, steps: List[Step]) -> bool:
        return any("--detectset" in self.step_flags(s) for s in steps)

    def check_detectset_order(self, steps: List[Step]) -> Optional[List[Step]]:
        """The options of --detectset only count for the functions after it: an erase or write before it would run
        with the Type options and slots of the GUI. Asks first; "move" puts Detect and set before the first of them.
        Returns the steps, or None to cancel."""
        first_change = next((i for i, s in enumerate(steps) if any(f in self.CHANGES for f in self.step_flags(s))), None)
        first_set = next(i for i, s in enumerate(steps) if "--detectset" in self.step_flags(s))
        if first_change is None or first_set < first_change:
            return steps
        if self.ask_detectset_order() != "move":
            return None
        out = list(steps)
        moved = out.pop(first_set)
        out.insert(first_change, moved)
        self.log("Detect and set moved before the first erase or write.\n")
        return out

    def ask_detectset_order(self) -> str:
        """The question of check_detectset_order(): "move" or "cancel"."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle(APP_NAME)
        box.setText("Detect and set comes after an erase or write.")
        box.setInformativeText("PiCartTool sets the options of the cartridges it finds only for the functions after "
                               "Detect and set (--detectset); an erase or write before it would run with the Type "
                               "options and Slots used of the GUI.")
        move = box.addButton("Move Detect and set before it", QMessageBox.AcceptRole)
        box.addButton(QMessageBox.Cancel)
        box.setDefaultButton(move)
        box.exec()
        return "move" if box.clickedButton() is move else "cancel"

    def written_image(self, steps: List[Step]) -> Tuple[Optional[str], bool]:
        """The image on the Pi of the last Write image of the steps (or None), and whether an EEPROM is written."""
        image, eeprom = None, False
        for s in steps:
            if s.action and s.action.flag == "--write":
                image = self.absolute(s.action.args[0], s.values[0])
            eeprom = eeprom or "--writeserial" in self.step_flags(s)
        return image, eeprom

    # The waits in ms before the 2nd and 3rd try when --detectset found no cartridge, as flash_game.sh does it (on
    # 2026-11-24 the first --detect after a swap found no cartridge in 5 of 6 rounds, the second one all of them)
    DETECTSET_RETRIES = (1000, 2000)

    def detectset_precheck(self, steps: List[Step], then: Callable = None, attempt: int = 0):
        """Before a command that erases or writes after --detectset: one run of --detectset alone, which detects the
        cartridges and says what it would set, without touching them. The command runs only when PiCartTool knows
        --detectset, found cartridges of one type it has options for, and that type fits the image (folder, EEPROM,
        size: options.image_types()). The cartridges may have been changed since the last Detect, so the slot table
        of the GUI is not enough. Afterwards the GUI has the type, slots and Type options of the cartridges, so even
        the command line shows them."""
        image, eeprom = self.written_image(steps)
        if image is not None:
            self.count_of(image)   # the size, for the check below when it is known by then

        def checked(_code, output):
            if "Unknown argument: --detectset" in output:
                QMessageBox.warning(self, APP_NAME, "This PiCartTool has no --detectset (patch 0024), so the command "
                                    "was not run and nothing was erased or written.\n\nUpdate Pi builds a new one.")
                return
            found = detect.parse_detectset(output)
            if found is None and "--detectset: no cartridge found" in output and \
                    attempt < len(self.DETECTSET_RETRIES) and not self.stop_event.is_set():
                wait = self.DETECTSET_RETRIES[attempt]
                self.log("Detect and set found no cartridge, again in %g s\n" % (wait / 1000))
                QTimer.singleShot(wait, lambda: self.connected() and not self.running and
                                  self.detectset_precheck(steps, then, attempt + 1))
                return
            if found is None:
                reason = next((line.strip() for line in output.splitlines() if line.startswith("--detectset:")),
                              "PiCartTool did not say what it found, see the output")
                QMessageBox.warning(self, APP_NAME, "Detect and set found no cartridges it can set the options for, so "
                                    "the command was not run and nothing was erased or written:\n\n%s" % reason)
                return
            key, used = found
            if image is not None:
                counted = self.byte_counts.get(image)
                types = o.image_types(image, counted[0] if counted else None, eeprom)
                if key not in types:
                    QMessageBox.warning(
                        self, APP_NAME, "The cartridges in slot%s %s are %s, but %s is an image for %s%s. The command "
                        "was not run, nothing was erased or written." % (
                            "s" if len(used) > 1 else "", ", ".join(map(str, used)), o.TYPE_NAMES[key], image,
                            " or ".join(o.TYPE_NAMES[t] for t in types) or "none of the flash cartridges",
                            " (it is written with an EEPROM)" if eeprom else ""))
                    return
            self.run(steps, then=then, prechecked=True)

        self.log("\nDetect and set: which cartridges are in the slots, before anything is erased or written\n")
        self.run([Step(o.find_action("--detectset"), [], [])], plain=True, then=checked)

    def detectset_done(self, output: str):
        """After a run with Detect and set (--detectset): the slot table from its --detect, then the type and the slots
        it set, so Slots used and Type options show what PiCartTool used."""
        slots = detect.parse(output)
        if slots:
            self.set_detected(slots)
        found = detect.parse_detectset(output)
        if found is None:
            if "Unknown argument: --detectset" in output:
                self.log("This PiCartTool has no --detectset (patch 0024): Update Pi builds a new one\n")
            return
        key, used = found
        self.slots.setUsed(used)
        self.active.setCurrentIndex(used[0] - 1)
        self.cart.setCurrentIndex(self.cart.findData(key))
        self.config.setText(o.PRESETS.get(key, ""))   # also when the type was selected already
        self.log("Detect and set: %s in slot%s %s, Slots used and Type options set as PiCartTool did\n" % (
            o.TYPE_NAMES[key], "s" if len(used) > 1 else "", ", ".join(map(str, used))))

    def explain_empty_ef1(self, steps: List[Step], output: str):
        """Read EasyFlash 1 of an empty cartridge: PiCartTool writes no file and exits with 1, say why."""
        if "The EasyFlash 1 is empty" in output and any(s.action and s.action.flag == "--readef1" for s in steps):
            QMessageBox.information(
                self, APP_NAME, "The EasyFlash 1 in programmer slot %d is empty (all banks of ROML and ROMH are $ff): "
                "there is nothing to read, so no .crt file was written.\n\nIf it should hold data, check with "
                "\"Flash ID and bank register\" that the EasyFlash 1 is seen." % (self.active.currentIndex() + 1))

    # --- TeensyROM firmware: a window that follows the run ------------------------------------------------------------
    def teensy_progress_start(self):
        """A window that stays open while Flash firmware runs: it asks for the program button, changes when the
        bootloader is found (PiCartTool prints the line of the command) and shows the result."""
        box = QMessageBox(QMessageBox.Information, APP_NAME, o.TEENSY_PRESS, QMessageBox.Close, self)
        box.setModal(False)
        box.setWindowModality(Qt.NonModal)
        self.teensy_box, self.teensy_seen = box, ""
        self.bridge.output.connect(self.teensy_progress_output)
        box.show()

    def teensy_progress_output(self, text: str):
        box = getattr(self, "teensy_box", None)
        if box is None:
            return
        self.teensy_seen = (self.teensy_seen + text)[-4000:]
        if o.TEENSY_FOUND in self.teensy_seen and "Written." not in self.teensy_seen:
            box.setText(o.TEENSY_WRITING)
        elif "Written." in self.teensy_seen:
            box.setText("Written. Reading the version of the new firmware…")

    def teensy_progress_end(self, code: int, output: str):
        box = getattr(self, "teensy_box", None)
        if box is None:
            return
        try:
            self.bridge.output.disconnect(self.teensy_progress_output)
        except (RuntimeError, TypeError):
            pass
        self.teensy_box = None
        version = teensy_version_text(output)
        if code == 0 and "Written." in output:
            box.setText("The firmware is written.\n\n%s" % (version or "The version could not be read."))
        elif "No Teensy bootloader" in output:
            box.setIcon(QMessageBox.Warning)
            box.setText("Nothing was written: the bootloader of the Teensy did not show up within 5 minutes "
                        "(the program button was not pressed).")
        elif "Written." in output:
            box.setText("The firmware is written, but the version could not be read:\n\n%s" % version)
        else:
            box.setIcon(QMessageBox.Warning)
            box.setText("The firmware update failed (exit %d), see the output below." % code)
        box.show()
        box.raise_()

    # --- Kung Fu Flash firmware: a window that follows the run, as for the TeensyROM ---------------------------------
    def kff_progress_start(self, model: int):
        """A window that stays open while Flash firmware of a Kung Fu Flash runs: DFU mode found, written, the request
        to remove BOOT0 and press the button, and whether it started without BOOT0."""
        box = QMessageBox(QMessageBox.Information, APP_NAME, "Waiting for the STM32 bootloader in DFU mode (BOOT0 set)…",
                          QMessageBox.Close, self)
        box.setModal(False)
        box.setWindowModality(Qt.NonModal)
        self.kff_box, self.kff_seen, self.kff_model = box, "", model
        self.bridge.output.connect(self.kff_progress_output)
        box.show()

    def kff_progress_text(self, seen: str) -> str:
        """The text of the window for the output so far."""
        if o.KFF_OK in seen:
            return "Started without BOOT0."
        if o.KFF_WRITTEN in seen and o.KFF_BUTTON in seen:
            return "Written and read back right. The power is off now.\n\n" + o.KFF_REMOVE[self.kff_model]
        if o.KFF_WRITTEN in seen:
            return "Written and read back right."
        if o.KFF_FOUND in seen:
            return "Bootloader found: writing the firmware (about 10 s). Leave the power on and do not press Stop."
        return "Waiting for the STM32 bootloader in DFU mode (BOOT0 set)…"

    def kff_progress_output(self, text: str):
        box = getattr(self, "kff_box", None)
        if box is None:
            return
        self.kff_seen = (self.kff_seen + text)[-8000:]
        box.setText(self.kff_progress_text(self.kff_seen))
        if o.KFF_BUTTON in text and o.KFF_WRITTEN in self.kff_seen:
            box.raise_()

    def kff_progress_end(self, code: int, output: str):
        box = getattr(self, "kff_box", None)
        if box is None:
            return
        try:
            self.bridge.output.disconnect(self.kff_progress_output)
        except (RuntimeError, TypeError):
            pass
        self.kff_box = None
        line = next((l for l in output.splitlines() if l.startswith(o.KFF_OK)), "")
        if code == 0 and line:
            box.setText("The firmware is written and read back right, and the Kung Fu Flash starts without BOOT0:\n\n"
                        + line)
        elif o.KFF_WRITTEN in output:
            box.setIcon(QMessageBox.Warning)
            box.setText("The firmware is written and read back right, but the check after the button failed (exit %d), "
                        "see the output below. Remove BOOT0 and run Started check." % code)
        elif "No STM32 bootloader" in output:
            box.setIcon(QMessageBox.Warning)
            box.setText("Nothing was written: no STM32 bootloader in DFU mode within 10 s. Is BOOT0 set? Sometimes it does "
                        "not show up after the power on with BOOT0 set: start again.")
        else:
            box.setIcon(QMessageBox.Warning)
            box.setText("The firmware update failed (exit %d), see the output below. Leave BOOT0 set and write it again."
                        % code)
        box.show()
        box.raise_()

    CHANGES = ("--erase", "--erasechips", "--erasestart", "--eraseifneeded", "--eraseblock", "--write", "--writebyte")

    # --- read back after Write image -------------------------------------------------------------------------------------
    def write_of(self, steps: List[Step]) -> Optional[tuple]:
        """(image, EEPROM or None) on the Pi of the last Write image (and Write EEPROM) of the steps, or None."""
        image = eeprom = None
        for s in steps:
            if s.action and s.action.flag == "--write":
                image = self.absolute(s.action.args[0], s.values[0])
            if s.action and s.action.flag == "--writeserial":
                eeprom = self.absolute(s.action.args[0], s.values[0])
        cart_type = self.cart.currentData()
        if image is None or cart_type not in identify.FLASH_TYPES:
            return None
        return image, eeprom if cart_type in (o.GMOD2, o.GMOD2DIY) else None

    def verify_write(self, steps: List[Step]):
        """Compares every slot used with the image followed by $ff (only the banks of the image), and the EEPROM when it
        was written: one run of PiCartTool --verify and --verifyserial (patch 0020), which reads about three times as
        fast as --read and compares on the Pi. Then Identify. A PiCartTool without --verify: verify_by_reading()."""
        image, eeprom = self.write_of(steps)
        cart_type = self.cart.currentData()
        slots = self.slots.used()
        conn = self.conn

        def size():
            counted = conn.count_bytes(image)
            if counted is None:
                raise ValueError("%s can not be read on the Pi" % image)
            return counted[0]

        def sized(result):
            if isinstance(result, Exception):
                self.log("Read back: %s\n" % result)
                self.flash_changed(0)
                return
            banks = max(1, min(identify.FULL[cart_type], (result + 0x1fff) // 0x2000))
            tokens = self.gpio_tokens() + o.PRESETS[cart_type].split() + self.slots.args() + ["--verify", str(banks), image]
            if eeprom:
                tokens += ["--verifyserial", eeprom]
            self.log("\nRead back: %d banks of slot %s\n" % (banks, ", ".join(str(n) for n in slots)))

            def ran(_code, output):
                if not verify.supported(output):
                    self.log("Read back: this PiCartTool has no --verify (build it again with build_picarttool.sh), "
                             "reading every slot with --read instead\n")
                    self.verify_by_reading(image, eeprom, banks)
                    return
                self.verified(verify.parse(output, slots, bool(eeprom)))

            self.run([Step(None, [], [], raw=tokens)], plain=True, then=ran)

        in_thread(self.bridge, size, sized)

    def verify_by_reading(self, image: str, eeprom: Optional[str], banks: int):
        """The read back for a PiCartTool without --verify: every slot read into a file with --read (and --readserial)
        and compared on the Pi."""
        cart_type = self.cart.currentData()
        slots = self.slots.used()
        conn = self.conn
        files = {n: posixpath.join(self.workdir, "verify_slot%d.bin" % n) for n in slots}
        eeproms = {n: posixpath.join(self.workdir, "verify_slot%d.fae" % n) for n in slots} if eeprom else {}
        tokens = self.gpio_tokens() + o.PRESETS[cart_type].split()
        for n in slots:
            tokens += ["--activeslot", str(n - 1), "--read", str(banks), files[n]]
            if eeprom:
                tokens += ["--readserial", eeproms[n]]

        def ran(code, _output):
            if code != 0:
                self.log("Read back: the read failed\n")
                self.flash_changed(1, "Writing...")
                return

            def compare():
                """On the Pi: the SHA-1 of every read and of the image filled up with $ff to the same size. Only a
                read that differs is fetched, for the bytes that differ."""
                folder = tempfile.mkdtemp(prefix="picartgui-")
                fetched = {}

                def fetch(remote):
                    if remote not in fetched:
                        local = os.path.join(folder, posixpath.basename(remote))
                        conn.download(remote, local)
                        with open(local, "rb") as f:
                            fetched[remote] = f.read()
                    return fetched[remote]

                reads = conn.sizes_and_sha1(list(files.values()) + list(eeproms.values()))
                expected = {}

                def one(read, source):
                    if read not in reads:
                        return "FAIL, the read is missing"
                    size, sha1 = reads[read]
                    if (source, size) not in expected:
                        expected[(source, size)] = conn.sha1_padded(source, size)
                    if sha1 == expected[(source, size)]:
                        return "OK"
                    return compare_text(fetch(source), fetch(read))

                out = {}
                for n in slots:
                    text = "flash " + one(files[n], image)
                    if eeprom:
                        text += ", EEPROM " + one(eeproms[n], eeprom)
                    out[n] = text
                return out

            in_thread(self.bridge, compare, self.verified)

        self.run([Step(None, [], [], raw=tokens)], plain=True, then=ran)

    def verified(self, result):
        if isinstance(result, Exception):
            self.log("Read back: %s\n" % result)
            self.flash_changed(0)
            return
        wrong = [n for n, text in result.items() if "FAIL" in text]
        for n, text in sorted(result.items()):
            self.log("Read back, slot %d: %s\n" % (n, text))
            if "FAIL" in text:
                self.set_status(n, "read back wrong: " + text, "fail")
            else:
                self.set_status(n, "written, read back OK", "ok")
        self.log("Read back: %d of %d slots right\n" % (len(result) - len(wrong), len(result)))
        if wrong:
            QMessageBox.warning(self, APP_NAME, "Read back after writing: slot %s differs from the image.\n\n%s"
                                % (", ".join(str(n) for n in wrong), "\n".join("Slot %d: %s" % (n, result[n])
                                                                               for n in wrong)))
        self.flash_changed(0, statuses=False)

    def changes_flash(self, steps: List[Step], program: Optional[str]) -> bool:
        """The run erased or wrote the flash: a game script, or a step that erases or writes."""
        if program is not None:
            return True
        for s in steps:
            flags = [s.action.flag] if s.action else [x for x in s.raw if x.startswith("--")]
            if any(f in self.CHANGES for f in flags):
                return True
        return False

    # What PiCartTool prints when it starts to erase or write the flash
    STARTED = ("Erasing", "Looking for data", "Writing...", "Writing single byte")

    STATUS_COLORS = {"ok": "#2da44e", "fail": "#cf222e", "warn": "#d4a72c", "busy": "#2f81f7", "off": "#808080"}

    def set_status(self, n: int, text: str, kind: str):
        """The column Last write of slot n: ok (green), fail (red), warn (yellow), busy (blue), off (grey)."""
        self.slot_status[n] = (text, kind)
        item = QTableWidgetItem(("✓ " if kind == "ok" else "✗ " if kind == "fail" else "") + text)
        item.setBackground(QBrush(QColor(self.STATUS_COLORS[kind] + "55")))
        item.setToolTip(text)
        self.slot_table.setItem(n - 1, 3, item)

    def cartridge_in(self, n: int) -> bool:
        return self.cart_types.get(n) not in (None, o.EMPTY, o.UNKNOWN)

    def write_statuses(self, code: int, output: str):
        """The column Last write after a run that erased or wrote: the slots used, and the other slots that hold a
        cartridge (they got every write too, but were not checked)."""
        failed = {int(m.group(2)): m.group(1) for m in
                  re.finditer(r"problem verifying the byte at address \$([0-9a-fA-F]+) slot (\d)", output)}
        wrote = "Writing" in output
        for n in self.slots.used():
            if n in failed:
                self.set_status(n, "write failed at $%s" % failed[n], "fail")
            elif code != 0:
                self.set_status(n, "stopped or failed", "fail")
            elif wrote:
                self.set_status(n, "written, not read back", "warn")
            else:
                self.set_status(n, "erased", "warn")
        for n in range(1, 6):
            if n not in self.slots.used() and self.cartridge_in(n):
                self.set_status(n, "not used: got the writes too, not checked", "warn")

    def flash_changed(self, code: int, output: str = "", statuses: bool = True):
        """After an erase or write the column ROM is out of date: Identify again, or "?" after an error. A run that was
        stopped before it erased or wrote anything (for example while it waited for the button) changes nothing."""
        if code != 0 and not any(s in output for s in self.STARTED):
            return
        if statuses:
            self.write_statuses(code, output)
        used = [n for n in self.slots.used() if self.cart_types.get(n) in identify.FLASH_TYPES]
        for n in used:
            self.slot_roms.pop(n, None)
            # "…" until Identify has read it again; without the ROM database there is no Identify after a write
            self.slot_table.setItem(n - 1, 2, QTableWidgetItem("?" if code != 0 else "…" if identify.available() else ""))
        if code == 0 and used and identify.available():
            self.log("The flash was changed: Identify again\n")
            self.identify_slots()

    def download_results(self, steps: List[Step]):
        """Copies the output files with "Save here" to this computer: a file through a save dialog (the result of Read
        flash of a Gmod2 or Megabyter also as .crt), a folder into the download folder."""
        jobs = []
        for s in steps:
            if not s.action:
                continue
            for arg, value, wanted in zip(s.action.args, s.values, s.downloads):
                # A file of a read is also fetched without "Save here", for the ROM database
                named = arg.kind == o.OUTFILE and s.action.flag in identify.READS and identify.available()
                if value.strip() and (wanted or named):
                    jobs.append((s.action, arg.kind, self.absolute(arg, value), wanted))
        if not jobs:
            return
        target = self.download_dir.text().strip()
        os.makedirs(target, exist_ok=True)
        conn = self.conn
        cart_type = self.cart.currentData()
        slot = self.active.currentIndex() + 1   # the slot of --activeslot, read by the single slot reads

        def fetch(kind, remote):
            if kind == o.OUTDIR:
                folder = os.path.join(target, posixpath.basename(remote.rstrip("/")))
                os.makedirs(folder, exist_ok=True)
                for e in conn.listdir(remote):
                    if not e.is_dir:
                        conn.download(posixpath.join(remote, e.name), os.path.join(folder, e.name))
                return folder
            local = os.path.join(tempfile.mkdtemp(prefix="picartgui-"), posixpath.basename(remote))
            conn.download(remote, local)
            return local

        for action, kind, remote, wanted in jobs:
            self.log("Downloading %s…\n" % remote)

            def fetched(result, action=action, kind=kind, remote=remote, wanted=wanted):
                if isinstance(result, Exception):
                    self.log("Download failed: %s\n" % result)
                elif kind == o.OUTDIR:
                    self.log("Saved %s\n" % result)
                else:
                    answer = self.identify_file(result) if action.flag in identify.READS else None
                    rom = identify.answer_slot_rom(answer) if answer and action.flag in identify.WHOLE_READS else None
                    if rom:
                        self.slot_roms[slot] = rom
                        self.slot_table.setItem(slot - 1, 2, QTableWidgetItem(rom.text))
                    if wanted:
                        self.save_file(result, action, cart_type, target, answer)

            in_thread(self.bridge, lambda k=kind, r=remote: fetch(k, r), fetched)

    def identify_file(self, local: str) -> Optional["identify.Answer"]:
        """Names the ROM of a file that was read, with the ROM database of the repository, in the output."""
        try:
            answer = identify.identify(local)
        except Exception as e:  # noqa: BLE001 - the database is a help, a read must not fail because of it
            self.log("ROM database: %s\n" % e)
            return None
        if answer:
            self.log("ROM database, %s: %s\n" % (os.path.basename(local), "\n    ".join(answer.lines)))
        return answer

    def save_file(self, local: str, action: o.Action, cart_type: str, target: str,
                  answer: Optional["identify.Answer"] = None):
        """Asks where the downloaded file goes. Read flash of a Gmod2 or Megabyter can be saved as .crt as well. A ROM
        the database knows is offered under its name."""
        name = os.path.basename(local)
        as_crt = action.flag == "--read" and cart_type in crt.HARDWARE
        stem = os.path.splitext(name)[0]
        extension = os.path.splitext(name)[1]
        if answer and answer.name:
            stem = answer.name
        filters = "CRT file (*.crt);;Raw image (*.bin)" if as_crt else "All files (*)"
        default = os.path.join(target, stem + (".crt" if as_crt else extension))
        title = "Save %s" % name + (" (%s)" % answer.lines[0].split(" (")[0] if answer else "")
        path, chosen = QFileDialog.getSaveFileName(self, title, default, filters)
        if not path:
            self.log("Not saved: %s (it stays on the Pi)\n" % name)
            return
        with open(local, "rb") as f:
            data = f.read()
        if as_crt and (chosen.startswith("CRT") or path.lower().endswith(".crt")):
            data = crt.from_raw(data, cart_type, stem)
            if not path.lower().endswith(".crt"):
                path += ".crt"
            self.log("Saved %s (CRT file, %s, %d banks)\n" % (path, o.TYPE_NAMES[cart_type],
                                                              (len(data) - 0x40) // (16 + crt.BANK)))
        else:
            self.log("Saved %s\n" % path)
        with open(path, "wb") as f:
            f.write(data)

    def stop(self):
        self.stop_event.set()
        self.log("\n[stopping]\n")

    def send_input(self):
        text = self.input.text()
        if self.running:
            self.stdin.put(text + "\n")
            self.log("> %s\n" % text)
        self.input.clear()

    def save_output(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save output", "picarttool.log")
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(self.output.toPlainText())

    def choose_download_dir(self):
        path = QFileDialog.getExistingDirectory(self, "Downloads", self.download_dir.text())
        if path:
            self.download_dir.setText(path)

    def shutdown(self):
        self.stop_event.set()
        if self.conn:
            self.conn.close()


# ----------------------------------------------------------------------------------------------------------------------
class MainWindow(QMainWindow):
    def __init__(self, hosts_path: Optional[str] = None):
        super().__init__()
        self.hosts_path = hosts_path
        self.setWindowTitle(APP_NAME)
        self.resize(1400, 900)
        self.hosts: List[h.Host] = h.load(hosts_path)
        self.panels: Dict[str, HostPanel] = {}
        self.info_pending = False   # main(): the Info window of the start is still to come, Detect after connecting waits

        central = QSplitter()
        self.setCentralWidget(central)
        side = QWidget()
        sl = QVBoxLayout(side)
        sl.addWidget(QLabel("Raspberry Pis"))
        self.host_list = QListWidget()
        self.host_list.currentRowChanged.connect(self.host_selected)
        self.host_list.itemDoubleClicked.connect(lambda _item: self.edit_host())
        sl.addWidget(self.host_list, 1)
        for label, slot in (("Add…", self.add_host), ("Edit…", self.edit_host), ("Copy", self.copy_host),
                            ("Remove", self.remove_host)):
            b = QPushButton(label)
            b.clicked.connect(slot)
            sl.addWidget(b)
        central.addWidget(side)
        self.stack = QStackedWidget()
        self.empty = QLabel("Add a Raspberry Pi with \"Add…\".")
        self.empty.setAlignment(Qt.AlignCenter)
        self.stack.addWidget(self.empty)
        central.addWidget(self.stack)
        central.setSizes([220, 1180])

        quit_action = QAction("Quit", self)
        quit_action.triggered.connect(self.close)
        self.menuBar().addMenu("File").addAction(quit_action)
        identify_action = QAction("Identify ROM file…", self)
        identify_action.setToolTip("Which ROM a file of this computer is, from the ROM database of the repository")
        identify_action.triggered.connect(self.identify_local)
        self.menuBar().actions()[0].menu().insertAction(quit_action, identify_action)
        update_action = QAction("Update Pi…", self)
        update_action.setToolTip("git pull and build PiCartTool on the selected Pi")
        update_action.triggered.connect(lambda: self.current_panel() and self.current_panel().update_pi())
        self.menuBar().actions()[0].menu().insertAction(quit_action, update_action)
        mass_action = QAction("Mass flashing…", self)
        mass_action.setToolTip("The same game on several Pis at once, with an overview")
        mass_action.triggered.connect(self.mass_flashing)
        self.menuBar().actions()[0].menu().insertAction(quit_action, mass_action)
        self.mass_dialog = None
        add_action = QAction("Add ROM file to database…", self)
        add_action.triggered.connect(self.add_local_to_database)
        self.menuBar().actions()[0].menu().insertAction(quit_action, add_action)
        search_action = QAction("Search ROM database…", self)
        search_action.triggered.connect(self.search_database)
        self.menuBar().actions()[0].menu().insertAction(quit_action, search_action)
        # Keys for the selected Pi
        for keys, name in (("F5", "run_detect"), ("F6", "identify_slots"), ("Ctrl+Return", "run_steps"),
                           ("Ctrl+Enter", "run_steps"), ("Escape", "stop")):
            action = QAction(name, self)
            action.setShortcut(QKeySequence(keys))
            action.setShortcutContext(Qt.WindowShortcut)
            action.triggered.connect(lambda _checked=False, name=name: self.panel_key(name))
            self.addAction(action)
        # Alt+1 … Alt+9, Alt+0: the first … tenth Pi of the list
        for n in range(10):
            action = QAction("Pi %d" % (n + 1), self)
            action.setShortcut(QKeySequence("Alt+%d" % ((n + 1) % 10)))
            action.setShortcutContext(Qt.WindowShortcut)
            action.triggered.connect(lambda _checked=False, n=n: self.select_host(n))
            self.addAction(action)
        tools = self.menuBar().addMenu("Tools")
        tools.addAction("CRT info / convert…", self.crt_info)
        tools.addAction("Compare two files…", lambda: CompareDialog(self).exec())
        tools.addAction("EasyFlash 3 menu…", self.ef3_menu)
        tools.addAction("Megabyter menu (UC-Builder)…", lambda: UCMenuDialog(self).show())
        tools.addAction("TeensyROM check…", self.teensy_check)
        tools.addAction("Kung Fu Flash check…", lambda: self.teensy_check(kff_only=True))
        if layout.CARTRIDGE:    # chacocmd and its udev rule are in the cartridge repository
            tools.addAction("Turbo Chameleon check…", self.chameleon_check)
        tools.addAction("PiCartTool help (--help)…", self.picarttool_help)
        info_action = QAction("Info", self)
        info_action.triggered.connect(self.show_info)
        self.menuBar().addAction(info_action)

        for host in self.hosts:
            self.add_panel(host)
        default = h.default_host(self.hosts)
        if self.hosts:
            self.host_list.setCurrentRow(self.hosts.index(default) if default else 0)
        for host in self.hosts:
            if host.auto_connect or host is default:
                self.panels[host.id].connect()

    def select_host(self, row: int):
        """Alt+1 … Alt+0: selects the Pi in this row of the list, if there is one."""
        if row < self.host_list.count():
            self.host_list.setCurrentRow(row)
            self.host_list.setFocus()

    def panel_key(self, name: str):
        """F5 Detect, F6 Identify, Ctrl+Enter Run command, Esc Stop, on the selected Pi."""
        panel = self.current_panel()
        if panel is None:
            return
        if name == "stop":
            if panel.running:
                panel.stop()
        elif panel.connected() and not panel.running:
            getattr(panel, name)()

    def take_default(self, host: h.Host):
        """When host was made the default Pi, the others are no longer it."""
        if host.default:
            h.set_default(self.hosts, host)
            for panel in self.panels.values():
                self.host_state_changed(panel)

    def picarttool_help(self):
        """Tools → PiCartTool help (--help)…: the options of the PiCartTool of the selected Pi, in a window."""
        panel = self.current_panel()
        if panel is None or not panel.connected():
            QMessageBox.information(self, APP_NAME, "Connect to a Pi first.")
            return
        conn = panel.conn
        dlg = TextDialog(self, "PiCartTool help: %s" % panel.host.name, "asking…")
        dlg.show()

        def shown(result):
            if isinstance(result, Exception):
                dlg.set_text("Error: %s" % result)
            elif about.parse_version(result) is None:
                dlg.set_text("This PiCartTool does not know --help (a build before patch 0012). Update Pi builds the "
                             "new one.\n\n" + result)
            else:
                dlg.set_text(result)

        self.help_bridge = Bridge()
        self.help_bridge.done.connect(lambda then, result: then(result))
        in_thread(self.help_bridge, lambda: conn.run_shell(about.help_command(conn.host.picarttool)), shown)

    def teensy_check(self, kff_only: bool = False):
        """Tools → TeensyROM check… (a Teensy over USB, the udev rule and teensy_loader_cli) and Tools → Kung Fu Flash
        check… (a Kung Fu Flash over USB, dfu-util and its udev rule) on the selected Pi."""
        panel = self.current_panel()
        if panel is None or not panel.connected():
            QMessageBox.information(self, APP_NAME, "Connect to a Pi first.")
            return
        if panel.running:
            QMessageBox.information(self, APP_NAME, "PiCartTool is running on %s, try again when it ends."
                                    % panel.host.name)
            return
        panel.teensy_check(manual=True, kff_only=kff_only)

    def chameleon_check(self):
        """Tools → Turbo Chameleon check…: the Chameleon over USB and chacocmd on the selected Pi."""
        panel = self.current_panel()
        if panel is None or not panel.connected():
            QMessageBox.information(self, APP_NAME, "Connect to a Pi first.")
            return
        if panel.running:
            QMessageBox.information(self, APP_NAME, "PiCartTool is running on %s, try again when it ends."
                                    % panel.host.name)
            return
        panel.chameleon_check()

    def ef3_menu(self):
        """Tools → EasyFlash 3 menu…: with an EF3 in the programmer of the selected Pi (after Detect) a question:
        the EF3 in that programmer slot, or an image file; else the image file at once."""
        panel = self.current_panel()
        slots = sorted(n for n, t in panel.cart_types.items() if t == o.EF3) \
            if panel is not None and panel.connected() else []
        if not slots:
            open_ef3_image(self)
            return
        box = QMessageBox(self)
        box.setWindowTitle(APP_NAME)
        box.setIcon(QMessageBox.Question)
        box.setText("Which EasyFlash 3 menu do you want to edit?")
        box.setInformativeText("The EF3 in the programmer is changed at once; an image file (a backup of --readef3) "
                               "is changed on this computer and then saved or written to an EF3.")
        choices = {}
        for n in slots:
            choices[box.addButton("EF3 in programmer slot %d of %s" % (n, panel.host.label()),
                                  QMessageBox.AcceptRole)] = n
        file_button = box.addButton("Image file…", QMessageBox.AcceptRole)
        box.addButton(QMessageBox.Cancel)
        box.exec()
        clicked = box.clickedButton()
        if clicked is file_button:
            open_ef3_image(self)
        elif clicked in choices:
            panel.active.setCurrentIndex(choices[clicked] - 1)
            panel.ef3_editor()

    def current_panel(self) -> Optional["HostPanel"]:
        row = self.host_list.currentRow()
        return self.panels[self.hosts[row].id] if 0 <= row < len(self.hosts) else None

    def mass_flashing(self):
        if self.mass_dialog is None:
            self.mass_dialog = MassDialog(self)
        elif self.mass_dialog.table.rowCount() != len(self.hosts):
            self.mass_dialog.fill_rows()
        self.mass_dialog.show()
        self.mass_dialog.raise_()

    def add_local_to_database(self):
        if not identify.available():
            QMessageBox.information(self, APP_NAME, "The ROM database is not there: %s needs romdb.py and roms.tsv."
                                    % identify.ROMDB)
            return
        path, _ = QFileDialog.getOpenFileName(self, "Add ROM file to database", "", "Raw images (*.bin *.faf);;All files (*)")
        if not path:
            return
        answer = identify.identify(path)
        if answer.verdict in ("known", "contains"):
            QMessageBox.information(self, APP_NAME, "It is known already:\n\n%s" % answer.lines[0])
            return
        add_to_database(self, self.current_panel(), path, None,
                        "%s: %s\nA file of this computer: read it twice and compare before adding it." %
                        (os.path.basename(path), answer.lines[0]))

    def crt_info(self):
        path, _ = QFileDialog.getOpenFileName(self, "CRT file or raw image", "",
                                              "Images (*.crt *.bin *.faf *.rom);;All files (*)")
        if path:
            CrtInfoDialog(self, path).exec()

    def search_database(self):
        if not identify.available():
            QMessageBox.information(self, APP_NAME, "The ROM database is not there: %s needs romdb.py and roms.tsv."
                                    % identify.ROMDB)
            return
        SearchDialog(self).exec()

    def identify_local(self):
        if not identify.available():
            QMessageBox.information(self, APP_NAME, "The ROM database is not there: %s needs romdb.py and roms.tsv."
                                    % identify.ROMDB)
            return
        path, _ = QFileDialog.getOpenFileName(self, "Identify ROM file", "",
                                              "ROM images (*.bin *.crt *.faf *.rom);;All files (*)")
        if not path:
            return
        answer = identify.identify(path)
        check = identify.crt_check(path)
        QMessageBox.information(self, "Identify ROM file", "%s\n\n%s" % (os.path.basename(path),
                                                                          "\n".join(answer.lines + ([check] if check else []))))

    def show_info(self):
        dlg = InfoDialog(self, self.current_panel())
        dlg.exec()

    def startup_info(self):
        """The Info window of the start; the Detect after connecting of the Pis starts when it is closed."""
        self.info_pending = True
        try:
            self.show_info()
        finally:
            self.info_pending = False
        for panel in self.panels.values():
            if panel.detect_waiting:
                panel.detect_waiting = False
                if panel.connected() and not panel.running:
                    panel.detect_after_connect()

    def add_panel(self, host: h.Host):
        panel = HostPanel(host, self)
        self.panels[host.id] = panel
        self.stack.addWidget(panel)
        self.host_list.addItem(QListWidgetItem(host.label()))
        self.host_state_changed(panel)

    def host_state_changed(self, panel: HostPanel):
        if not hasattr(self, "host_list"):
            return
        for i, host in enumerate(self.hosts):
            if host.id == panel.host.id and i < self.host_list.count():
                mark = "● " if panel.connected() else "○ "
                self.host_list.item(i).setText(mark + host.label() + ("  ★" if host.default else "") +
                                               ("  …" if panel.running else ""))

    def host_selected(self, row: int):
        if 0 <= row < len(self.hosts):
            self.stack.setCurrentWidget(self.panels[self.hosts[row].id])
        else:
            self.stack.setCurrentWidget(self.empty)

    def save(self):
        h.save(self.hosts, self.hosts_path)

    def edit(self, host: h.Host) -> Optional[str]:
        dlg = HostDialog(self, host, self.panels.get(host.id))
        if dlg.exec() != QDialog.Accepted:
            return None
        error = dlg.apply()
        if error:
            QMessageBox.warning(self, APP_NAME, "The keyring did not take the password: %s" % error)
        return dlg.typed_password()

    def add_host(self):
        host = h.Host()
        password = self.edit(host)
        if password is None:
            return
        self.hosts.append(host)
        self.add_panel(host)
        self.take_default(host)
        self.save()
        self.host_list.setCurrentRow(len(self.hosts) - 1)
        if password:
            self.panels[host.id].session_password = password

    def copy_host(self):
        row = self.host_list.currentRow()
        if not 0 <= row < len(self.hosts):
            return
        src = self.hosts[row]
        host = h.Host(**{k: v for k, v in src.__dict__.items() if k not in ("id", "name", "save_password", "default")})
        host.name = src.name + " copy"
        if self.edit(host) is None:
            return
        self.hosts.append(host)
        self.add_panel(host)
        self.save()
        self.host_list.setCurrentRow(len(self.hosts) - 1)

    def edit_host(self):
        row = self.host_list.currentRow()
        if not 0 <= row < len(self.hosts):
            return
        host = self.hosts[row]
        password = self.edit(host)
        if password is None:
            return
        self.take_default(host)
        self.save()
        panel = self.panels[host.id]
        if password:
            panel.session_password = password
        panel.refresh_title()
        panel.update_preview()
        self.host_state_changed(panel)

    def remove_host(self):
        row = self.host_list.currentRow()
        if not 0 <= row < len(self.hosts):
            return
        host = self.hosts[row]
        if QMessageBox.question(self, APP_NAME, "Remove %s from the list?" % host.label()) != QMessageBox.Yes:
            return
        panel = self.panels.pop(host.id)
        panel.shutdown()
        self.stack.removeWidget(panel)
        panel.deleteLater()
        h.set_password(host, None)
        del self.hosts[row]
        self.host_list.takeItem(row)
        self.save()

    def closeEvent(self, event):
        running = [p.host.name for p in self.panels.values() if p.running]
        if running and QMessageBox.question(self, APP_NAME, "PiCartTool is still running on %s. Quit anyway?"
                                            % ", ".join(running)) != QMessageBox.Yes:
            event.ignore()
            return
        for p in self.panels.values():
            p.shutdown()
        event.accept()


def main(argv=None) -> int:
    argv = argv if argv is not None else sys.argv
    app = QApplication(argv)
    app.setApplicationName(APP_NAME)
    hosts_path = None
    if "--hosts" in argv:
        hosts_path = argv[argv.index("--hosts") + 1]
    icon = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "icon.svg")
    if os.path.exists(icon):
        app.setWindowIcon(QIcon(icon))
    w = MainWindow(hosts_path)
    w.show()
    # The Info window at every start: the versions of the GUI and of PiCartTool. The Pis connect meanwhile, their Detect
    # waits until it is closed.
    w.info_pending = True
    QTimer.singleShot(500, w.startup_info)
    return app.exec()
