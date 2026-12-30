"""The chrome_* tools: schemas, handlers, the setup scenarios and the system prompt section.

Every browser command carries the id of the Hermes conversation it belongs to (`session`); the
extension applies that conversation's grants. The id comes from Hermes (handler kwargs), never
from the model's arguments. Scheduled runs are sent as `cron-<id>`, which the extension treats as
unattended.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import ipaddress
import json
import os
import pathlib
import re
import shutil
import socket
import subprocess
import tempfile
import time

from . import approval_hook, bridge_launcher, hermes_compat
from .hermes_chrome import client

SKILL = "chrome-bridge:chrome-bridge"
MAX_SESSION = 200
PROMPT_MAX = 600
TAILNET = ipaddress.ip_network(("100." "64.0.0", 10))  # Tailscale (CGNAT) range
SCENARIOS = ("same-pc", "tailscale", "lan", "docker")
APPROVAL_WAIT = 5 * 60 + 10  # the extension's approval window waits 5 min, then denies
SCREENSHOT_DIR = "screenshots"  # under the plugin data dir (0700), not the shared /tmp
SCREENSHOT_PREFIX = "chrome-screenshot-"
SCREENSHOT_MAX_AGE = 3600  # seconds; older screenshots are deleted at the next screenshot
SCREENSHOT_MAX_FILES = 50  # and only the newest ones are kept

# Self-approval: Hermes sends its approval cards to the chat apps of its gateway. If the agent could
# use that app's web client in Chrome, it could press Approve on its own card. Each gateway
# platform maps to the web client host(s) to block (a block covers subdomains). The extension
# already blocks these by default (extension/lib/policy.js); the user may have removed them.
CHAT_WEB_HOSTS = {
    "telegram": ("web.telegram.org",),
    "whatsapp": ("web.whatsapp.com",),
    "whatsapp_cloud": ("web.whatsapp.com",),
    "discord": ("discord.com",),
    "slack": ("app.slack.com",),
    "teams": ("teams.microsoft.com", "teams.live.com", "teams.cloud.microsoft"),
    "google_chat": ("chat.google.com",),
    "matrix": ("app.element.io",),
    "sms": ("messages.google.com",),  # Google Messages for web, if the phone uses it
    "ntfy": ("ntfy.sh",),
}
# Platforms whose web client is self-hosted or the user's choice: ask the user for the host.
CHAT_ASK_USER = {
    "matrix": "if they use another Matrix web client or their own Element, ask for its address",
    "mattermost": "Mattermost is self-hosted: ask for the address of their server",
    "email": "ask which webmail they read Hermes' mail in, and block it (Gmail: mail.google.com; "
             "if they will not block it, at least mark it \"ask every time\" in the extension)",
    "ntfy": "if they use their own ntfy server, ask for its address",
    "irc": "ask whether they use an IRC web client, and its address",
    "bluebubbles": "ask whether they use the BlueBubbles web app, and its address",
    "raft": "ask for the address of their Raft workspace in the browser",
    "buzz": "ask whether they use a Buzz web client, and its address",
    "api_server": "ask for the address of the Hermes web app (or other client) they use with it",
}
# Platforms with no web client in a normal browser (or no person answering): nothing to block.
CHAT_NO_WEB = frozenset(("signal", "simplex", "line", "photon", "a2a"))
GMAIL_WARNING = ("Google Chat also lives inside Gmail: granting mail.google.com lets the agent reach "
                 "the Chat panel and approve its own cards there. Suggest marking mail.google.com "
                 "\"ask every time\" in the extension (or blocking it).")


def _err(code: str, message: str) -> dict:
    return {"ok": False, "error": {"code": code, "message": message}}


def _out(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def _fail(code: str, message: str) -> str:
    return _out({"error": {"code": code, "message": message}})


# ---- addresses --------------------------------------------------------------------------------

def is_local_address(host: str) -> bool:
    """True if `host` is an IP address of this machine (we can bind a socket to it)."""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as s:
            s.bind((str(ip), 0))
    except OSError:
        return False
    return True


def tailscale_addresses() -> list[str]:
    """IPv4 addresses of this machine in the Tailscale range (CGNAT, 100.64/10)."""
    found: list[str] = []
    commands = [["tailscale", "ip", "-4"], ["ip", "-o", "-4", "addr", "show"]]
    for argv in commands:
        if shutil.which(argv[0]) is None:
            continue
        try:
            out = subprocess.run(argv, capture_output=True, text=True, timeout=3).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        for m in re.finditer(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b", out):
            try:
                ip = ipaddress.ip_address(m.group(1))
            except ValueError:
                continue
            if ip in TAILNET and str(ip) not in found and is_local_address(str(ip)):
                found.append(str(ip))
    return found


in_container = bridge_launcher.in_container


# ---- runtime ----------------------------------------------------------------------------------

class Runtime:
    """What the handlers and hooks share: the data directory, the bridge and the Hermes ctx."""

    def __init__(self, data_dir, *, hermes_ctx=None, compat=None, call=None, restart=None,
                 is_local_address=is_local_address, tailscale_addresses=tailscale_addresses,
                 in_container=in_container, clock=time.time):
        self.data_dir = pathlib.Path(data_dir)
        self.ctx = hermes_ctx
        self.compat = compat if compat is not None else hermes_compat
        if call is not None:
            self.call = call
        self._restart = restart
        self.is_local_address = is_local_address
        self.tailscale_addresses = tailscale_addresses
        self.in_container = in_container
        self.clock = clock
        self.approvals = approval_hook.ApprovalState(self.data_dir, clock)

    def call(self, cmd, args=None, session=None, timeout=None) -> dict:
        """The bridge's reply envelope; failures to reach it become {"ok": False, ...}."""
        if not bridge_launcher.has_config(self.data_dir):
            return _err("NOT_SET_UP", f"the Chrome bridge is not set up yet: load skill {SKILL} "
                                      "and follow its setup steps")
        cfg = bridge_launcher.load_config(self.data_dir)
        try:
            sock = bridge_launcher.ensure_bridge(self.data_dir, cfg["host"], cfg["port"])
            return client.call(str(sock), cmd, args, timeout, session)
        except (bridge_launcher.BridgeStartError, client.BridgeUnavailable, OSError) as e:
            return _err("NO_BRIDGE", str(e))

    def restart(self):
        if self._restart is not None:
            return self._restart()
        return bridge_launcher.restart_bridge(self.data_dir)

    def scheduled(self, base: str) -> bool:
        cron = None
        if self.ctx is not None and hasattr(self.ctx, "current_cron_execution"):
            try:
                cron = self.ctx.current_cron_execution()
            except Exception:
                cron = None
        return cron is not None or self.compat.cron_session_env() or base.startswith("cron_")

    def session_for(self, ids: dict) -> str | None:
        """The conversation id sent to the extension, or None if Hermes gave none."""
        # Never task_id: it is often "default", shared by every context without a session.
        base = next((str(ids[k]) for k in ("conversation_id", "session_id")
                     if isinstance(ids.get(k), str) and ids[k].strip()), None)
        if base is None:
            return None
        base = base.strip()
        if len(base) > MAX_SESSION - 10:
            base = "h-" + hashlib.sha256(base.encode("utf-8")).hexdigest()[:40]
        if self.scheduled(base):
            return f"cron-{base}"
        return f"chat-{base}" if base.startswith("cron-") else base


# ---- tool handlers ----------------------------------------------------------------------------

def _envelope(env: dict) -> str:
    if env.get("ok") is True:
        return _out(env.get("result"))
    err = env.get("error") if isinstance(env.get("error"), dict) else {}
    return _fail(str(err.get("code") or "ERROR"), str(err.get("message") or "unknown error"))


def _browser(cmd: str, keys: tuple[str, ...]):
    def handler(rt: Runtime, args: dict, **ids) -> str:
        session = rt.session_for(ids)
        if session is None:
            return _fail("NO_SESSION", "Hermes gave no conversation id for this call")
        a = {k: v for k, v in (args or {}).items() if k in keys}
        return _envelope(rt.call(cmd, a, session=session))
    return handler


def chrome_screenshot(rt: Runtime, args: dict, **ids) -> str:
    session = rt.session_for(ids)
    if session is None:
        return _fail("NO_SESSION", "Hermes gave no conversation id for this call")
    a = {k: v for k, v in (args or {}).items() if k in ("tabId", "format", "quality", "activate")}
    env = rt.call("page.screenshot", a, session=session)
    if env.get("ok") is not True:
        return _envelope(env)
    res = dict(env.get("result") or {})
    data = res.pop("data", None)
    try:
        raw = base64.b64decode(data or "", validate=True)
    except (binascii.Error, ValueError, TypeError):
        return _fail("BAD_RESULT", "the extension sent an invalid image")
    suffix = ".jpg" if res.get("mime") == "image/jpeg" else ".png"
    shots = _screenshot_dir(rt)
    fd, path = tempfile.mkstemp(prefix=SCREENSHOT_PREFIX, suffix=suffix, dir=str(shots))
    try:
        os.fchmod(fd, 0o600)
        data = raw
        while data:
            data = data[os.write(fd, data):]
    finally:
        os.close(fd)
    _prune_screenshots(shots, keep=pathlib.Path(path))
    res["path"] = path
    return _out(res)


def _screenshot_dir(rt: Runtime) -> pathlib.Path:
    """`<data dir>/screenshots`, 0700: pages of logged-in sites must not pile up in /tmp."""
    bridge_launcher.prepare_data_dir(rt.data_dir)
    shots = rt.data_dir / SCREENSHOT_DIR
    shots.mkdir(mode=0o700, exist_ok=True)
    os.chmod(shots, 0o700)
    return shots


def _prune_screenshots(shots: pathlib.Path, keep: pathlib.Path) -> None:
    """Delete our screenshots older than SCREENSHOT_MAX_AGE, then all but the newest
    SCREENSHOT_MAX_FILES. Best effort: a file another call removed first is fine."""
    now = time.time()
    found = []
    for p in shots.glob(SCREENSHOT_PREFIX + "*"):
        try:
            found.append((p.stat().st_mtime, p))
        except OSError:
            continue
    found.sort(reverse=True)  # newest first
    kept = 0
    for mtime, p in found:
        if p == keep or (now - mtime <= SCREENSHOT_MAX_AGE and kept < SCREENSHOT_MAX_FILES - 1):
            kept += p != keep
            continue
        try:
            p.unlink()
        except OSError:
            pass


def chrome_request_access(rt: Runtime, args: dict, **ids) -> str:
    """Runs only after the approval hook let the call through (a person approved it, or the
    extension allows unattended use). Sends the grant to the extension."""
    try:
        sites, plan = approval_hook.validate_request(args)
    except ValueError as e:
        return _fail("BAD_REQUEST", str(e))
    session = rt.session_for(ids)
    if session is None:
        return _fail("NO_SESSION", "Hermes gave no conversation id for this call")
    key, ask, choice = rt.approvals.take(session, sites)
    if key is None:  # the card (or the unattended check) did not cover exactly these sites
        return _fail("NOT_APPROVED", "no approval matches this request for these sites in this "
                                     "conversation; call chrome_request_access again")
    if key == approval_hook.BROWSER_KEY:
        return _ask_in_chrome(rt, session, sites, plan)
    scope = "session" if choice in ("session", "always") and not ask else "task"
    env = rt.call("grant", {"session": session, "sites": sites, "scope": scope})
    if env.get("ok") is not True:
        return _envelope(env)
    until = (env.get("result") or {}).get("until")
    return _out({"granted": True, "sites": sites, "scope": scope, "until": until})


def _ask_in_chrome(rt: Runtime, session: str, sites: list[str], plan: str) -> str:
    """"Approve in Chrome" mode: the extension shows the request in its own window and, if the
    person allows it, makes the grant itself. Blocks until the answer (5 minutes at most)."""
    env = rt.call("approval.ask", {"session": session, "sites": sites, "plan": plan},
                  timeout=APPROVAL_WAIT)
    if env.get("ok") is not True:
        err = env.get("error") if isinstance(env.get("error"), dict) else {}
        if err.get("code") == "DENIED":
            return _fail("DENIED", "the user did not approve this in Chrome (denied it, closed the "
                                   "window or did not answer within 5 minutes). Do not retry unless "
                                   "the user asks.")
        return _envelope(env)
    res = env.get("result") or {}
    scope = res.get("granted")
    return _out({"granted": True, "sites": sites, "scope": scope, "until": res.get("until"),
                 "approvedIn": "chrome"})


def _entry_covers(entry: str, host: str) -> bool:
    e = approval_hook._entry_host(entry)
    return bool(e) and (host == e or host.endswith("." + e))


def chat_apps(rt: Runtime, blocked=None) -> dict:
    """Which web hosts to block so the agent cannot approve its own Hermes cards in the chat app
    the user answers them in. `blocked`: the extension's block list, if known."""
    try:
        platforms = rt.compat.gateway_platforms()
    except Exception:
        platforms = None
    out: dict = {"platforms": platforms, "block": [], "alreadyBlocked": [], "askUser": []}
    if platforms is None:
        out["note"] = ("Could not read which chat apps Hermes uses: ask the user which app they "
                       "answer Hermes' approval cards in, and block its web address with "
                       "chrome_block_site.")
        return out
    hosts: set[str] = set()
    for name in platforms:
        hosts.update(CHAT_WEB_HOSTS.get(name, ()))
        if name in CHAT_ASK_USER:
            out["askUser"].append({"platform": name, "how": CHAT_ASK_USER[name]})
        elif name not in CHAT_WEB_HOSTS and name not in CHAT_NO_WEB:
            out["askUser"].append({"platform": name, "how": "ask whether they answer Hermes on a "
                                                            "website for it, and its address"})
    entries = [b for b in blocked or [] if isinstance(b, str)]
    for h in sorted(hosts):
        (out["alreadyBlocked"] if any(_entry_covers(b, h) for b in entries) else out["block"]).append(h)
    if blocked is None:  # rules unknown (not paired yet): propose them all
        out["block"], out["alreadyBlocked"] = sorted(hosts), []
    if "google_chat" in platforms or "email" in platforms:
        out["warning"] = GMAIL_WARNING
    out["note"] = ("Ask the user which of these apps they answer Hermes' approval cards in, and "
                   "call chrome_block_site for each host in `block` for it (and for any host from "
                   "`askUser`), so the agent can never approve its own cards in that app's web client.")
    return out


def chrome_status(rt: Runtime, args: dict, **ids) -> str:
    env = rt.call("status")
    if env.get("ok") is not True:
        return _envelope(env)
    out = {"bridge": env.get("result"), "rules": None, "terminalBackend": rt.compat.terminal_backend(),
           "skill": SKILL}
    blocked = None
    if (env.get("result") or {}).get("connected"):
        pol = rt.call("policy.status", timeout=5)
        if pol.get("ok") is True and isinstance(pol.get("result"), dict):
            rules = dict(pol["result"])
            session = rt.session_for(ids)
            rules["grants"] = [g for g in rules.get("grants") or []
                               if isinstance(g, dict) and g.get("session") == session]
            out["rules"] = rules
            blocked = rules.get("blocked") if isinstance(rules.get("blocked"), list) else []
    out["chatApps"] = chat_apps(rt, blocked)
    return _out(out)


def chrome_block_site(rt: Runtime, args: dict, **ids) -> str:
    host = (args or {}).get("host")
    if not isinstance(host, str) or not host.strip():
        return _fail("BAD_REQUEST", "`host` is required, e.g. mail.example.com")
    return _envelope(rt.call("policy.block", {"host": host.strip()}))


def _public_url(cfg: dict) -> str:
    return f"ws://{cfg.get('advertise') or cfg['host']}:{cfg['port']}"


def chrome_pair(rt: Runtime, args: dict, **ids) -> str:
    env = rt.call("pair.start")
    if env.get("ok") is not True:
        return _envelope(env)
    res = env.get("result") or {}
    return _out({"code": res.get("code"), "expiresAt": res.get("expiresAt"),
                 "url": _public_url(bridge_launcher.load_config(rt.data_dir))})


LAN_WARNING = ("On a plain home network pairing and login work without sending the code, but page "
               "content travels unencrypted between Chrome and Hermes, and someone who records the "
               "pairing could, with real effort, work out the token offline (pair again if you "
               "suspect that). Tailscale encrypts everything; prefer the tailscale scenario if you can.")


def _isolation(backend: str | None) -> str:
    if backend is None:
        return ("Could not read terminal.backend; assume the agent's commands run next to the "
                "bridge (no isolation).")
    if backend == "local":
        return ("terminal.backend is local: the agent's commands run as the same user as the "
                "bridge, so they could reach it directly. The extension's rules still apply. For "
                "isolation, run the terminal in a separate sandbox (docker, ssh) or turn on "
                "\"approve in the browser\" in the extension.")
    return (f"terminal.backend is {backend}: the agent's commands run apart from the plugin. "
            "That isolates the bridge only if that environment cannot reach the plugin's data "
            "directory or the bridge port.")


def _ipv4(host) -> ipaddress.IPv4Address | None:
    try:
        ip = ipaddress.ip_address(str(host).strip())
    except ValueError:
        return None
    return ip if ip.version == 4 else None


def chrome_setup(rt: Runtime, args: dict, **ids) -> str:
    args = args or {}
    scenario, host = args.get("scenario"), args.get("host")
    if scenario not in SCENARIOS:
        return _fail("BAD_REQUEST", f"`scenario` must be one of {', '.join(SCENARIOS)}")
    if host is not None and (not isinstance(host, str) or _ipv4(host) is None):
        return _fail("BAD_REQUEST", "`host` must be an IPv4 address of this machine")
    ip = _ipv4(host) if host is not None else None
    cfg = bridge_launcher.load_config(rt.data_dir)
    port = cfg["port"]
    new = {"port": port}
    out: dict = {"scenario": scenario, "port": port}
    if scenario == "same-pc":
        if ip is not None and not ip.is_loopback:
            return _fail("BAD_REQUEST", "same-pc listens on 127.0.0.1 only")
        new["host"] = "127.0.0.1"
    elif scenario == "tailscale":
        if ip is None:
            found = rt.tailscale_addresses()
            if not found:
                return _fail("NOT_FOUND", "no Tailscale address on this machine: is Tailscale up? "
                                          "Or pass `host`.")
            ip = ipaddress.ip_address(found[0])
        if ip not in TAILNET or not rt.is_local_address(str(ip)):
            return _fail("BAD_REQUEST", f"{ip} is not a Tailscale address of this machine")
        new["host"] = str(ip)
    elif scenario == "lan":
        if ip is None:
            return _fail("BAD_REQUEST", "pass `host`: this machine's address on the home network")
        if not ip.is_private or ip.is_loopback or ip.is_link_local or ip in TAILNET \
                or not rt.is_local_address(str(ip)):
            return _fail("BAD_REQUEST", f"{ip} is not a home-network address of this machine")
        new["host"] = str(ip)
        out["warning"] = LAN_WARNING
    else:  # docker: listen on every address inside the container, publish on one address only
        if not rt.in_container():
            return _fail("BAD_REQUEST", "Hermes does not run in a container here, so the docker "
                                        "scenario would listen on every address of this machine; "
                                        "use same-pc, tailscale or lan")
        published = ip or ipaddress.ip_address("127.0.0.1")
        if not (published.is_loopback or published in TAILNET or
                (published.is_private and not published.is_link_local)):
            return _fail("BAD_REQUEST", f"{published} is a public address: publish the port on "
                                        "127.0.0.1 or the host's Tailscale address only")
        new.update(host="0.0.0.0", advertise=str(published))
        out["ports"] = f'ports: ["{published}:{port}:{port}"]'
        out["note"] = ("Add this line to the Hermes service in docker-compose and recreate the "
                       "container. Never publish the port as 0.0.0.0.")
    bridge_launcher.save_config(rt.data_dir, new)
    try:
        rt.restart()
    except (bridge_launcher.BridgeStartError, OSError) as e:
        return _fail("NO_BRIDGE", f"config saved, but the bridge did not start: {e}")
    backend = rt.compat.terminal_backend()
    out.update(host=new["host"], url=_public_url(new), terminalBackend=backend,
               isolation=_isolation(backend), chatApps=chat_apps(rt),
               next="call chrome_pair and give the user the url and code")
    return _out(out)


_TAB = {"tabId": {"type": "integer", "description": "Tab id from chrome_tabs or chrome_open. "
                                                    "Omit for the active tab."}}


def _schema(name, description, props=None, required=()):
    return {"name": name, "description": description,
            "parameters": {"type": "object", "properties": props or {}, "required": list(required)}}


SCHEMAS = {
    "chrome_status": _schema(
        "chrome_status", "Bridge and extension state: connected, paired, and the user's rules "
                         "(ask mode, site mode, blocked hosts). Call it first."),
    "chrome_tabs": _schema("chrome_tabs", "List the open tabs (tabId, url, title, active, hermes = "
                                          "opened by you). Hidden sites show only the domain."),
    "chrome_open": _schema("chrome_open", "Open a URL in a new tab of the blue 'Hermes' group and wait "
                                          "for it to load. Returns tabId.",
                           {"url": {"type": "string"}, "active": {"type": "boolean"}}, ["url"]),
    "chrome_close": _schema("chrome_close", "Close a tab you opened.",
                            {"tabId": {"type": "integer"}}, ["tabId"]),
    "chrome_navigate": _schema("chrome_navigate", "Go to a URL in a tab, or back/forward/reload.",
                               {**_TAB, "url": {"type": "string"},
                                "action": {"type": "string", "enum": ["back", "forward", "reload"]}}),
    "chrome_read": _schema("chrome_read", "Read a page: text (default), html, or ax (accessibility "
                                          "tree, good for finding buttons and fields).",
                           {**_TAB, "format": {"type": "string", "enum": ["text", "html", "ax"]},
                            "selector": {"type": "string", "description": "CSS selector to read only part"},
                            "maxChars": {"type": "integer", "minimum": 0}}),
    "chrome_click": _schema("chrome_click", "Click an element (CSS selector) or viewport x,y.",
                            {**_TAB, "selector": {"type": "string"}, "x": {"type": "number"},
                             "y": {"type": "number"},
                             "button": {"type": "string", "enum": ["left", "middle", "right"]},
                             "clickCount": {"type": "integer", "minimum": 1}}),
    "chrome_type": _schema("chrome_type", "Type text into the focused element or into `selector`.",
                           {**_TAB, "text": {"type": "string"}, "selector": {"type": "string"},
                            "clear": {"type": "boolean"}, "submit": {"type": "boolean"}}, ["text"]),
    "chrome_screenshot": _schema("chrome_screenshot", "Screenshot of the visible part of a tab, saved "
                                                      "to a file; returns its path (CSS pixels, same "
                                                      "space as chrome_click x,y).",
                                 {**_TAB, "format": {"type": "string", "enum": ["png", "jpeg"]},
                                  "quality": {"type": "integer", "minimum": 0, "maximum": 100},
                                  "activate": {"type": "boolean"}}),
    "chrome_wait": _schema("chrome_wait", "Wait until all given conditions hold: selector exists "
                                          "(visible), text on the page, URL contains.",
                           {**_TAB, "selector": {"type": "string"}, "visible": {"type": "boolean"},
                            "text": {"type": "string"}, "urlIncludes": {"type": "string"},
                            "timeoutMs": {"type": "integer", "minimum": 0}}),
    "chrome_request_access": _schema(
        "chrome_request_access", "Ask the user, on an approval card, to let you use these sites in "
                                 "their Chrome for this conversation. Call it once per task, when a "
                                 "command returns APPROVAL_REQUIRED, with a concrete plan. If the "
                                 "user turned on \"approve in Chrome\", the request shows in Chrome "
                                 "instead: tell the user to answer it there (it waits up to 5 min).",
        {"sites": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 5,
                   "description": "Host names only, e.g. mail.example.com"},
         "plan": {"type": "string", "description": "What you will open, read, click and type"}},
        ["sites", "plan"]),
    "chrome_block_site": _schema("chrome_block_site", "Add a host to the user's block list (for "
                                                      "example when the user asks). Cannot unblock.",
                                 {"host": {"type": "string"}}, ["host"]),
    "chrome_pair": _schema("chrome_pair", "Make a one-time pairing code (10 min) and the bridge "
                                          "address for the user to type into the extension popup."),
    "chrome_setup": _schema("chrome_setup", "Choose where the bridge listens and restart it: same-pc "
                                            "(127.0.0.1), tailscale, lan, or docker (Hermes in a "
                                            "container). Only during setup, with the user.",
                            {"scenario": {"type": "string", "enum": list(SCENARIOS)},
                             "host": {"type": "string", "description": "IPv4 address (tailscale/lan; "
                                                                       "for docker, where the port is "
                                                                       "published)"}},
                            ["scenario"]),
}

HANDLERS = {
    "chrome_status": chrome_status,
    "chrome_tabs": _browser("tabs.list", ()),
    "chrome_open": _browser("tabs.open", ("url", "active")),
    "chrome_close": _browser("tabs.close", ("tabId",)),
    "chrome_navigate": _browser("page.navigate", ("tabId", "url", "action")),
    "chrome_read": _browser("page.read", ("tabId", "format", "selector", "maxChars")),
    "chrome_click": _browser("page.click", ("tabId", "selector", "x", "y", "button", "clickCount")),
    "chrome_type": _browser("page.type", ("tabId", "text", "selector", "clear", "submit")),
    "chrome_screenshot": chrome_screenshot,
    "chrome_wait": _browser("page.wait", ("tabId", "selector", "visible", "text", "urlIncludes",
                                          "timeoutMs")),
    "chrome_request_access": chrome_request_access,
    "chrome_block_site": chrome_block_site,
    "chrome_pair": chrome_pair,
    "chrome_setup": chrome_setup,
}


# ---- system prompt section --------------------------------------------------------------------

ASK_TEXT = {"always": "every task needs the user's approval (chrome_request_access), reading included",
            "actions": "reading is free; clicking, typing, navigating and opening tabs need approval",
            "never": "no approval needed"}


def prompt_section(rt: Runtime, info=None) -> str:
    """At most 600 characters: what the agent should know before trying the chrome_* tools."""
    head = f"Chrome Bridge: the user's own Chrome. Load skill {SKILL} before using chrome_* tools."
    env = rt.call("status", timeout=1.5)
    st = env.get("result") if env.get("ok") is True else None
    if not isinstance(st, dict):
        return f"{head} Chrome not connected (bridge not running or not set up)."[:PROMPT_MAX]
    if not st.get("paired"):
        return f"{head} Chrome is not paired yet; the skill explains setup."[:PROMPT_MAX]
    if not st.get("connected"):
        return f"{head} Paired, but Chrome not connected now (extension off or PC away)."[:PROMPT_MAX]
    pol = rt.call("policy.status", timeout=1.5)
    rules = pol.get("result") if pol.get("ok") is True else None
    if not isinstance(rules, dict):
        return f"{head} Chrome connected; rules unavailable."[:PROMPT_MAX]
    ask_mode = rules.get("askMode")
    parts = [head, f"Ask mode: {ask_mode} ({ASK_TEXT.get(ask_mode, 'unknown')}).",
             f"Site mode: {rules.get('siteMode')}.",
             f"Approve in browser: {'on (the user answers in Chrome, not on a card)' if rules.get('browserApproval') else 'off'}.",
             "The extension enforces all rules; never work around BLOCKED_SITE."]
    asks = [a for a in rules.get("ask") or [] if isinstance(a, str)]
    if asks:
        parts.append("Ask every time: " + ", ".join(asks[:5]) + ".")
    text = " ".join(parts)
    blocked = [b for b in rules.get("blocked") or [] if isinstance(b, str)][:20]
    total = len(rules.get("blocked") or [])
    for n in range(len(blocked), -1, -1):
        more = f" (+{total - n} more)" if total > n else ""
        line = f" Blocked: {', '.join(blocked[:n])}{more}." if total else ""
        if len(text) + len(line) <= PROMPT_MAX:
            return text + line
    return text[:PROMPT_MAX]
