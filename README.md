# Chrome Bridge for Hermes Agent

**Unofficial — not affiliated with Nous Research.**

Let your Hermes Agent use your own Chrome, with the
accounts you are already signed in to. You ask from your phone (Telegram, the app, the web) or from
the terminal; Hermes shows an approval card in that same chat; you answer **Only this time** or
**This session**; and then it opens, reads, clicks and types in your tabs.

Português: [README.pt-BR.md](README.pt-BR.md)

```
Hermes + this plugin                                      your computer
  chrome_* tools --> bridge  <======== WebSocket =======  Chrome extension
  approval card in your chat                              (the extension dials out;
                                                           nothing on your computer listens
                                                           on the network)
```

It has two parts:

- a **Chrome extension** (this repository's `extension/`), which holds your rules and enforces
  them, and
- a **Hermes plugin** (`plugin/`), which gives Hermes the `chrome_*` tools, runs the bridge and asks
  for your approval.

Hermes can only **tighten** the rules (add a site to the block list). Loosening them, or turning
approvals off, can only be done by you, on the extension's settings page. See [SECURITY.md](SECURITY.md)
for what that does and does not protect against.

## Install

Three steps. You need Hermes Agent with plugin support, and Chrome 116 or newer.

1. **Install the extension.** Download `chrome-bridge-for-hermes-extension-<version>.zip` from the
   [latest release](https://github.com/madkey77/chrome-bridge-for-hermes/releases/latest) and unzip it
   somewhere it can stay (Chrome reads the files from that folder; do not delete it). Open
   `chrome://extensions`, turn on **Developer mode**, click **Load unpacked** and choose the unzipped
   folder. Pin the extension if you like.
2. **Install the plugin.** On the machine where Hermes runs:

   ```
   hermes plugins install madkey77/chrome-bridge-for-hermes#plugin
   ```

   Then enable it the way Hermes tells you (`hermes plugins`), and restart Hermes.
3. **Ask Hermes to set up Chrome.** In any chat: *"set up my Chrome"*. Hermes asks where Chrome is
   (below), starts the bridge and shows a pairing address and a one-time code. Type both into the
   extension's popup. Hermes then runs a small test on `example.com` so you see the approval card, the
   notice on the page and the badge.

The extension starts **off** and unpaired: nothing can reach your browser until you pair it.

### Where is Chrome?

Hermes asks, and you pick one of three setups.

| Setup | Use it when | The bridge listens on |
|---|---|---|
| **Same computer** (default) | Chrome and Hermes run on one computer | `127.0.0.1` |
| **Another computer, or away from home** | Chrome is on another machine | the Hermes machine's **Tailscale** address (`100.x.y.z`). Recommended: it is encrypted end to end. A plain home-network address works too, with a warning: pairing and login work, but page content travels unencrypted on the home network, and someone who records the pairing could, with real effort, work out the key offline (see [SECURITY.md](SECURITY.md)) |
| **Hermes in Docker** | Hermes runs in a container | inside the container on every address; you publish the port on the host **only** on `127.0.0.1` or the host's Tailscale address, with the `ports:` line Hermes gives you. Never publish it as `0.0.0.0` |

Port forwarding on your router is not supported, and the bridge refuses to listen on `0.0.0.0` or
`::` unless it is started with `--allow-any-address`. Only the Docker setup passes that flag, and it first checks that Hermes really runs in a container.

## What you see

- **The approval card**, in the channel you are chatting on. It names the sites and what Hermes plans
  to do. *Only this time* lasts for the task (it lapses after 20 minutes without use, 4 hours at
  most). *This session* lasts for the conversation, 24 hours at most. *Always* works like *This
  session*. *Deny* says no.
- **A notice on the page** (*Hermes is using this tab*, with a **Stop** button) while Hermes works in
  a tab, and Chrome's own "is debugging this browser" bar.
- **A badge** on the extension icon: connected, error or off.
- **The popup**: on/off switch, **Pause** and **Resume**, how many conversations have access, the last
  actions, and **New version X** when a release is out.

Hermes opens its own tabs in a blue **Hermes** tab group. Pause, the Stop button, and cancelling
Chrome's debugging bar all stop everything at once.

## Rules, and where to change them

All rules live in the extension (open **Settings** in the popup). Hermes cannot open that page and
cannot weaken the rules.

| Setting | Options (default first) |
|---|---|
| **Ask before Hermes uses a site** | **Always**: each task or conversation asks first, reading included. **Only for actions**: reading is free; clicking, typing, navigating and opening tabs ask. **Never** (asks you to confirm): allowed sites need no approval |
| **Which sites Hermes can use** | **All except blocked**: everything, except the block list. **Only allowed sites**: only the sites you list |
| **Site rules** | Per site: **Allowed**, **Ask every time** (every task asks, "this session" is not offered) or **Blocked**. A rule covers subdomains; `host:port` limits it to a port |
| **Approve in Chrome** | Off. On: access is given only by a click in a window the extension opens, never from the Hermes chat. No card is shown in the chat, and nothing shows there while the request waits (up to about 5 minutes): you must be at the computer to answer |
| **Allow in scheduled tasks** | Off. Scheduled tasks have nobody to ask, so they are refused. On: **every** case with nobody to answer a card gets access without one, "only this time": scheduled tasks, but also chats in YOLO, `approvals.mode: off`, one-shot `chat -q` runs, and webhook or API turns |
| **Check for new versions** | On: once a day the extension asks GitHub for the latest release and tells you in the popup. Nothing is installed by itself |

Out of the box, the web versions of the chat apps Hermes can send its approval cards to are blocked
(Telegram Web, WhatsApp Web, `discord.com`, `app.slack.com`, Teams, `chat.google.com`,
`app.element.io` and Google Messages), so that Hermes can never press **Approve** on its own card in
your browser; so are your own computer's addresses (`localhost`, `127.0.0.1`, `[::1]`), and
`accounts.google.com` is *Ask every time*. During setup Hermes looks at which chat apps it is set up
with, asks which one you answer its cards in, and blocks that app's web address (for a self-hosted
one, such as Mattermost, it asks you for the address), plus the address of your Hermes web app.
If you use one of these sites yourself and want Hermes there, unblock it on the settings page, but
never the one where you answer Hermes' cards.

**Gmail is not blocked**, but Google Chat lives inside it: if you answer Hermes in Google Chat or by
email in Gmail, a grant for `mail.google.com` lets Hermes reach those cards. Mark `mail.google.com`
*Ask every time* (or block it).

A grant covers each site in the request with its subdomains (`github.com` also covers
`gist.github.com`), and the card says so. A grant for a whole domain ending such as `com.br` or
`co.uk` is refused.

Fixed locks that no setting turns off: anything that is not `http` or `https` (`chrome://`,
`file://`, `chrome-extension://`...), the Chrome Web Store, and loopback or "any address" IP literals.

The **Active access** list on the settings page shows which conversation has which sites and for how
long, with a **Revoke** button for each. Access never carries over to another conversation, to a
scheduled task, or to a site that was not in the request. A site Hermes reaches by a redirect in the
middle of a task, outside what you approved, is refused (`APPROVAL_REQUIRED` on the next command), and what it had read
from that page is discarded. If a page you opened or navigated to lands on such a site, Hermes gets back only the domain.

**CAPTCHAs.** By default Hermes stops and asks you to solve a CAPTCHA in Chrome. If you tell it in the
conversation that it may solve them ("you can solve captchas"), it tries, at most twice per CAPTCHA,
on sites already approved for the task, and asks you if it cannot. That permission lasts only for that
conversation, and it never uses a CAPTCHA-solving service.

## The tools

`chrome_status`, `chrome_tabs`, `chrome_open`, `chrome_close`, `chrome_navigate`, `chrome_read`,
`chrome_click`, `chrome_type`, `chrome_screenshot`, `chrome_wait`, `chrome_request_access` (the
approval card), `chrome_block_site`, `chrome_pair` and `chrome_setup` (only during setup, with your
confirmation). The plugin ships a skill, `chrome-bridge`, that tells Hermes how to use them. The wire
protocol is in [docs/PROTOCOL.md](docs/PROTOCOL.md).

## Troubleshooting

| What you see | What it means, and what to do |
|---|---|
| Popup says *Waiting for the bridge* or *Can't reach the bridge* | Hermes is not running, the address is wrong, or (another computer) the two are not on the same Tailscale network. Ask Hermes to run `chrome_status`. After a Hermes restart the extension reconnects by itself, with no new pairing |
| *That code is not right* / *expired* / *Too many wrong tries* | A code works once, for 10 minutes, and five wrong tries cancel it. Ask Hermes for a new one (`chrome_pair`). Lower case, spaces and a missing hyphen are fine |
| *Protocol mismatch* | The extension and the plugin are different versions. Update both to the same release |
| Hermes says `NO_EXTENSION` | Chrome is closed, or the extension is off or not paired. Open Chrome, switch the extension on in the popup |
| `APPROVAL_REQUIRED` | Normal: Hermes needs your approval for that site in this conversation and shows a card. A grant for one conversation never covers another |
| No card appears, and Hermes says it was refused | Nobody could answer a card (a scheduled task, a one-shot `chat -q`, a webhook, or Hermes approvals set to off or YOLO). Either run it from a chat you are in, or turn on **Allow in scheduled tasks** in the extension if you want it unattended |
| `BLOCKED_SITE` | The site is blocked by your rules or by a fixed lock. Change the rule on the settings page if you want; Hermes cannot |
| `BROWSER_APPROVAL_ON` / Hermes waits for you | **Approve in Chrome** is on: answer in the window the extension opened (or the notification). It gives up after 5 minutes. See the timeout note below |
| `PAUSED` | You pressed Stop or Pause, or cancelled Chrome's debugging bar. Press **Resume** in the popup |
| `CDP_ERROR`: *Another debugger is already attached* | DevTools is open on that tab. Close it |
| A screenshot of a hidden tab fails | Switch to the tab, or Hermes retries with `activate: true` |
| In Docker, the extension cannot connect | The container's port must be published on the host: add the `ports:` line Hermes gave you and recreate the container. With `network_mode: host` use the *same computer* or *Tailscale* setup instead |

The bridge's log is `bridge.log` in the plugin's data directory, `plugin-data/chrome-bridge/` inside
your Hermes home. Tokens and pairing codes are never written to it.

## Known limits

- **`plugins.isolation: host`.** If you run Hermes plugins in a separate host process, a **per-chat
  `/yolo`** is not visible to the plugin, so the approval card is approved automatically for that
  chat. Do not use `/yolo` together with this plugin in that setup, or turn on **Approve in Chrome**
  so the answer cannot come from Hermes. (`--yolo`, `approvals.mode: off` and one-shot runs are
  detected and refused.)
- **"Always" on the card.** Each *Always* answer adds a `plugin_rule:chrome:...` entry to
  `command_allowlist` in your Hermes configuration. It is harmless: it names one conversation and
  one set of sites plus a random value that is never used again after 24 hours, so it matches
  nothing later. To tidy up, delete those lines from `command_allowlist`.
- **Approve in Chrome and Hermes' tool timeout.** The approval window waits up to 5 minutes, so
  Hermes' per-tool timeout the `timeouts.tools.sequential_call` and `timeouts.tools.concurrent_batch` settings (the batch default of 420 s, also set by `HERMES_CONCURRENT_TOOL_TIMEOUT_S`, is fine) must stay above
  about 330 seconds, or Hermes gives up before you answer.
- **Names that point at your own computer.** The lock on your computer's addresses checks the
  address written in the URL. A name that resolves to it (`localtest.me`, `*.nip.io`, DNS rebinding)
  is not caught, so do not grant such names.
- **Pairing on a plain home network.** Without Tailscale, someone who records the pairing could,
  with real effort, work out the key offline. If you suspect that, pair again. Tailscale avoids it.
- **Accepted risks.** The extension is installed unpacked, from a folder on your disk, and Hermes
  runs as the same user as you. Anything that can write to that folder or run commands as you can
  change the extension. [SECURITY.md](SECURITY.md) says what that means and how to reduce it.

## Updating

The extension tells you in the popup when a new release exists; it never installs anything. To
update, download the new zip, replace the files in the folder you loaded, and press the reload
button on `chrome://extensions`. Update the plugin with `hermes plugins update`. Keep both on the same
release.

## Development

```
./scripts/test.sh                      # Python and JS suites, and an end-to-end run in headless Chrome
bash scripts/check-private.sh          # scans the tree for personal data
bash scripts/build-release.sh          # dist/chrome-bridge-for-hermes-extension-<version>.zip, from HEAD
```

The plugin and the bridge use only the Python standard library (3.11 or newer); the extension has no
dependencies and no build step. Notes on the Hermes plugin API this relies on are in
[docs/HERMES-PLUGIN-API-NOTES.md](docs/HERMES-PLUGIN-API-NOTES.md).

MIT-0 licensed. See [LICENSE](LICENSE). Security reports: [SECURITY.md](SECURITY.md).
