"""Headless Chrome driven over CDP --remote-debugging-pipe (stdlib only)."""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time


def find_chrome():
    for name in ("google-chrome", "chromium", "chromium-browser"):
        path = shutil.which(name)
        if path:
            return path
    return None


# Moves the pipe ends to fds 3/4 and execs chrome (same pid). Not `sh -c "3<&N"`:
# dash rejects multi-digit fd numbers, which breaks as soon as N >= 10.
_TRAMPOLINE = (
    "import fcntl, os, sys\n"
    "fds = [int(a) for a in sys.argv[1:3]]\n"
    "r, w = (fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 10) for fd in fds)\n"
    "[os.close(fd) for fd in fds]\n"
    "os.dup2(r, 3); os.dup2(w, 4)\n"
    "os.execv(sys.argv[3], sys.argv[3:])\n"
)


class _Future:
    def __init__(self):
        self.event = threading.Event()
        self.msg = None


class Chrome:
    def __init__(self, binary=None, extra_args=()):
        self.extra_args = list(extra_args)
        self.binary = binary or find_chrome()
        if not self.binary:
            raise RuntimeError("no chrome binary found")
        self.profile = tempfile.mkdtemp(prefix="hermes-chrome-prof-")
        self._lock = threading.Lock()
        self._next_id = 0
        self._pending = {}
        self._events = []
        self._cond = threading.Condition()
        self._closed = False
        self.proc = None
        self._to_chrome = self._from_chrome = None
        try:
            self._launch()
        except BaseException:
            self.close()
            raise

    def _launch(self):
        r1, w1 = os.pipe()  # chrome reads fd 3
        r2, w2 = os.pipe()  # chrome writes fd 4
        args = [
            self.binary, "--headless=new", "--remote-debugging-pipe",
            "--enable-unsafe-extension-debugging", "--no-first-run",
            "--no-default-browser-check", "--user-data-dir=" + self.profile,
            *self.extra_args, "about:blank",
        ]
        try:
            self.proc = subprocess.Popen(
                [sys.executable, "-I", "-c", _TRAMPOLINE, str(r1), str(w2)] + args,
                pass_fds=(r1, w2),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,  # own process group: teardown reaps renderers/GPU too
            )
        except BaseException:
            for fd in (r1, w1, r2, w2):
                os.close(fd)
            raise
        os.close(r1)
        os.close(w2)
        self._to_chrome = w1
        self._from_chrome = r2
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    def _read_loop(self):
        buf = b""
        while True:
            try:
                data = os.read(self._from_chrome, 65536)
            except (OSError, TypeError):  # fd closed underneath us
                data = b""
            if not data:
                break
            buf += data
            while b"\0" in buf:
                part, buf = buf.split(b"\0", 1)
                try:
                    msg = json.loads(part)
                except ValueError:
                    continue
                self._dispatch(msg)
        # EOF: fail every waiter
        with self._lock:
            self._closed = True
            pend, self._pending = self._pending, {}
        for fut in pend.values():
            fut.msg = {"error": {"message": "chrome connection closed"}}
            fut.event.set()
        with self._cond:
            self._cond.notify_all()

    def _dispatch(self, msg):
        if "id" in msg:
            with self._lock:
                fut = self._pending.pop(msg["id"], None)
            if fut:
                fut.msg = msg
                fut.event.set()
        else:
            with self._cond:
                self._events.append(msg)
                self._cond.notify_all()

    def send(self, method, params=None, session_id=None, timeout=15):
        fut = _Future()
        with self._lock:
            if self._closed:
                raise RuntimeError("chrome connection closed")
            self._next_id += 1
            mid = self._next_id
            self._pending[mid] = fut
        msg = {"id": mid, "method": method, "params": params or {}}
        if session_id:
            msg["sessionId"] = session_id
        try:
            os.write(self._to_chrome, json.dumps(msg).encode() + b"\0")
        except OSError as e:
            with self._lock:
                self._pending.pop(mid, None)
            raise RuntimeError("chrome connection closed: %s" % e)
        if not fut.event.wait(timeout):
            with self._lock:
                self._pending.pop(mid, None)
            raise RuntimeError("timeout waiting for %s" % method)
        if "error" in fut.msg:
            raise RuntimeError("%s failed: %s" % (method, fut.msg["error"]))
        return fut.msg.get("result", {})

    def load_extension(self, path):
        return self.send("Extensions.loadUnpacked", {"path": str(path)})["id"]

    def wait_target(self, pred, timeout=10):
        deadline = time.monotonic() + timeout
        while True:
            targets = self.send("Target.getTargets")["targetInfos"]
            for t in targets:
                if pred(t):
                    return t
            if time.monotonic() >= deadline:
                raise RuntimeError("timeout waiting for target")
            time.sleep(0.1)

    def attach(self, target_id):
        return self.send(
            "Target.attachToTarget", {"targetId": target_id, "flatten": True}
        )["sessionId"]

    def evaluate(self, session_id, expr, timeout=15):
        res = self.send(
            "Runtime.evaluate",
            {"expression": expr, "awaitPromise": True, "returnByValue": True},
            session_id=session_id,
            timeout=timeout,
        )
        if "exceptionDetails" in res:
            d = res["exceptionDetails"]
            exc = d.get("exception") or {}
            desc = exc.get("description")
            if desc is None and "value" in exc:  # non-Error rejection, e.g. Promise.reject("x")
                desc = repr(exc["value"])
            desc = desc or d.get("text")
            raise RuntimeError("evaluate exception: %s" % desc)
        return res["result"].get("value")

    def new_page(self, url):
        tid = self.send("Target.createTarget", {"url": url})["targetId"]
        sid = self.attach(tid)
        self.send("Runtime.enable", session_id=sid)
        self.send("Page.enable", session_id=sid)
        return sid

    def close(self):
        proc, self.proc = self.proc, None
        if proc is not None:
            if not self._closed and self._to_chrome is not None:
                try:
                    self.send("Browser.close", timeout=3)
                except Exception:
                    pass
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            # Renderer/GPU/zygote children can outlive the browser process: reap the group.
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        # Join the reader before closing its fd (EOF arrives once chrome is gone).
        if getattr(self, "_reader", None):
            self._reader.join(5)
        for name in ("_to_chrome", "_from_chrome"):
            fd = getattr(self, name, None)
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
                setattr(self, name, None)
        shutil.rmtree(self.profile, ignore_errors=True)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
