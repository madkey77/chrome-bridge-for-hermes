import asyncio
import json
import logging
import os
import shutil
import stat
import tempfile
import unittest

from hermes_chrome.daemon import Bridge
from hermes_chrome.wsproto import ConnectionClosed, client_connect

from hermes_chrome import auth, pairing

from tests.python.fake_extension import FakeError, connect_fake, pair_fake

TOKEN = "test-token-abc"


async def eventually(pred, timeout=2.0):
    end = asyncio.get_running_loop().time() + timeout
    while not pred():
        if asyncio.get_running_loop().time() > end:
            raise AssertionError("condition not met")
        await asyncio.sleep(0.01)


class DaemonBase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.sock = os.path.join(self.dir, "bridge.sock")
        self.exts = []
        self.bridge = Bridge(TOKEN, auth_fail_delay=0)
        await self.bridge.start("127.0.0.1", 0, self.sock)
        self.addAsyncCleanup(self._teardown)

    async def _teardown(self):
        for e in self.exts:
            await e.close()
        await self.bridge.stop()

    async def fake(self, handler=None, token=TOKEN):
        async def default(cmd, args):
            return {}
        e = await connect_fake(self.bridge.ws_port, token, handler or default)
        self.exts.append(e)
        return e

    async def _ctl(self, line: bytes) -> dict:
        r, w = await asyncio.open_unix_connection(self.sock)
        w.write(line)
        await w.drain()
        out = await asyncio.wait_for(r.readline(), 2)
        self.assertEqual(await r.read(), b"")  # bridge closed the connection
        w.close()
        return json.loads(out)


class TestBridge(DaemonBase):
    async def test_status_without_extension(self):
        r = await self.bridge.call("status")
        self.assertTrue(r["ok"])
        self.assertFalse(r["result"]["connected"])
        self.assertEqual(r["result"]["protocol"], 2)

    async def test_no_extension(self):
        r = await self.bridge.call("tabs.list", session="S")
        self.assertEqual(r["error"]["code"], "NO_EXTENSION")

    async def test_roundtrip(self):
        async def h(cmd, args):
            self.assertEqual(cmd, "tabs.list")
            return {"tabs": []}
        e = await self.fake(h)
        self.assertTrue(e.authenticated)
        r = await self.bridge.call("tabs.list", session="S")
        self.assertEqual(r, {"ok": True, "result": {"tabs": []}})
        st = self.bridge.status()
        self.assertTrue(st["connected"])
        self.assertEqual(st["client"]["name"], "fake")
        self.assertIsNotNone(st["since"])

    async def test_error_passthrough(self):
        async def h(cmd, args):
            raise FakeError("ELEMENT_NOT_FOUND", "no #x")
        await self.fake(h)
        r = await self.bridge.call("page.click", {"selector": "#x"}, session="S")
        self.assertEqual(r, {"ok": False, "error": {"code": "ELEMENT_NOT_FOUND", "message": "no #x"}})

    async def test_wrong_token_rejected(self):
        e = await self.fake(token="wrong")
        self.assertFalse(e.authenticated)
        self.assertTrue(e.auth_error)
        await asyncio.wait_for(e.closed_event.wait(), 2)
        self.assertEqual(e.close_code, 4401)
        self.assertFalse(self.bridge.status()["connected"])

    async def test_request_before_auth_closes(self):
        ws = await client_connect("127.0.0.1", self.bridge.ws_port)
        await ws.recv_text()  # hello
        await ws.send_text(json.dumps({"type": "response", "id": "r1", "ok": True, "result": {}}))
        with self.assertRaises(ConnectionClosed):
            await asyncio.wait_for(ws.recv_text(), 2)
        self.assertFalse(self.bridge.status()["connected"])
        r = await self.bridge.call("tabs.list", session="S")
        self.assertEqual(r["error"]["code"], "NO_EXTENSION")

    async def test_timeout(self):
        async def h(cmd, args):
            await asyncio.sleep(1)
            return {}
        await self.fake(h)
        r = await self.bridge.call("tabs.list", timeout=0.1, session="S")
        self.assertEqual(r["error"]["code"], "TIMEOUT")

    async def test_dead_session_is_dropped(self):
        b = Bridge(TOKEN, auth_fail_delay=0, session_timeout=0.3)
        sock = os.path.join(self.dir, "b4.sock")
        await b.start("127.0.0.1", 0, sock)
        self.addAsyncCleanup(b.stop)
        e = await connect_fake(b.ws_port, TOKEN, lambda c, a: {})
        self.exts.append(e)
        await eventually(lambda: b.status()["connected"])
        await e.ping()  # traffic keeps the session alive...
        await asyncio.sleep(0.2)
        await e.ping()
        await asyncio.sleep(0.2)
        self.assertTrue(b.status()["connected"])
        await eventually(lambda: not b.status()["connected"], timeout=2)  # ...silence does not
        r = await b.call("tabs.list", session="S")
        self.assertEqual(r["error"]["code"], "NO_EXTENSION")

    async def test_new_session_replaces_old(self):
        async def slow(cmd, args):
            await asyncio.sleep(5)
            return {"from": "A"}

        async def fast(cmd, args):
            return {"from": "B"}
        a = await self.fake(slow)
        t = asyncio.create_task(self.bridge.call("tabs.list", session="S"))
        await asyncio.sleep(0.1)
        await self.fake(fast)
        r = await asyncio.wait_for(t, 1)
        self.assertEqual(r["error"]["code"], "NO_EXTENSION")
        self.assertIn("reconnected", r["error"]["message"])
        await asyncio.wait_for(a.closed_event.wait(), 2)
        self.assertEqual(a.close_code, 4000)
        r = await self.bridge.call("tabs.list", session="S")
        self.assertEqual(r["result"], {"from": "B"})

    async def test_disconnect_fails_pending(self):
        async def slow(cmd, args):
            await asyncio.sleep(5)
            return {}
        a = await self.fake(slow)
        t = asyncio.create_task(self.bridge.call("tabs.list", session="S"))
        await asyncio.sleep(0.1)
        await a.close()
        r = await asyncio.wait_for(t, 1)
        self.assertEqual(r["error"]["code"], "NO_EXTENSION")
        await eventually(lambda: not self.bridge.status()["connected"])

    async def test_ping_pong(self):
        e = await self.fake()
        await e.ping()
        msg = await asyncio.wait_for(e.inbox.get(), 2)
        self.assertEqual(msg, {"type": "pong"})

    async def test_control_socket_protocol(self):
        r = await self._ctl(b'{"cmd":"status"}\n')
        self.assertTrue(r["ok"])
        r = await self._ctl(b"garbage\n")
        self.assertEqual(r["error"]["code"], "BAD_REQUEST")
        r = await self._ctl(b'{"cmd": 5}\n')
        self.assertEqual(r["error"]["code"], "BAD_REQUEST")
        r = await self._ctl(b'{"cmd":"tabs.list","session":"S"}\n')
        self.assertEqual(r["error"]["code"], "NO_EXTENSION")
        self.assertEqual(stat.S_IMODE(os.stat(self.sock).st_mode), 0o600)

    async def test_control_socket_relays(self):
        async def h(cmd, args):
            return {"cmd": cmd, "args": args}
        await self.fake(h)
        r = await self._ctl(b'{"cmd":"page.click","args":{"selector":"a"},"timeout":5,"session":"S"}\n')
        self.assertEqual(r["result"], {"cmd": "page.click", "args": {"selector": "a"}})

    async def test_page_wait_timeout_derivation(self):
        self.assertEqual(self.bridge._timeout_for("page.wait", {"timeoutMs": 2000}, None), 7)
        self.assertEqual(self.bridge._timeout_for("page.wait", {}, None), 15)
        self.assertEqual(self.bridge._timeout_for("page.wait", {}, 1), 1)
        self.assertEqual(self.bridge._timeout_for("tabs.list", None, None), 30.0)

    async def test_auth_timeout_closes_silent_peer(self):
        b = Bridge(TOKEN, auth_timeout=0.1, auth_fail_delay=0)
        sock = os.path.join(self.dir, "b2.sock")
        await b.start("127.0.0.1", 0, sock)
        self.addAsyncCleanup(b.stop)
        r, w = await asyncio.open_connection("127.0.0.1", b.ws_port)
        self.assertEqual(await asyncio.wait_for(r.read(), 2), b"")  # closed, no handshake sent
        w.close()

    async def test_stop_removes_socket(self):
        b = Bridge(TOKEN)
        sock = os.path.join(self.dir, "b3.sock")
        await b.start("127.0.0.1", 0, sock)
        self.assertTrue(os.path.exists(sock))
        await b.stop()
        self.assertFalse(os.path.exists(sock))


class TestRelay(DaemonBase):
    """The bridge tags requests with the conversation and relays rule/grant messages; it decides nothing."""

    async def test_request_carries_session(self):
        e = await self.fake(lambda cmd, args: _async({"tabs": []}))
        await self.bridge.call("tabs.list", session="chat-A")
        await self.bridge.call("tabs.list", session="cron-1")
        self.assertEqual([r["session"] for r in e.requests], ["chat-A", "cron-1"])
        self.assertEqual(e.requests[0]["cmd"], "tabs.list")

    async def test_request_without_session_is_refused_before_reaching_the_extension(self):
        e = await self.fake()
        for sess in (None, "", "   ", 5, "x" * 500):
            r = await self.bridge.call("page.read", {}, session=sess)
            self.assertEqual(r["error"]["code"], "BAD_REQUEST", sess)
        self.assertEqual(e.requests, [])

    async def test_session_over_control_socket(self):
        e = await self.fake()
        r = await self._ctl(b'{"cmd":"page.read","session":"chat-Z"}\n')
        self.assertTrue(r["ok"])
        self.assertEqual(e.requests[0]["session"], "chat-Z")
        r = await self._ctl(b'{"cmd":"page.read","session":5}\n')
        self.assertEqual(r["error"]["code"], "BAD_REQUEST")
        r = await self._ctl(b'{"cmd":"page.read"}\n')
        self.assertEqual(r["error"]["code"], "BAD_REQUEST")

    async def test_grant_is_forwarded(self):
        e = await self.fake()
        e.control_result = {"until": 123}
        r = await self.bridge.call("grant", {"session": "chat-A", "sites": ["a.test"], "scope": "task", "extra": 1})
        self.assertEqual(r, {"ok": True, "result": {"until": 123}})
        msg = e.controls[0]
        self.assertEqual({k: v for k, v in msg.items() if k != "id"},
                         {"type": "grant", "session": "chat-A", "sites": ["a.test"], "scope": "task"})
        self.assertTrue(msg["id"])

    async def test_approval_ask_is_forwarded(self):
        e = await self.fake()
        e.control_result = {"granted": "task", "until": 5}
        r = await self.bridge.call("approval.ask", {"session": "chat-A", "sites": ["a.test"],
                                                    "plan": "read it", "scope": "session"}, timeout=310)
        self.assertEqual(r, {"ok": True, "result": {"granted": "task", "until": 5}})
        self.assertEqual({k: v for k, v in e.controls[0].items() if k != "id"},
                         {"type": "approval.ask", "session": "chat-A", "sites": ["a.test"], "plan": "read it"})
        r = await self.bridge.call("approval.ask", {"session": "chat-A", "sites": ["a.test"]})
        self.assertEqual(r["error"]["code"], "BAD_REQUEST")

    async def test_policy_messages_are_forwarded(self):
        e = await self.fake()
        await self.bridge.call("policy.block", {"host": "bank.test"})
        await self.bridge.call("policy.status")
        self.assertEqual([(m["type"], m.get("host")) for m in e.controls],
                         [("policy.block", "bank.test"), ("policy.status", None)])

    async def test_control_messages_with_missing_fields_are_refused(self):
        e = await self.fake()
        r = await self.bridge.call("grant", {"session": "chat-A"})
        self.assertEqual(r["error"]["code"], "BAD_REQUEST")
        r = await self.bridge.call("policy.block", {})
        self.assertEqual(r["error"]["code"], "BAD_REQUEST")
        self.assertEqual(e.controls, [])

    async def test_no_remove_or_set_for_rules(self):
        e = await self.fake()
        for cmd in ("policy.remove", "policy.set", "policy.allow"):
            r = await self.bridge.call(cmd, {"host": "localhost"})  # no session: not a control message
            self.assertEqual(r["error"]["code"], "BAD_REQUEST")
        self.assertEqual((e.controls, e.requests), ([], []))

    async def test_control_without_extension(self):
        r = await self.bridge.call("policy.status")
        self.assertEqual(r["error"]["code"], "NO_EXTENSION")

    async def test_status_has_no_policy_section(self):
        self.assertNotIn("policy", self.bridge.status())
        self.assertNotIn("approvals", self.bridge.status())


async def _async(value):
    return value


class TestControlPath(DaemonBase):
    async def test_stale_socket_replaced(self):
        import socket
        path = os.path.join(self.dir, "stale.sock")
        s = socket.socket(socket.AF_UNIX)
        s.bind(path)
        s.close()  # file remains, nobody listening
        b = Bridge(TOKEN)
        await b.start("127.0.0.1", 0, path)
        self.addAsyncCleanup(b.stop)
        r, w = await asyncio.open_unix_connection(path)
        w.write(b'{"cmd":"status"}\n')
        self.assertTrue(json.loads(await r.readline())["ok"])
        w.close()

    async def test_second_bridge_raises_first_keeps_working(self):
        b = Bridge(TOKEN)
        with self.assertRaises(RuntimeError):
            await b.start("127.0.0.1", 0, self.sock)
        self.assertIsNone(b._ws_server)
        r, w = await asyncio.open_unix_connection(self.sock)
        w.write(b'{"cmd":"status"}\n')
        self.assertTrue(json.loads(await r.readline())["ok"])
        w.close()

    async def test_stop_keeps_foreign_socket(self):
        b = Bridge(TOKEN)
        path = os.path.join(self.dir, "own.sock")
        await b.start("127.0.0.1", 0, path)
        os.unlink(path)
        open(path, "w").close()  # someone else's file now lives here
        await b.stop()
        self.assertTrue(os.path.exists(path))


class TestBridgeInit(unittest.TestCase):
    def test_empty_token_rejected(self):
        for bad in ("", "   ", "\n"):
            with self.assertRaises(ValueError):
                Bridge(bad)

    def test_no_token_means_unpaired(self):
        self.assertFalse(Bridge().status()["paired"])
        self.assertTrue(Bridge(TOKEN).status()["paired"])


class TestPairing(DaemonBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.saved = []
        self.bridge.on_token_changed(self.saved.append)

    @staticmethod
    def plain(code):
        return pairing.normalize(code)

    async def test_hello_announces_pairing_only_with_active_code(self):
        e = await self.fake()
        self.assertFalse(e.hello.get("pairing", False))
        self.assertEqual(e.hello["protocol"], 2)
        self.bridge.start_pairing()
        e2 = await self.fake()
        self.assertIs(e2.hello["pairing"], True)

    async def test_pair_then_reconnect_with_derived_token(self):
        code = self.plain(self.bridge.start_pairing())
        e = await pair_fake(self.bridge.ws_port, code, lambda c, a: {})
        self.exts.append(e)
        self.assertTrue(e.authenticated)
        await eventually(lambda: self.bridge.status()["connected"])
        self.assertEqual(self.saved, [e.token])
        await e.close()
        await eventually(lambda: not self.bridge.status()["connected"])
        e2 = await self.fake(token=e.token)
        self.assertTrue(e2.authenticated)
        # the old token is gone and the code is spent
        old = await self.fake(token=TOKEN)
        self.assertFalse(old.authenticated)
        again = await pair_fake(self.bridge.ws_port, code, lambda c, a: {})
        self.exts.append(again)
        self.assertEqual(again.pair_error, "expired")

    async def test_pair_wrong_code_then_lock(self):
        self.bridge.start_pairing()
        for _ in range(4):
            e = await pair_fake(self.bridge.ws_port, "00000000000A", lambda c, a: {})
            self.exts.append(e)
            self.assertFalse(e.authenticated)
            self.assertEqual(e.pair_error, "bad_code")
            await asyncio.wait_for(e.closed_event.wait(), 2)
            self.assertEqual(e.close_code, 4401)
        e = await pair_fake(self.bridge.ws_port, "00000000000A", lambda c, a: {})
        self.exts.append(e)
        self.assertEqual(e.pair_error, "locked")
        self.assertEqual(self.saved, [])
        e = await self.fake()
        self.assertFalse(e.hello.get("pairing", False))

    async def test_pair_without_active_code_is_expired(self):
        e = await pair_fake(self.bridge.ws_port, "00000000000A", lambda c, a: {})
        self.exts.append(e)
        self.assertEqual(e.pair_error, "expired")

    async def test_expired_code(self):
        code = self.plain(self.bridge.start_pairing(ttl=-1))
        e = await pair_fake(self.bridge.ws_port, code, lambda c, a: {})
        self.exts.append(e)
        self.assertEqual(e.pair_error, "expired")

    async def test_new_code_replaces_previous(self):
        first = self.plain(self.bridge.start_pairing())
        second = self.plain(self.bridge.start_pairing())
        self.assertNotEqual(first, second)
        e = await pair_fake(self.bridge.ws_port, first, lambda c, a: {})
        self.exts.append(e)
        self.assertEqual(e.pair_error, "bad_code")

    async def test_repair_drops_active_session_and_old_token(self):
        old = await self.fake()
        self.assertTrue(old.authenticated)
        code = self.plain(self.bridge.start_pairing())
        new = await pair_fake(self.bridge.ws_port, code, lambda c, a: {})
        self.exts.append(new)
        self.assertTrue(new.authenticated)
        await asyncio.wait_for(old.closed_event.wait(), 2)
        self.assertEqual(old.close_code, 4000)
        late = await self.fake(token=TOKEN)
        self.assertFalse(late.authenticated)

    async def test_unpaired_bridge_accepts_only_pairing(self):
        b = Bridge(auth_fail_delay=0)
        await b.start("127.0.0.1", 0, os.path.join(self.dir, "u.sock"))
        self.addAsyncCleanup(b.stop)
        e = await connect_fake(b.ws_port, TOKEN, lambda c, a: {})
        self.exts.append(e)
        self.assertFalse(e.authenticated)
        code = self.plain(b.start_pairing())
        e = await pair_fake(b.ws_port, code, lambda c, a: {})
        self.exts.append(e)
        self.assertTrue(e.authenticated)
        self.assertTrue(b.status()["paired"])

    async def test_pair_start_control_command(self):
        r = await self.bridge.call("pair.start")
        self.assertTrue(r["ok"])
        self.assertRegex(r["result"]["code"], r"^[0-9A-Z]{4}-[0-9A-Z]{4}-[0-9A-Z]{4}$")
        self.assertGreater(r["result"]["expiresAt"], __import__("time").time() + 500)
        self.assertTrue(self.bridge.status()["pairing"])

    async def test_token_never_logged(self):
        logging.disable(logging.NOTSET)
        with self.assertLogs(level=logging.DEBUG) as cm:
            code = self.bridge.start_pairing()
            plain = self.plain(code)
            bad = await pair_fake(self.bridge.ws_port, "00000000000A", lambda c, a: {})
            self.exts.append(bad)
            e = await pair_fake(self.bridge.ws_port, plain, lambda c, a: {})
            self.exts.append(e)
            await eventually(lambda: self.bridge.status()["connected"])
            wrong = await self.fake(token="wrong-token-value")
            self.assertFalse(wrong.authenticated)
            status = json.dumps(self.bridge.status())
        text = "\n".join(cm.output) + status
        for secret in (code, plain, e.token, TOKEN):
            self.assertNotIn(secret, text)
        self.assertNotIn(auth.derive_token(plain, "x", "y"), text)


if __name__ == "__main__":
    unittest.main()
