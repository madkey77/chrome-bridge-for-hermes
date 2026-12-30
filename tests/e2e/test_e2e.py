"""End-to-end: the real extension in headless Chrome talking to the real bridge.

Loopback only: the bridge listens on 127.0.0.1:<ephemeral> and the control socket lives in a temp
dir. The extension never lets Hermes touch loopback addresses, so the fixture page is served from
127.0.0.1 but reached as http://app.fixture.test:<port> (Chrome maps *.fixture.test to 127.0.0.1).

The extension is paired through its own popup with a one-time code, like a person would; every
browser command then carries a conversation id, and the site rules and grants are the real ones.
"""
import asyncio
import base64
import json
import os
import pathlib
import shutil
import struct
import tempfile
import threading
import time
import unittest
import zlib

from hermes_chrome import auth, client
from hermes_chrome.daemon import Bridge
from tests.support.chrome import Chrome, find_chrome
from tests.support.static_server import serve

ROOT = pathlib.Path(__file__).resolve().parents[2]

FIXTURE_TITLE = "Hermes E2E Fixture"
# The label the overlay shows, read from the extension's English strings so it cannot drift.
OVERLAY_TEXT = json.loads((ROOT / "extension/_locales/en/messages.json").read_text(encoding="utf-8"))["overlayLabel"]["message"]


def _pixel(b64, x, y):
    """RGB of one pixel of an 8-bit, non-interlaced RGB/RGBA PNG (stdlib only)."""
    raw = base64.b64decode(b64)
    pos, idat = 8, b""
    while pos < len(raw):
        n, kind = struct.unpack(">I4s", raw[pos:pos + 8])
        body = raw[pos + 8:pos + 8 + n]
        if kind == b"IHDR":
            w, h, depth, ctype, _, _, interlace = struct.unpack(">IIBBBBB", body)
            assert depth == 8 and ctype in (2, 6) and interlace == 0, (depth, ctype, interlace)
        elif kind == b"IDAT":
            idat += body
        pos += 12 + n
    bpp = 3 if ctype == 2 else 4
    data, stride, prev = zlib.decompress(idat), w * bpp, bytearray(w * bpp)
    for row in range(y + 1):
        ft, cur = data[row * (stride + 1)], bytearray(data[row * (stride + 1) + 1:(row + 1) * (stride + 1)])
        for i in range(stride):
            a = cur[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            if ft == 1: cur[i] = (cur[i] + a) & 255
            elif ft == 2: cur[i] = (cur[i] + b) & 255
            elif ft == 3: cur[i] = (cur[i] + (a + b) // 2) & 255
            elif ft == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                cur[i] = (cur[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        prev = cur
    return tuple(prev[x * bpp:x * bpp + 3])


class BridgeThread:
    """A Bridge running on its own asyncio loop in a background thread. Like the plugin's bridge it
    keeps its token in a file, so a restart on the same file is a restart of the same pairing."""

    def __init__(self, token_path, port, control_path):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        try:
            token = auth.load_token(token_path) or None
        except FileNotFoundError:
            token = None
        self.bridge = Bridge(token)
        self.bridge.on_token_changed(lambda t: auth.save_token(token_path, t))
        try:
            self._run(self.bridge.start("127.0.0.1", port, control_path))
        except BaseException:
            self._shutdown_loop()
            raise
        self.port = self.bridge.ws_port

    def _run(self, coro, timeout=10):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def _shutdown_loop(self):
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        self.loop.close()

    def stop(self):
        try:
            self._run(self.bridge.stop())
        finally:
            self._shutdown_loop()


APP = "app.fixture.test"          # the site the conversation is given access to
OTHER = "blocked.fixture.test"    # a site the user blocks
A, B = "chat-A", "chat-B"         # two conversations of Hermes


@unittest.skipUnless(find_chrome(), "chrome not installed")
class EndToEnd(unittest.TestCase):
    tab_id = None

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="hermes-e2e-")
        cls.ctl = os.path.join(cls.tmp, "bridge.sock")
        cls.token_path = pathlib.Path(cls.tmp, "token")
        cls.bridge = cls.server = cls.chrome = None
        try:
            cls.bridge = BridgeThread(cls.token_path, 0, cls.ctl)  # unpaired: no token yet
            cls.port = cls.bridge.port
            cls.server, cls.base_ip = serve(ROOT)
            cls.base = "http://%s:%d" % (APP, cls.server.server_address[1])
            cls.chrome = Chrome(extra_args=["--host-resolver-rules=MAP *.fixture.test 127.0.0.1"])
            cls.ext_id = cls.chrome.load_extension(ROOT / "extension")
            prefix = "chrome-extension://%s/" % cls.ext_id
            target = cls.chrome.wait_target(
                lambda t: t["type"] == "service_worker" and t["url"].startswith(prefix))
            cls.sw = cls.chrome.attach(target["targetId"])
            cls.chrome.send("Runtime.enable", session_id=cls.sw)
            cls._poll(lambda: cls.chrome.evaluate(cls.sw, 'typeof globalThis.hermes === "object"'),
                      10, "service worker never exposed globalThis.hermes")
            cls._pair_through_the_popup()
        except BaseException:
            cls._teardown()
            raise

    @classmethod
    def tearDownClass(cls):
        cls._teardown()

    @classmethod
    def _teardown(cls):
        if cls.chrome is not None:
            cls.chrome.close()
            cls.chrome = None
        if cls.bridge is not None:
            cls.bridge.stop()
            cls.bridge = None
        if cls.server is not None:
            cls.server.shutdown()
            cls.server.server_close()
            cls.server = None
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # ---- helpers ---------------------------------------------------------

    @classmethod
    def _poll(cls, pred, timeout, message):
        deadline = time.monotonic() + timeout
        while True:
            try:
                if pred():
                    return
            except (RuntimeError, client.BridgeUnavailable):
                pass
            if time.monotonic() >= deadline:
                raise AssertionError("%s\nservice worker console:\n%s" % (message, cls._sw_console()))
            time.sleep(0.1)

    @classmethod
    def _pair_through_the_popup(cls):
        """What a person does: Hermes shows an address and a code; both are typed into the popup.
        The code goes in lower case and without its hyphens, which must work."""
        env = client.call(cls.ctl, "pair.start")
        code = env["result"]["code"]
        url = "ws://127.0.0.1:%d" % cls.port
        sid = cls.chrome.new_page("chrome-extension://%s/popup.html" % cls.ext_id)
        try:
            cls._poll(lambda: cls.chrome.evaluate(sid, '!document.getElementById("pairView").hidden'),
                      10, "the popup never showed the pairing screen")
            cls.chrome.evaluate(sid, "(() => {"
                'document.getElementById("serverUrl").value = %s;'
                'document.getElementById("pairingCode").value = %s;'
                'document.getElementById("pairForm").requestSubmit(); })()'
                % (json.dumps(url), json.dumps(code.replace("-", "").lower())))
            cls._poll(cls._connected, 15, "the extension never paired and connected")
        finally:
            popup = cls.chrome.wait_target(lambda t: t["type"] == "page" and t["url"].endswith("/popup.html"))
            cls.chrome.send("Target.closeTarget", {"targetId": popup["targetId"]})

    @classmethod
    def _connected(cls):
        env = client.call(cls.ctl, "status")
        return env["ok"] and env["result"]["connected"]

    @classmethod
    def _sw_console(cls):
        lines = []
        for ev in list(cls.chrome._events) if cls.chrome else []:
            if ev.get("sessionId") != getattr(cls, "sw", None):
                continue
            p = ev.get("params", {})
            if ev.get("method") == "Runtime.consoleAPICalled":
                lines.append("%s: %s" % (p.get("type"), " ".join(
                    str(a.get("value", a.get("description", ""))) for a in p.get("args", []))))
            elif ev.get("method") == "Runtime.exceptionThrown":
                d = p.get("exceptionDetails", {})
                lines.append("exception: %s" % ((d.get("exception") or {}).get("description") or d.get("text")))
        return "\n".join(lines) or "(empty)"

    def call(self, cmd, args=None, session=A, timeout=None):
        return client.call(self.ctl, cmd, args, timeout, session)

    def ok(self, cmd, args=None, session=A, timeout=None):
        env = self.call(cmd, args, session, timeout)
        self.assertTrue(env.get("ok"), "%s %r -> %r\nservice worker console:\n%s"
                        % (cmd, args, env, self._sw_console()))
        return env["result"]

    def refused(self, cmd, code, args=None, session=A):
        env = self.call(cmd, args, session)
        self.assertFalse(env.get("ok"), env)
        self.assertEqual(env["error"]["code"], code, env)
        return env["error"]

    def page(self, cmd, **args):
        args.setdefault("tabId", type(self).tab_id)
        return self.ok(cmd, args)

    def fixture_session(self):
        target = self.chrome.wait_target(
            lambda t: t["type"] == "page" and t["url"].endswith("/tests/e2e/fixture.html"))
        return self.chrome.attach(target["targetId"])

    # ---- pairing, rules and grants ----------------------------------------

    def test_00_paired_with_a_one_time_code(self):
        st = self.ok("status", session=None)
        self.assertTrue(st["paired"] and st["connected"], st)
        self.assertFalse(st["pairing"], "the code is spent")
        self.assertEqual(st["protocol"], 2)
        # the bridge saved the token it derived; the extension keeps its own copy
        self.assertTrue(self.token_path.read_text().strip())
        self.assertEqual(self.token_path.stat().st_mode & 0o777, 0o600)
        stored = self.chrome.evaluate(self.sw, "chrome.storage.local.get('token').then((r) => !!r.token)")
        self.assertTrue(stored)

    def test_01_no_grant_means_approval_required(self):
        err = self.refused("tabs.open", "APPROVAL_REQUIRED", {"url": self.base + "/tests/e2e/fixture.html"})
        self.assertIn(APP, err["message"])

    def test_02_grant_for_session_a_then_open_read_click(self):
        grant = self.ok("grant", {"session": A, "sites": [APP], "scope": "task"}, session=None)
        self.assertGreater(grant["until"], time.time() * 1000)
        res = self.ok("tabs.open", {"url": self.base + "/tests/e2e/fixture.html"})
        self.assertIsInstance(res["tabId"], int)
        type(self).tab_id = res["tabId"]
        read = self.page("page.read")
        self.assertNotIn("Clicked", read["content"])
        self.assertIn(FIXTURE_TITLE, read["content"])
        self.assertEqual(read["title"], FIXTURE_TITLE)
        self.page("page.type", selector="#name", text="Hermes")
        self.page("page.click", selector="#go")
        self.assertTrue(self.page("page.wait", text="Clicked:Hermes", timeoutMs=5000)["matched"])

    def test_03_session_b_has_no_access(self):
        self.refused("tabs.open", "APPROVAL_REQUIRED", {"url": self.base + "/tests/e2e/fixture.html"}, session=B)
        self.refused("page.read", "APPROVAL_REQUIRED", {"tabId": self.tab_id}, session=B)
        self.refused("page.click", "APPROVAL_REQUIRED", {"tabId": self.tab_id, "selector": "#go"}, session=B)
        mine = [t for t in self.ok("tabs.list", session=B)["tabs"] if t["tabId"] == self.tab_id]
        self.assertEqual(len(mine), 1)
        self.assertIs(mine[0]["approvalRequired"], True)
        self.assertNotIn("fixture.html", mine[0]["url"])  # only the origin is shown
        # a scheduled task gets nothing either, even though conversation A has a grant
        self.refused("page.read", "DISABLED", {"tabId": self.tab_id}, session="cron-nightly")
        self.assertTrue(self.page("page.read")["content"])  # and A is unaffected

    def test_04_blocked_host_stays_blocked_even_with_a_grant(self):
        self.ok("grant", {"session": A, "sites": [OTHER], "scope": "task"}, session=None)
        added = self.ok("policy.block", {"host": OTHER}, session=None)
        self.assertTrue(added["added"])
        rules = self.ok("policy.status", session=None)
        self.assertIn(OTHER, rules["blocked"])
        self.refused("page.navigate", "BLOCKED_SITE", {"tabId": self.tab_id, "url": "http://%s/x" % OTHER})
        self.refused("tabs.open", "BLOCKED_SITE", {"url": "http://%s/x" % OTHER})
        # the fixed lock: the machine's own addresses, whatever the rules and grants say
        self.refused("tabs.open", "BLOCKED_SITE", {"url": self.base_ip + "/tests/e2e/fixture.html"})
        self.assertTrue(self.page("page.read")["content"])  # the tab is still on the allowed site

    # ---- the page commands, now under a grant -------------------------------

    def test_05_submit(self):
        self.page("page.type", selector="#name", text="x", clear=True, submit=True)
        self.assertEqual(self.page("page.read", selector="#submitted")["content"], "yes")

    def test_05b_type_unfocusable_is_error(self):
        self.page("page.type", selector="#name", text="keep", clear=True)
        err = self.refused("page.type", "ELEMENT_NOT_FOUND",
                           {"tabId": self.tab_id, "selector": "#plain", "text": "LEAK", "submit": True})
        self.assertTrue(err["message"])
        sid = self.fixture_session()
        try:
            self.assertEqual(self.chrome.evaluate(sid, 'document.getElementById("name").value'), "keep")
        finally:
            self.chrome.send("Target.detachFromTarget", {"sessionId": sid})

    def test_05c_clear_contenteditable(self):
        self.page("page.type", selector="#ce", text="new", clear=True)
        self.assertEqual(self.page("page.read", selector="#ce")["content"], "new")
        self.assertNotIn("old", self.page("page.read", selector="#ce", format="html")["content"])

    def test_06_wait_late(self):
        # Watch the page itself: the overlay's new-document script must not throw.
        sid = self.fixture_session()
        self.chrome.send("Runtime.enable", session_id=sid)
        seen = len(self.chrome._events)
        self.page("page.navigate", action="reload")
        self.assertTrue(self.page("page.wait", selector="#late", timeoutMs=5000)["matched"])
        errors = [ev["params"]["exceptionDetails"] for ev in self.chrome._events[seen:]
                  if ev.get("sessionId") == sid and ev.get("method") == "Runtime.exceptionThrown"]
        self.assertEqual(errors, [])
        self.assertTrue(self.chrome.evaluate(sid, "!!window.__hermesOverlay"))
        self.chrome.send("Target.detachFromTarget", {"sessionId": sid})

    def test_07_screenshot(self):
        res = self.page("page.screenshot")
        self.assertEqual(res["mime"], "image/png")
        raw = base64.b64decode(res["data"])
        self.assertTrue(raw.startswith(b"\x89PNG"))
        self.assertEqual(struct.unpack(">II", raw[16:24]), (res["width"], res["height"]))
        self.assertGreater(res["width"], 0)

    def test_07b_screenshot_is_css_px_at_dpr_2(self):
        # Override through the extension's own debugger session, the one that captures.
        cdp = "hermes.feedback.cdp.send(%d, 'Emulation.%%s', %%s)" % self.tab_id
        self.chrome.evaluate(self.sw, cdp % ("setDeviceMetricsOverride", json.dumps(
            {"width": 700, "height": 500, "deviceScaleFactor": 2, "mobile": False})))
        try:
            res = self.page("page.screenshot")
        finally:
            self.chrome.evaluate(self.sw, cdp % ("clearDeviceMetricsOverride", "{}"))
        raw = base64.b64decode(res["data"])
        self.assertEqual((res["width"], res["height"]), (700, 500))
        self.assertEqual(struct.unpack(">II", raw[16:24]), (700, 500))

    def test_07c_screenshot_of_scrolled_page_shows_the_viewport(self):
        sid = self.fixture_session()
        try:
            self.chrome.evaluate(sid, "window.scrollTo(0, 2500); window.scrollY")
            res = self.page("page.screenshot")
        finally:
            self.chrome.evaluate(sid, "window.scrollTo(0, 0)")
            self.chrome.send("Target.detachFromTarget", {"sessionId": sid})
        # the blue block fills the viewport at this scroll offset; the top of the document is not blue
        for px in (_pixel(res["data"], 20, 20), _pixel(res["data"], res["width"] // 2, res["height"] // 2),
                   _pixel(res["data"], res["width"] - 40, res["height"] - 20)):
            self.assertEqual(px, (0, 0, 255))

    def test_08_ax(self):
        self.assertIn("button", self.page("page.read", format="ax")["content"])

    def test_09_list_and_group(self):
        tabs = self.ok("tabs.list")["tabs"]
        mine = [t for t in tabs if t["tabId"] == self.tab_id]
        self.assertEqual(len(mine), 1, tabs)
        self.assertIs(mine[0]["hermes"], True)

    def test_10_pause(self):
        self.chrome.evaluate(self.sw, "hermes.feedback.pause()")
        try:
            self.refused("page.read", "PAUSED", {"tabId": self.tab_id})
        finally:
            self.chrome.evaluate(self.sw, "hermes.feedback.resume()")
        self.page("page.read")

    def test_11_overlay_not_in_text(self):
        self.assertEqual(OVERLAY_TEXT, "Hermes is using this tab")
        sid = self.fixture_session()
        try:  # the overlay is on the page right now, with that very label...
            self.assertTrue(self.chrome.evaluate(sid, "!!window.__hermesOverlay"))
        finally:
            self.chrome.send("Target.detachFromTarget", {"sessionId": sid})
        # ...and still is not part of what Hermes reads
        self.assertNotIn(OVERLAY_TEXT, self.page("page.read")["content"])

    # ---- the bridge restarts -------------------------------------------------

    def test_12_reconnect_after_bridge_restart_without_pairing_again(self):
        cls = type(self)
        token_before = self.token_path.read_text()
        cls.bridge.stop()
        cls.bridge = None
        self.assertFalse(os.path.exists(self.ctl), "the old bridge is gone")
        cls.bridge = BridgeThread(self.token_path, cls.port, cls.ctl)  # as the plugin restarts it
        self.assertEqual(cls.bridge.port, cls.port)
        self.assertTrue(self.ok("status", session=None)["paired"], "the token came back from its file")
        self._poll(self._connected, 20, "extension did not reconnect after bridge restart")
        self.assertEqual(self.token_path.read_text(), token_before, "no new pairing took place")
        self.assertFalse(self.ok("status", session=None)["pairing"])
        # the very next command works, and so does conversation A's grant (it lives in the browser)
        self.assertTrue(self.page("page.read")["content"])
        self.refused("page.read", "APPROVAL_REQUIRED", {"tabId": self.tab_id}, session=B)

    def test_13_close(self):
        self.page("tabs.close")
        ids = [t["tabId"] for t in self.ok("tabs.list")["tabs"]]
        self.assertNotIn(self.tab_id, ids)


if __name__ == "__main__":
    unittest.main()
