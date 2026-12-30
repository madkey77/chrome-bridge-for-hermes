"""bridge_launcher: one bridge per data directory, shared by every Hermes process."""
import json
import os
import pathlib
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from hermes_chrome import client

from plugin import bridge_launcher, tools

ROOT = pathlib.Path(__file__).resolve().parents[2]

# Runs in a separate process: ensure_bridge, then print the pid the bridge reports.
CHILD = """
import json, pathlib, sys
sys.path.insert(0, sys.argv[1])
from plugin import bridge_launcher, tools
from plugin.hermes_chrome import client
sock = bridge_launcher.ensure_bridge(pathlib.Path(sys.argv[2]), "127.0.0.1", 0)
print(json.dumps(client.call(str(sock), "status")["result"]["pid"]))
"""


def _bridge_pids(data_dir: str) -> list[int]:
    """Processes running `hermes_chrome serve` for this data directory (Linux /proc)."""
    pids = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/cmdline", "rb") as f:
                argv = f.read().split(b"\0")
        except OSError:
            continue
        if b"hermes_chrome" in argv and b"serve" in argv and any(data_dir.encode() in a for a in argv):
            pids.append(int(entry))
    return pids


class LauncherBase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="hcb-")
        self.data = pathlib.Path(self.dir) / "data"
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.addCleanup(self._kill_bridges)

    def _kill_bridges(self):
        for pid in _bridge_pids(str(self.data)):
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        end = time.monotonic() + 5
        while _bridge_pids(str(self.data)) and time.monotonic() < end:
            time.sleep(0.05)


class TestEnsureBridge(LauncherBase):
    def test_second_call_reuses_running_bridge(self):
        # Focus 4: gateway and CLI both load the plugin; only one bridge may run.
        procs = [subprocess.Popen([sys.executable, "-c", CHILD, str(ROOT), str(self.data)],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                 for _ in range(2)]
        outs = []
        for p in procs:
            out, err = p.communicate(timeout=30)
            self.assertEqual(p.returncode, 0, err)
            outs.append(json.loads(out))
        self.assertEqual(outs[0], outs[1])
        self.assertEqual(_bridge_pids(str(self.data)), [outs[0]])
        # A third call in this process reuses it too.
        sock = bridge_launcher.ensure_bridge(self.data, "127.0.0.1", 0)
        self.assertEqual(client.call(str(sock), "status")["result"]["pid"], outs[0])

    def test_stale_socket_is_replaced(self):
        bridge_launcher.prepare_data_dir(self.data)
        path = self.data / "bridge.sock"
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(str(path))
        s.close()  # the file stays, nobody listens: what a crashed bridge leaves behind
        self.assertTrue(stat.S_ISSOCK(os.lstat(path).st_mode))
        sock = bridge_launcher.ensure_bridge(self.data, "127.0.0.1", 0)
        self.assertEqual(sock, path)
        env = client.call(str(sock), "status")
        self.assertTrue(env["ok"])
        self.assertEqual(len(_bridge_pids(str(self.data))), 1)

    def test_data_dir_and_files_are_private(self):
        self.data.mkdir(mode=0o755)
        os.chmod(self.data, 0o755)
        sock = bridge_launcher.ensure_bridge(self.data, "127.0.0.1", 0)
        self.assertEqual(stat.S_IMODE(os.stat(self.data).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(sock).st_mode), 0o600)
        log = self.data / "bridge.log"
        self.assertTrue(log.exists())
        self.assertEqual(stat.S_IMODE(os.stat(log).st_mode), 0o600)

    def test_stop_bridge_stops_the_process(self):
        sock = bridge_launcher.ensure_bridge(self.data, "127.0.0.1", 0)
        self.assertEqual(len(_bridge_pids(str(self.data))), 1)
        self.assertTrue(bridge_launcher.stop_bridge(self.data))
        self.assertEqual(_bridge_pids(str(self.data)), [])
        self.assertIsNone(bridge_launcher.bridge_status(sock))
        self.assertFalse(bridge_launcher.stop_bridge(self.data))  # nothing running

    def test_bridge_that_cannot_start_raises(self):
        # `serve` exits at once on an address it cannot listen on; the caller must hear about it.
        with self.assertRaises(bridge_launcher.BridgeStartError):
            bridge_launcher.ensure_bridge(self.data, "999.1.1.1", 0)


class _NoHermes:
    def approval_bypass_active(self):
        return True

    def no_human_present(self):
        return True

    def cron_session_env(self):
        return False

    def terminal_backend(self):
        return None


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class TestRuntimeWithRealBridge(LauncherBase):
    def tool(self, rt, name, args=None, **ids):
        return json.loads(tools.HANDLERS[name](rt, args or {}, **ids))

    def test_tools_start_and_use_the_bridge(self):
        rt = tools.Runtime(self.data, compat=_NoHermes())
        self.assertEqual(self.tool(rt, "chrome_status")["error"]["code"], "NOT_SET_UP")
        self.assertEqual(_bridge_pids(str(self.data)), [])  # nothing starts before setup
        port = _free_port()
        bridge_launcher.save_config(self.data, {"host": "127.0.0.1", "port": port})
        st = self.tool(rt, "chrome_status", conversation_id="c1")
        self.assertFalse(st["bridge"]["connected"])
        self.assertFalse(st["bridge"]["paired"])
        pair = self.tool(rt, "chrome_pair")
        self.assertRegex(pair["code"], r"^[0-9A-Z]{4}-[0-9A-Z]{4}-[0-9A-Z]{4}$")
        self.assertEqual(pair["url"], f"ws://127.0.0.1:{port}")
        self.assertEqual(self.tool(rt, "chrome_tabs", conversation_id="c1")["error"]["code"], "NO_EXTENSION")
        self.assertIn("Chrome", tools.prompt_section(rt))
        self.assertEqual(len(_bridge_pids(str(self.data))), 1)
        # Setup restarts the bridge with the new config: still one process, a new pid.
        old = st["bridge"]["pid"]
        out = self.tool(rt, "chrome_setup", {"scenario": "same-pc"})
        self.assertEqual(out["url"], f"ws://127.0.0.1:{port}")
        new = self.tool(rt, "chrome_status")["bridge"]["pid"]
        self.assertNotEqual(new, old)
        self.assertEqual(_bridge_pids(str(self.data)), [new])


class TestAnyAddress(LauncherBase):
    def _argv(self, inside: bool):
        seen = []

        class Stop(Exception):
            pass

        def fake_popen(argv, **kw):
            seen.append(argv)
            raise Stop

        bridge_launcher.prepare_data_dir(self.data)
        with mock.patch.object(bridge_launcher, "in_container", lambda: inside), \
                mock.patch.object(bridge_launcher.subprocess, "Popen", fake_popen):
            try:
                bridge_launcher.ensure_bridge(self.data, "0.0.0.0", 18765)
            except Stop:
                pass
        return seen

    def test_all_addresses_refused_outside_a_container(self):
        # Minor 5: a hand-edited or stale config.json must not bind every address of the machine.
        with self.assertRaises(bridge_launcher.BridgeStartError) as cm:
            self._argv(inside=False)
        self.assertIn("container", str(cm.exception))
        self.assertEqual(_bridge_pids(str(self.data)), [])

    def test_all_addresses_allowed_inside_a_container(self):
        argv = self._argv(inside=True)[0]
        self.assertIn("--allow-any-address", argv)
        self.assertEqual(argv[argv.index("--host") + 1], "0.0.0.0")


class TestConfig(LauncherBase):
    def test_default_config(self):
        self.assertEqual(bridge_launcher.load_config(self.data),
                         {"host": "127.0.0.1", "port": 18765})

    def test_config_round_trip_is_private(self):
        bridge_launcher.save_config(self.data, {"host": "127.0.0.1", "port": 18800})
        self.assertEqual(bridge_launcher.load_config(self.data)["port"], 18800)
        self.assertEqual(stat.S_IMODE(os.stat(self.data / "config.json").st_mode), 0o600)

    def test_malformed_config_falls_back_to_defaults(self):
        bridge_launcher.prepare_data_dir(self.data)
        (self.data / "config.json").write_text("{not json")
        self.assertEqual(bridge_launcher.load_config(self.data),
                         {"host": "127.0.0.1", "port": 18765})


if __name__ == "__main__":
    unittest.main()
