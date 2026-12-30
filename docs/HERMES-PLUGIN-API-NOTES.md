# Hermes plugin API notes

What the Chrome Bridge plugin relies on in Hermes Agent, with the place in the Hermes source
that shows it. Paths are relative to the Hermes repository root. Line numbers are from the
revision these notes were written against (the code of the installed release and of the
source checkout were byte-identical for every file cited; the `apps/docs/` pages exist only
in the source checkout). Each answer is marked **confirmed in code** (read in the code path
that runs) or **assumption** (documented or inferred, not traced end to end).

Public API = what `hermes_cli/data/plugin_api.json` lists, what `PluginContext`
(`hermes_cli/plugins_context.py`) hands out, and the hook contracts in
`apps/docs/content/en/user-guide/features/hooks.md`. Everything else the plugin needs is
imported only in `plugin/hermes_compat.py`.

## 1. What `pre_tool_call` returns to escalate to the approval card

**Confirmed in code.**

- Shape: `{"action": "approve", "message": str, "rule_key": str}`. `message` and `rule_key`
  are optional; `{"action": "block", "message": str}` vetoes; `block` beats `approve`
  whatever the registration order; among approves the first valid one wins.
  `hermes_cli/plugins.py:1303-1355` (`_get_pre_tool_call_directive_details`), documented in
  `apps/docs/content/en/user-guide/features/hooks.md:575-585`.
- The approve directive goes to `approval.gate.request_tool_approval(tool_name, message,
  rule_key=rule_key or tool_name)`; a gate error, a denial or a timeout blocks the call (fail
  closed). `hermes_cli/plugins.py:1384-1413`.
- Card text: `message` becomes the gate's `description`, shown on the card (redacted for
  display on gateway surfaces). `approval/gate.py:1427-1430`, `approval/gate.py:1158-1170`.
- `rule_key` is honoured: the allowlist key is `plugin_rule:<rule_key>`
  (`approval/gate.py:1439-1443`). Without it Hermes derives `tool_name:<hash of message>`
  (`approval/gate.py:1428-1429`).
- Hiding "always" is **not possible** for a plugin: the gate offers session and always unless
  the decision is "one shot" (smart-deny override, manual-only class, unfinished scan), which a
  plugin cannot request. `approval/gate.py:1106-1107` (`allow_permanent = not one_shot`),
  `approval/gate.py:1164-1168` (gateway card data), `approval/gate.py:1218-1220` (CLI prompt).
  Consequence for the plugin: the conversation id goes into `rule_key`, so "always" only
  matches later requests of the same conversation, i.e. it behaves like "this session".
- The plugin escalation never uses the guardian LLM ("smart" mode): `_run_approval_gate`
  calls `_human_decision` without `smart` (`approval/gate.py:1344-1348`), and the action gate
  has no approval transport (`approval/gate.py:1017-1018`).

## 2. Does the choice (once / session / always) reach the tool handler?

**Confirmed in code: not directly.** On consent the gate returns `{"approved": True,
"message": None}` (`approval/gate.py:1119-1136`, `approval/gate.py:625-626`), and the plugin
layer turns that into "no block" (`hermes_cli/plugins.py:1410-1413`). Nothing about the
choice is passed to the handler (`tools/calls.py:316-317` lists the handler kwargs).

What does work:

- With a stable `rule_key`, `session` and `always` persist the key for the approval session
  (`approval/gate.py:506-516`, `_persist_choice`), and the next escalation with the same key is
  approved without a card (`approval/gate.py:1302-1304`, `is_approved`). This is how "this
  session" is implemented: each later `chrome_request_access` of the same conversation passes
  without a card and the plugin sends a new `task` grant.
- The choice is observable through the public `post_approval_response` hook, which carries
  `pattern_key` (= `plugin_rule:<rule_key>`) and `choice` (`once`, `session`, `always`,
  `deny`, `timeout`, `cancelled`, `notify_failed`). It fires on the CLI prompt
  (`approval/gate.py:1217-1221`) and on gateway cards (`approval/gateway_wait.py:122-127`,
  payload built at `approval/gateway_wait.py:186-193`), before the gate returns and before the
  handler runs. Hook contract: `apps/docs/content/en/user-guide/features/hooks.md:1584-1620`.
  The plugin records the choice per `pattern_key` and uses `scope='session'` for the grant when
  it saw `session` or `always` for that exact key; otherwise `scope='task'`.
- The approval session key is `HERMES_SESSION_KEY` (the chat), not the conversation id
  (`approval/context.py:183-188`). Two conversations in the same chat (after `/new`) share it;
  the conversation id inside `rule_key` keeps their approvals apart.
- The session cache has no expiry of its own, and "always" goes into the permanent allowlist,
  which is global (`approval/gate.py:482-516`). To honour the 24 h cap of "this session", the
  plugin's `rule_key` is `chrome:<conversation>:<sites>#<nonce>`: the nonce is random, kept in the
  plugin data directory for 24 h (file lock around each update) and then replaced. A key is never
  recomputed, so a lost or corrupt record only costs a new card (plugin decision, not a Hermes
  feature). "Always" answers leave one `plugin_rule:chrome:...` entry each in the user's
  `command_allowlist`; they never match again after their 24 h.

**Conclusion: "this session, per conversation" works.** No blocker for Task 6.

## 3. How the plugin gets the current conversation id

**Confirmed in code.**

- Tool handlers receive `task_id`, `session_id` and `conversation_id` as keyword arguments
  (`tools/calls.py:316-317`); the registry passes only the kwargs the handler's signature names,
  so the handler takes `**kwargs` (`tools/registry.py:1028-1031`; documented at
  `apps/docs/content/en/developer-guide/plugins/index.md:3275-3283`).
- `pre_tool_call` receives the same ids (`hermes_cli/plugins.py:1317-1322`; hook table at
  `apps/docs/content/en/user-guide/features/hooks.md:455`).
- `conversation_id` is "the conversation's first session id, which stays the same when a
  rotating compression replaces `session_id`, and which a delegated subagent shares with its
  delegator" (`apps/docs/content/en/user-guide/features/hooks.md:399`). The plugin keys grants
  on `conversation_id`, falling back to `session_id`; never `task_id`, which is often
  `"default"` and shared by every context without a session (no id: the plugin refuses).
- `register_session_env` is not useful here: it only sets environment variables for local
  terminal subprocesses (`hermes_cli/plugins_context.py:852-855`,
  `apps/docs/content/en/developer-guide/plugins/index.md:2148-2170`).

### Scheduled (cron) runs vs interactive conversations

**Confirmed in code.**

- The scheduler names a cron run's session `cron_<job id>_<YYYYmmdd_HHMMSS>` (underscore), or
  uses the session id of the gateway admission when the job runs inside the gateway
  (`cron/scheduler.py:2439-2440`); that id comes from `local_session_id(...)` and has no cron
  prefix (`gateway/session_cron.py:124`). Compression can also move the run to a new session id
  (`cron/scheduler.py:2027-2043`). Interactive sessions have no fixed prefix. So the id alone is
  not a reliable signal.
- The public signal is `ctx.current_cron_execution()`, non-`None` inside a scheduled run, from
  hooks and tool handlers (`hermes_cli/plugins_context.py:225-228`,
  `cron/execution_identity.py:67-69`; documented at
  `apps/docs/content/en/developer-guide/plugins/index.md:2558-2580`). Subagents spawned with
  `delegate_task` inside a run get `None` (same doc, line 2571).
- The approval layer itself detects cron through the session env `HERMES_CRON_SESSION`
  (`approval/context.py:220-222`), read with `gateway.session_context.get_session_env`, which
  `plugin_api.json` lists for platform plugins only. The plugin reads it in
  `plugin/hermes_compat.py` as a second signal (it also covers delegated children:
  **assumption**, not traced).
- The plugin therefore sends `cron-<conversation id>` to the extension when any of these is
  true: `ctx.current_cron_execution()` is not `None`, `HERMES_CRON_SESSION` is set, or the id
  starts with `cron_`. An interactive id never carries the `cron-` prefix (an id that happened
  to start with `cron-` is sent as `chat-<id>`).

## 4. YOLO / `approvals.mode: off`

**Confirmed in code: the escalation is approved without a card.** `_run_approval_gate`
returns approved first thing when YOLO is active or the mode is `off`
(`approval/gate.py:1300-1301`). YOLO covers `--yolo`, the per-session gateway `/yolo` and the
one-shot `hermes -z` turn (`approval/gate.py:400-406`, `gateway/session_finite.py:54-57`).

There is no public way to detect it. The plugin isolates the internal check in
`plugin/hermes_compat.py`: `approval.gate.is_approval_bypass_active()`
(`approval/gate.py:611-620`: `--yolo`, session `/yolo`, mode `off`) plus
`gateway.session_finite.unattended_turn()` (`hermes -z`). When either is true, or the check
cannot be imported (fail closed), `chrome_request_access` is refused unless "allow in
scheduled tasks" is on in the extension.

Other contexts where nobody can answer (cron, `chat -q`, webhook/API platforms) resolve in the
gate from `approvals.cron_mode` / `single_query_mode` / `unattended_mode`
(`approval/gate.py:1306-1342`). Their default is deny, but a user who sets one of them to
`approve` gets the card auto-approved with nobody looking. The gate decides whether a person can
answer with `_presence()` (`approval/gate.py:1238-1271`): no interactive CLI, no gateway
approval context and no ask bridge (it already clears all three for `chat -q`, cron and
unattended turns, and clears the ask bridge for webhook/API turns without an approver). The
plugin calls the same `approval.gate._presence()` from `plugin/hermes_compat.py`
(`no_human_present()`; not public, fails closed: if it cannot be imported, nobody is assumed to
be there). When nobody can answer, or the run is scheduled, `chrome_request_access` and
`chrome_setup` are refused before any card, unless "allow in scheduled tasks" is on in the
extension (then `chrome_request_access` gets a `task` grant without a card; `chrome_setup` stays
refused). The extension refuses `cron-` sessions on its own as well.

Limitation (**assumption**, from `apps/docs/content/en/user-guide/features/plugins.md:904-948`
and `hermes_cli/plugin_host_child.py:91-124`): under `plugins.isolation: host` the plugin runs
in a separate process. `ctx.*` calls are proxied to Hermes, but the compat check runs in the
plugin host, which does not see a per-session `/yolo`. In that setup a session `/yolo` is not
detected.

## 5. Plugin data directory

**Confirmed in code.** `plugins.plugin_storage.plugin_data_dir(name)` returns (and creates)
`<hermes home>/plugin-data/<name>/` and follows the active profile
(`plugins/plugin_storage.py:27-34`). It is created with `Path.mkdir`'s default mode, i.e. 0777
minus the umask (`hermes_dir_acl.py:422-436`, via `hermes_constants.py:616-644`), so usually
0755. The plugin chmods it to 0700 itself and writes the token file 0600. It survives
`hermes plugins update/remove` (`apps/docs/content/en/developer-guide/plugins/index.md:1387-1412`).
It raises `FileNotFoundError` when the active named profile was deleted.

## 6. Manifest and install from a subdirectory

**Confirmed in code** for the install source; **assumption** for the absence of tier gates
(no gate found, see below).

- `hermes plugins install madkey77/chrome-bridge-for-hermes#plugin` is parsed as the GitHub repo
  plus subdirectory `plugin` (`hermes_cli/plugins_cmd.py:342-348`; `owner/repo/plugin` works
  too). The subdirectory must stay inside the clone; links that escape it are refused
  (`hermes_cli/plugins_cmd.py:353-368`).
- `plugin.yaml` (v1) fields: `name`, `version`, `description`, `provides_tools`,
  `provides_hooks`, optional `author`, `requires_env`, `capabilities`; v2 adds
  `manifest_version`, `license`, `homepage`, `tags` and more. Unknown fields only warn.
  `apps/docs/content/en/developer-guide/plugins/index.md:527-560`, `:807-858`. The validator
  checks that `provides_tools` matches what `register()` registers (same doc, line 546).
- `register_skill(name, path)` registers a read-only skill as `<plugin name>:<name>`
  (`hermes_cli/plugins_content.py:32-66`). The code says it is listed in `<available_skills>`
  while the plugin is enabled (`hermes_cli/plugins_content.py:36-38`); the docs say it is not
  (`apps/docs/content/en/developer-guide/plugins/index.md:1465`). The prompt section names the
  skill explicitly, so either way the agent can find it.
- `register_system_prompt_section(id, callable)`: id of lowercase letters, digits, `.`, `_`,
  `-`; position `after_memory`; at most 4000 characters; the callable gets a read-only session
  mapping and its text is frozen into each new session's prompt; a raising callable is skipped
  (`hermes_cli/plugins_context.py:871-896`, `hermes_cli/plugins_dispatch.py:126-128`,
  `hermes_cli/plugins_dispatch.py:738-790`).
- Neither function checks a trust tier; tiers (`official`, `verified`, `community`) belong to
  the catalog (`hermes_cli/plugin_catalog.py:35`). A plugin installed straight from GitHub is
  not in the catalog. Skills shipped with a plugin are security-scanned at install with trust
  level `community` (`hermes_cli/plugins_install_scan.py:547`).

## 7. Terminal backend (for the isolation line of the setup)

**Confirmed in code.** The config key is `terminal.backend`, default `local`
(`hermes_cli/config_defaults.py:285-286`; other values in `cli-config.yaml.example:437-546`:
`ssh`, `docker`, `singularity`, `modal`, `daytona`). The plugin reads it with the public
`hermes_cli.config.cfg_get(hermes_cli.config.load_config_readonly(), "terminal", "backend")`
(`hermes_cli/config.py:1594`, `hermes_cli/config.py:1807-1811`). At run time the terminal tool
uses the `TERMINAL_ENV` value derived from it (`tools/terminal_tool.py:517`).

Isolation, as the setup explains it: `local` means the agent's commands run where the plugin
and the bridge run (no isolation). `docker` isolates only if the container is not the one
Hermes itself runs in and does not mount the plugin data directory; `ssh` isolates when the
remote user cannot reach the plugin data directory. The plugin only reports the backend; it
cannot verify the mounts.

## Hooks and APIs used by the plugin

| Need | API | Public? |
|---|---|---|
| tools | `ctx.register_tool` | yes |
| approval card | `pre_tool_call` returning `approve` | yes |
| user's choice | `post_approval_response` hook | yes |
| conversation id | handler / hook kwargs `conversation_id`, `session_id`, `task_id` | yes |
| scheduled run | `ctx.current_cron_execution()` | yes |
| scheduled run (2nd signal) | `gateway.session_context.get_session_env("HERMES_CRON_SESSION")` | platform plugins only, in `hermes_compat.py` |
| YOLO / approvals off | `approval.gate.is_approval_bypass_active`, `gateway.session_finite.unattended_turn` | no, in `hermes_compat.py` |
| data dir | `plugins.plugin_storage.plugin_data_dir` | yes |
| terminal backend | `hermes_cli.config.cfg_get` + `load_config_readonly` | yes |
| chat platforms in use (self-approval blocks) | `platforms.<name>.enabled` from `load_config_readonly`, `gateway.config.PLATFORM_TOKEN_ENV_NAMES` (only whether the variable is set), `HERMES_SESSION_PLATFORM` via `gateway.session_context.get_session_env` | config: yes; session platform: platform plugins only, in `hermes_compat.py` |
| skill, prompt section | `ctx.register_skill`, `ctx.register_system_prompt_section` | yes |
