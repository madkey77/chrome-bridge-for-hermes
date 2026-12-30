"""Minimal stdlib-only RFC 6455 WebSocket (text messages only)."""
import asyncio
import base64
import hashlib
import os
import struct

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
OP_CONT, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG = 0, 1, 2, 8, 9, 10
MAX_HEADER_BYTES = 65536


class HandshakeError(Exception):
    pass


class ConnectionClosed(Exception):
    def __init__(self, code: int = 1006, reason: str = ""):
        super().__init__(f"connection closed ({code}) {reason}".strip())
        self.code = code
        self.reason = reason


def _accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()


def _mask_bytes(data: bytes, mask: bytes) -> bytes:
    if not data:
        return data
    n = len(data)
    key = (mask * (n // 4 + 1))[:n]
    return (int.from_bytes(data, "big") ^ int.from_bytes(key, "big")).to_bytes(n, "big")


def encode_frame(opcode: int, payload: bytes, mask: bytes | None = None, fin: bool = True) -> bytes:
    b0 = (0x80 if fin else 0) | opcode
    mbit = 0x80 if mask is not None else 0
    n = len(payload)
    if n < 126:
        head = struct.pack("!BB", b0, mbit | n)
    elif n < 65536:
        head = struct.pack("!BBH", b0, mbit | 126, n)
    else:
        head = struct.pack("!BBQ", b0, mbit | 127, n)
    if mask is not None:
        return head + mask + _mask_bytes(payload, mask)
    return head + payload


class WebSocket:
    def __init__(self, reader, writer, *, is_client: bool, max_size: int = 16 * 1024 * 1024):
        self._reader = reader
        self._writer = writer
        self.is_client = is_client
        self.max_size = max_size
        self.closed = False
        self.request_headers: dict = {}
        self._send_lock = asyncio.Lock()

    async def _send_frame(self, opcode: int, payload: bytes) -> None:
        mask = os.urandom(4) if self.is_client else None
        data = encode_frame(opcode, payload, mask)
        async with self._send_lock:
            if self.closed and opcode != OP_CLOSE:
                raise ConnectionClosed(1006, "closed")
            try:
                self._writer.write(data)
                await self._writer.drain()
            except (ConnectionError, OSError) as e:
                self.closed = True
                raise ConnectionClosed(1006, str(e)) from e

    async def send_text(self, s: str) -> None:
        await self._send_frame(OP_TEXT, s.encode("utf-8"))

    async def _fail(self, code: int, reason: str):
        await self._close_quietly(code, reason)
        raise ConnectionClosed(code, reason)

    async def _close_quietly(self, code: int, reason: str = "") -> None:
        if not self.closed:
            try:
                await self._send_frame(OP_CLOSE, struct.pack("!H", code) + reason.encode()[:100])
            except ConnectionClosed:
                pass
        self.closed = True
        try:
            self._writer.close()
        except Exception:
            pass

    async def _read_frame(self):
        try:
            b0, b1 = await self._reader.readexactly(2)
            fin, opcode = bool(b0 & 0x80), b0 & 0x0F
            masked, n = bool(b1 & 0x80), b1 & 0x7F
            if b0 & 0x70:
                await self._fail(1002, "reserved bits")
            if n == 126:
                (n,) = struct.unpack("!H", await self._reader.readexactly(2))
            elif n == 127:
                (n,) = struct.unpack("!Q", await self._reader.readexactly(8))
            if opcode >= 8 and (n > 125 or not fin):
                await self._fail(1002, "bad control frame")
            if n > self.max_size:
                await self._fail(1009, "message too big")
            if not self.is_client and not masked:
                await self._fail(1002, "unmasked client frame")
            mask = await self._reader.readexactly(4) if masked else None
            payload = await self._reader.readexactly(n)
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            self.closed = True
            try:
                self._writer.close()
            except Exception:
                pass
            raise ConnectionClosed(1006, "eof") from None
        if mask:
            payload = _mask_bytes(payload, mask)
        return fin, opcode, payload

    async def recv_text(self) -> str:
        buf = bytearray()
        started = False
        while True:
            if self.closed:
                raise ConnectionClosed(1006, "closed")
            fin, opcode, payload = await self._read_frame()
            if opcode == OP_PING:
                await self._send_frame(OP_PONG, payload)
            elif opcode == OP_PONG:
                pass
            elif opcode == OP_CLOSE:
                code, reason = 1005, ""
                if len(payload) >= 2:
                    (code,) = struct.unpack("!H", payload[:2])
                    reason = payload[2:].decode("utf-8", "replace")
                await self._close_quietly(code if code != 1005 else 1000)
                raise ConnectionClosed(code, reason)
            elif opcode in (OP_TEXT, OP_CONT):
                if (opcode == OP_TEXT) == started:
                    await self._fail(1002, "bad fragmentation")
                started = True
                buf += payload
                if len(buf) > self.max_size:
                    await self._fail(1009, "message too big")
                if fin:
                    try:
                        return buf.decode("utf-8")
                    except UnicodeDecodeError:
                        await self._fail(1007, "invalid utf-8")
            else:
                await self._fail(1003, "unsupported opcode")

    async def close(self, code: int = 1000, reason: str = "") -> None:
        await self._close_quietly(code, reason)


async def _read_head(reader) -> list[str]:
    try:
        raw = await reader.readuntil(b"\r\n\r\n")
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError) as e:
        raise HandshakeError(f"bad http head: {type(e).__name__}") from e
    if len(raw) > MAX_HEADER_BYTES:
        raise HandshakeError("header too large")
    return raw.decode("latin-1").split("\r\n")[:-2]


def _parse_headers(lines: list[str]) -> dict:
    headers = {}
    for line in lines:
        name, sep, value = line.partition(":")
        if not sep:
            raise HandshakeError("malformed header")
        headers[name.strip().lower()] = value.strip()
    return headers


async def server_handshake(reader, writer) -> WebSocket:
    async def reject(msg: str):
        try:
            writer.write(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
        except (ConnectionError, OSError):
            pass
        writer.close()
        raise HandshakeError(msg)

    try:
        lines = await _read_head(reader)
    except HandshakeError as e:
        await reject(str(e))
    parts = lines[0].split(" ") if lines else []
    if len(parts) != 3 or parts[0] != "GET":
        await reject("not a GET request")
    try:
        headers = _parse_headers(lines[1:])
    except HandshakeError as e:
        await reject(str(e))
    if headers.get("upgrade", "").lower() != "websocket":
        await reject("missing Upgrade: websocket")
    if "upgrade" not in headers.get("connection", "").lower():
        await reject("missing Connection: Upgrade")
    if headers.get("sec-websocket-version") != "13":
        await reject("unsupported websocket version")
    key = headers.get("sec-websocket-key", "")
    try:
        ok = len(base64.b64decode(key, validate=True)) == 16
    except Exception:
        ok = False
    if not ok:
        await reject("bad Sec-WebSocket-Key")
    writer.write((
        "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
        f"Sec-WebSocket-Accept: {_accept_key(key)}\r\n\r\n").encode())
    await writer.drain()
    ws = WebSocket(reader, writer, is_client=False)
    ws.request_headers = headers
    return ws


async def client_connect(host: str, port: int, path: str = "/", headers: dict | None = None) -> WebSocket:
    reader, writer = await asyncio.open_connection(host, port)
    key = base64.b64encode(os.urandom(16)).decode()
    lines = [
        f"GET {path} HTTP/1.1", f"Host: {host}:{port}", "Upgrade: websocket",
        "Connection: Upgrade", f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13",
    ]
    lines += [f"{k}: {v}" for k, v in (headers or {}).items()]
    writer.write(("\r\n".join(lines) + "\r\n\r\n").encode())
    await writer.drain()
    try:
        resp = await _read_head(reader)
        status = resp[0].split(" ", 2) if resp else []
        rh = _parse_headers(resp[1:])
        if len(status) < 2 or status[1] != "101":
            raise HandshakeError(f"unexpected status: {resp[0] if resp else ''}")
        if rh.get("sec-websocket-accept") != _accept_key(key):
            raise HandshakeError("bad Sec-WebSocket-Accept")
    except HandshakeError:
        writer.close()
        raise
    return WebSocket(reader, writer, is_client=True)
