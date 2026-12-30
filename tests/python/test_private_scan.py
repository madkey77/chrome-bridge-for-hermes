import os
import pathlib
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "check-private.sh"

# Built by concatenation so this file does not match the generic patterns itself.
DIRTY = {
    "ip.txt": "host " + "100." + "101.102.103",
    "tailnet.txt": "url foo." + "tail1234." + "ts" + ".net",
    "home.txt": "path /" + "home/" + "alice/x",
    "pc.txt": "pc DESKTOP" + "-AB12CD3",
}


def scan(path, patterns="/dev/null"):
    env = dict(os.environ, HERMES_CHROME_PRIVATE_PATTERNS=patterns)
    return subprocess.run(["bash", str(SCRIPT), str(path)], env=env,
                          capture_output=True, text=True)


class PrivateScanTest(unittest.TestCase):
    def test_generic_patterns_flag_samples(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, text in DIRTY.items():
                pathlib.Path(tmp, name).write_text(text + "\n")
            pathlib.Path(tmp, "clean.txt").write_text("nothing personal here\n")
            r = scan(tmp)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        for name in DIRTY:
            self.assertIn(name, r.stdout)
        self.assertNotIn("clean.txt", r.stdout)

    def test_literal_patterns_file_is_used(self):
        with tempfile.TemporaryDirectory() as tmp:
            pathlib.Path(tmp, "a.txt").write_text("secret-literal-xyz\n")
            pats = pathlib.Path(tmp, "pats")
            pats.write_text("secret-literal-xyz\n")
            self.assertEqual(scan(tmp, "/dev/null").returncode, 0)
            self.assertEqual(scan(tmp, str(pats)).returncode, 1)

    def test_repo_is_clean(self):
        r = subprocess.run(["bash", str(SCRIPT), str(ROOT)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_bad_path_exits_2(self):
        r = scan("/nonexistent-dir-for-test")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)

    def test_require_private_with_missing_file_exits_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, HERMES_CHROME_PRIVATE_PATTERNS=tmp + "/missing")
            r = subprocess.run(["bash", str(SCRIPT), "--require-private", tmp],
                               env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)

    def test_missing_file_warns_but_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = scan(tmp, tmp + "/missing")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("warning", r.stderr)

    def test_comments_and_blank_lines_in_literal_file_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            pathlib.Path(tmp, "a.txt").write_text("anything\n")
            pats = pathlib.Path(tmp, "pats")
            pats.write_text("# comment\n\n")
            self.assertEqual(scan(tmp, str(pats)).returncode, 0)

    def test_history_names_commit_and_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            git = ["git", "-C", tmp, "-c", "user.name=t", "-c", "user.email=t@example.com"]
            subprocess.run(git + ["init", "-q"], check=True)
            pathlib.Path(tmp, "dirty.txt").write_text(DIRTY["ip.txt"] + "\n")
            subprocess.run(git + ["add", "."], check=True)
            subprocess.run(git + ["commit", "-qm", "x"], check=True)
            sha = subprocess.run(git + ["rev-parse", "--short=7", "HEAD"], check=True,
                                 capture_output=True, text=True).stdout.strip()
            pathlib.Path(tmp, "dirty.txt").write_text("clean now\n")  # working tree clean
            env = dict(os.environ, HERMES_CHROME_PRIVATE_PATTERNS="/dev/null")
            r = subprocess.run(["bash", str(SCRIPT), "--history", tmp], env=env,
                               capture_output=True, text=True)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(sha + " dirty.txt:", r.stdout)

    def test_history_clean_repo_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            git = ["git", "-C", tmp, "-c", "user.name=t", "-c", "user.email=t@example.com"]
            subprocess.run(git + ["init", "-q"], check=True)
            pathlib.Path(tmp, "ok.txt").write_text("fine\n")
            subprocess.run(git + ["add", "."], check=True)
            subprocess.run(git + ["commit", "-qm", "x"], check=True)
            r = subprocess.run(["bash", str(SCRIPT), "--history", tmp],
                               env=dict(os.environ, HERMES_CHROME_PRIVATE_PATTERNS="/dev/null"),
                               capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_invalid_literal_regex_exits_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            pathlib.Path(tmp, "a.txt").write_text("foo(\n")
            pats = pathlib.Path(tmp, "pats")
            pats.write_text("foo(\n")
            self.assertEqual(scan(tmp, str(pats)).returncode, 2)
            r = subprocess.run(["bash", str(SCRIPT), "--history", tmp],
                               env=dict(os.environ, HERMES_CHROME_PRIVATE_PATTERNS=str(pats)),
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)

    def _history_scan(self, name, text):
        with tempfile.TemporaryDirectory() as tmp:
            git = ["git", "-C", tmp, "-c", "user.name=t", "-c", "user.email=t@example.com"]
            subprocess.run(git + ["init", "-q"], check=True)
            pathlib.Path(tmp, name).write_text(text)
            subprocess.run(git + ["add", "."], check=True)
            subprocess.run(git + ["commit", "-qm", "x"], check=True)
            sha = subprocess.run(git + ["rev-parse", "--short=7", "HEAD"], check=True,
                                 capture_output=True, text=True).stdout.strip()
            pathlib.Path(tmp, name).unlink()  # working tree clean: only history holds the sample
            subprocess.run(git + ["commit", "-qam", "remove"], check=True)
            r = subprocess.run(["bash", str(SCRIPT), "--history", tmp],
                                  env=dict(os.environ, HERMES_CHROME_PRIVATE_PATTERNS="/dev/null"),
                                  capture_output=True, text=True)
            return sha, r

    def test_history_line_starting_with_plus_plus_is_not_a_header(self):
        sha, r = self._history_scan("a.txt", "++ " + "100." + "101.102.103\n")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_history_filename_with_spaces(self):
        sha, r = self._history_scan("my file.txt", DIRTY["ip.txt"] + "\n")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(sha + " my file.txt: ", r.stdout)


if __name__ == "__main__":
    unittest.main()
