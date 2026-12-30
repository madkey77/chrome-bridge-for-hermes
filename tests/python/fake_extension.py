"""Fake extension: the real client side of the bridge auth, for tests."""
import asyncio
import json
from typing import Awaitable, Callable

from hermes_chrome import auth
from hermes_chrome.wsproto import ConnectionClosed, client_connect


class FakeError(Exception):
    """Raise from a handler to answer with an error envelope."""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message)
        self.code = code
        self.message = message


class FakeExt:
    def __init__(self, ws):
        self.ws = ws
        self.authenticated = False
        self.auth_error = False
        self.close_code: int | None = None
        self.hello: dict = {}
        self.token: str | None = None
        self.pair_error: str | None = None
        self.inbox: asyncio.Queue = asyncio.Queue()  # messages that are neither requests nor control
        self.requests: list[dict] = []  # every browser request as received (cmd, args, session)
        self.controls: list[dict] = []  # grant / policy.* / approval.ask messages as received
        self.control_result: dict = {}  # answer to control messages
        self._tasks: set[asyncio.Task] = set()
        self._reader: asyncio.Task | None = None
        self.closed_event = asyncio.Event()

    async def send(self, obj: dict) -> None:
        await self.ws.send_text(json.dumps(obj))

    async def ping(self) -> None:
        await self.send({"type": "ping"})

    async def _answer(self, handler, msg: dict) -> None:
        rid = msg.get("id")
        try:
            out = await handler(msg.get("cmd"), msg.get("args") or {})
            if isinstance(out, dict) and "ok" in out:
                resp = {"type": "response", "id": rid, **out}
            else:
                resp = {"type": "response", "id": rid, "ok": True, "result": out}
        except FakeError as e:
            resp = {"type": "response", "id": rid, "ok": False,
                    "error": {"code": e.code, "message": e.message}}
        except Exception as e:  # noqa: BLE001
            resp = {"type": "response", "id": rid, "ok": False,
                    "error": {"code": "INTERNAL", "message": str(e)}}
        try:
            await self.send(resp)
        except ConnectionClosed:
            pass

    async def _read_loop(self, handler) -> None:
        try:
            while True:
                msg = json.loads(await self.ws.recv_text())
                if msg.get("type") in ("grant", "policy.block", "policy.status", "approval.ask"):
                    self.controls.append(msg)
                    await self.send({"type": "response", "id": msg.get("id"), "ok": True,
                                     "result": self.control_result})
                elif msg.get("type") == "request":
                    self.requests.append(msg)
                    t = asyncio.create_task(self._answer(handler, msg))
                    self._tasks.add(t)
                    t.add_done_callback(self._tasks.discard)
                else:
                    await self.inbox.put(msg)
        except ConnectionClosed as e:
            self.close_code = e.code
        finally:
            self.closed_event.set()

    async def close(self) -> None:
        for t in list(self._tasks):
            t.cancel()
        if self._reader:
            if not self.ws.closed:
                try:
                    await asyncio.wait_for(self.ws.close(), 2)
                except Exception:  # noqa: BLE001
                    pass
            try:
                await asyncio.wait_for(self._reader, 2)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                self._reader.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)


async def connect_fake(port: int, token: str,
                       handler: Callable[[str, dict], Awaitable[dict]]) -> FakeExt:
    ws = await client_connect("127.0.0.1", port)
    ext = FakeExt(ws)
    hello = json.loads(await ws.recv_text())
    ext.hello = hello
    n1 = hello["nonce"]
    n2 = auth.make_nonce()
    await ext.send({"type": "auth", "nonce": n2, "mac": auth.ext_proof(token, n1, n2),
                    "client": {"name": "fake", "version": "0"}})
    reply = json.loads(await ws.recv_text())
    if reply.get("type") == "auth_ok" and auth.verify(auth.srv_proof(token, n1, n2), reply.get("mac")):
        ext.authenticated = True
    else:
        ext.auth_error = reply.get("type") == "auth_error"
    ext._reader = asyncio.create_task(ext._read_loop(handler))
    return ext


async def pair_fake(port: int, code: str,
                    handler: Callable[[str, dict], Awaitable[dict]]) -> FakeExt:
    """Connect without a token and pair with `code` (normalized, no hyphen).

    On success `ext.token` holds the derived token and the session is live; on failure
    `ext.pair_error` holds the reason sent by the bridge.
    """
    ws = await client_connect("127.0.0.1", port)
    ext = FakeExt(ws)
    hello = json.loads(await ws.recv_text())
    ext.hello = hello
    n1 = hello["nonce"]
    n2 = auth.make_nonce()
    await ext.send({"type": "pair", "nonce": n2, "mac": auth.pair_ext_proof(code, n1, n2),
                    "client": {"name": "fake", "version": "0"}})
    reply = json.loads(await ws.recv_text())
    if reply.get("type") == "pair_ok" and auth.verify(auth.pair_srv_proof(code, n1, n2), reply.get("mac")):
        ext.authenticated = True
        ext.token = auth.derive_token(code, n1, n2)
    else:
        ext.pair_error = reply.get("reason") if reply.get("type") == "pair_error" else None
    ext._reader = asyncio.create_task(ext._read_loop(handler))
    return ext
