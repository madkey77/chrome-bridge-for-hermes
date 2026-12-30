"""Start the bridge on demand, once per data directory.

Hermes may load the plugin in several processes at once (gateway and CLI), and only one of them
may listen on the port. Whoever needs the bridge takes an exclusive lock on `bridge.lock`, reuses
the bridge if its control socket answers, and otherwise starts one, detached from the calling
process so it outlives a Hermes restart (the extension then reconnects without pairing again).

Files in the data directory (0700): config.json {host, port[, advertise]}, token (0600, written by
the bridge after pairing), bridge.sock (0600), bridge.log (0600), bridge.lock.
"""
from __future__ import annotations

import fcntl
import ipaddress
import json
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import time

from .hermes_chrome import client

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 18765
START_TIMEOUT = 5.0
PLUGIN_DIR = pathlib.Path(__file__).resolve().parent
# Bridges this process started: kept so they are not reported as leaked and get reaped.
_SPAWNED: list[subprocess.Popen] = []


class BridgeStartError(RuntimeError):
    """The bridge did not come up; the message says where to look."""


def prepare_data_dir(data_dir: pathlib.Path) -> pathlib.Path:
    data_dir = pathlib.Path(data_dir)
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(data_dir, 0o700)  # Hermes creates it with the default mode
    return data_dir


def write_private(path: pathlib.Path, text: str) -> None:
    """Atomic write, file 0600. The temp file has a unique name, so two processes never share it."""
    path = pathlib.Path(path)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        try:
            os.fchmod(fd, 0o600)
            os.write(fd, text.encode("utf-8"))
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def in_container() -> bool:
    """Best effort: Docker (/.dockerenv), Podman (/run/.containerenv) or a container cgroup."""
    if os.path.exists("/.dockerenv") or os.path.exists("/run/.containerenv"):
        return True
    try:
        with open("/proc/1/cgroup", encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return False
    return any(w in text for w in ("docker", "containerd", "kubepods", "libpod"))


def load_config(data_dir: pathlib.Path) -> dict:
    """{host, port[, advertise]}; anything missing or malformed means the default."""
    cfg = {"host": DEFAULT_HOST, "port": DEFAULT_PORT}
    try:
        raw = json.loads((pathlib.Path(data_dir) / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return cfg
    if not isinstance(raw, dict):
        return cfg
    host, port, adv = raw.get("host"), raw.get("port"), raw.get("advertise")
    if isinstance(host, str) and host.strip():
        cfg["host"] = host.strip()
    if isinstance(port, int) and not isinstance(port, bool) and 0 < port < 65536:
        cfg["port"] = port
    if isinstance(adv, str) and adv.strip():
        cfg["advertise"] = adv.strip()
    return cfg


def save_config(data_dir: pathlib.Path, cfg: dict) -> None:
    data_dir = prepare_data_dir(data_dir)
    write_private(data_dir / "config.json", json.dumps(cfg, indent=2) + "\n")


def has_config(data_dir: pathlib.Path) -> bool:
    return (pathlib.Path(data_dir) / "config.json").is_file()


def socket_path(data_dir: pathlib.Path) -> pathlib.Path:
    return pathlib.Path(data_dir) / "bridge.sock"


def bridge_status(sock: pathlib.Path, timeout: float = 2.0) -> dict | None:
    """The bridge's `status` result, or None if nothing answers on the socket."""
    try:
        env = client.call(str(sock), "status", timeout=timeout)
    except client.BridgeUnavailable:
        return None
    result = env.get("result") if env.get("ok") is True else None
    return result if isinstance(result, dict) else None


def _is_any_address(host: str) -> bool:
    try:
        return ipaddress.ip_address(host.strip("[]")).is_unspecified
    except ValueError:
        return False


class FileLock:
    """Exclusive fcntl lock on a file: serializes Hermes processes sharing a data directory."""

    def __init__(self, path: pathlib.Path):
        self.path = pathlib.Path(path)

    def __enter__(self):
        self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        try:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
        finally:
            os.close(self.fd)


def _spawn(data_dir: pathlib.Path, host: str, port: int, sock: pathlib.Path) -> subprocess.Popen:
    argv = [sys.executable, "-m", "hermes_chrome", "serve", "--host", host, "--port", str(port),
            "--control", str(sock), "--token-file", str(data_dir / "token")]
    if _is_any_address(host):
        # Only the docker setup writes such a host. Outside a container it would listen on every
        # address of the machine, so a hand-edited or stale config is refused here too.
        if not in_container():
            raise BridgeStartError(f"config.json asks to listen on {host} (all addresses), which is "
                                   "only allowed inside a container; run chrome_setup again")
        argv.append("--allow-any-address")
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(p for p in (str(PLUGIN_DIR), env.get("PYTHONPATH")) if p)
    log_fd = os.open(data_dir / "bridge.log", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.fchmod(log_fd, 0o600)
        return subprocess.Popen(argv, cwd=str(PLUGIN_DIR), env=env, stdin=subprocess.DEVNULL,
                                stdout=log_fd, stderr=log_fd, start_new_session=True, close_fds=True)
    finally:
        os.close(log_fd)


def ensure_bridge(data_dir: pathlib.Path, host: str, port: int) -> pathlib.Path:
    """Return the control socket of the running bridge, starting one if none answers."""
    data_dir = prepare_data_dir(data_dir)
    with FileLock(data_dir / "bridge.lock"):
        return _ensure_locked(data_dir, host, port)


def stop_bridge(data_dir: pathlib.Path, timeout: float = 5.0) -> bool:
    """Stop the bridge serving this data directory. False if none was running."""
    data_dir = prepare_data_dir(data_dir)
    with FileLock(data_dir / "bridge.lock"):
        return _stop_locked(data_dir, timeout)


def restart_bridge(data_dir: pathlib.Path) -> pathlib.Path:
    """Stop the running bridge (if any) and start one with the saved config, under one lock."""
    data_dir = prepare_data_dir(data_dir)
    with FileLock(data_dir / "bridge.lock"):
        _stop_locked(data_dir, 5.0)
        cfg = load_config(data_dir)
        return _ensure_locked(data_dir, cfg["host"], cfg["port"])


def _ensure_locked(data_dir: pathlib.Path, host: str, port: int) -> pathlib.Path:
    sock = socket_path(data_dir)
    if bridge_status(sock) is not None:
        return sock
    _SPAWNED[:] = [p for p in _SPAWNED if p.poll() is None]
    proc = _spawn(data_dir, host, port, sock)  # a stale socket file is cleared by the bridge
    _SPAWNED.append(proc)
    end = time.monotonic() + START_TIMEOUT
    while time.monotonic() < end:
        if bridge_status(sock, timeout=1.0) is not None:
            return sock
        if proc.poll() is not None:
            raise BridgeStartError(f"the bridge exited at start (code {proc.returncode}); "
                                   f"see {data_dir / 'bridge.log'}")
        time.sleep(0.05)
    proc.terminate()
    raise BridgeStartError(f"the bridge did not answer within {START_TIMEOUT:g}s; "
                           f"see {data_dir / 'bridge.log'}")


def _stop_locked(data_dir: pathlib.Path, timeout: float) -> bool:
    sock = socket_path(data_dir)
    st = bridge_status(sock)
    if st is None:
        return False
    pid = st.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1:
        raise BridgeStartError("the running bridge does not report its pid; stop it by hand")
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return False
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if bridge_status(sock, timeout=0.5) is None and not _alive(pid):
            return True
        time.sleep(0.05)
    raise BridgeStartError(f"the bridge (pid {pid}) did not stop within {timeout:g}s")


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:  # our own child that already exited is a zombie until reaped
        done, _ = os.waitpid(pid, os.WNOHANG)
        return done == 0
    except ChildProcessError:
        return True
