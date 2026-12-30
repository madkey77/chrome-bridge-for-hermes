# Security

Chrome Bridge for Hermes Agent (unofficial, not affiliated with Nous Research) lets an AI agent act
in your real Chrome, with your signed-in accounts. This file says what it protects against, what it
does not, and how to report a problem.

## Reporting a vulnerability

Please report privately, not in a public issue: use **Report a vulnerability** on the repository's
**Security** tab on GitHub (private vulnerability reporting). Say what you found, how to reproduce it
and which versions it affects. If that option is not visible, open an issue that says only that you
have a security report, without details, and ask for a private channel. Do not post tokens, pairing
codes or page contents.

## What is being protected

- Your logged-in browser: reading pages, clicking, typing and navigating as you.
- The pairing token, which lets a client drive the bridge, and the pairing code that creates it.
- The rules you set (what needs approval, which sites are blocked).

## Who is trusted, and for what

| Piece | Trusted to |
|---|---|
| **The extension** | Hold the rules and grants and enforce them before every command. It is the one place the agent cannot reach: the debugger the extension uses refuses every non-web page, so the agent cannot open or drive the extension's own pages |
| **The bridge** | Authenticate the extension and relay. It decides nothing about sites or approvals |
| **The Hermes plugin** | Ask for your approval on Hermes' own card and forward the answer to the extension |
| **You** | Answer the card, and change rules on the extension's settings page |

The agent (the model, and anything that can steer it, such as a web page it reads) is **not**
trusted. It can only call the `chrome_*` tools. Through them it can add a site to the block list,
never remove one or change a setting. There is no protocol message that does.

## Threat model

1. **A web page tries to steer the agent (prompt injection).** The agent can only tighten the rules.
   The most dangerous thing a steered agent could do is approve its own Hermes card: Hermes sends
   its cards to a chat app, and if the agent can use that app's web client in Chrome, it can press
   **Approve** there, for Chrome access and for anything else Hermes asks about. So the block list
   starts with the web clients of the chat apps Hermes can send cards to (Telegram Web, WhatsApp
   Web, Discord, Slack's `app.slack.com`, Teams, Google Chat, Element's `app.element.io`, Google
   Messages) and the computer's own addresses. During setup the plugin reads which chat platforms
   Hermes is set up with, asks which one you answer cards in and blocks its web host (a
   self-hosted one, such as Mattermost, by the address you give), and the address of the Hermes web
   app. **Gmail is not blocked**, because reading mail is a main use, but Google Chat also lives
   inside `mail.google.com`: if you answer cards in Google Chat or by email in Gmail, mark
   `mail.google.com` *Ask every time* or block it, because a grant for it lets the agent reach the
   cards. A grant covers only the sites in the request (each with its subdomains, and never a
   public suffix such as `com.br` or `co.uk`, which the plugin and the extension both refuse) and
   only that conversation; a redirect to another site mid-task is refused and what was read is
   discarded, and going back or forward in a tab is checked before the page loads. Fixed locks
   (non-web URLs, the Chrome Web Store, loopback addresses) cannot be configured away.
2. **Someone else on the network tries to use or listen to the bridge.** The bridge listens on
   `127.0.0.1` unless you choose otherwise, refuses `0.0.0.0` and `::` unless `--allow-any-address` is given (only the Docker setup passes it, after checking it runs in a container), and nothing
   is exposed to the internet. Anyone who can reach the port still needs the token: the connection
   is an HMAC challenge in both directions (the extension also checks the bridge). Pairing uses a
   one-time code of 60 bits that never crosses the wire (the token is derived from it), expires in
   10 minutes and is cancelled by five wrong tries, with a one-second delay per failure. On a plain
   home network the page content travels unencrypted; use Tailscale (encrypted) for anything but the
   same computer. On such a network, see also the pairing risk under Accepted risks.
3. **Another conversation, or a scheduled task, tries to ride on an approval.** Grants are keyed to
   the conversation id Hermes gives the plugin, kept in the extension, and expire (20 minutes idle
   or 4 hours for "only this time", 24 hours for "this session"). They live in browser session
   storage: they survive the extension's worker restarting, not Chrome restarting. A scheduled task
   gets nothing unless you turned on **Allow in scheduled tasks** (which reaches further than its name: see threat 4).
4. **Nobody is there to answer.** One-shot runs, webhooks, scheduled tasks, `--yolo` and
   `approvals.mode: off` have no person to read a card, and Hermes might approve it by itself. The
   plugin refuses those (see the limitation below for one gap), **unless** you turned on **Allow in scheduled tasks** in the extension.
   That switch covers every one of these cases, not just scheduled tasks: chats in YOLO, `approvals.mode: off`,
   one-shot `chat -q` runs, and webhook or API turns all get a grant with no card and nobody looking,
   always "only this time" (20 minutes idle, 4 hours at most). Turn it on only if you accept that.
5. **An approval is forged by the agent.** In the default mode the extension trusts a grant that
   arrives from the plugin. An agent that can run commands as the same user as the plugin could talk to
   the bridge directly. It still cannot pass the fixed locks or the block list, which live in the
   extension. Turning on **Approve in Chrome** closes this, as long as the agent cannot write to the
   extension's folder or to Chrome's profile (see Accepted risks): then a grant exists only if you click
   it in a window the extension opens itself, and the bridge cannot create one at all. It does not help
   against an agent that runs as your user on the machine where Chrome runs, because that agent can
   rewrite the unpacked extension (turning the option off, or dropping the locks) or edit Chrome's stored data.

## Accepted risks

These are known and are not fixed by this project. They are why isolation, below, matters.

- **Hermes runs as the same user as you ("same user").** The plugin and the bridge keep the pairing
  token and the control socket in the plugin's data directory with permissions 0700/0600, which
  keeps other users out, not processes of the same user. If Hermes' terminal tool runs commands
  as that user, an agent (or a prompt injection steering it) can read the token and talk to the
  bridge directly. See threat 5.
- **The extension is installed unpacked.** It is loaded from a folder on your disk (Chrome Web Store
  distribution and a signed package are out of scope for now). Anything that can write to that folder
  can rewrite the extension, including its rules and its locks, and a terminal tool running as you
  can do that, also through a Windows share (`/mnt/c` from WSL). Nothing in this project can prevent
  that.

- **Names that point at this computer.** The loopback lock checks the address written in the URL
  (`127.0.0.1`, `[::1]`, `localhost` by default). A DNS name that resolves to a loopback address
  (`localtest.me`, `127.0.0.1.nip.io`, or a name whose DNS answer changes, "DNS rebinding") is not
  caught by it. If such a site is granted, or `never`/`actions` lets it through, pages served on
  this computer can be reached through it. The Hermes web server checks the `Host` header on its
  own, which covers the main self-approval case; for other local services, do not grant such names.
- **Pairing on a plain home network can be recorded.** Without Tailscale the pairing exchange
  travels unencrypted. The 60-bit code never crosses the wire, but someone who records the
  exchange can try codes offline against what they saw, with no time limit and no five-try lock,
  and, if they find the code, compute the long-lived token. That takes serious effort, but if you
  suspect someone on your network recorded a pairing, pair again (a new pairing replaces the
  token). Tailscale avoids this, which is one more reason to use it for another computer.

To reduce the first two risks, run Hermes' terminal commands somewhere that cannot reach the plugin's data
directory, the bridge port, or the extension's folder: a separate sandbox or Docker terminal backend
(not the container Hermes itself runs in), or a restricted user over SSH. During setup Hermes reads
`terminal.backend` and tells you which case you are in. **Approve in Chrome** mitigates the first risk only when Chrome runs on a machine the agent's commands cannot reach (for example Hermes on a server and Chrome on your own computer). It does nothing for the second risk, and nothing on the same computer as the agent.

## Known limitations

- **`plugins.isolation: host`.** The plugin finds out that approvals would be answered by Hermes
  itself (`--yolo`, `approvals.mode: off`, one-shot runs) through a check inside Hermes. When Hermes
  runs plugins in a separate host process, that check does not see a **per-chat `/yolo`**, so in that
  setup the approval card is auto-approved when you used `/yolo` in the chat. Avoid `/yolo` there, or
  use **Approve in Chrome**. The extension's own rules and locks still apply.
- **"Always" answers accumulate in Hermes' allowlist.** Each *Always* answer on the card makes Hermes
  add a `plugin_rule:chrome:<conversation>:<sites>#<random>` entry to `command_allowlist` in its
  configuration. The key includes the conversation and a random value kept for 24 hours and then
  replaced, so an old entry matches no future request and is harmless. You can delete those lines
  from `command_allowlist` at any time; nothing breaks. "Always" never gives more than "this
  session" does (a grant of at most 24 hours).
- **Approve in Chrome needs a long enough tool timeout.** The window waits 5 minutes. Keep Hermes'
  per-tool timeout (`timeouts.tools.sequential_call` and `timeouts.tools.concurrent_batch`; the batch default is 420 s, also set by
  `HERMES_CONCURRENT_TOOL_TIMEOUT_S`) above about 330 seconds.
- **The plugin uses a few Hermes internals** to detect "approvals off" and "nobody is there" (the
  approval gate). They are isolated in one file and fail closed: if they cannot be read, the request
  is refused.

## What the project never does

No telemetry and no calls to third parties. The only request the extension makes on its own is the
optional once-a-day check of this repository's latest release on GitHub (no cookies, nothing about
you), which you can turn off. The token is never written to logs, tool results or error messages.
The one-time pairing code is shown in the chat on purpose (Hermes gives it to you to type into the
extension) and never written to the log; it is useless once spent or after 10 minutes.
