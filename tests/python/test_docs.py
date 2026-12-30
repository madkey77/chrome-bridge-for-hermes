import pathlib
import re
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]


def read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


class DocsTest(unittest.TestCase):
    def test_readme_has_the_three_steps(self):
        t = read("README.md")
        self.assertIn("hermes plugins install madkey77/chrome-bridge-for-hermes#plugin", t)
        self.assertIn("Load unpacked", t)
        self.assertIn("Unofficial", t)
        self.assertIn("not affiliated with Nous Research", t)
        for scenario in ("same computer", "Tailscale", "Docker"):
            self.assertIn(scenario, t)

    def test_readme_pt_br_mirrors_it(self):
        t = read("README.pt-BR.md")
        self.assertIn("hermes plugins install madkey77/chrome-bridge-for-hermes#plugin", t)
        self.assertIn("Load unpacked", t)  # the name of the button in Chrome's English UI is kept
        self.assertIn("Carregar sem compactação", t)
        self.assertIn("Não oficial", t)
        self.assertIn("README.md", t)
        self.assertIn("README.pt-BR.md", read("README.md"))

    def test_readme_covers_the_known_limits(self):
        t = read("README.md")
        for needle in ("plugins.isolation", "command_allowlist", "Allow in scheduled tasks",
                       "Approve in Chrome", "SECURITY.md"):
            self.assertIn(needle, t)

    def test_security_model(self):
        t = read("SECURITY.md")
        self.assertIn("same user", t)
        self.assertIn("unpacked", t)
        self.assertIn("plugins.isolation: host", t)
        self.assertIn("command_allowlist", t)
        self.assertIn("plugin_rule:chrome:", t)
        self.assertRegex(t, r"(?i)report")

    def test_protocol_documents_every_error_code(self):
        codes = re.findall(r"^\s+([A-Z_]+): '\1',?$", read("extension/lib/protocol.js"), re.M)
        self.assertGreaterEqual(len(codes), 15)
        doc = read("docs/PROTOCOL.md")
        for code in codes:
            self.assertIn(code, doc, code)

    def test_protocol_documents_v2_messages(self):
        doc = read("docs/PROTOCOL.md")
        for needle in ("protocol\": 2", "pair", "pair_ok", "pair_error", "session", "grant",
                       "policy.block", "policy.status", "approval.ask", "APPROVAL_REQUIRED",
                       "BLOCKED_SITE", "BROWSER_APPROVAL_ON", "DENIED", "--token-file"):
            self.assertIn(needle, doc, needle)

    def test_documented_tools_exist(self):
        from plugin import tools  # the names the docs list are the names the plugin registers
        docs = read("README.md") + read("docs/PROTOCOL.md")
        for name in tools.HANDLERS:
            self.assertIn(name, docs, name)

    def test_relative_links_resolve(self):
        for rel in ("README.md", "README.pt-BR.md", "SECURITY.md", "docs/PROTOCOL.md"):
            base = (ROOT / rel).parent
            for target in re.findall(r"\]\((?!https?:|mailto:|#)([^)#\s]+)", read(rel)):
                self.assertTrue((base / target).exists(), f"{rel}: {target}")

    def test_no_personal_data(self):
        r = subprocess.run(["bash", str(ROOT / "scripts" / "check-private.sh"), str(ROOT)],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
