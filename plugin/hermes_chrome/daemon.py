"""Bridge daemon: authenticated WebSocket session to the extension + unix control socket.

The bridge only relays. Site rules and per-session grants live in the extension and are enforced
there; nothing in this module decides whether a command may run.
"""
import asyncio
import datetime
import itertools
import json
import logging
import os
import stat
import time

from . import auth, pairing
from .wsproto import ConnectionClosed, HandshakeError, WebSocket, server_handshake

log = logging.getLogger("hermes_chrome.daemon")

PROTOCOL = 2
CLOSE_REPLACED = 4000
CLOSE_AUTH = 4401
CLOSE_BAD_FIRST = 4400
CLOSE_BOUND = 2.0
CONTROL_LINE_LIMIT = 1024 * 1024
CONTROL_READ_TIMEOUT = 10.0
MAX_NONCE_LEN = 256
# The extension pings every 20 s; silence for this long means the session is dead.
SESSION_TIMEOUT = 60.0
MAX_SESSION_LEN = 200
# Control messages the extension understands besides browser commands, and the fields each carries.
CONTROL_FIELDS = {
    "grant": ("session", "sites", "scope"),
    "policy.block": ("host",),
    "policy.status": (),
    # "Approve in Chrome": the extension shows its own window and answers within 5 minutes.
    "approval.ask": ("session", "sites", "plan"),
}


def _err(code: str, message: str) -> dict:
    return {"ok": False, "error": {"code": code, "message": message}}


def _abort(writer) -> None:
    try:
        writer.transport.abort()
    except Exception:  # noqa: BLE001
        pass


class _AuthFailed(Exception):
    def __init__(self, ws: WebSocket, close_code: int, reason: str, send_error: bool,
                 reply: dict | None = None):
        super().__init__(reason)
        self.reply = reply
        self.ws = ws
        self.close_code = close_code
        self.reason = reason
        self.send_error = send_error


class _Session:
    def __init__(self, ws: WebSocket, writer, client: dict):
        self.ws = ws
        self.writer = writer
        self.client = client
        self.since = datetime.datetime.now(datetime.timezone.utc).isoformat()
        self.pending: dict[str, asyncio.Future] = {}

    def fail_pending(self, message: str) -> None:
        for fut in self.pending.values():
            if not fut.done():
                fut.set_result(_err("NO_EXTENSION", message))
        self.pending.clear()


class Bridge:
    def __init__(self, token: str | None = None, *, request_timeout: float = 30.0,
                 auth_timeout: float = 10.0, auth_fail_delay: float = 1.0,
                 session_timeout: float = SESSION_TIMEOUT):
        if token is not None and (not isinstance(token, str) or not token.strip()):
            raise ValueError("token must be a non-empty string")
        self._token = token  # None: unpaired, only pairing is accepted
        self._pairing: pairing.PairingSlot | None = None
        self._token_listeners: list = []
        self.request_timeout = request_timeout
        self.auth_timeout = auth_timeout
        self.auth_fail_delay = auth_fail_delay
        self.session_timeout = session_timeout
        self.ws_port: int = 0
        self._ids = itertools.count(1)
        self._session: _Session | None = None
        self._ws_server = None
        self._ctl_server = None
        self._control_path: str | None = None
        self._ctl_id: tuple | None = None
        self._tasks: set[asyncio.Task] = set()

    # ---- lifecycle -------------------------------------------------------

    async def start(self, ws_host: str, ws_port: int, control_path: str) -> None:
        parent = os.path.dirname(os.path.abspath(control_path))
        os.makedirs(parent, mode=0o700, exist_ok=True)
        self._ws_server = await asyncio.start_server(self._ws_conn, ws_host, ws_port)
        try:
            self.ws_port = self._ws_server.sockets[0].getsockname()[1]
            await self._clear_stale_socket(control_path)
            old_umask = os.umask(0o177)
            try:
                self._ctl_server = await asyncio.start_unix_server(
                    self._ctl_conn, control_path, limit=CONTROL_LINE_LIMIT)
            finally:
                os.umask(old_umask)
            os.chmod(control_path, 0o600)
            st = os.stat(control_path)
            self._ctl_id = (st.st_dev, st.st_ino)
            self._control_path = control_path
        except BaseException:
            for srv in (self._ws_server, self._ctl_server):
                if srv is not None:
                    srv.close()
                    await srv.wait_closed()
            self._ws_server = self._ctl_server = None
            raise
        log.info("bridge listening ws=%s:%d control=%s", ws_host, self.ws_port, control_path)

    @staticmethod
    async def _clear_stale_socket(path: str) -> None:
        try:
            if not stat.S_ISSOCK(os.lstat(path).st_mode):
                raise RuntimeError(f"{path} exists and is not a socket")
        except FileNotFoundError:
            return
        try:
            _, w = await asyncio.open_unix_connection(path)
        except FileNotFoundError:
            return
        except ConnectionRefusedError:
            try:
                os.unlink(path)  # nobody listening: stale
            except FileNotFoundError:
                pass
            return
        w.close()
        raise RuntimeError(f"bridge already running (control socket {path} is live)")

    async def stop(self) -> None:
        for srv in (self._ws_server, self._ctl_server):
            if srv is not None:
                srv.close()
        session, self._session = self._session, None
        if session is not None:
            session.fail_pending("bridge stopping")
            await self._close_ws(session.ws, session.writer, 1001, "bridge stopping")
        tasks = list(self._tasks)
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for srv in (self._ws_server, self._ctl_server):
            if srv is not None:
                await srv.wait_closed()
        self._ws_server = self._ctl_server = None
        if self._control_path:
            try:
                st = os.stat(self._control_path)
                if (st.st_dev, st.st_ino) == self._ctl_id:  # only our own socket
                    os.unlink(self._control_path)
            except FileNotFoundError:
                pass
            self._control_path = None

    async def _close_ws(self, ws: WebSocket, writer, code: int, reason: str) -> None:
        """Close with a bound: a peer that stopped reading must not hang us."""
        try:
            await asyncio.wait_for(ws.close(code, reason), CLOSE_BOUND)
        except Exception:  # noqa: BLE001
            _abort(writer)

    def _track(self) -> None:
        task = asyncio.current_task()
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # ---- pairing ---------------------------------------------------------

    def start_pairing(self, ttl: float = pairing.DEFAULT_TTL) -> str:
        """Arm a fresh one-time code (replacing any previous one) and return it for display."""
        code = pairing.new_code()
        self._pairing = pairing.PairingSlot(code, time.time() + ttl)
        return code

    def on_token_changed(self, callback) -> None:
        """callback(token) runs whenever pairing mints a new token, so the caller can persist it."""
        self._token_listeners.append(callback)

    def _set_token(self, token: str) -> None:
        self._token = token
        for cb in self._token_listeners:
            try:
                cb(token)
            except Exception as e:  # noqa: BLE001
                log.error("could not persist the new token: %s", type(e).__name__)

    def _pairing_active(self) -> bool:
        return self._pairing is not None and self._pairing.active

    # ---- status / call ---------------------------------------------------

    def status(self) -> dict:
        s = self._session
        st = {"connected": s is not None, "client": s.client if s else None,
              "since": s.since if s else None, "protocol": PROTOCOL,
              "paired": self._token is not None, "pairing": self._pairing_active(),
              "pid": os.getpid()}
        return st

    def _timeout_for(self, cmd: str, args: dict | None, timeout: float | None) -> float:
        if timeout is not None:
            return float(timeout)
        if cmd == "page.wait":
            ms = (args or {}).get("timeoutMs")
            if isinstance(ms, bool) or not isinstance(ms, (int, float)) or ms < 0:
                ms = 10000
            return ms / 1000 + 5
        return self.request_timeout

    async def call(self, cmd: str, args: dict | None = None, timeout: float | None = None,
                   session: str | None = None) -> dict:
        """Run a control command or relay a browser command, tagged with the conversation
        (`session`) it belongs to. Browser commands without a session are refused."""
        if cmd == "status":
            return {"ok": True, "result": self.status()}
        if cmd == "pair.start":
            code = self.start_pairing()
            return {"ok": True, "result": {"code": code, "expiresAt": int(self._pairing.expires_at)}}
        if cmd in CONTROL_FIELDS:
            args = args or {}
            missing = [f for f in CONTROL_FIELDS[cmd] if f not in args]
            if missing:
                return _err("BAD_REQUEST", f"{cmd} requires: {', '.join(missing)}")
            return await self._forward({"type": cmd, **{f: args[f] for f in CONTROL_FIELDS[cmd]}},
                                       timeout=timeout)
        if not isinstance(session, str) or not session.strip() or len(session) > MAX_SESSION_LEN:
            return _err("BAD_REQUEST", "session is required: the id of the conversation making the request")
        return await self._forward({"type": "request", "cmd": cmd, "args": args or {}, "session": session},
                                   timeout=timeout)

    async def _forward(self, msg: dict, timeout: float | None = None) -> dict:
        """Send `msg` (an id is added) to the extension and wait for its response."""
        session = self._session
        if session is None:
            return _err("NO_EXTENSION", "no extension connected")
        try:
            limit = self._timeout_for(msg.get("cmd", ""), msg.get("args"), timeout)
        except (TypeError, ValueError):
            return _err("BAD_REQUEST", "invalid timeout")
        rid = f"r{next(self._ids)}"
        fut = asyncio.get_running_loop().create_future()
        session.pending[rid] = fut
        data = json.dumps({**msg, "id": rid})
        sent = False
        try:
            async with asyncio.timeout(limit):
                await session.ws.send_text(data)
                sent = True
                return await fut
        except TimeoutError:
            if not sent:  # peer not draining: the stream is unusable, drop it
                _abort(session.writer)
            return _err("TIMEOUT", f"no reply from extension within {limit:g}s")
        except ConnectionClosed:
            return _err("NO_EXTENSION", "extension disconnected")
        finally:
            session.pending.pop(rid, None)

    # ---- websocket side --------------------------------------------------

    async def _authenticate(self, reader, writer) -> tuple[WebSocket, dict]:
        ws = await server_handshake(reader, writer)
        n1 = auth.make_nonce()
        hello = {"type": "hello", "protocol": PROTOCOL, "nonce": n1}
        if self._pairing_active():
            hello["pairing"] = True
        await ws.send_text(json.dumps(hello))
        try:
            msg = json.loads(await ws.recv_text())
        except ValueError:
            msg = None
        kind = msg.get("type") if isinstance(msg, dict) else None
        if kind not in ("auth", "pair"):
            raise _AuthFailed(ws, CLOSE_BAD_FIRST, "expected auth", send_error=False)
        n2 = msg.get("nonce")
        if not isinstance(n2, str) or not n2 or len(n2) > MAX_NONCE_LEN:
            raise _AuthFailed(ws, CLOSE_AUTH, "bad nonce", send_error=True)
        if kind == "pair":
            await self._pair(ws, msg, n1, n2)
        else:
            token = self._token
            if token is None or not auth.verify(auth.ext_proof(token, n1, n2), msg.get("mac")):
                raise _AuthFailed(ws, CLOSE_AUTH, "bad credentials", send_error=True)
            await ws.send_text(json.dumps({"type": "auth_ok", "mac": auth.srv_proof(token, n1, n2)}))
        client = msg.get("client")
        return ws, client if isinstance(client, dict) else {}

    async def _pair(self, ws: WebSocket, msg: dict, n1: str, n2: str) -> None:
        slot = self._pairing
        if slot is None:
            raise self._pair_failed(ws, "expired")
        if not slot.check(n1, n2, msg.get("mac")):
            raise self._pair_failed(ws, slot.reason or "bad_code")
        self._pairing = None
        token = auth.derive_token(slot.code, n1, n2)
        self._set_token(token)
        await ws.send_text(json.dumps({"type": "pair_ok", "mac": auth.pair_srv_proof(slot.code, n1, n2)}))
        log.info("paired with a new extension")

    @staticmethod
    def _pair_failed(ws: WebSocket, reason: str) -> _AuthFailed:
        return _AuthFailed(ws, CLOSE_AUTH, f"pairing refused: {reason}", send_error=True,
                           reply={"type": "pair_error", "reason": reason})

    async def _ws_conn(self, reader, writer) -> None:
        self._track()
        ws: WebSocket | None = None
        session: _Session | None = None
        try:
            try:
                async with asyncio.timeout(self.auth_timeout):
                    ws, client = await self._authenticate(reader, writer)
            except TimeoutError:
                # recv_text is not cancel-safe: never reuse this stream
                log.warning("auth timeout; dropping connection")
                _abort(writer)
                return
            except HandshakeError as e:
                log.warning("websocket handshake failed: %s", e)
                return
            except _AuthFailed as e:
                log.warning("auth rejected: %s", e.reason)
                await self._reject(e)
                return
            except ConnectionClosed:
                return
            session = _Session(ws, writer, client)
            old, self._session = self._session, session
            if old is not None:
                old.fail_pending("extension reconnected")
                await self._close_ws(old.ws, old.writer, CLOSE_REPLACED, "replaced by new session")
            log.info("extension connected: %s", client)
            await self._read_loop(session)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("websocket connection error")
        finally:
            if session is not None and self._session is session:
                self._session = None
            if session is not None:
                session.fail_pending("extension disconnected")
                log.info("extension disconnected")
            _abort_if_open(writer)

    async def _reject(self, e: _AuthFailed) -> None:
        if e.send_error:
            try:
                await asyncio.wait_for(e.ws.send_text(json.dumps(
                    e.reply or {"type": "auth_error", "message": e.reason})), CLOSE_BOUND)
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(self.auth_fail_delay)  # anti brute-force
        await self._close_ws(e.ws, e.ws._writer, e.close_code, e.reason)

    async def _read_loop(self, session: _Session) -> None:
        ws = session.ws
        while True:
            try:
                async with asyncio.timeout(self.session_timeout):
                    raw = await ws.recv_text()
            except TimeoutError:
                # recv_text is not cancel-safe: drop the stream; the caller then clears the session
                log.warning("no message from extension for %gs; dropping session", self.session_timeout)
                _abort(session.writer)
                return
            except ConnectionClosed:
                return
            try:
                msg = json.loads(raw)
            except ValueError:
                log.warning("ignoring non-JSON message from extension")
                continue
            if not isinstance(msg, dict):
                continue
            kind = msg.get("type")
            if kind == "ping":
                try:
                    await ws.send_text('{"type":"pong"}')
                except ConnectionClosed:
                    return
            elif kind == "response":
                fut = session.pending.get(msg.get("id"))
                if fut is None or fut.done():
                    continue
                if msg.get("ok") is True:
                    fut.set_result({"ok": True, "result": msg.get("result")})
                else:
                    e = msg.get("error")
                    if not isinstance(e, dict):
                        e = {}
                    fut.set_result(_err(str(e.get("code") or "INTERNAL"),
                                        str(e.get("message") or "extension error")))

    # ---- control socket --------------------------------------------------

    async def _ctl_conn(self, reader, writer) -> None:
        self._track()
        try:
            resp = await self._ctl_request(reader)
            writer.write((json.dumps(resp) + "\n").encode())
            await asyncio.wait_for(writer.drain(), CLOSE_BOUND)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.debug("control connection ended: %r", e)
        finally:
            writer.close()

    async def _ctl_request(self, reader) -> dict:
        try:
            line = await asyncio.wait_for(reader.readline(), CONTROL_READ_TIMEOUT)
        except (asyncio.LimitOverrunError, ValueError):
            return _err("BAD_REQUEST", "request too large")
        except asyncio.TimeoutError:
            return _err("BAD_REQUEST", "no request received")
        try:
            req = json.loads(line)
        except ValueError:
            return _err("BAD_REQUEST", "invalid JSON")
        if not isinstance(req, dict) or not isinstance(req.get("cmd"), str) or not req["cmd"]:
            return _err("BAD_REQUEST", "cmd must be a non-empty string")
        args, timeout = req.get("args"), req.get("timeout")
        if args is not None and not isinstance(args, dict):
            return _err("BAD_REQUEST", "args must be an object")
        if timeout is not None and (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
                                    or timeout <= 0):
            return _err("BAD_REQUEST", "timeout must be a positive number")
        session = req.get("session")
        if session is not None and not isinstance(session, str):
            return _err("BAD_REQUEST", "session must be a string")
        return await self.call(req["cmd"], args, timeout, session)


def _abort_if_open(writer) -> None:
    try:
        writer.close()
    except Exception:  # noqa: BLE001
        pass
