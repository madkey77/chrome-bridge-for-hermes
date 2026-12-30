"""One-time pairing code: generation, forgiving input parsing and attempt accounting.

The code is 12 Crockford base32 symbols (60 bits), shown as XXXX-XXXX-XXXX. It is the HMAC
key of the pairing handshake, so it never crosses the wire; the long-lived token is derived
from it (auth.derive_token) and the code is then spent.
"""
import secrets
import time

from . import auth

ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
CODE_LEN = 12
MAX_ATTEMPTS = 5
DEFAULT_TTL = 600
_LOOKALIKES = str.maketrans({"I": "1", "L": "1", "O": "0"})


def new_code() -> str:
    raw = "".join(secrets.choice(ALPHABET) for _ in range(CODE_LEN))
    return "-".join(raw[i:i + 4] for i in range(0, CODE_LEN, 4))


def normalize(code) -> str | None:
    """Upper-case, drop spaces and hyphens, map I/L to 1 and O to 0. None if not a valid code."""
    if not isinstance(code, str):
        return None
    out = "".join(code.split()).replace("-", "").upper().translate(_LOOKALIKES)
    if len(out) != CODE_LEN or any(c not in ALPHABET for c in out):
        return None
    return out


class PairingSlot:
    """The single active code. Spent on first success, locked after MAX_ATTEMPTS failures."""

    def __init__(self, code: str, expires_at: float, attempts_left: int = MAX_ATTEMPTS, *,
                 clock=time.time):
        plain = normalize(code)
        if plain is None:
            raise ValueError("invalid pairing code")
        self._code = plain
        self.expires_at = expires_at
        self.attempts_left = attempts_left
        self._clock = clock
        self._spent = False
        self.reason: str | None = None  # why the last check() failed

    @property
    def active(self) -> bool:
        return not self._spent and self.attempts_left > 0 and self._clock() < self.expires_at

    def check(self, n1: str, n2: str, mac) -> bool:
        if self._spent or self._clock() >= self.expires_at:
            self.reason = "expired"
            return False
        if self.attempts_left <= 0:
            self.reason = "locked"
            return False
        if auth.verify(auth.pair_ext_proof(self._code, n1, n2), mac):
            self._spent = True
            self.reason = None
            return True
        self.attempts_left -= 1
        self.reason = "locked" if self.attempts_left <= 0 else "bad_code"
        return False

    @property
    def code(self) -> str:
        return self._code
