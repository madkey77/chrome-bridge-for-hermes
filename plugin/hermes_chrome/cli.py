"""hermes-chrome command line: run the bridge, or drive Chrome through it."""
import argparse
import asyncio
import base64
import binascii
import ipaddress
import json
import math
import logging
import os
import pathlib
import signal
import socket
import sys

from . import auth, client

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 18765
# Commands the bridge or the extension handle themselves; they are not tied to a conversation.
CONTROL_CMDS = frozenset({"status", "pair.start", "grant", "policy.block", "policy.status"})


def _home() -> pathlib.Path:
    env = os.environ.get("HERMES_CHROME_HOME")
    return pathlib.Path(env) if env else pathlib.Path(__file__).resolve().parents[2]


def _default_socket() -> str:
    return str(_home() / "run" / "bridge.sock")


def _default_token() -> str:
    return str(_home() / ".secrets" / "token")


def _port(s: str) -> int:
    try:
        v = int(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid port: {s!r}") from None
    if not 0 <= v <= 65535:
        raise argparse.ArgumentTypeError(f"port out of range: {s}")
    return v


def _timeout(s: str) -> float:
    try:
        v = float(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid timeout: {s!r}") from None
    if not math.isfinite(v) or v <= 0:
        raise argparse.ArgumentTypeError("timeout must be a finite positive number")
    return v


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # one-line usage errors, exit 2 (argparse default code)
        self.print_usage(sys.stderr)
        self.exit(2, f"{self.prog}: error: {message}\n")


def _build() -> argparse.ArgumentParser:
    p = _Parser(prog="hermes-chrome",
                description="Drive Chrome through the Hermes bridge. "
                            "Shortcut: `hermes-chrome tabs.list` == `hermes-chrome call tabs.list`.")
    sub = p.add_subparsers(dest="sub", parser_class=_Parser, metavar="{serve,status,call,pair}")

    s = sub.add_parser("serve", help="run the bridge daemon")
    s.add_argument("--host", default=DEFAULT_HOST)
    s.add_argument("--port", type=_port, default=DEFAULT_PORT)
    s.add_argument("--control", "--socket", dest="socket", default=None, help="control socket path")
    s.add_argument("--token-file", default=None,
                   help="where the pairing token is kept (file 0600, directory 0700); without it "
                        "the bridge starts unpaired and only accepts pairing")
    s.add_argument("--allow-any-address", action="store_true",
                   help="allow listening on 0.0.0.0 or :: (only for a container whose network is not shared)")

    st = sub.add_parser("status", help="bridge and extension status")
    st.add_argument("--control", "--socket", dest="socket", default=None)

    pr = sub.add_parser("pair", help="print a one-time pairing code to type into the extension")
    pr.add_argument("--control", "--socket", dest="socket", default=None)

    c = sub.add_parser("call", help="run a command in the browser (for debugging)")
    c.add_argument("cmd")
    c.add_argument("--session", default=None,
                   help="id of the conversation the command belongs to (required for browser commands)")
    c.add_argument("--args", default=None, help="JSON object of arguments")
    c.add_argument("--timeout", type=_timeout, default=None, help="seconds")
    c.add_argument("--out", default=None, help="write base64 `data` of the result to this file")
    c.add_argument("--control", "--socket", dest="socket", default=None)
    return p


def _emit(env: dict) -> None:
    sys.stdout.write(json.dumps(env) + "\n")
    sys.stdout.flush()


def _fail(msg: str, code: int = 2) -> int:
    sys.stderr.write(msg.rstrip("\n") + "\n")
    return code


# ---- commands ------------------------------------------------------------

def _cmd_pair(a) -> int:
    try:
        env = client.call(a.socket or _default_socket(), "pair.start")
    except client.BridgeUnavailable as e:
        return _fail(str(e))
    result = env.get("result")
    if env.get("ok") is not True or not isinstance(result, dict) or not isinstance(result.get("code"), str):
        _emit(env)
        return 1
    print(result["code"])
    sys.stderr.write("Type this code into the extension within 10 minutes. It works once.\n")
    return 0


def _cmd_status(a) -> int:
    try:
        env = client.call(a.socket or _default_socket(), "status")
    except client.BridgeUnavailable as e:
        return _fail(str(e))
    _emit(env)
    return 0 if env.get("ok") is True else 1


def _cmd_call(a) -> int:
    args = None
    if a.args is not None:
        try:
            args = json.loads(a.args)
        except ValueError:
            return _fail("--args must be valid JSON")
        if not isinstance(args, dict):
            return _fail("--args must be a JSON object")
    if a.cmd not in CONTROL_CMDS and not a.session:
        return _fail("--session is required: the id of the conversation this command belongs to")
    try:
        env = client.call(a.socket or _default_socket(), a.cmd, args, a.timeout, a.session)
    except client.BridgeUnavailable as e:
        return _fail(str(e))
    if env.get("ok") is not True:
        _emit(env)
        return 1
    result = env.get("result")
    if a.out and isinstance(result, dict) and isinstance(result.get("data"), str):
        try:
            raw = base64.b64decode(result["data"], validate=True)
            with open(a.out, "wb") as f:
                f.write(raw)
        except (binascii.Error, ValueError):
            return _fail("result data is not valid base64", 1)
        except OSError as e:
            return _fail(f"cannot write {a.out}: {e.strerror or e}", 1)
        result = {k: v for k, v in result.items() if k != "data"}
        result["path"] = a.out
        env = {**env, "result": result}
    _emit(env)
    return 0


def _is_any_address(host: str) -> bool:
    """True for 0.0.0.0, :: and anything that resolves to them (e.g. "0" or an empty host)."""
    host = host.strip().strip("[]")
    if not host:
        return True
    try:
        return ipaddress.ip_address(host).is_unspecified
    except ValueError:
        pass
    try:  # forms like "0" are not valid IP literals for ipaddress but bind to every address
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return False
    return any(ipaddress.ip_address(i[4][0].split("%")[0]).is_unspecified for i in infos)


def _cmd_serve(a) -> int:
    from .daemon import Bridge

    if _is_any_address(a.host) and not a.allow_any_address:
        return _fail(f"refusing to listen on {a.host or 'all addresses'}: anything that can reach the port could "
                     "try to pair. Use a specific address, or pass --allow-any-address if the network is isolated")
    token_path = pathlib.Path(a.token_file or _default_token())
    try:
        token = auth.load_token(token_path) or None
    except FileNotFoundError:
        token = None  # unpaired: the bridge only accepts pairing until a token is saved
    except OSError as e:
        return _fail(f"cannot read token file {token_path}: {e.strerror or e}")
    sock = a.socket or _default_socket()
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(message)s")

    async def run() -> int:
        bridge = Bridge(token)
        bridge.on_token_changed(lambda t: auth.save_token(token_path, t))
        try:
            await bridge.start(a.host, a.port, sock)
        except RuntimeError as e:
            return _fail(str(e))
        except OSError as e:
            return _fail(f"cannot start bridge: {e.strerror or e}")
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop.set)
        sys.stderr.write(f"listening on ws://{a.host}:{bridge.ws_port}, control socket {sock}\n")
        sys.stderr.flush()
        try:
            await stop.wait()
        finally:
            await bridge.stop()
        return 0

    return asyncio.run(run())


def main(argv: list[str]) -> int:
    argv = list(argv)
    if argv and "." in argv[0] and not argv[0].startswith("-"):
        argv = ["call", *argv]
    parser = _build()
    try:
        a = parser.parse_args(argv)
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else 2
    if a.sub is None:
        parser.print_usage(sys.stderr)
        return 2
    return {"serve": _cmd_serve, "status": _cmd_status, "call": _cmd_call, "pair": _cmd_pair}[a.sub](a)
