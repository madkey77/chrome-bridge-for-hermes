"""Synchronous client for the bridge control socket."""
import json
import socket


class BridgeUnavailable(Exception):
    """The control socket is missing, refused, or the bridge hung up."""


def call(control_path: str, cmd: str, args: dict | None = None,
         timeout: float | None = None, session: str | None = None) -> dict:
    """`session` identifies the conversation a browser command belongs to; the extension
    applies that conversation's grants."""
    req: dict = {"cmd": cmd}
    if session is not None:
        req["session"] = session
    if args is not None:
        req["args"] = args
    if timeout is not None:
        req["timeout"] = timeout
    payload = (json.dumps(req) + "\n").encode("utf-8")
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(5.0)
        try:
            sock.connect(str(control_path))
        except OSError as e:  # missing, refused, permission, path too long
            raise BridgeUnavailable(f"bridge not reachable at {control_path}: {e.strerror or e}") from None
        # The daemon always answers within its own timeout; this is a backstop only.
        sock.settimeout(timeout + 15.0 if timeout is not None else None)
        try:
            sock.sendall(payload)
            buf = bytearray()
            while not buf.endswith(b"\n"):
                chunk = sock.recv(65536)
                if not chunk:
                    break
                buf += chunk
        except OSError as e:
            raise BridgeUnavailable(f"bridge connection failed: {e.strerror or e}") from None
    finally:
        sock.close()
    if not buf.endswith(b"\n"):
        raise BridgeUnavailable("bridge closed the connection without a reply")
    try:
        env = json.loads(buf)
    except ValueError:
        raise BridgeUnavailable("bridge sent an invalid reply") from None
    if not isinstance(env, dict):
        raise BridgeUnavailable("bridge sent an invalid reply")
    return env
