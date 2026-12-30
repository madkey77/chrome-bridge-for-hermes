import asyncio
import os
import unittest

from hermes_chrome import wsproto
from hermes_chrome.wsproto import (
    ConnectionClosed, HandshakeError, client_connect, encode_frame, server_handshake,
)

MASK = b"\x01\x02\x03\x04"


class WsTestBase(unittest.IsolatedAsyncioTestCase):
    async def start(self, handler):
        self.server = await asyncio.start_server(handler, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.addAsyncCleanup(self._stop)

    async def _stop(self):
        self.server.close()
        await self.server.wait_closed()

    async def echo_handler(self, reader, writer):
        try:
            ws = await server_handshake(reader, writer)
            while True:
                await ws.send_text(await ws.recv_text())
        except (ConnectionClosed, HandshakeError):
            pass
        finally:
            writer.close()

    async def raw_upgrade(self, key="dGhlIHNhbXBsZSBub25jZQ=="):
        r, w = await asyncio.open_connection("127.0.0.1", self.port)
        w.write((
            "GET /x HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\n"
            "Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\n"
            f"Sec-WebSocket-Key: {key}\r\n\r\n").encode())
        await w.drain()
        head = await r.readuntil(b"\r\n\r\n")
        return r, w, head


class TestWsproto(WsTestBase):
    async def test_accept_key(self):
        await self.start(self.echo_handler)
        r, w, head = await self.raw_upgrade()
        self.assertIn(b"Sec-WebSocket-Accept: s3pPLMBiTxaQ9kYGzzhZRbK+xOo=", head)
        w.close()

    async def test_text_roundtrip(self):
        await self.start(self.echo_handler)
        ws = await client_connect("127.0.0.1", self.port)
        await ws.send_text("olá")
        self.assertEqual(await ws.recv_text(), "olá")
        await ws.close()

    async def test_large_message_roundtrip(self):
        await self.start(self.echo_handler)
        ws = await client_connect("127.0.0.1", self.port)
        msg = "x" * (3 * 1024 * 1024)
        await ws.send_text(msg)
        self.assertEqual(await ws.recv_text(), msg)
        await ws.close()

    async def test_fragmented_message(self):
        got = asyncio.Future()

        async def handler(reader, writer):
            ws = await server_handshake(reader, writer)
            got.set_result(await ws.recv_text())
            writer.close()

        await self.start(handler)
        r, w, _ = await self.raw_upgrade()
        w.write(encode_frame(1, b"he", MASK, fin=False) + encode_frame(0, b"llo", MASK))
        await w.drain()
        self.assertEqual(await asyncio.wait_for(got, 5), "hello")
        w.close()

    async def test_ping_answered(self):
        async def handler(reader, writer):
            ws = await server_handshake(reader, writer)
            try:
                await ws.recv_text()
            except ConnectionClosed:
                pass

        await self.start(handler)
        r, w, _ = await self.raw_upgrade()
        w.write(encode_frame(9, b"x", MASK))
        await w.drain()
        self.assertEqual(await asyncio.wait_for(r.readexactly(3), 5), b"\x8a\x01x")
        w.close()

    async def test_close(self):
        got = asyncio.Future()

        async def handler(reader, writer):
            ws = await server_handshake(reader, writer)
            try:
                await ws.recv_text()
            except ConnectionClosed as e:
                got.set_result(e)
            writer.close()

        await self.start(handler)
        ws = await client_connect("127.0.0.1", self.port)
        await ws.close(1000)
        e = await asyncio.wait_for(got, 5)
        self.assertEqual(e.code, 1000)

    async def test_bad_handshake(self):
        got = asyncio.Future()

        async def handler(reader, writer):
            try:
                await server_handshake(reader, writer)
            except HandshakeError as e:
                got.set_result(e)

        await self.start(handler)
        r, w = await asyncio.open_connection("127.0.0.1", self.port)
        w.write(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
        await w.drain()
        data = await asyncio.wait_for(r.read(100), 5)
        self.assertTrue(data.startswith(b"HTTP/1.1 400"))
        self.assertIsInstance(await asyncio.wait_for(got, 5), HandshakeError)
        w.close()

    async def test_oversize(self):
        got = asyncio.Future()

        async def handler(reader, writer):
            ws = await server_handshake(reader, writer)
            ws.max_size = 10
            try:
                await ws.recv_text()
            except ConnectionClosed as e:
                got.set_result(e)
            writer.close()

        await self.start(handler)
        ws = await client_connect("127.0.0.1", self.port)
        await ws.send_text("a" * 20)
        e = await asyncio.wait_for(got, 5)
        self.assertEqual(e.code, 1009)
        await ws.close()

    async def test_unmasked_client_frame_rejected(self):
        got = asyncio.Future()

        async def handler(reader, writer):
            ws = await server_handshake(reader, writer)
            try:
                await ws.recv_text()
            except ConnectionClosed as e:
                got.set_result(e)
            writer.close()

        await self.start(handler)
        r, w, _ = await self.raw_upgrade()
        w.write(encode_frame(1, b"hi"))
        await w.drain()
        self.assertEqual((await asyncio.wait_for(got, 5)).code, 1002)
        w.close()

    async def test_request_headers_and_eof(self):
        got = asyncio.Future()

        async def handler(reader, writer):
            ws = await server_handshake(reader, writer)
            hdrs = ws.request_headers
            try:
                await ws.recv_text()
            except ConnectionClosed as e:
                got.set_result((hdrs, e))

        await self.start(handler)
        ws = await client_connect("127.0.0.1", self.port, "/p", {"X-Foo": "bar"})
        ws._writer.close()
        hdrs, e = await asyncio.wait_for(got, 5)
        self.assertEqual(hdrs["x-foo"], "bar")
        self.assertEqual(e.code, 1006)


if __name__ == "__main__":
    unittest.main()
