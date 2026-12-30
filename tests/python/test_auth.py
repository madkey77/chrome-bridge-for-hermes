import os
import pathlib
import stat
import tempfile
import unittest

from hermes_chrome import auth


class MacVectorTests(unittest.TestCase):
    def test_ext_proof_vector(self):
        self.assertEqual(
            auth.ext_proof("test-token", "n1", "n2"),
            "97f45cca2a8f98228f94a4a28259ab4e975b11f41baf45d0a38720753f286a93",
        )

    def test_srv_proof_vector(self):
        self.assertEqual(
            auth.srv_proof("test-token", "n1", "n2"),
            "6ff9d6005b0787f1d3f2bd688689a9b67d9d99714a6ea17ded36b24f9f272b6a",
        )

    def test_mac_is_hex_hmac_sha256(self):
        self.assertEqual(
            auth.mac("test-token", "ext|n1|n2"),
            auth.ext_proof("test-token", "n1", "n2"),
        )


class VerifyTests(unittest.TestCase):
    def test_equal_strings(self):
        x = auth.mac("k", "m")
        self.assertTrue(auth.verify(x, x))

    def test_last_char_changed(self):
        x = auth.mac("k", "m")
        self.assertFalse(auth.verify(x, x[:-1] + ("0" if x[-1] != "0" else "1")))

    def test_none_is_false(self):
        self.assertFalse(auth.verify(auth.mac("k", "m"), None))

    def test_non_str_is_false(self):
        x = auth.mac("k", "m")
        self.assertFalse(auth.verify(x, x.encode()))
        self.assertFalse(auth.verify(x, 123))


class TokenTests(unittest.TestCase):
    def test_generate_token_length(self):
        self.assertGreaterEqual(len(auth.generate_token()), 43)

    def test_generate_token_unique(self):
        self.assertNotEqual(auth.generate_token(), auth.generate_token())

    def test_make_nonce_is_hex_32(self):
        n = auth.make_nonce()
        self.assertEqual(len(n), 32)
        int(n, 16)

    def test_save_load_roundtrip_with_modes(self):
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d) / "sub" / "dir" / "token"
            auth.save_token(path, "abc-123")
            self.assertEqual(auth.load_token(path), "abc-123")
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(os.stat(path.parent).st_mode), 0o700)

    def test_load_strips_whitespace(self):
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d) / "token"
            path.write_text("  tok\n")
            self.assertEqual(auth.load_token(path), "tok")

    def test_load_missing_raises(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(FileNotFoundError):
                auth.load_token(pathlib.Path(d) / "nope")

    def test_save_overwrites_and_keeps_mode(self):
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d) / "token"
            auth.save_token(path, "first")
            auth.save_token(path, "second")
            self.assertEqual(auth.load_token(path), "second")
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

    def test_save_is_atomic_a_failed_write_keeps_the_old_token(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d) / "token"
            auth.save_token(path, "first")
            with mock.patch.object(auth.os, "write", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    auth.save_token(path, "second")
            self.assertEqual(auth.load_token(path), "first")
            self.assertEqual(sorted(p.name for p in pathlib.Path(d).iterdir()), ["token"])

    def test_save_fsyncs_before_replacing(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d) / "token"
            order = []
            real_fsync, real_replace = os.fsync, os.replace
            with mock.patch.object(auth.os, "fsync", side_effect=lambda fd: (order.append("fsync"), real_fsync(fd))), \
                    mock.patch.object(auth.os, "replace", side_effect=lambda a, b: (order.append("replace"), real_replace(a, b))):
                auth.save_token(path, "tok")
            self.assertEqual(order[:2], ["fsync", "replace"])
            self.assertEqual(auth.load_token(path), "tok")
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
