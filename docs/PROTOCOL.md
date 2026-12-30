# Protocol (version 2)

How the extension, the bridge and the Hermes plugin talk to each other. Version 1 is gone: there is
no compatibility mode, and a bridge and an extension with different versions refuse each other
(`protocol mismatch` in the popup). Update both.

```
Hermes plugin (chrome_* tools)  --control socket-->  bridge  <==WebSocket==  extension (Chrome)
                                 JSON lines, unix     (hermes-chrome serve)   the extension dials out
```

- The **bridge** (`plugin/hermes_chrome/`, Python standard library only) listens on one WebSocket
  address (default `127.0.0.1:18765`) and on a unix control socket (mode 0600). It authenticates the
  extension and relays; it decides nothing about sites or approvals.
- The **extension** enforces the site rules and the per-conversation grants. Nothing the bridge can
  send removes a block or turns a rule off.
- The **plugin** starts one bridge per Hermes home, keeps the token in a file (`--token-file`, 0600)
  and talks to the bridge over the control socket.

## Control socket (plugin or `hermes-chrome` CLI to bridge)

One request per connection, one JSON object per line, one JSON object back.

```json
{"cmd": "page.read", "session": "chat-1234", "args": {"tabId": 7}, "timeout": 30}
```

| field | meaning |
|---|---|
| `cmd` | command name (below) |
| `args` | optional object |
| `timeout` | optional, seconds. Default 30 s; `page.wait` uses its own `timeoutMs` + 5 s |
| `session` | the id of the Hermes **conversation** the command belongs to. **Required for every browser command** (`tabs.*`, `page.*`); the bridge answers `BAD_REQUEST` without it. Scheduled runs are sent as `cron-<id>`. Up to 200 characters. |

The answer is an envelope: `{"ok": true, "result": {...}}` or
`{"ok": false, "error": {"code": "...", "message": "..."}}`.

Commands the bridge or extension handle themselves (no `session` needed):

| `cmd` | args | result |
|---|---|---|
| `status` | none | `{connected, client, since, protocol, paired, pairing, pid}` |
| `pair.start` | none | `{code, expiresAt}`: arms a fresh one-time code and replaces any earlier one |
| `grant` | `session`, `sites` (hosts), `scope` (`task` or `session`) | `{until}` (ms since epoch). Refused with `BROWSER_APPROVAL_ON` when "Approve in Chrome" is on |
| `policy.block` | `host` | `{added}`: adds a block entry. This is the only change to the rules the protocol allows |
| `policy.status` | none | rules summary (`askMode`, `siteMode`, `browserApproval`, `allowUnattended`, `blocked`, `ask`) and the live `grants` |
| `approval.ask` | `session`, `sites`, `plan` | waits (5 minutes at most) for the person to answer in the extension's own window; `{granted: "task" or "session", until}` or `DENIED` |

## Pairing (protocol 2)

A pairing code is 12 symbols of Crockford base32, shown as `XXXX-XXXX-XXXX` (60 bits). It is
single use, valid for 10 minutes, and five wrong tries invalidate it. The extension accepts lower
case, spaces and a missing hyphen; `I` and `L` read as `1`, `O` as `0`. The code never crosses the
wire: it is the key of an HMAC-SHA256 challenge, and both sides derive the long-lived token from it.

1. Bridge to extension: `{"type": "hello", "protocol": 2, "nonce": n1, "pairing": true}` (`pairing`
   only while a code is armed).
2. Extension: `{"type": "pair", "nonce": n2, "mac": HMAC(code, "pair-ext|n1|n2"), "client": {...}}`.
3. Bridge, on success: `{"type": "pair_ok", "mac": HMAC(code, "pair-srv|n2|n1")}`. Both sides then
   compute `token = HMAC(code, "token|n1|n2")`; the bridge stores it (the plugin passes
   `--token-file`) and the code is spent.
4. Bridge, on failure: `{"type": "pair_error", "reason": "bad_code" | "expired" | "locked"}` and the
   connection closes (code 4401) after a one-second delay. The extension does not retry a refused
   code.

## Authentication of later connections

1. `hello` as above.
2. Extension: `{"type": "auth", "nonce": n2, "mac": HMAC(token, "ext|n1|n2"), "client": {...}}`.
3. Bridge: `{"type": "auth_ok", "mac": HMAC(token, "srv|n2|n1")}`; the extension checks it, so the
   extension also knows it is talking to the real bridge. Otherwise `auth_error` and close 4401.

The extension pings every 20 seconds (`{"type": "ping"}`, answered with `{"type": "pong"}`); the
bridge drops a session that is silent for 60 seconds. One extension session at a time: a new one
replaces the old (close code 4000). The token survives a bridge restart (`--token-file`), so after
the bridge or Hermes restarts the extension reconnects on its own, with no new pairing.

## Messages after authentication

Bridge to extension (each carries an `id` the answer repeats):

```json
{"type": "request", "id": "r7", "cmd": "page.read", "args": {"tabId": 7}, "session": "chat-1234"}
{"type": "grant", "id": "r8", "session": "chat-1234", "sites": ["example.com"], "scope": "task"}
{"type": "policy.block", "id": "r9", "host": "bank.example"}
{"type": "policy.status", "id": "r10"}
{"type": "approval.ask", "id": "r11", "session": "chat-1234", "sites": ["example.com"], "plan": "..."}
```

Extension to bridge: `{"type": "response", "id": "r7", "ok": true, "result": {...}}` or
`{"type": "response", "id": "r7", "ok": false, "error": {"code": "...", "message": "..."}}`.

## Browser commands

| command | args | result |
|---|---|---|
| `tabs.list` | none | `{tabs: [{tabId, windowId, url, title, active, hermes}]}`. Tabs the conversation may not see are reduced to their origin (`url` becomes `scheme://host/`, the title is replaced) and carry `blocked: true` (blocked site) or `approvalRequired: true` plus `site` (no grant yet) |
| `tabs.open` | `url`, `active` | `{tabId, url}` (opened in the blue "Hermes" tab group). If it landed on a site the conversation may not use (a redirect), the answer is still ok but `url` is only the origin, there is no `title`, and `blocked: true` is set |
| `tabs.close` | `tabId` | `{closed: true}` |
| `page.navigate` | `tabId`, `url` or `action` (`back`, `forward`, `reload`) | `{tabId, url, title}`; same redirect rule as `tabs.open` (origin-only `url`, no `title`, `blocked: true`) |
| `page.read` | `tabId`, `format` (`text`, `html`, `ax`), `selector`, `maxChars` | `{tabId, url, title, format, content, truncated}` |
| `page.click` | `tabId`, `selector` or `x`,`y`, `button`, `clickCount` | `{x, y}` |
| `page.type` | `tabId`, `text`, `selector`, `clear`, `submit` | `{typed}` |
| `page.screenshot` | `tabId`, `format` (`png`, `jpeg`), `quality`, `activate` | `{mime, data (base64), width, height}` in CSS pixels |
| `page.wait` | `tabId`, `selector`, `visible`, `text`, `urlIncludes`, `timeoutMs` | `{matched, elapsedMs}` |

`tabId` is optional where a tab is the target; the active tab is used then.

## Rules, grants and who decides

The extension checks every command against, in this order:

1. **Fixed locks** (nothing turns them off): anything that is not http(s), the Chrome Web Store and
   loopback or "any address" IP literals are `BLOCKED_SITE`. `about:blank` is allowed.
2. **Site rules** (set only on the settings page, except that `policy.block` can add a block):
   a blocked host is `BLOCKED_SITE`; in allowlist mode an unlisted host is too.
3. **Grants**, per conversation: unless "Ask before Hermes uses a site" is `Never` (or `Only for
   actions` and the command only reads), the conversation needs a live grant that names the site.
   Without one the answer is `APPROVAL_REQUIRED` with the host, as
   `approval required: {"site": "example.com"}`.
   - `task` ("only this time"): ends 20 minutes after the last use, 4 hours after it was given at
     the latest.
   - `session` ("this session"): ends 24 hours after it was given.
   - A grant covers only the sites listed in it, their subdomains, and only the conversation it was
     given to. Sites marked "Ask every time" accept only a `task` grant that names that exact host.
   - Each site must be a host name of two labels or more, without `*`, port, scheme or path; an IP
     address must be a full IPv4 address; and a two-label host made of a generic label under a
     two-letter country code (`com.br`, `co.uk`, `gov.br`) is a public suffix and refused. `grant`
     and `approval.ask` answer `BAD_REQUEST` for any other value (`extension/lib/hosts.js`).
   - Grants live in `chrome.storage.session`: they survive the extension's service worker
     restarting, not the browser restarting.
4. After a content command (`page.read`, `page.screenshot`, `page.wait`) runs, the tab is checked
   again. If it ended up on a site the conversation may not use (a redirect, a link), the result is
   dropped and the answer is `APPROVAL_REQUIRED` or `BLOCKED_SITE` for that site.
   `page.navigate` with `back` or `forward` checks the URL of the history entry before loading it.

A session id that starts with `cron-` is a scheduled task. It is `DISABLED` unless "Allow in
scheduled tasks" is on, and then it can only be given "only this time" grants: a `grant` with
`scope: "session"` for it is `BAD_REQUEST`.

## Error codes

| code | meaning |
|---|---|
| `BAD_REQUEST` | missing or malformed argument (including a missing `session`) |
| `UNKNOWN_COMMAND` | the extension does not know the command |
| `NO_EXTENSION` | no extension is connected to the bridge (Chrome closed, extension off, not paired) |
| `TIMEOUT` | no answer in time, or a navigation or wait condition did not finish. A navigation may still complete |
| `TAB_NOT_FOUND` | no tab with that id |
| `ELEMENT_NOT_FOUND` | the selector matches nothing, or the element is not visible or focusable |
| `PAUSED` | the user pressed Stop or Pause (or cancelled Chrome's debugging bar); only they can resume |
| `BLOCKED_SITE` | the site is blocked by the rules or a fixed lock. It cannot be approved |
| `APPROVAL_REQUIRED` | the conversation has no grant for this site; ask the user (`chrome_request_access`). The message names the host |
| `DISABLED` | a scheduled task, and "Allow in scheduled tasks" is off; or "Approve in Chrome" is asked while it is off |
| `DENIED` | the user denied the request in the extension's approval window, closed it, or did not answer in 5 minutes |
| `BUSY` | too many approval requests are already waiting in Chrome (3) |
| `BROWSER_APPROVAL_ON` | "Approve in Chrome" is on, so access can only be given in the extension's own window (`approval.ask`), never by a `grant` message |
| `CDP_ERROR` | Chrome's debugger refused: another debugger is attached to the tab, a screenshot of a hidden tab, navigation failed |
| `INTERNAL` | unexpected error in the extension |

The bridge itself can also answer `BAD_REQUEST`, `NO_EXTENSION` and `TIMEOUT`.

## Running the bridge by hand

The plugin does this for you. For debugging:

```
python3 -m hermes_chrome serve --host 127.0.0.1 --port 18765 --control /path/to/bridge.sock --token-file /path/to/token
python3 -m hermes_chrome pair   --control /path/to/bridge.sock
python3 -m hermes_chrome status --control /path/to/bridge.sock
python3 -m hermes_chrome call page.read --session debug-1 --args '{"tabId": 7}' --control /path/to/bridge.sock
```

`serve` refuses `0.0.0.0` and `::` unless `--allow-any-address` is given; that is for a container
whose published port is limited to one address. Until a token has been saved (nothing at the token
file yet) the bridge accepts only pairing. Run these from the `plugin/` directory, or put it on
`PYTHONPATH`.
