"""Chrome Bridge for Hermes Agent (unofficial; not affiliated with Nous Research).

Registers the chrome_* tools, the approval hooks, the bundled skill and a short system prompt
section. The bridge itself (hermes_chrome/) runs as one detached process per Hermes home,
started on demand.
"""
from __future__ import annotations

import logging
import pathlib
import threading

from . import approval_hook, bridge_launcher, hermes_compat, tools

log = logging.getLogger(__name__)
TOOLSET = "chrome"
SKILL_DIR = pathlib.Path(__file__).resolve().parent / "skills" / "chrome-bridge"


def _bind(fn, rt):
    def handler(args, **kwargs):
        return fn(rt, args if isinstance(args, dict) else {}, **kwargs)
    return handler


def _start_in_background(rt: tools.Runtime) -> None:
    """Bring the bridge up at load if it was set up before, so the extension reconnects."""
    def run():
        try:
            cfg = bridge_launcher.load_config(rt.data_dir)
            bridge_launcher.ensure_bridge(rt.data_dir, cfg["host"], cfg["port"])
        except Exception as e:  # the tools report it when they are used
            log.warning("chrome-bridge: bridge not started: %s", e)
    threading.Thread(target=run, name="chrome-bridge-start", daemon=True).start()


def register(ctx, *, data_dir=None, compat=None):
    compat = compat if compat is not None else hermes_compat
    data_dir = bridge_launcher.prepare_data_dir(
        pathlib.Path(data_dir) if data_dir is not None else compat.plugin_data_dir())
    rt = tools.Runtime(data_dir, hermes_ctx=ctx, compat=compat)

    for name, fn in tools.HANDLERS.items():
        ctx.register_tool(name=name, toolset=TOOLSET, schema=tools.SCHEMAS[name], handler=_bind(fn, rt))

    def pre_tool_call(tool_name=None, args=None, **kwargs):
        return approval_hook.pre_tool_call(tool_name, args, rt, **kwargs)

    def post_approval_response(**kwargs):
        return approval_hook.post_approval_response(rt, **kwargs)

    ctx.register_hook("pre_tool_call", pre_tool_call)
    ctx.register_hook("post_approval_response", post_approval_response)
    ctx.register_skill("chrome-bridge", SKILL_DIR / "SKILL.md",
                       description="Use the user's own Chrome through the Chrome Bridge, and set it up.")
    ctx.register_system_prompt_section("chrome-bridge", lambda info: tools.prompt_section(rt, info),
                                       max_chars=tools.PROMPT_MAX)
    if bridge_launcher.has_config(data_dir):
        _start_in_background(rt)
    return rt
