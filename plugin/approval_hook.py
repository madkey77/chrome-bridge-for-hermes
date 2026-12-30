"""The approval card for `chrome_request_access`, through Hermes' own approval gate.

`pre_tool_call` escalates the call with a `rule_key` that carries the conversation and the
sites. Hermes then asks the person (once / session / always / deny) and runs the tool handler
only on consent; the handler sends the grant to the extension. Because the conversation is in
the key, Hermes' "session" and "always" answers only cover later requests of the same
conversation for the same sites. Details and sources: docs/HERMES-PLUGIN-API-NOTES.md.

- Sites the extension marks `ask` get a fresh key per request: never answered from a cache.
- Each key ends in a random nonce kept on disk for 24 h (the cap of "this session"); a key is
  never recomputed, so losing the file only costs a new card, and a key Hermes stored for
  "always" is never used again after its 24 h.
- Nobody to answer (scheduled run, YOLO, approvals off, `chat -q` / webhook / API turns):
  refused, unless the extension has "allow in scheduled tasks" on; then there is no card and the
  grant is a `task` grant.
- The handler grants only a request the hook let through for exactly the same sites.
- The person's answer reaches the plugin through the `post_approval_response` hook; `session`
  or `always` turns the grant into a `session` grant (never for `ask` sites).
- "Approve in Chrome" (`browserApproval` in the extension): no card. The hook lets the call
  through for exactly these sites; the handler asks the extension (`approval.ask`), which shows
  its own window and makes the grant itself. Hermes' YOLO or a missing person can't answer that
  window, so only scheduled tasks are refused here (the extension refuses them too) unless
  "allow in scheduled tasks" is on.
"""
from __future__ import annotations

import json
import re
import secrets
import threading

from . import bridge_launcher

TOOL = "chrome_request_access"
MAX_SITES = 5
MAX_PLAN = 2000
ROTATE_AFTER = 24 * 3600
MAX_KEYS = 2000  # rotation records kept on disk
CHOICE_TTL = 3600
PENDING_TTL = 2 * 3600  # a card can wait for an answer this long
UNATTENDED_KEY = "unattended"
BROWSER_KEY = "browser"  # pending entry: the person answers in Chrome, the extension grants
PATTERN_PREFIX = "plugin_rule:"
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?"
_HOST_RE = re.compile(rf"^(?=.{{1,253}}$){_LABEL}(?:\.{_LABEL})+$")  # two labels or more
_IPV4_RE = re.compile(r"^(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(\.(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)){3}$")
# Generic second-level labels under a two-letter country code (com.br, co.uk, gov.br, ac.jp): a
# grant covers subdomains, so a grant for one would cover every site under it. The same list is in
# extension/lib/hosts.js, which checks it again on its own.
GENERIC_SLDS = frozenset((
    "ac", "adm", "adv", "art", "blog", "co", "com", "ed", "edu", "eng", "go", "gob", "gouv", "gov", "govt",
    "gv", "ind", "int", "jus", "leg", "lg", "ltd", "me", "med", "mil", "mp", "ne", "net", "nhs", "nom", "or",
    "org", "plc", "sch", "tur",
))


def grant_host_problem(host: str) -> str | None:
    """None if `host` (lower case, no trailing dot) may be named in a grant, else why not."""
    if not _HOST_RE.match(host):
        return ("give one host name with at least two labels, such as mail.example.com "
                "(no *, port, scheme or path)")
    labels = host.split(".")
    if labels[-1].isdigit() and not _IPV4_RE.match(host):
        return "an IP address must be a full IPv4 address"
    if len(labels) == 2 and len(labels[1]) == 2 and labels[1].isalpha() and labels[0] in GENERIC_SLDS:
        return (f"{host} is a public suffix: it would cover every site under it; name the site, "
                f"such as example.{host}")
    return None


def coverage(sites: list[str]) -> str:
    """What a grant covers, said plainly: "github.com and its subdomains, ..."."""
    return ", ".join(f"{h} and its subdomains" for h in sites)


def validate_request(args) -> tuple[list[str], str]:
    """(sorted unique hosts, plan) or ValueError with a message for the model."""
    if not isinstance(args, dict):
        raise ValueError("arguments must be an object with `sites` and `plan`")
    sites, plan = args.get("sites"), args.get("plan")
    if not isinstance(sites, list) or not 1 <= len(sites) <= MAX_SITES:
        raise ValueError(f"`sites` must be a list of 1 to {MAX_SITES} host names")
    hosts = set()
    for s in sites:
        if not isinstance(s, str):
            raise ValueError("each site must be a host name such as mail.example.com")
        h = s.strip().lower().rstrip(".")
        why = grant_host_problem(h)
        if why:
            raise ValueError(f"not a site that can be granted: {s!r}: {why}")
        hosts.add(h)
    if not isinstance(plan, str) or not plan.strip():
        raise ValueError("`plan` must say what you will open, read, click and type")
    if len(plan) > MAX_PLAN:
        raise ValueError(f"`plan` is longer than {MAX_PLAN} characters")
    return sorted(hosts), plan.strip()


def _entry_host(entry: str) -> str:
    entry = entry.strip().lower()
    if entry.startswith("["):
        return entry.split("]", 1)[0] + "]"
    return entry.split(":", 1)[0]


def is_ask(sites: list[str], rules: dict) -> bool:
    """True if any site matches an `ask` entry of the extension (the entry or a subdomain)."""
    asks = [_entry_host(a) for a in rules.get("ask") or [] if isinstance(a, str)]
    return any(s == a or s.endswith("." + a) for s in sites for a in asks if a)


class ApprovalState:
    """Rule keys, the answers seen for them, and the requests waiting for their handler."""

    def __init__(self, data_dir, clock):
        self.path = data_dir / "approvals.json"
        self.data_dir = data_dir
        self.clock = clock
        self._lock = threading.Lock()
        self._choices: dict[str, tuple[str, float]] = {}
        self._pending: dict[tuple[str, tuple[str, ...]], tuple[str, bool]] = {}

    def _load(self) -> dict:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}  # lost records only mean new keys (and new cards), never reused ones
        return raw if isinstance(raw, dict) else {}

    def rule_key(self, session: str, sites: list[str], ask: bool) -> str:
        """`chrome:<session>:<sites>#<nonce>`. The nonce is random and kept on disk for 24 h, so
        a key can never be recomputed: a lost or corrupt record gives a new key and a new card."""
        base = f"chrome:{session}:{','.join(sites)}"
        if ask:
            return f"{base}#ask-{secrets.token_hex(8)}"
        now = self.clock()
        bridge_launcher.prepare_data_dir(self.data_dir)
        with self._lock, bridge_launcher.FileLock(self.data_dir / "approvals.lock"):
            keys = self._load()
            rec = keys.get(base)
            valid = (isinstance(rec, dict) and isinstance(rec.get("nonce"), str)
                     and len(rec["nonce"]) >= 16 and isinstance(rec.get("since"), (int, float))
                     and not isinstance(rec.get("since"), bool) and 0 <= now - rec["since"] < ROTATE_AFTER)
            if not valid:
                rec = {"nonce": secrets.token_hex(8), "since": now}
                keys[base] = rec
                keys = {k: v for k, v in keys.items()  # expired records are useless: drop them
                        if isinstance(v, dict) and isinstance(v.get("since"), (int, float))
                        and now - v["since"] < ROTATE_AFTER}
                if len(keys) > MAX_KEYS:
                    for k in sorted(keys, key=lambda k: keys[k]["since"])[:len(keys) - MAX_KEYS]:
                        del keys[k]
                bridge_launcher.write_private(self.path, json.dumps(keys))
        return f"{base}#{rec['nonce']}"

    def expect(self, session: str, sites: list[str], key: str, ask: bool) -> None:
        """The hook let a request for exactly these sites through (card shown, or unattended
        use allowed); only such a request may be granted by the handler."""
        now = self.clock()
        with self._lock:
            self._pending = {k: v for k, v in self._pending.items() if now - v[2] < PENDING_TTL}
            self._pending[(session, tuple(sites))] = (key, ask, now)

    def record_choice(self, key: str, choice: str) -> None:
        now = self.clock()
        with self._lock:
            self._choices = {k: v for k, v in self._choices.items() if now - v[1] < CHOICE_TTL}
            self._choices[key] = (choice, now)

    def take(self, session: str, sites: list[str]) -> tuple[str | None, bool, str | None]:
        """(rule key, ask, the person's answer) for a request about to be granted; consumed.
        Key None: the hook never let this exact request through."""
        now = self.clock()
        with self._lock:
            key, ask, t = self._pending.pop((session, tuple(sites)), (None, False, 0))
            if key is not None and now - t >= PENDING_TTL:
                key = None
            choice = self._choices.pop(key, (None, 0))[0] if key else None
        return key, ask, choice


def _block(message: str) -> dict:
    return {"action": "block", "message": message}


def _setup_card(args) -> dict:
    """chrome_setup changes where the bridge listens: a person confirms each change."""
    args = args if isinstance(args, dict) else {}
    scenario, host = args.get("scenario"), args.get("host")
    where = f"{scenario}" + (f" ({host})" if isinstance(host, str) and host.strip() else "")
    return {"action": "approve", "rule_key": f"chrome-setup:{secrets.token_hex(6)}",
            "message": f"Hermes wants to change where the Chrome bridge listens: {where}. "
                       "The bridge restarts and Chrome reconnects."}


def pre_tool_call(tool_name, args, ctx, **ids):
    """Hermes `pre_tool_call` hook. `ctx` is the plugin's tools.Runtime."""
    if tool_name == "chrome_setup":
        if ctx.compat.approval_bypass_active() or ctx.compat.no_human_present():
            return _block("BLOCKED: chrome_setup changes where the Chrome bridge listens and needs a "
                          "person to confirm it, but nobody can answer an approval card here.")
        return _setup_card(args)
    if tool_name != TOOL:
        return None
    try:
        sites, plan = validate_request(args)
    except ValueError as e:
        return _block(f"{TOOL}: {e}")
    session = ctx.session_for(ids)
    if session is None:
        return _block(f"{TOOL}: Hermes gave no conversation id, so the access cannot be limited "
                      "to this conversation")
    env = ctx.call("policy.status", timeout=5)
    if env.get("ok") is not True or not isinstance(env.get("result"), dict):
        err = env.get("error") or {}
        return _block(f"{TOOL}: Chrome not connected ({err.get('code', 'ERROR')}). "
                      "Run chrome_status and tell the user.")
    rules = env["result"]
    if rules.get("browserApproval") is True:
        if session.startswith("cron-") and rules.get("allowUnattended") is not True:
            return _block(f"BLOCKED: {TOOL} needs a person to approve it in Chrome, but this is a "
                          "scheduled task. The extension only allows this with \"allow in scheduled "
                          "tasks\" turned on, which only the user can do. Do not retry; tell the user.")
        ctx.approvals.expect(session, sites, BROWSER_KEY, is_ask(sites, rules))
        return None
    if session.startswith("cron-"):
        why = "this is a scheduled task"
    elif ctx.compat.approval_bypass_active():
        why = "Hermes approvals are off (YOLO or approvals.mode: off), so no one would see a card"
    elif ctx.compat.no_human_present():
        why = ("no person can answer an approval card here (a one-shot `chat -q`, webhook or API "
               "turn), and Hermes might approve it by itself")
    else:
        why = None
    if why is not None:
        if rules.get("allowUnattended") is True:
            # The user allowed it in the extension; nobody is there to see a card.
            ctx.approvals.expect(session, sites, UNATTENDED_KEY, False)
            return None
        return _block(f"BLOCKED: {TOOL} needs a person to approve it, but {why}. The extension only "
                      "allows this with \"allow in scheduled tasks\" turned on, which only the user "
                      "can do in the extension popup. Do not retry; tell the user.")
    ask = is_ask(sites, rules)
    key = ctx.approvals.rule_key(session, sites, ask)
    ctx.approvals.expect(session, sites, key, ask)
    return {"action": "approve", "rule_key": key,
            "message": f"Hermes wants to use your Chrome on {coverage(sites)}.\n\nPlan:\n{plan}"}


def post_approval_response(ctx, pattern_key=None, choice=None, **_):
    """Hermes `post_approval_response` hook: remember the answer for our own keys."""
    if not isinstance(pattern_key, str) or not isinstance(choice, str):
        return None
    if pattern_key.startswith(PATTERN_PREFIX + "chrome:"):
        ctx.approvals.record_choice(pattern_key[len(PATTERN_PREFIX):], choice)
    return None
