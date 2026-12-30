import asyncio
import base64
import contextlib
import io
import json
import os
import pathlib
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from hermes_chrome import cli, client, pairing
from hermes_chrome.daemon import Bridge

from tests.python.fake_extension import FakeError, connect_fake, pair_fake

ROOT = pathlib.Path(__file__).resolve().parents[2]
TOKEN = "cli-test-token"


def run_cli(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


class CliBase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.sock = os.path.join(self.dir, "bridge.sock")
        self.token_file = os.path.join(self.dir, "token")


class TestCliOffline(CliBase):
    def test_cli_bridge_down(self):
        code, out, err = run_cli(["tabs.list", "--session", "S", "--socket", self.sock])
        self.assertEqual(code, 2)
        self.assertIn("bridge", err)
        self.assertNotIn("Traceback", err)
        self.assertEqual(out, "")
        self.assertEqual(len(err.strip().splitlines()), 1)

    def test_cli_status_bridge_down(self):
        code, _, err = run_cli(["status", "--socket", self.sock])
        self.assertEqual(code, 2)
        self.assertIn("bridge", err)

    def test_cli_bad_args_json(self):
        for bad in ("{nope", "[1]", '"x"'):
            code, out, err = run_cli(["call", "tabs.list", "--args", bad, "--socket", self.sock])
            self.assertEqual(code, 2, bad)
            self.assertNotIn("Traceback", err)

    def test_cli_bad_timeout(self):
        for bad in ("0", "-1", "nan", "inf", "abc"):
            code, _, err = run_cli(["call", "tabs.list", "--timeout", bad, "--socket", self.sock])
            self.assertEqual(code, 2, bad)
            self.assertNotIn("Traceback", err)

    def test_cli_no_command(self):
        code, _, _ = run_cli([])
        self.assertEqual(code, 2)


class TestCliLive(CliBase):
    def setUp(self):
        super().setUp()
        self.handler = self._default_handler
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_loop)
        self.bridge = Bridge(TOKEN, auth_fail_delay=0)
        self._run(self.bridge.start("127.0.0.1", 0, self.sock))
        self.addCleanup(lambda: self._run(self.bridge.stop()))
        self.ext = self._run(connect_fake(self.bridge.ws_port, TOKEN, self._dispatch))
        self.addCleanup(lambda: self._run(self.ext.close()))
        self._run(self._wait_connected())

    async def _dispatch(self, cmd, args):
        return await self.handler(cmd, args)

    async def _default_handler(self, cmd, args):
        return {"tabs": []}

    async def _wait_connected(self):
        for _ in range(200):
            if self.bridge.status()["connected"]:
                return
            await asyncio.sleep(0.01)
        raise AssertionError("fake extension never connected")

    def _run(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(10)

    def _stop_loop(self):
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        self.loop.close()

    def test_cli_status_json(self):
        code, out, _ = run_cli(["status", "--socket", self.sock])
        self.assertEqual(code, 0)
        env = json.loads(out)
        self.assertTrue(env["ok"])
        self.assertTrue(env["result"]["connected"])

    def test_cli_call_shortcut(self):
        code, out, _ = run_cli(["tabs.list", "--session", "S", "--socket", self.sock])
        self.assertEqual(code, 0)
        env = json.loads(out)
        self.assertTrue(env["ok"])
        self.assertEqual(env["result"], {"tabs": []})

    def test_cli_call_explicit_args_and_timeout(self):
        seen = {}

        async def h(cmd, args):
            seen.update(cmd=cmd, args=args)
            return {}
        self.handler = h
        code, out, _ = run_cli(["call", "tabs.open", "--args", '{"url":"https://x.test"}',
                                "--timeout", "5", "--session", "chat-1", "--socket", self.sock])
        self.assertEqual(code, 0)
        self.assertEqual(seen, {"cmd": "tabs.open", "args": {"url": "https://x.test"}})
        self.assertEqual(self.ext.requests[-1]["session"], "chat-1")

    def test_cli_shortcut_with_options(self):
        code, out, _ = run_cli(["page.read", "--args", "{}", "--session", "S", "--socket", self.sock])
        self.assertEqual(code, 0)

    def test_cli_call_requires_session_for_browser_commands(self):
        code, out, err = run_cli(["tabs.list", "--socket", self.sock])
        self.assertEqual(code, 2)
        self.assertIn("--session", err)
        self.assertEqual(self.ext.requests, [])

    def test_cli_control_commands_need_no_session(self):
        code, out, _ = run_cli(["call", "policy.block", "--args", '{"host":"bank.test"}', "--socket", self.sock])
        self.assertEqual(code, 0)
        self.assertEqual(self.ext.controls[-1]["type"], "policy.block")
        self.assertEqual(self.ext.controls[-1]["host"], "bank.test")

    def test_cli_error_exit1(self):
        async def h(cmd, args):
            raise FakeError("TAB_NOT_FOUND", "no such tab")
        self.handler = h
        code, out, _ = run_cli(["tabs.list", "--session", "S", "--socket", self.sock])
        self.assertEqual(code, 1)
        env = json.loads(out)
        self.assertFalse(env["ok"])
        self.assertEqual(env["error"]["code"], "TAB_NOT_FOUND")

    def test_cli_timeout_exit1(self):
        async def h(cmd, args):
            await asyncio.sleep(5)
        self.handler = h
        code, out, _ = run_cli(["tabs.list", "--timeout", "0.2", "--session", "S", "--socket", self.sock])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["error"]["code"], "TIMEOUT")

    def test_cli_screenshot_out(self):
        async def h(cmd, args):
            return {"mime": "image/png", "data": base64.b64encode(b"PNG").decode()}
        self.handler = h
        target = os.path.join(self.dir, "shot.png")
        code, out, _ = run_cli(["page.screenshot", "--out", target, "--session", "S", "--socket", self.sock])
        self.assertEqual(code, 0)
        self.assertEqual(pathlib.Path(target).read_bytes(), b"PNG")
        env = json.loads(out)
        self.assertEqual(env["result"]["path"], target)
        self.assertNotIn("data", env["result"])
        self.assertEqual(env["result"]["mime"], "image/png")

    def test_cli_out_without_data_is_untouched(self):
        target = os.path.join(self.dir, "none.bin")
        code, out, _ = run_cli(["tabs.list", "--out", target, "--session", "S", "--socket", self.sock])
        self.assertEqual(code, 0)
        self.assertFalse(os.path.exists(target))
        self.assertEqual(json.loads(out)["result"], {"tabs": []})

    def test_cli_out_bad_base64(self):
        async def h(cmd, args):
            return {"data": "!!!not base64!!!"}
        self.handler = h
        target = os.path.join(self.dir, "bad.bin")
        code, out, err = run_cli(["page.screenshot", "--out", target, "--session", "S", "--socket", self.sock])
        self.assertEqual(code, 1)
        self.assertNotIn("Traceback", err)


class TestServeProcess(CliBase):
    def _env(self):
        env = dict(os.environ, HERMES_CHROME_HOME=self.dir,
                   PYTHONPATH=str(ROOT / "plugin"))
        return env

    def _spawn(self, *extra):
        return subprocess.Popen(
            [sys.executable, "-m", "hermes_chrome", "serve", "--port", "0", *extra],
            env=self._env(), stderr=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def test_serve_refuses_any_address_without_flag(self):
        for host in ("0.0.0.0", "::", "0"):
            p = self._spawn("--host", host)
            _, err = p.communicate(timeout=10)
            self.assertEqual(p.returncode, 2, host)
            self.assertIn("--allow-any-address", err)
            self.assertNotIn("Traceback", err)
            self.assertFalse(os.path.exists(os.path.join(self.dir, "run", "bridge.sock")))

    def test_serve_allows_any_address_with_flag(self):
        p = self._spawn("--host", "0.0.0.0", "--allow-any-address")
        self.addCleanup(lambda: p.poll() is None and p.kill())
        lines = [p.stderr.readline(), p.stderr.readline()]
        self.assertTrue(any(l.startswith("listening on ws://0.0.0.0:") for l in lines), lines)
        p.send_signal(signal.SIGTERM)
        p.communicate(timeout=10)
        self.assertEqual(p.returncode, 0)

    def test_pair_command_prints_a_code_that_pairs(self):
        p = self._spawn()
        self.addCleanup(lambda: p.poll() is None and p.kill())
        lines = [p.stderr.readline(), p.stderr.readline()]
        port = int(next(l for l in lines if l.startswith("listening on ws://")).split("ws://127.0.0.1:")[1].split(",")[0])
        sock = os.path.join(self.dir, "run", "bridge.sock")
        code, out, _ = run_cli(["pair", "--control", sock])
        self.assertEqual(code, 0)
        shown = out.strip()
        self.assertIsNotNone(pairing.normalize(shown))
        self.assertRegex(shown, r"^[0-9A-Z]{4}-[0-9A-Z]{4}-[0-9A-Z]{4}$")

        async def go():
            ext = await pair_fake(port, pairing.normalize(shown), lambda c, a: {})
            try:
                return ext.authenticated
            finally:
                await ext.close()
        self.assertTrue(asyncio.run(go()))
        p.send_signal(signal.SIGTERM)
        p.communicate(timeout=10)

    def test_serve_starts_unpaired_and_persists_token_after_pairing(self):
        token_file = os.path.join(self.dir, "state", "token")
        p = self._spawn("--token-file", token_file)
        self.addCleanup(lambda: p.poll() is None and p.kill())
        lines = [p.stderr.readline(), p.stderr.readline()]
        line = next(l for l in lines if l.startswith("listening on ws://"))
        port = int(line.split("ws://127.0.0.1:")[1].split(",")[0])
        sock = os.path.join(self.dir, "run", "bridge.sock")
        code, out, _ = run_cli(["status", "--socket", sock])
        self.assertFalse(json.loads(out)["result"]["paired"])
        self.assertFalse(os.path.exists(token_file))
        r = client.call(sock, "pair.start")
        plain = pairing.normalize(r["result"]["code"])

        async def go():
            ext = await pair_fake(port, plain, lambda c, a: {})
            try:
                return ext.token
            finally:
                await ext.close()
        token = asyncio.run(go())
        deadline = time.time() + 5
        while not os.path.exists(token_file) and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(pathlib.Path(token_file).read_text().strip(), token)
        self.assertEqual(stat.S_IMODE(os.stat(token_file).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(token_file)).st_mode), 0o700)
        p.send_signal(signal.SIGTERM)
        _, err = p.communicate(timeout=10)
        self.assertNotIn(token, err)
        self.assertNotIn(plain, err)

    def test_serve_runs_and_stops_on_sigterm(self):
        p = self._spawn()
        self.addCleanup(lambda: p.poll() is None and p.kill())
        lines = [p.stderr.readline(), p.stderr.readline()]
        # INFO logging is configured: the daemon's own line comes with a timestamp and level
        self.assertTrue(any("INFO" in l and "bridge listening" in l for l in lines), lines)
        line = next(l for l in lines if l.startswith("listening on ws://"))
        self.assertIn("listening on ws://127.0.0.1:", line)
        self.assertIn("control socket", line)
        sock = os.path.join(self.dir, "run", "bridge.sock")
        self.assertTrue(os.path.exists(sock))
        code, out, _ = run_cli(["status", "--socket", sock])
        self.assertEqual(code, 0)
        st = json.loads(out)["result"]
        self.assertEqual((st["connected"], st["paired"], st["pairing"]), (False, False, False))
        self.assertNotIn("policy", st)  # the bridge holds no rules: they live in the extension
        # a second serve on the same socket must refuse cleanly
        p2 = self._spawn()
        _, err2 = p2.communicate(timeout=10)
        self.assertEqual(p2.returncode, 2)
        self.assertIn("already running", err2)
        self.assertNotIn("Traceback", err2)
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=10)
        self.assertEqual(p.returncode, 0)
        self.assertFalse(os.path.exists(sock))
        p.stderr.close()
        p.stdout.close()


class TestWrapper(unittest.TestCase):
    def test_bin_wrapper_help(self):
        r = subprocess.run([str(ROOT / "bin" / "hermes-chrome"), "--help"],
                           capture_output=True, text=True, timeout=20)
        self.assertEqual(r.returncode, 0)
        self.assertIn("usage", r.stdout.lower())

    def test_bin_wrapper_via_symlink(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        link = os.path.join(d, "hc")
        os.symlink(ROOT / "bin" / "hermes-chrome", link)
        r = subprocess.run([link, "--help"], capture_output=True, text=True, timeout=20, cwd=d)
        self.assertEqual(r.returncode, 0)


if __name__ == "__main__":
    unittest.main()

