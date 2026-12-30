"""HMAC-SHA256 helpers for the bridge <-> extension mutual handshake."""
import hmac
import hashlib
import os
import pathlib
import secrets
import tempfile


def generate_token() -> str:
    return secrets.token_urlsafe(32)


def make_nonce() -> str:
    return secrets.token_hex(16)


def mac(token: str, msg: str) -> str:
    return hmac.new(token.encode("utf-8"), msg.encode("utf-8"), hashlib.sha256).hexdigest()


def ext_proof(token: str, n1: str, n2: str) -> str:
    return mac(token, f"ext|{n1}|{n2}")


def srv_proof(token: str, n1: str, n2: str) -> str:
    return mac(token, f"srv|{n2}|{n1}")


def pair_ext_proof(code: str, n1: str, n2: str) -> str:
    return mac(code, f"pair-ext|{n1}|{n2}")


def pair_srv_proof(code: str, n1: str, n2: str) -> str:
    return mac(code, f"pair-srv|{n2}|{n1}")


def derive_token(code: str, n1: str, n2: str) -> str:
    return mac(code, f"token|{n1}|{n2}")


def verify(expected: str, got: object) -> bool:
    if not isinstance(got, str):
        return False
    return hmac.compare_digest(expected.encode("utf-8"), got.encode("utf-8"))


def save_token(path: pathlib.Path, token: str) -> None:
    """Atomic: a temp file in the same directory (0600), fsync, then rename over the old one, so a
    crash never leaves an empty or half-written token (the bridge would come back unpaired)."""
    path = pathlib.Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        try:
            os.fchmod(fd, 0o600)
            data = token.encode("utf-8")
            while data:
                data = data[os.write(fd, data):]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def load_token(path: pathlib.Path) -> str:
    return pathlib.Path(path).read_text(encoding="utf-8").strip()
