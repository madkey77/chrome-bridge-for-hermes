import json
import os
import pathlib
import subprocess
import tempfile
import unittest
import zipfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "build-release.sh"
WF = ROOT / ".github" / "workflows"


class BuildReleaseTest(unittest.TestCase):
    def test_zip_holds_only_the_extension_at_its_root(self):
        committed = subprocess.run(["git", "-C", str(ROOT), "show", "HEAD:extension/manifest.json"],
                                   capture_output=True, text=True, check=True).stdout
        version = json.loads(committed)["version"]
        with tempfile.TemporaryDirectory() as out:
            r = subprocess.run(["bash", str(SCRIPT), out], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            z = pathlib.Path(out, f"chrome-bridge-for-hermes-extension-{version}.zip")
            self.assertTrue(z.is_file(), r.stdout)
            names = zipfile.ZipFile(z).namelist()
        self.assertIn("manifest.json", names)
        self.assertIn("service_worker.js", names)
        self.assertIn("_locales/en/messages.json", names)
        for bad in ("tests/", "plugin/", ".superpowers/", "docs/", "extension/"):
            self.assertFalse([n for n in names if n.startswith(bad)], bad)


class VersionTest(unittest.TestCase):
    def test_plugin_skill_and_extension_share_one_version(self):
        import re
        ext = json.loads((ROOT / "extension" / "manifest.json").read_text(encoding="utf-8"))["version"]
        yml = (ROOT / "plugin" / "plugin.yaml").read_text(encoding="utf-8")
        skill = (ROOT / "plugin" / "skills" / "chrome-bridge" / "SKILL.md").read_text(encoding="utf-8")
        self.assertEqual(re.search(r'^version:\s*"?([^"\s]+)"?\s*$', yml, re.M).group(1), ext)
        self.assertEqual(re.search(r'^version:\s*"?([^"\s]+)"?\s*$', skill, re.M).group(1), ext)


class WorkflowTest(unittest.TestCase):
    def read(self, name):
        return (WF / name).read_text(encoding="utf-8")

    def test_test_workflow_runs_suite_and_generic_scan(self):
        t = self.read("test.yml")
        self.assertIn("pull_request", t)
        self.assertIn("push", t)
        self.assertIn("scripts/test.sh", t)
        self.assertIn("scripts/check-private.sh", t)
        self.assertNotIn("--require-private", t)  # the private list is not in CI

    def test_release_workflow_checks_tag_and_attaches_zip(self):
        r = self.read("release.yml")
        self.assertIn("v*", r)
        self.assertIn("scripts/test.sh", r)
        self.assertIn("scripts/build-release.sh", r)
        self.assertIn("manifest.json", r)  # tag must equal the manifest version
        self.assertIn("contents: write", r)

    def test_ci_scan_passes_without_the_private_list(self):
        env = dict(os.environ, HERMES_CHROME_PRIVATE_PATTERNS="/nonexistent/private-patterns.txt")
        r = subprocess.run(["bash", str(ROOT / "scripts" / "check-private.sh")], env=env,
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
