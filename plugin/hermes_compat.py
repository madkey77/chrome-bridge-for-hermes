"""Every Hermes import the plugin makes lives here, so a Hermes upgrade that moves something
breaks one file, and each fallback is chosen on purpose. See docs/HERMES-PLUGIN-API-NOTES.md.

Public API (hermes_cli/data/plugin_api.json): plugins.plugin_storage, hermes_cli.config, gateway.config.
Not public: approval.gate (is_approval_bypass_active, _presence), gateway.session_finite, gateway.session_context (the last is public
for platform plugins only). Their fallbacks fail closed.
"""
from __future__ import annotations

import logging
import pathlib

log = logging.getLogger(__name__)

PLUGIN_NAME = "chrome-bridge"


def plugin_data_dir(name: str = PLUGIN_NAME) -> pathlib.Path:
    """`<hermes home>/plugin-data/<name>/` (created by Hermes; the caller makes it 0700)."""
    from plugins.plugin_storage import plugin_data_dir as _dir
    return pathlib.Path(_dir(name))


def approval_bypass_active() -> bool:
    """True when Hermes would approve the card by itself: --yolo, the session's /yolo,
    approvals.mode: off (approval/gate.py is_approval_bypass_active) or a `hermes -z` turn
    (gateway/session_finite.py unattended_turn). If Hermes cannot be asked, assume it would."""
    try:
        from approval.gate import is_approval_bypass_active
        from gateway.session_finite import unattended_turn
        return bool(is_approval_bypass_active()) or bool(unattended_turn())
    except Exception:  # moved, renamed, or not running inside Hermes
        log.warning("chrome-bridge: cannot check the Hermes approval mode; treating it as bypassed")
        return True


def no_human_present() -> bool:
    """True when no person can answer an approval card in the current context, mirroring the
    gate's own presence check (approval/gate.py _presence): a one-shot `chat -q`, a cron run, an
    unattended turn, or a webhook/API platform turn with no approver. In those contexts Hermes
    resolves the card from approvals.single_query_mode / unattended_mode / cron_mode, which a user
    may have set to approve. If Hermes cannot be asked, assume nobody is there."""
    try:
        from approval.gate import _presence
        _callback, is_cli, is_gateway, is_ask = _presence()
    except Exception:
        log.warning("chrome-bridge: cannot check whether a person can answer; assuming nobody can")
        return True
    return not (is_cli or is_gateway or is_ask)


def cron_session_env() -> bool:
    """HERMES_CRON_SESSION of the current session (what the approval layer reads to spot cron).
    A second signal next to ctx.current_cron_execution(); False when unavailable."""
    try:
        from gateway.session_context import get_session_env
        value = str(get_session_env("HERMES_CRON_SESSION", "") or "").strip().lower()
    except Exception:
        return False
    return value in ("1", "true", "yes", "on")


def terminal_backend() -> str | None:
    """`terminal.backend` from the Hermes config ("local", "docker", "ssh", ...), None if unknown."""
    try:
        from hermes_cli.config import cfg_get, load_config_readonly
        value = cfg_get(load_config_readonly(), "terminal", "backend", default="local")
    except Exception:
        return None
    if value is None:
        return None
    return str(value).strip().lower() or "local"


def gateway_platforms() -> list[str] | None:
    """The Hermes gateway platforms that may deliver approval cards to the user, sorted: those
    `enabled` under `platforms:` in the config (hermes_cli.config, public), those whose bot token
    is set in the environment (gateway.config PLATFORM_TOKEN_ENV_NAMES, public; only whether the
    variable is set is read), and the platform of the current conversation (session context, not
    public). None when none of these could be read: the caller must then ask the user."""
    import os

    found: set[str] = set()
    readable = False
    try:
        from hermes_cli.config import load_config_readonly
        platforms = (load_config_readonly() or {}).get("platforms")
        readable = True
        if isinstance(platforms, dict):
            for name, block in platforms.items():
                if isinstance(name, str) and isinstance(block, dict) and block.get("enabled") is True:
                    found.add(name.strip().lower())
    except Exception:
        pass
    try:
        from gateway.config import PLATFORM_TOKEN_ENV_NAMES
        readable = True
        for platform, env_name in dict(PLATFORM_TOKEN_ENV_NAMES).items():
            name = str(getattr(platform, "value", platform)).strip().lower()
            if isinstance(env_name, str) and os.environ.get(env_name, "").strip():
                found.add(name)
    except Exception:
        pass
    try:
        from gateway.session_context import get_session_env
        current = str(get_session_env("HERMES_SESSION_PLATFORM", "") or "").strip().lower()
        readable = True
        if current:
            found.add(current)
    except Exception:
        pass
    found.discard("")
    found.discard("local")  # the terminal: no web client
    return sorted(found) if readable else None
