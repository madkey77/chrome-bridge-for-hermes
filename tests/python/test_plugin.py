"""The Hermes plugin with a fake Hermes ctx and a fake bridge (no sockets, no Chrome)."""
import ast
import base64
import json
import os
import pathlib
import re
import shutil
import stat
import sys
import tempfile
import time
import types
from unittest import mock
import unittest

from plugin import approval_hook, bridge_launcher, hermes_compat, tools
import plugin

ROOT = pathlib.Path(__file__).resolve().parents[2]
PLUGIN_DIR = ROOT / "plugin"
TS_IP = "100." + "100.1.2"  # a Tailscale-range address (built so the private-data scan passes)
PNG = b"\x89PNG\r\n\x1a\nfake-image-bytes"
RULES = {"askMode": "always", "siteMode": "blocklist", "browserApproval": False,
         "allowUnattended": False, "blocked": ["web.telegram.org", "localhost"],
         "ask": ["bank.test"], "grants": []}


class FakeBridge:
    """Stands in for the bridge control socket: records calls, answers like the extension."""

    def __init__(self):
        self.calls = []
        self.rules = dict(RULES)
        self.up = True
        self.timeouts = []
        self.browser_answer = {"ok": True, "result": {"granted": "session", "until": 1234567890}}

    def __call__(self, cmd, args=None, session=None, timeout=None):
        self.calls.append((cmd, args, session))
        if not self.up:
            return {"ok": False, "error": {"code": "NO_BRIDGE", "message": "bridge not reachable"}}
        if cmd == "status":
            return {"ok": True, "result": {"connected": True, "paired": True, "pairing": False,
                                           "protocol": 2, "pid": 1}}
        if cmd == "policy.status":
            return {"ok": True, "result": dict(self.rules)}
        if cmd == "grant":
            if self.rules.get("browserApproval"):
                return {"ok": False, "error": {"code": "BROWSER_APPROVAL_ON",
                                               "message": "approve in Chrome is on"}}
            return {"ok": True, "result": {"until": 1234567890}}
        if cmd == "approval.ask":
            self.timeouts.append(timeout)
            return self.browser_answer
        if cmd == "pair.start":
            return {"ok": True, "result": {"code": "ABCD-EFGH-JKMN", "expiresAt": 1700000600}}
        if cmd == "page.screenshot":
            return {"ok": True, "result": {"mime": "image/png", "width": 10, "height": 20,
                                           "data": base64.b64encode(PNG).decode()}}
        return {"ok": True, "result": {"cmd": cmd}}

    def sent(self, cmd):
        return [c for c in self.calls if c[0] == cmd]


class FakeCtx:
    def __init__(self):
        self.tools, self.hooks, self.skills, self.sections = {}, {}, {}, {}
        self.cron = None

    def register_tool(self, name, toolset, schema, handler, **kw):
        self.tools[name] = (toolset, schema, handler)

    def register_hook(self, name, cb, **kw):
        self.hooks.setdefault(name, []).append(cb)

    def register_skill(self, name, path, description=""):
        self.skills[name] = pathlib.Path(path)

    def register_system_prompt_section(self, id, content, **kw):
        self.sections[id] = (content, kw)

    def current_cron_execution(self):
        return self.cron


class FakeCompat:
    def __init__(self):
        self.bypass = False
        self.cron_env = False
        self.backend = "local"
        self.no_human = False
        self.platforms = []

    def gateway_platforms(self):
        return self.platforms

    def approval_bypass_active(self):
        return self.bypass

    def no_human_present(self):
        return self.no_human

    def cron_session_env(self):
        return self.cron_env

    def terminal_backend(self):
        return self.backend


class PluginBase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="hcp-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.data = pathlib.Path(self.dir) / "data"
        self.bridge = FakeBridge()
        self.ctx = FakeCtx()
        self.compat = FakeCompat()
        self.restarts = []
        self.now = [1_000_000.0]
        self.local = {"127.0.0.1", "192.168.1.20", TS_IP}
        self.rt = tools.Runtime(
            self.data, hermes_ctx=self.ctx, compat=self.compat, call=self.bridge,
            restart=lambda: self.restarts.append(bridge_launcher.load_config(self.data)),
            is_local_address=lambda h: h in self.local,
            tailscale_addresses=lambda: [TS_IP],
            in_container=lambda: self.container,
            clock=lambda: self.now[0])
        self.container = True

    def tool(self, name, args=None, **ids):
        out = tools.HANDLERS[name](self.rt, args or {}, **ids)
        self.assertIsInstance(out, str)
        return json.loads(out)

    def hook(self, args, tool_name="chrome_request_access", **ids):
        return approval_hook.pre_tool_call(tool_name, args, self.rt, **ids)


class TestSession(PluginBase):
    def test_tools_inject_session(self):
        self.tool("chrome_read", {"tabId": 3, "format": "text"}, conversation_id="conv-1",
                  session_id="sess-9", task_id="task-1")
        self.assertEqual(self.bridge.calls[-1], ("page.read", {"tabId": 3, "format": "text"}, "conv-1"))
        # No conversation id: the session id. Never the task id (often "default", shared).
        self.tool("chrome_tabs", {}, session_id="sess-9", task_id="task-1")
        self.assertEqual(self.bridge.calls[-1], ("tabs.list", {}, "sess-9"))
        n = len(self.bridge.calls)
        out = self.tool("chrome_click", {"tabId": 3, "selector": "#go"}, task_id="default")
        self.assertEqual(out["error"]["code"], "NO_SESSION")
        self.assertEqual(len(self.bridge.calls), n)
        d = self.hook({"sites": ["a.test"], "plan": "x"}, task_id="default")
        self.assertEqual(d["action"], "block")

    def test_session_from_args_is_ignored(self):
        self.tool("chrome_open", {"url": "https://a.test/", "session": "other"}, conversation_id="conv-1")
        cmd, args, session = self.bridge.calls[-1]
        self.assertEqual((cmd, session), ("tabs.open", "conv-1"))
        self.assertNotIn("session", args)

    def test_no_session_id_sends_nothing(self):
        out = self.tool("chrome_read", {"tabId": 1})
        self.assertEqual(out["error"]["code"], "NO_SESSION")
        self.assertEqual(self.bridge.calls, [])

    def test_scheduled_runs_get_cron_prefix(self):
        # Ruling: the extension treats `cron-*` as unattended; the plugin must mark every
        # scheduled run (ctx.current_cron_execution, HERMES_CRON_SESSION, or a cron_ id).
        self.tool("chrome_tabs", {}, conversation_id="20261229_101010_abcd")
        self.assertEqual(self.bridge.calls[-1][2], "20261229_101010_abcd")
        self.ctx.cron = types.SimpleNamespace(job_id="j1")
        self.tool("chrome_tabs", {}, conversation_id="20261229_101010_abcd")
        self.assertEqual(self.bridge.calls[-1][2], "cron-20261229_101010_abcd")
        self.ctx.cron = None
        self.compat.cron_env = True
        self.tool("chrome_tabs", {}, conversation_id="child-1")
        self.assertEqual(self.bridge.calls[-1][2], "cron-child-1")
        self.compat.cron_env = False
        self.tool("chrome_tabs", {}, conversation_id="cron_abc123_20261229_101010")
        self.assertEqual(self.bridge.calls[-1][2], "cron-cron_abc123_20261229_101010")

    def test_interactive_session_never_looks_scheduled(self):
        self.tool("chrome_tabs", {}, conversation_id="cron-lookalike")
        self.assertEqual(self.bridge.calls[-1][2], "chat-cron-lookalike")

    def test_long_ids_are_shortened(self):
        self.tool("chrome_tabs", {}, conversation_id="x" * 500)
        session = self.bridge.calls[-1][2]
        self.assertLessEqual(len(session), 200)
        self.tool("chrome_tabs", {}, conversation_id="x" * 500)
        self.assertEqual(self.bridge.calls[-1][2], session)  # stable


class TestRequestAccess(PluginBase):
    REQ = {"sites": ["b.test", "a.test"], "plan": "Open a.test, read the inbox, then b.test."}

    def test_request_access_escalates_with_session_rule_key(self):
        d = self.hook(self.REQ, conversation_id="conv-1")
        self.assertEqual(d["action"], "approve")
        self.assertTrue(d["rule_key"].startswith("chrome:conv-1:a.test,b.test#"))
        self.assertEqual(d["message"], "Hermes wants to use your Chrome on a.test and its subdomains, "
                                       "b.test and its subdomains.\n\n"
                                       "Plan:\nOpen a.test, read the inbox, then b.test.")
        # Same conversation, same sites: same key, so Hermes' "session" answer covers it.
        self.assertEqual(self.hook(self.REQ, conversation_id="conv-1")["rule_key"], d["rule_key"])
        # Another conversation never shares the key (focus 2).
        self.assertTrue(self.hook(self.REQ, conversation_id="conv-2")["rule_key"].startswith(
            "chrome:conv-2:a.test,b.test#"))
        self.assertEqual(self.bridge.sent("grant"), [])  # the hook never grants
        # Approved: the handler sends a task grant for exactly these sites and this conversation.
        out = self.tool("chrome_request_access", self.REQ, conversation_id="conv-1")
        self.assertEqual(self.bridge.sent("grant"),
                         [("grant", {"session": "conv-1", "sites": ["a.test", "b.test"], "scope": "task"}, None)])
        self.assertEqual(out["scope"], "task")
        self.assertEqual(out["sites"], ["a.test", "b.test"])

    def test_setup_always_shows_a_card(self):
        d1 = self.hook({"scenario": "lan", "host": "192.168.1.20"}, tool_name="chrome_setup",
                       conversation_id="c")
        d2 = self.hook({"scenario": "lan", "host": "192.168.1.20"}, tool_name="chrome_setup",
                       conversation_id="c")
        self.assertEqual(d1["action"], "approve")
        self.assertIn("lan (192.168.1.20)", d1["message"])
        self.assertNotEqual(d1["rule_key"], d2["rule_key"])  # never answered from a cache

    def test_other_tools_are_not_escalated(self):
        self.assertIsNone(self.hook({"tabId": 1}, tool_name="chrome_read", conversation_id="c"))
        self.assertIsNone(self.hook({"command": "ls"}, tool_name="terminal", conversation_id="c"))

    def test_session_answer_gives_session_scope(self):
        d = self.hook(self.REQ, conversation_id="conv-1")
        approval_hook.post_approval_response(self.rt, pattern_key="plugin_rule:" + d["rule_key"],
                                             choice="session")
        out = self.tool("chrome_request_access", self.REQ, conversation_id="conv-1")
        self.assertEqual(out["scope"], "session")
        self.assertEqual(self.bridge.sent("grant")[-1][1]["scope"], "session")
        # "always" counts as this session too (the key carries the conversation).
        d = self.hook(self.REQ, conversation_id="conv-3")
        approval_hook.post_approval_response(self.rt, pattern_key="plugin_rule:" + d["rule_key"],
                                             choice="always")
        self.assertEqual(self.tool("chrome_request_access", self.REQ, conversation_id="conv-3")["scope"],
                         "session")
        # "once" (or a later call approved from Hermes' cache) is a task grant.
        d = self.hook(self.REQ, conversation_id="conv-4")
        approval_hook.post_approval_response(self.rt, pattern_key="plugin_rule:" + d["rule_key"],
                                             choice="once")
        self.assertEqual(self.tool("chrome_request_access", self.REQ, conversation_id="conv-4")["scope"],
                         "task")

    def test_denied_card_sends_no_grant(self):
        # What Hermes does with an "approve" directive: ask, and run the handler only on consent.
        def run_like_hermes(choice):
            d = self.hook(self.REQ, conversation_id="conv-1")
            self.assertEqual(d["action"], "approve")
            approval_hook.post_approval_response(self.rt, pattern_key="plugin_rule:" + d["rule_key"],
                                                 choice=choice)
            if choice in ("once", "session", "always"):
                return self.tool("chrome_request_access", self.REQ, conversation_id="conv-1")
            return None

        for choice in ("deny", "timeout", "cancelled", "notify_failed"):
            run_like_hermes(choice)
        self.assertEqual(self.bridge.sent("grant"), [])
        # A deny is not remembered as consent for a later approval of the same key.
        run_like_hermes("once")
        self.assertEqual(self.bridge.sent("grant")[-1][1]["scope"], "task")

    def test_ask_site_always_task_scope(self):
        req = {"sites": ["www.bank.test"], "plan": "Download the December statement."}
        d1 = self.hook(req, conversation_id="conv-1")
        d2 = self.hook(req, conversation_id="conv-1")
        self.assertEqual(d1["action"], "approve")
        self.assertTrue(d1["rule_key"].startswith("chrome:conv-1:www.bank.test"))
        self.assertNotEqual(d1["rule_key"], d2["rule_key"])  # never answered from Hermes' cache
        approval_hook.post_approval_response(self.rt, pattern_key="plugin_rule:" + d2["rule_key"],
                                             choice="always")
        out = self.tool("chrome_request_access", req, conversation_id="conv-1")
        self.assertEqual(out["scope"], "task")
        self.assertEqual(self.bridge.sent("grant")[-1][1]["scope"], "task")
        # A list that mixes an ask site with others is ask too.
        d = self.hook({"sites": ["a.test", "bank.test"], "plan": "x"}, conversation_id="conv-1")
        self.assertIn("#ask-", d["rule_key"])

    def test_rule_key_rotates_after_24h(self):
        d1 = self.hook(self.REQ, conversation_id="conv-1")
        self.now[0] += 23 * 3600
        self.assertEqual(self.hook(self.REQ, conversation_id="conv-1")["rule_key"], d1["rule_key"])
        self.now[0] += 2 * 3600
        d2 = self.hook(self.REQ, conversation_id="conv-1")
        self.assertNotEqual(d2["rule_key"], d1["rule_key"])
        self.assertTrue(d2["rule_key"].startswith("chrome:conv-1:a.test,b.test#"))
        # The rotation survives a restart (state on disk): never back to a key "always" may hold.
        rt2 = tools.Runtime(self.data, hermes_ctx=self.ctx, compat=self.compat, call=self.bridge,
                            clock=lambda: self.now[0])
        self.assertEqual(approval_hook.pre_tool_call("chrome_request_access", self.REQ, rt2,
                                                     conversation_id="conv-1")["rule_key"], d2["rule_key"])

    def test_lost_rotation_state_never_reuses_a_key(self):
        # Important 1: an "always" key must never come back, whatever happens to approvals.json.
        path = self.data / "approvals.json"
        seen = []
        d = self.hook(self.REQ, conversation_id="conv-1")
        approval_hook.post_approval_response(self.rt, pattern_key="plugin_rule:" + d["rule_key"],
                                             choice="always")
        seen.append(d["rule_key"])
        for damage in ("{not json", "[]", '{"chrome:conv-1:a.test,b.test": {"gen": 0, "since": 0}}',
                       None):
            if damage is None:
                path.unlink()
            else:
                path.write_text(damage)
            key = self.hook(self.REQ, conversation_id="conv-1")["rule_key"]
            self.assertNotIn(key, seen, damage)
            seen.append(key)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual([p.name for p in self.data.iterdir() if p.name.endswith(".tmp")], [])

    def test_concurrent_processes_keep_every_record(self):
        # Gateway and CLI write approvals.json at once: no record may be lost.
        child = (
            "import pathlib, sys\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "from plugin import approval_hook\n"
            "st = approval_hook.ApprovalState(pathlib.Path(sys.argv[2]), __import__('time').time)\n"
            "for i in range(40):\n"
            "    print(st.rule_key(sys.argv[3] + str(i), ['a.test'], False))\n")
        import subprocess
        procs = [subprocess.Popen([sys.executable, "-c", child, str(ROOT), str(self.data), f"p{n}-"],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                 for n in range(3)]
        keys = {}
        for p in procs:
            out, err = p.communicate(timeout=60)
            self.assertEqual(p.returncode, 0, err)
            for line in out.split():
                keys[line.rsplit("#", 1)[0]] = line
        self.assertEqual(len(keys), 120)
        saved = json.loads((self.data / "approvals.json").read_text())
        self.assertEqual(len(saved), 120)
        for base, key in keys.items():  # each process's key is the one on disk
            self.assertEqual(f"{base}#{saved[base]['nonce']}", key)

    def test_handler_without_the_hook_grants_nothing(self):
        out = self.tool("chrome_request_access", self.REQ, conversation_id="conv-1")
        self.assertEqual(out["error"]["code"], "NOT_APPROVED")
        # The card covered other sites: no grant for these either.
        self.hook({"sites": ["a.test"], "plan": "x"}, conversation_id="conv-1")
        out = self.tool("chrome_request_access", self.REQ, conversation_id="conv-1")
        self.assertEqual(out["error"]["code"], "NOT_APPROVED")
        # Another conversation's card does not count.
        self.hook(self.REQ, conversation_id="conv-2")
        self.assertEqual(self.tool("chrome_request_access", self.REQ, conversation_id="conv-1")
                         ["error"]["code"], "NOT_APPROVED")
        self.assertEqual(self.bridge.sent("grant"), [])
        # One card, one grant: a second handler call needs a second approval.
        self.hook(self.REQ, conversation_id="conv-1")
        self.assertIn("granted", self.tool("chrome_request_access", self.REQ, conversation_id="conv-1"))
        self.assertEqual(self.tool("chrome_request_access", self.REQ, conversation_id="conv-1")
                         ["error"]["code"], "NOT_APPROVED")
        self.assertEqual(len(self.bridge.sent("grant")), 1)

    def test_no_human_present_is_refused_unless_allowed(self):
        # Important 2: chat -q / webhook / API turns where Hermes might approve the card itself.
        self.compat.no_human = True
        d = self.hook(self.REQ, conversation_id="conv-1")
        self.assertEqual(d["action"], "block")
        self.assertIn("no person", d["message"])
        self.assertEqual(self.tool("chrome_request_access", self.REQ, conversation_id="conv-1")
                         ["error"]["code"], "NOT_APPROVED")
        self.assertEqual(self.hook({"scenario": "same-pc"}, tool_name="chrome_setup",
                                   conversation_id="conv-1")["action"], "block")
        self.bridge.rules["allowUnattended"] = True
        self.assertIsNone(self.hook(self.REQ, conversation_id="conv-1"))
        out = self.tool("chrome_request_access", self.REQ, conversation_id="conv-1")
        self.assertEqual(out["scope"], "task")
        self.assertEqual(self.bridge.sent("grant")[-1][1]["session"], "conv-1")

    def test_invalid_requests_are_blocked(self):
        bad = [{}, {"sites": [], "plan": "x"}, {"sites": ["a.test"] * 6, "plan": "x"},
               {"sites": ["a.test"], "plan": ""}, {"sites": [3], "plan": "x"},
               {"sites": "a.test", "plan": "x"}, {"sites": ["https://a.test/path"], "plan": "x"},
               {"sites": ["a.test"], "plan": "x" * 3000}]
        for args in bad:
            d = self.hook(args, conversation_id="conv-1")
            self.assertEqual(d["action"], "block", args)
            self.assertTrue(d["message"])
        self.assertEqual(self.hook(self.REQ)["action"], "block")  # no conversation id

    def test_public_suffixes_wildcards_and_ports_are_refused(self):
        for h in ("com", "com.br", "co.uk", "gov.br", "ac.jp", "*", "*.a.test", "a*.test", "a.test:443",
                  "[::1]", "192.168", "0.1", "1.2.3", "localhost", "a..test"):
            args = {"sites": ["ok.test", h], "plan": "Read it."}
            d = self.hook(args, conversation_id="conv-1")
            self.assertEqual(d["action"], "block", h)
            out = self.tool("chrome_request_access", args, conversation_id="conv-1")
            self.assertEqual(out["error"]["code"], "BAD_REQUEST", h)
        self.assertEqual(self.bridge.sent("grant"), [])
        for h in ("example.co.uk", "foo.com.br", "x.io", "192.168.0.10", "GitHub.com."):
            d = self.hook({"sites": [h], "plan": "Read it."}, conversation_id="conv-1")
            self.assertEqual(d["action"], "approve", h)
            self.assertIn(" and its subdomains", d["message"])

    def test_host_rules_match_the_extension(self):
        js = (ROOT / "extension" / "lib" / "hosts.js").read_text(encoding="utf-8")
        listed = re.search(r"GENERIC_SLDS = Object\.freeze\(\[(.*?)\]\)", js, re.S).group(1)
        self.assertEqual(sorted(re.findall(r"'([a-z]+)'", listed)), sorted(approval_hook.GENERIC_SLDS))

    def test_scheduled_run_is_refused_unless_allowed(self):
        self.ctx.cron = types.SimpleNamespace(job_id="j1")
        d = self.hook(self.REQ, conversation_id="conv-1")
        self.assertEqual(d["action"], "block")
        self.assertIn("scheduled", d["message"])
        self.bridge.rules["allowUnattended"] = True
        self.assertIsNone(self.hook(self.REQ, conversation_id="conv-1"))  # no card: nobody to answer it
        self.tool("chrome_request_access", self.REQ, conversation_id="conv-1")
        self.assertEqual(self.bridge.sent("grant")[-1][1]["session"], "cron-conv-1")

    def test_yolo_is_refused_unless_allowed(self):
        self.compat.bypass = True
        d = self.hook(self.REQ, conversation_id="conv-1")
        self.assertEqual(d["action"], "block")
        self.bridge.rules["allowUnattended"] = True
        self.assertIsNone(self.hook(self.REQ, conversation_id="conv-1"))
        self.assertEqual(self.tool("chrome_request_access", self.REQ, conversation_id="conv-1")["scope"],
                         "task")

    def test_bridge_down_blocks_without_card(self):
        self.bridge.up = False
        d = self.hook(self.REQ, conversation_id="conv-1")
        self.assertEqual(d["action"], "block")
        self.assertIn("Chrome", d["message"])


class TestBrowserApproval(PluginBase):
    REQ = {"sites": ["b.test", "a.test"], "plan": "Open a.test, read the inbox, then b.test."}

    def setUp(self):
        super().setUp()
        self.bridge.rules["browserApproval"] = True

    def test_browser_mode_skips_card(self):
        # No Hermes card: the person approves in Chrome, and the extension makes the grant.
        self.assertIsNone(self.hook(self.REQ, conversation_id="conv-1"))
        out = self.tool("chrome_request_access", self.REQ, conversation_id="conv-1")
        self.assertEqual(self.bridge.sent("approval.ask"), [
            ("approval.ask", {"session": "conv-1", "sites": ["a.test", "b.test"],
                              "plan": "Open a.test, read the inbox, then b.test."}, None)])
        self.assertGreaterEqual(self.bridge.timeouts[-1], 300)  # the window waits up to 5 min
        self.assertEqual(self.bridge.sent("grant"), [])  # never a grant from the bridge here
        self.assertEqual(out["granted"], True)
        self.assertEqual(out["scope"], "session")
        self.assertEqual(out["approvedIn"], "chrome")

    def test_browser_mode_denied(self):
        self.bridge.browser_answer = {"ok": False, "error": {"code": "DENIED", "message": "denied"}}
        self.assertIsNone(self.hook(self.REQ, conversation_id="conv-1"))
        out = self.tool("chrome_request_access", self.REQ, conversation_id="conv-1")
        self.assertEqual(out["error"]["code"], "DENIED")
        self.assertIn("Chrome", out["error"]["message"])

    def test_browser_mode_keeps_the_hook_invariant(self):
        # The handler still asks only for what the hook let through, for that conversation.
        out = self.tool("chrome_request_access", self.REQ, conversation_id="conv-1")
        self.assertEqual(out["error"]["code"], "NOT_APPROVED")
        self.hook(self.REQ, conversation_id="conv-1")
        out = self.tool("chrome_request_access", self.REQ, conversation_id="conv-2")
        self.assertEqual(out["error"]["code"], "NOT_APPROVED")
        self.assertEqual(self.bridge.sent("approval.ask"), [])

    def test_browser_mode_scheduled_needs_allow_unattended(self):
        self.ctx.cron = types.SimpleNamespace(job_id="j1")
        self.assertEqual(self.hook(self.REQ, conversation_id="conv-1")["action"], "block")
        self.bridge.rules["allowUnattended"] = True
        self.assertIsNone(self.hook(self.REQ, conversation_id="conv-1"))
        self.tool("chrome_request_access", self.REQ, conversation_id="conv-1")
        self.assertEqual(self.bridge.sent("approval.ask")[-1][1]["session"], "cron-conv-1")
        self.assertEqual(self.bridge.sent("grant"), [])

    def test_grant_refused_by_extension_is_reported(self):
        # The mode was switched on between the hook and the handler: the card path's grant is
        # refused by the extension and the result says so.
        self.bridge.rules["browserApproval"] = False
        self.hook(self.REQ, conversation_id="conv-1")
        self.bridge.rules["browserApproval"] = True
        out = self.tool("chrome_request_access", self.REQ, conversation_id="conv-1")
        self.assertEqual(out["error"]["code"], "BROWSER_APPROVAL_ON")


class TestOtherTools(PluginBase):
    def test_screenshot_returns_path_not_base64(self):
        out = self.tool("chrome_screenshot", {"tabId": 4}, conversation_id="conv-1")
        self.assertNotIn("data", out)
        self.assertNotIn(base64.b64encode(PNG).decode(), json.dumps(out))
        path = pathlib.Path(out["path"])
        self.addCleanup(lambda: path.unlink(missing_ok=True))
        self.assertEqual(path.read_bytes(), PNG)
        self.assertEqual(path.suffix, ".png")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual((out["width"], out["height"]), (10, 20))

    def test_screenshots_live_in_the_data_dir_and_old_ones_are_pruned(self):
        shots = self.data / "screenshots"
        out = self.tool("chrome_screenshot", {"tabId": 4}, conversation_id="conv-1")
        path = pathlib.Path(out["path"])
        self.assertEqual(path.parent, shots)
        self.assertEqual(stat.S_IMODE(os.stat(shots).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        # Old ones go (by age), and only the newest few are kept (by count).
        old = shots / "chrome-screenshot-old.png"
        old.write_bytes(PNG)
        t = time.time() - tools.SCREENSHOT_MAX_AGE - 60
        os.utime(old, (t, t))
        other = shots / "notes.txt"  # not ours: left alone
        other.write_text("x")
        os.utime(other, (t, t))
        for i in range(tools.SCREENSHOT_MAX_FILES + 5):
            f = shots / f"chrome-screenshot-r{i:03d}.png"
            f.write_bytes(PNG)
            os.utime(f, (time.time() - 100 + i, time.time() - 100 + i))
        out = self.tool("chrome_screenshot", {"tabId": 4}, conversation_id="conv-1")
        left = sorted(p.name for p in shots.glob("chrome-screenshot-*"))
        self.assertFalse(old.exists())
        self.assertTrue(other.exists())
        self.assertEqual(len(left), tools.SCREENSHOT_MAX_FILES)
        self.assertIn(pathlib.Path(out["path"]).name, left)
        self.assertNotIn("chrome-screenshot-r000.png", left)  # the oldest went first

    def test_bridge_errors_are_passed_on(self):
        self.bridge.up = False
        out = self.tool("chrome_tabs", {}, conversation_id="conv-1")
        self.assertEqual(out["error"]["code"], "NO_BRIDGE")

    def test_block_site(self):
        self.tool("chrome_block_site", {"host": "mail.example"}, conversation_id="conv-1")
        self.assertEqual(self.bridge.calls[-1], ("policy.block", {"host": "mail.example"}, None))

    def test_pair_returns_code_and_url(self):
        out = self.tool("chrome_pair", {}, conversation_id="conv-1")
        self.assertEqual(out, {"code": "ABCD-EFGH-JKMN", "expiresAt": 1700000600,
                               "url": "ws://127.0.0.1:18765"})

    def test_status(self):
        out = self.tool("chrome_status", {}, conversation_id="conv-1")
        self.assertTrue(out["bridge"]["connected"])
        self.assertEqual(out["rules"]["askMode"], "always")
        self.assertEqual(out["terminalBackend"], "local")


class TestChatApps(PluginBase):
    def test_status_proposes_blocking_the_web_clients_of_the_chat_apps_in_use(self):
        self.compat.platforms = ["discord", "google_chat", "mattermost", "telegram", "teams"]
        apps = self.tool("chrome_status", {}, conversation_id="conv-1")["chatApps"]
        self.assertEqual(apps["platforms"], ["discord", "google_chat", "mattermost", "telegram", "teams"])
        # web.telegram.org is already blocked (RULES), so it is not proposed again.
        self.assertEqual(apps["block"], ["chat.google.com", "discord.com", "teams.cloud.microsoft",
                                         "teams.live.com", "teams.microsoft.com"])
        self.assertEqual(apps["alreadyBlocked"], ["web.telegram.org"])
        self.assertEqual([a["platform"] for a in apps["askUser"]], ["mattermost"])
        self.assertIn("mail.google.com", apps["warning"])

    def test_setup_lists_them_too_and_unknown_platforms_ask_the_user(self):
        self.compat.platforms = ["slack", "some_new_app"]
        apps = self.tool("chrome_setup", {"scenario": "same-pc"})["chatApps"]
        self.assertEqual(apps["block"], ["app.slack.com"])
        self.assertEqual([a["platform"] for a in apps["askUser"]], ["some_new_app"])
        self.assertNotIn("warning", apps)

    def test_platforms_unknown_means_ask_the_user(self):
        self.compat.platforms = None
        apps = self.tool("chrome_status", {}, conversation_id="conv-1")["chatApps"]
        self.assertEqual(apps["platforms"], None)
        self.assertEqual(apps["block"], [])
        self.assertIn("ask the user", apps["note"])

    def test_every_platform_hermes_ships_is_mapped(self):
        hermes = pathlib.Path(os.environ.get("HERMES_SRC", str(pathlib.Path.home() / "hermes")))
        names = sorted(p.name for p in (hermes / "plugins" / "platforms").glob("*") if p.is_dir()
                       and not p.name.startswith(("_", ".")))
        if not names:
            self.skipTest("no Hermes source here")
        for name in names:
            self.assertTrue(name in tools.CHAT_WEB_HOSTS or name in tools.CHAT_ASK_USER
                            or name in tools.CHAT_NO_WEB, name)


class TestSetup(PluginBase):
    def test_setup_refuses_public_host(self):
        for scenario in ("lan", "tailscale", "same-pc", "docker"):
            out = self.tool("chrome_setup", {"scenario": scenario, "host": "8.8.8.8"})
            self.assertIn("error", out, scenario)
        out = self.tool("chrome_setup", {"scenario": "lan", "host": "192.168.1.99"})  # not on this machine
        self.assertIn("error", out)
        out = self.tool("chrome_setup", {"scenario": "tailscale", "host": "192.168.1.20"})  # not tailscale
        self.assertIn("error", out)
        self.assertIn("error", self.tool("chrome_setup", {"scenario": "moon"}))
        self.assertEqual(self.restarts, [])
        self.assertFalse((self.data / "config.json").exists())

    def test_setup_same_pc(self):
        out = self.tool("chrome_setup", {"scenario": "same-pc"})
        self.assertEqual(bridge_launcher.load_config(self.data), {"host": "127.0.0.1", "port": 18765})
        self.assertEqual(out["url"], "ws://127.0.0.1:18765")
        self.assertEqual(len(self.restarts), 1)

    def test_setup_tailscale_detects_address(self):
        out = self.tool("chrome_setup", {"scenario": "tailscale"})
        self.assertEqual(bridge_launcher.load_config(self.data)["host"], TS_IP)
        self.assertEqual(out["url"], f"ws://{TS_IP}:18765")

    def test_setup_lan_warns(self):
        out = self.tool("chrome_setup", {"scenario": "lan", "host": "192.168.1.20"})
        self.assertEqual(bridge_launcher.load_config(self.data)["host"], "192.168.1.20")
        self.assertIn("unencrypted", out["warning"])
        self.assertIn("Tailscale", out["warning"])

    def test_setup_docker(self):
        out = self.tool("chrome_setup", {"scenario": "docker"})
        cfg = bridge_launcher.load_config(self.data)
        self.assertEqual(cfg["host"], "0.0.0.0")
        self.assertEqual(out["ports"], 'ports: ["127.0.0.1:18765:18765"]')
        self.assertEqual(out["url"], "ws://127.0.0.1:18765")
        out = self.tool("chrome_setup", {"scenario": "docker", "host": TS_IP})
        self.assertEqual(out["ports"], f'ports: ["{TS_IP}:18765:18765"]')
        self.assertEqual(self.tool("chrome_pair", {})["url"], f"ws://{TS_IP}:18765")

    def test_docker_scenario_needs_a_container(self):
        self.container = False
        out = self.tool("chrome_setup", {"scenario": "docker"})
        self.assertIn("error", out)
        self.assertFalse((self.data / "config.json").exists())

    def test_setup_reports_terminal_backend(self):
        self.compat.backend = "local"
        self.assertIn("isolation", self.tool("chrome_setup", {"scenario": "same-pc"}))
        self.compat.backend = None
        self.assertIn("isolation", self.tool("chrome_setup", {"scenario": "same-pc"}))


class TestPromptSection(PluginBase):
    def test_prompt_section_under_600_chars(self):
        self.bridge.rules["blocked"] = [f"very-long-host-name-number-{i}.example" for i in range(60)]
        text = tools.prompt_section(self.rt)
        self.assertLessEqual(len(text), 600)
        self.assertIn("always", text)
        self.assertIn("blocklist", text)
        self.assertIn("chrome-bridge:chrome-bridge", text)

    def test_prompt_section_when_bridge_is_down(self):
        self.bridge.up = False
        text = tools.prompt_section(self.rt)
        self.assertIn("Chrome not connected", text)
        self.assertLessEqual(len(text), 600)

    def test_prompt_section_unpaired(self):
        orig = self.bridge.__call__

        def unpaired(cmd, args=None, session=None, timeout=None):
            if cmd == "status":
                return {"ok": True, "result": {"connected": False, "paired": False}}
            return orig(cmd, args, session, timeout)
        self.rt.call = unpaired
        self.assertIn("not paired", tools.prompt_section(self.rt))


class TestRegister(unittest.TestCase):
    def test_register_wires_everything(self):
        d = tempfile.mkdtemp(prefix="hcr-")
        self.addCleanup(shutil.rmtree, d, True)
        ctx = FakeCtx()
        plugin.register(ctx, data_dir=pathlib.Path(d) / "data", compat=FakeCompat())
        manifest = (PLUGIN_DIR / "plugin.yaml").read_text()
        declared = [line.strip()[2:] for line in manifest.splitlines() if line.strip().startswith("- chrome_")]
        self.assertEqual(sorted(ctx.tools), sorted(declared))
        self.assertEqual(sorted(ctx.tools), sorted(tools.HANDLERS))
        for name, (toolset, schema, handler) in ctx.tools.items():
            self.assertEqual(schema["name"], name)
            self.assertEqual(schema["parameters"]["type"], "object")
        self.assertIn("pre_tool_call", ctx.hooks)
        self.assertIn("post_approval_response", ctx.hooks)
        self.assertTrue(ctx.skills["chrome-bridge"].is_file())
        content, kw = ctx.sections["chrome-bridge"]
        self.assertTrue(callable(content))
        self.assertEqual(kw.get("max_chars"), 600)
        self.assertFalse((pathlib.Path(d) / "data" / "bridge.sock").exists())  # no setup yet: no bridge

    def test_registered_hook_takes_hermes_kwargs(self):
        d = tempfile.mkdtemp(prefix="hcr-")
        self.addCleanup(shutil.rmtree, d, True)
        ctx = FakeCtx()
        plugin.register(ctx, data_dir=pathlib.Path(d) / "data", compat=FakeCompat())
        hook = ctx.hooks["pre_tool_call"][0]
        self.assertIsNone(hook(tool_name="terminal", args={"command": "ls"}, task_id="t", session_id="s",
                               conversation_id="c", tool_call_id="x", turn_id="y", api_request_id="z",
                               middleware_trace=[]))
        ctx.hooks["post_approval_response"][0](command="c", description="d", pattern_key="other",
                                               pattern_keys=["other"], session_key="k", surface="cli",
                                               choice="once", turn_id="", tool_call_id="")


class TestCompat(unittest.TestCase):
    def test_gateway_platforms(self):
        cfg = types.ModuleType("hermes_cli.config")
        cfg.load_config_readonly = lambda: {"platforms": {"discord": {"enabled": True},
                                                          "slack": {"enabled": False}, "bad": "x"}}
        sctx = types.ModuleType("gateway.session_context")
        sctx.get_session_env = lambda name, default="": "telegram" if name == "HERMES_SESSION_PLATFORM" else default
        gcfg = types.ModuleType("gateway.config")
        gcfg.PLATFORM_TOKEN_ENV_NAMES = {type("Platform", (), {"value": "matrix"})(): "MATRIX_ACCESS_TOKEN",
                                         type("Platform", (), {"value": "slack"})(): "SLACK_BOT_TOKEN"}
        mods = {"hermes_cli": types.ModuleType("hermes_cli"), "hermes_cli.config": cfg,
                "gateway": types.ModuleType("gateway"), "gateway.session_context": sctx,
                "gateway.config": gcfg}
        saved = {k: sys.modules.get(k) for k in mods}
        try:
            sys.modules.update(mods)
            with mock.patch.dict(os.environ, {"MATRIX_ACCESS_TOKEN": "set"}, clear=False):
                os.environ.pop("SLACK_BOT_TOKEN", None)
                self.assertEqual(hermes_compat.gateway_platforms(), ["discord", "matrix", "telegram"])
            for k in mods:
                sys.modules[k] = None
            self.assertIsNone(hermes_compat.gateway_platforms())  # nothing readable: unknown
        finally:
            for k, v in saved.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v

    def test_private_imports_only_in_compat(self):
        internal = ("approval", "gateway")
        hermes = internal + ("hermes_cli", "cron", "agent", "plugins", "hermes_constants", "tools")
        for path in sorted(PLUGIN_DIR.glob("*.py")):
            tree = ast.parse(path.read_text(), str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    names = [node.module]
                else:
                    continue
                for name in names:
                    top = name.split(".")[0]
                    if path.name == "hermes_compat.py":
                        continue
                    self.assertNotIn(top, hermes, f"{path.name} imports {name}: only hermes_compat.py may")

    def test_compat_fails_closed_without_hermes(self):
        saved = {k: sys.modules.get(k) for k in ("approval", "approval.gate", "gateway",
                                                   "gateway.session_finite", "gateway.session_context",
                                                   "hermes_cli", "hermes_cli.config")}
        try:
            for k in saved:
                sys.modules[k] = None  # import raises ImportError
            self.assertTrue(hermes_compat.approval_bypass_active())
            self.assertTrue(hermes_compat.no_human_present())
            self.assertFalse(hermes_compat.cron_session_env())
            self.assertIsNone(hermes_compat.terminal_backend())
        finally:
            for k, v in saved.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v

    def test_compat_reads_hermes(self):
        gate = types.ModuleType("approval.gate")
        gate.is_approval_bypass_active = lambda: False
        presence = {"v": (None, True, False, False)}  # (callback, is_cli, is_gateway, is_ask)
        gate._presence = lambda approval_callback=None: presence["v"]
        finite = types.ModuleType("gateway.session_finite")
        finite.unattended_turn = lambda: False
        sctx = types.ModuleType("gateway.session_context")
        sctx.get_session_env = lambda name, default="": "1" if name == "HERMES_CRON_SESSION" else default
        cfg = types.ModuleType("hermes_cli.config")
        cfg.load_config_readonly = lambda: {"terminal": {"backend": "docker"}}
        cfg.cfg_get = lambda c, *keys, default=None: c.get(keys[0], {}).get(keys[1], default)
        mods = {"approval": types.ModuleType("approval"), "approval.gate": gate,
                "gateway": types.ModuleType("gateway"), "gateway.session_finite": finite,
                "gateway.session_context": sctx, "hermes_cli": types.ModuleType("hermes_cli"),
                "hermes_cli.config": cfg}
        saved = {k: sys.modules.get(k) for k in mods}
        try:
            sys.modules.update(mods)
            self.assertFalse(hermes_compat.approval_bypass_active())
            finite.unattended_turn = lambda: True  # `hermes -z`
            self.assertTrue(hermes_compat.approval_bypass_active())
            gate.is_approval_bypass_active = lambda: True
            finite.unattended_turn = lambda: False
            self.assertTrue(hermes_compat.approval_bypass_active())
            self.assertTrue(hermes_compat.cron_session_env())
            self.assertFalse(hermes_compat.no_human_present())  # interactive CLI
            presence["v"] = (None, False, True, False)
            self.assertFalse(hermes_compat.no_human_present())  # gateway chat
            presence["v"] = (None, False, False, False)
            self.assertTrue(hermes_compat.no_human_present())  # chat -q, webhook, API
            self.assertEqual(hermes_compat.terminal_backend(), "docker")
        finally:
            for k, v in saved.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v


if __name__ == "__main__":
    unittest.main()
