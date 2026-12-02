"""Runs PiCartTool on a Pi over SSH (or locally, for the simulator) and moves files. No Qt in here, so it can be tested
without a display. Every method blocks; the GUI calls them from worker threads."""
import hashlib
import os
import posixpath
import queue
import shlex
import shutil
import stat
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Callable, List, Optional

from . import hosts as h


class UnknownHostKey(Exception):
    def __init__(self, hostname: str, key_type: str, fingerprint: str, key):
        super().__init__("Unknown host key of %s" % hostname)
        self.hostname = hostname
        self.key_type = key_type
        self.fingerprint = fingerprint
        self.key = key


class NeedPassword(Exception):
    pass


@dataclass
class Entry:
    name: str
    is_dir: bool
    size: int


class Connection:
    host: h.Host

    def connect(self) -> None: ...
    def close(self) -> None: ...
    def is_connected(self) -> bool: ...
    def listdir(self, path: str) -> List[Entry]: ...
    def upload(self, local: str, remote: str) -> None: ...
    def download(self, remote: str, local: str) -> None: ...
    def run_shell(self, command: str) -> str: ...

    def file_sha1(self, path: str) -> Optional[str]:
        """SHA-1 of a file on the Pi, None when it is not there (to leave out an upload of the same file)."""
        out = self.run_shell("[ -f %s ] && sha1sum %s" % (shlex.quote(path), shlex.quote(path))).split()
        return out[0] if out and len(out[0]) == 40 else None

    def sha1_padded(self, path: str, size: int) -> Optional[str]:
        """SHA-1 of a file on the Pi filled up (or cut) to size bytes with $ff, as a read of the cartridge has it."""
        q = shlex.quote(path)
        out = self.run_shell("{ cat %s; head -c %d /dev/zero | tr '\\000' '\\377'; } | head -c %d | sha1sum"
                             % (q, size, size)).split()
        return out[0] if out and len(out[0]) == 40 else None

    def sizes_and_sha1(self, paths: List[str]) -> dict:
        """path -> (size, SHA-1) of files on the Pi; a missing file is left out."""
        out = {}
        for path in paths:
            q = shlex.quote(path)
            words = self.run_shell("[ -f %s ] && stat -c %%s %s && sha1sum %s" % (q, q, q)).split()
            if len(words) >= 2 and words[0].isdigit() and len(words[1]) == 40:
                out[path] = (int(words[0]), words[1])
        return out

    def free_name(self, path: str) -> str:
        """path, or name_2.ext, name_3.ext … when it is there already."""
        stem, ext = posixpath.splitext(path)
        n = 2
        candidate = path
        while self.file_sha1(candidate) is not None:
            candidate = "%s_%d%s" % (stem, n, ext)
            n += 1
        return candidate

    def picarttool_running(self) -> bool:
        """True when a PiCartTool runs on the Pi already (for example a game script that waits for the button): a second
        one would use the GPIO at the same time."""
        name = os.path.basename(self.host.picarttool.replace("\\", "/"))
        return bool(self.run_shell("pgrep -x %s >/dev/null && echo running" % shlex.quote(name[:15])).strip())

    def count_bytes(self, path: str) -> Optional[tuple]:
        """(size, bytes that are not $ff) of a file, for the estimate of --write; None when it can not be read."""
        q = shlex.quote(path)
        out = self.run_shell("export LC_ALL=C; [ -r %s ] && wc -c < %s && tr -d '\\377' < %s | wc -c" % (q, q, q)).split()
        try:
            return int(out[0]), int(out[1])
        except (IndexError, ValueError):
            return None

    def command_line(self, args: List[str], program: Optional[str] = None, sudo: bool = True) -> str:
        """The shell command for PiCartTool (or another program, for example a game script) with these arguments, as
        it is shown in the GUI and run on the Pi. sudo=False: as the user (git pull of Update Pi)."""
        cmd = " ".join(shlex.quote(a) for a in [program or self.host.picarttool] + args)
        if sudo and self.host.kind == h.SSH and self.host.use_sudo:
            if self.host.sudo_password:
                # No echo of the password that is sent on stdin
                return "stty -echo; sudo -S -p '' " + cmd
            return "sudo -n " + cmd
        return cmd

    def run(self, args: List[str], on_output: Callable[[str], None], stdin: "queue.Queue[str]",
            stop: threading.Event, program: Optional[str] = None, sudo: bool = True) -> int: ...


def _fingerprint(key) -> str:
    import base64
    import hashlib
    digest = hashlib.sha256(key.asbytes()).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


class SshConnection(Connection):
    def __init__(self, host: h.Host, password: Optional[str] = None):
        self.host = host
        self.password = password
        self.client = None

    def connect(self) -> None:
        import paramiko

        class _Reject(paramiko.MissingHostKeyPolicy):
            def missing_host_key(self, client, hostname, key):
                raise UnknownHostKey(hostname, key.get_name(), _fingerprint(key), key)

        client = paramiko.SSHClient()
        try:
            client.load_system_host_keys()
        except Exception:
            pass
        own = h.known_hosts_file()
        if os.path.exists(own):
            client.load_host_keys(own)
        client.set_missing_host_key_policy(_Reject())

        hostname, port, username, key_files = self.host.hostname, self.host.port, self.host.username, []
        # ~/.ssh/config: HostName, User, Port and IdentityFile, as ssh uses them
        config_path = os.path.expanduser("~/.ssh/config")
        if os.path.exists(config_path):
            cfg = paramiko.SSHConfig.from_path(config_path).lookup(self.host.hostname)
            hostname = cfg.get("hostname", hostname)
            if not username:
                username = cfg.get("user", "")
            if self.host.port == 22 and "port" in cfg:
                port = int(cfg["port"])
            key_files += [os.path.expanduser(k) for k in cfg.get("identityfile", [])]
        if self.host.key_file:
            key_files.insert(0, os.path.expanduser(self.host.key_file))
        key_files = [k for k in key_files if os.path.exists(k)]
        try:
            client.connect(hostname, port=port, username=username or None, password=self.password,
                           passphrase=self.password, key_filename=key_files or None,
                           allow_agent=self.host.use_agent, look_for_keys=True, timeout=10)
        except paramiko.AuthenticationException as e:
            client.close()
            raise NeedPassword(str(e))
        except paramiko.PasswordRequiredException as e:
            client.close()
            raise NeedPassword(str(e))
        transport = client.get_transport()
        if transport:
            transport.set_keepalive(30)
        self.client = client

    @staticmethod
    def accept_key(error: UnknownHostKey) -> None:
        """Saves a host key the user accepted in the known_hosts file of the GUI."""
        import paramiko
        path = h.known_hosts_file()
        keys = paramiko.HostKeys()
        if os.path.exists(path):
            keys.load(path)
        keys.add(error.hostname, error.key.get_name(), error.key)
        keys.save(path)

    def is_connected(self) -> bool:
        t = self.client.get_transport() if self.client else None
        return bool(t and t.is_active())

    def close(self) -> None:
        if self.client:
            self.client.close()
            self.client = None

    def _sftp(self):
        return self.client.open_sftp()

    def listdir(self, path: str) -> List[Entry]:
        sftp = self._sftp()
        try:
            out = []
            for a in sftp.listdir_attr(path):
                out.append(Entry(a.filename, stat.S_ISDIR(a.st_mode or 0), a.st_size or 0))
            return out
        finally:
            sftp.close()

    def upload(self, local: str, remote: str) -> None:
        """Uploads into a temporary name and renames it: PiCartTool runs with sudo, so a file it wrote (for example
        read.bin in local/picartgui of the repository) belongs to root and can not be overwritten, but the folder belongs to the user, so the
        rename replaces it."""
        sftp = self._sftp()
        part = "%s.part-%s" % (remote, uuid.uuid4().hex[:8])   # unique: two uploads at once
        try:
            try:
                sftp.put(local, part)
                sftp.posix_rename(part, remote)
            except PermissionError as e:
                raise PermissionError("no permission to write %s on the Pi (%s)" % (remote, e)) from e
            except Exception:
                try:
                    sftp.remove(part)
                except Exception:
                    pass
                raise
        finally:
            sftp.close()

    def download(self, remote: str, local: str) -> None:
        sftp = self._sftp()
        try:
            sftp.get(remote, local)
        finally:
            sftp.close()

    def run_shell(self, command: str) -> str:
        _, stdout, stderr = self.client.exec_command(command, timeout=30)
        return stdout.read().decode("utf-8", "replace") + stderr.read().decode("utf-8", "replace")

    def sudo_check(self, with_password: bool) -> bool:
        """True when sudo runs a command: sudo -n without a password, or sudo -S with the login password on stdin."""
        if with_password:
            stdin, stdout, _ = self.client.exec_command("sudo -S -p '' true && echo sudo-ok", timeout=30)
            stdin.write((self.password or "") + "\n")
            stdin.flush()
        else:
            _, stdout, _ = self.client.exec_command("sudo -n true && echo sudo-ok", timeout=30)
        return "sudo-ok" in stdout.read().decode("utf-8", "replace")

    def run(self, args, on_output, stdin, stop, program=None, sudo=True) -> int:
        channel = self.client.get_transport().open_session()
        # A terminal, so PiCartTool writes its output line by line and Ctrl-C reaches it
        channel.get_pty(term="dumb", width=200, height=50)
        channel.exec_command(self.command_line(args, program, sudo))
        if sudo and self.host.use_sudo and self.host.sudo_password:
            channel.send((self.password or "") + "\n")
        stopping_since = None
        while True:
            if channel.recv_ready():
                on_output(channel.recv(4096).decode("utf-8", "replace"))
                continue
            if channel.exit_status_ready():
                while channel.recv_ready():
                    on_output(channel.recv(4096).decode("utf-8", "replace"))
                break
            try:
                while True:
                    channel.send(stdin.get_nowait())
            except queue.Empty:
                pass
            if stop.is_set():
                if stopping_since is None:
                    channel.send("\x03")
                    stopping_since = time.monotonic()
                elif time.monotonic() - stopping_since > 3:
                    channel.close()
                    return -1
            time.sleep(0.02)
        code = channel.recv_exit_status()
        channel.close()
        return code


class LocalConnection(Connection):
    """Runs the program on this computer, for example sim/PiCartToolSim with PICARTSIM_SLOTS in the environment."""

    def __init__(self, host: h.Host):
        self.host = host
        self.connected = False

    def connect(self) -> None:
        if not os.path.exists(self.host.picarttool):
            raise FileNotFoundError(self.host.picarttool)
        self.connected = True

    def is_connected(self) -> bool:
        return self.connected

    def close(self) -> None:
        self.connected = False

    def listdir(self, path: str) -> List[Entry]:
        out = []
        for name in os.listdir(path):
            full = os.path.join(path, name)
            out.append(Entry(name, os.path.isdir(full), os.path.getsize(full) if os.path.isfile(full) else 0))
        return out

    def upload(self, local: str, remote: str) -> None:
        part = "%s.part-%s" % (remote, uuid.uuid4().hex[:8])   # unique: two uploads at once
        shutil.copyfile(local, part)
        os.replace(part, remote)

    def download(self, remote: str, local: str) -> None:
        shutil.copyfile(remote, local)

    def run_shell(self, command: str) -> str:
        r = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=30)
        return r.stdout + r.stderr

    def file_sha1(self, path: str) -> Optional[str]:
        if not os.path.isfile(path):
            return None
        with open(path, "rb") as f:
            return hashlib.sha1(f.read()).hexdigest()

    def count_bytes(self, path: str) -> Optional[tuple]:
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError:
            return None
        return len(data), len(data) - data.count(b"\xff")

    def environment(self) -> dict:
        env = dict(os.environ)
        for part in shlex.split(self.host.environment or ""):
            if "=" in part:
                k, v = part.split("=", 1)
                env[k] = v
        return env

    def run(self, args, on_output, stdin, stop, program=None, sudo=True) -> int:
        cmd = [program or self.host.picarttool] + args
        cwd = os.path.dirname(os.path.abspath(self.host.picarttool))
        if sys.platform != "win32":
            import pty
            master, slave = pty.openpty()
            # A session of its own: Stop ends the whole process group, also the PiCartTool a script started
            proc = subprocess.Popen(cmd, stdin=slave, stdout=slave, stderr=slave, cwd=cwd, env=self.environment(),
                                    close_fds=True, start_new_session=True)
            os.close(slave)
            reader = lambda: _read_fd(master)
            writer = lambda data: os.write(master, data.encode())
        else:
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    cwd=cwd, env=self.environment())
            master = None
            chunks: "queue.Queue[bytes]" = queue.Queue()

            def pump():
                for chunk in iter(lambda: proc.stdout.read1(4096), b""):
                    chunks.put(chunk)

            threading.Thread(target=pump, daemon=True).start()

            def reader():
                try:
                    return chunks.get(timeout=0.05)
                except queue.Empty:
                    return b""

            writer = lambda data: (proc.stdin.write(data.encode()), proc.stdin.flush())
        try:
            stopping = False
            while True:
                data = reader()
                if data:
                    on_output(data.decode("utf-8", "replace"))
                elif proc.poll() is not None:
                    break
                try:
                    while True:
                        writer(stdin.get_nowait())
                except queue.Empty:
                    pass
                if stop.is_set() and not stopping:
                    if sys.platform != "win32":
                        import signal
                        try:
                            os.killpg(proc.pid, signal.SIGTERM)
                        except ProcessLookupError:
                            pass
                    else:
                        proc.terminate()
                    stopping = True
            return proc.wait()
        finally:
            if master is not None:
                os.close(master)


def _read_fd(fd: int) -> bytes:
    import select
    ready, _, _ = select.select([fd], [], [], 0.05)
    if not ready:
        return b""
    try:
        return os.read(fd, 4096)
    except OSError:
        return b""


def self_test(conn: Connection) -> List[tuple]:
    """Checks a connection that is already open, for the Test button of the host dialog: who is logged in, whether
    PiCartTool is there and can be run, and whether sudo works as set. Returns (ok, text) pairs; ok is True, False or None
    (only a note)."""
    host = conn.host
    out = []
    if host.kind == h.LOCAL:
        path = host.picarttool
        ok = os.path.isfile(path) and os.access(path, os.X_OK)
        out.append((ok, "Program %s %s" % (path, "found" if ok else "not found or not executable")))
        return out
    who = conn.run_shell("echo \"$(id -un)@$(hostname)\"").strip()
    out.append((True, "Logged in as %s" % who))
    path = host.picarttool
    answer = conn.run_shell("if [ -x %s ]; then echo yes; elif [ -e %s ]; then echo noexec; else echo missing; fi"
                            % (shlex.quote(path), shlex.quote(path))).strip()
    if answer == "yes":
        out.append((True, "PiCartTool found: %s" % path))
    elif answer == "noexec":
        out.append((False, "PiCartTool is not executable: %s" % path))
    else:
        out.append((False, "PiCartTool not found: %s (build it: Update Pi, or build_picarttool.sh in the cartridge repository)" % path))
    if not host.use_sudo:
        out.append((None, "Without sudo: PiCartTool needs root for the GPIO"))
    elif host.sudo_password:
        ok = conn.sudo_check(True)
        out.append((ok, "sudo -S with the login password " + ("works" if ok else "failed (wrong or no password)")))
    else:
        ok = conn.sudo_check(False)
        out.append((ok, "sudo -n (without a password) " + ("works" if ok else
                                                           "failed: tick \"sudo asks for the password\"")))
    return out


def make_connection(host: h.Host, password: Optional[str] = None) -> Connection:
    if host.kind == h.LOCAL:
        return LocalConnection(host)
    return SshConnection(host, password)
