import re
import unittest

from hermes_chrome import auth, pairing

CODE = "K7QM2XPA9ZZZ"
VECTOR_TOKEN = "f1720da82d0c9d8ca15141a25a61df4a2c50ccaadda9b04f9496479fd1cffdc1"


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


def slot(clock=None, ttl=600, **kw):
    clock = clock or Clock()
    return pairing.PairingSlot(CODE, clock() + ttl, clock=clock, **kw), clock


def good_mac(n1="n1", n2="n2"):
    return auth.pair_ext_proof(CODE, n1, n2)


class CodeFormatTests(unittest.TestCase):
    def test_new_code_shape(self):
        code = pairing.new_code()
        self.assertRegex(code, r"^[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}$")
        self.assertNotEqual(code, pairing.new_code())
        self.assertEqual(pairing.normalize(code), code.replace("-", ""))

    def test_normalize_accepts_messy_input(self):
        self.assertEqual(pairing.normalize(" k7qm 2xpa-9zzz "), CODE)
        self.assertEqual(pairing.normalize("K7QM2XPA9ZZZ"), CODE)
        self.assertIsNone(pairing.normalize("K7QM2XPA9ZZ"))  # 11 symbols
        self.assertIsNone(pairing.normalize("K7QM2XPA9ZZZZ"))  # 13 symbols
        self.assertIsNone(pairing.normalize("K7QM2XPA9ZZU"))  # U is not in the alphabet
        self.assertIsNone(pairing.normalize(None))

    def test_normalize_crockford_lookalikes(self):
        self.assertEqual(pairing.normalize("oOiIlL000000"), "001111000000")


class DerivationTests(unittest.TestCase):
    def test_token_derivation_matches_js_vector(self):
        self.assertEqual(auth.derive_token(CODE, "aa", "bb"), VECTOR_TOKEN)
        self.assertEqual(auth.pair_ext_proof(CODE, "aa", "bb"),
                         "38d35da3202d6588a03816b9c0cdefc0f72f2a0e8a59989a22358cc7218a6c74")
        self.assertEqual(auth.pair_srv_proof(CODE, "aa", "bb"),
                         "0b234153d931cae7240f538b0ae3ca8be1270248400e0f3aa7c134a04d49a3f4")


class SlotTests(unittest.TestCase):
    def test_correct_proof_accepted(self):
        s, _ = slot()
        self.assertTrue(s.check("n1", "n2", good_mac()))

    def test_code_is_single_use(self):
        s, _ = slot()
        self.assertTrue(s.check("n1", "n2", good_mac()))
        self.assertFalse(s.check("n1", "n2", good_mac()))
        self.assertEqual(s.reason, "expired")
        self.assertFalse(s.active)

    def test_fifth_wrong_attempt_locks(self):
        s, _ = slot()
        for i in range(4):
            self.assertFalse(s.check("n1", "n2", "bad"))
            self.assertEqual(s.reason, "bad_code")
            self.assertTrue(s.active)
        self.assertFalse(s.check("n1", "n2", "bad"))
        self.assertEqual(s.reason, "locked")
        self.assertFalse(s.active)
        # even the right proof is refused once locked
        self.assertFalse(s.check("n1", "n2", good_mac()))
        self.assertEqual(s.reason, "locked")

    def test_expired_code_rejected(self):
        s, clock = slot(ttl=600)
        clock.now += 601
        self.assertFalse(s.active)
        self.assertFalse(s.check("n1", "n2", good_mac()))
        self.assertEqual(s.reason, "expired")

    def test_non_string_mac_counts_as_wrong(self):
        s, _ = slot()
        self.assertFalse(s.check("n1", "n2", None))
        self.assertEqual(s.attempts_left, 4)


if __name__ == "__main__":
    unittest.main()
