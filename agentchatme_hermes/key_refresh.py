"""The key file, read again by Hermes for the hosted tools in a running process.

Why this exists
───────────────
Hermes reads a profile's secret sources (this plugin's key file:
:mod:`.key_source`) once per process and profile home, and two of its paths
share that one mark (``hermes_cli/env_loader.py``: ``_APPLIED_HOMES``):

* the process-wide load (``load_hermes_dotenv``), which puts the key into the
  process environment; and
* the per-profile load (``hydrate_profile_secret_sources``), which keeps a
  per-profile copy and leaves the environment as it is.

A single-profile gateway reconnects a new or failed MCP server from a
housekeeping thread that reads the process environment
(``gateway/run_profile_reconcile.py`` → ``_load_mcp_config``). So in a
gateway that was already running when the agent signed up (a first install:
the plugin loaded with no key, the key file came later), whichever load ran
first after the key was saved decides. When the per-profile load ran first,
the environment never gets the key, every reconnect of
``mcp_servers.agentchat`` fails with ``${AGENTCHAT_API_KEY} in url/headers is
not set``, and that lasts until the gateway restarts. Seen in Hermes Desktop
(v0.23.5, 2026-11-29); reproduced against Hermes' own code on v0.23.5, and
the same code is on v0.23.2 and ``main``. A terminal chat on the same
gateway usually hid it: its ``/agentchat allow`` was followed by a connect in
the chat's own scope, which reads the per-profile copy.

What it does
────────────
Hermes' own sequence after plugin discovery
(``PluginManager._refresh_secret_sources_after_discovery``, described in
Hermes' ``website/docs/developer-guide/secret-source-plugin.md``), for this
profile's home only: forget the home's mark (``reset_secret_source_cache``),
load again (``load_hermes_dotenv(hermes_home=home)``: the process environment
in a single-profile process, the per-profile copy in a multiplexed one), and
fold the result into a scope already installed
(``agent.secret_scope.refresh_installed_secret_scope``, public). No sibling
profile's values are touched; the plugin opens no ``.env`` itself (Hermes'
loader does, as it does on every turn).

``hermes_cli.env_loader`` is not on Hermes' published plugin API (the
catalog's rule 9 lists the import). Hermes has no public call that reads a
profile's sources again, and without one a new agent's tools stay
unconnected until the person restarts the gateway. The import is lazy and
guarded: a Hermes without these helpers gets ``unsupported`` and nothing
else changes (``docs/hermes-coupling.md``).

When
────
Only where a key can have appeared after Hermes last read the sources, in
the gateway: the activation watcher's late start (the key file was saved
after ``register()``), the person's yes before the tools' entry is written,
and while Hermes reports the server failed for exactly this cause
(:func:`.hosted_tools.wait_for_hosted_tools`, at most once per
:data:`SELF_HEAL_INTERVAL_S`). Always in the profile's scope.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import TYPE_CHECKING, Literal

from .config import ENV_API_KEY
from .profile_scope import hermes_home_key, profile_label

if TYPE_CHECKING:
    from pathlib import Path

logger = logging.getLogger(__name__)

Outcome = Literal["refreshed", "still_missing", "no_key", "unsupported", "failed"]

# The self-heal (a failed server whose cause is the missing variable) reads the
# sources again at most this often per profile: each read runs every enabled
# source of the profile (a vault's helper too), and Hermes retries a failed
# server on its own schedule anyway.
SELF_HEAL_INTERVAL_S = 300.0

_last_self_heal: dict[str, float] = {}
_self_heal_lock = threading.Lock()


def _key_file_usable(home: Path) -> bool:
    from . import key_store

    try:
        return key_store.read_store(home).usable
    except Exception:
        return False


def _visible_to_hermes(home: Path) -> bool | None:
    """Does Hermes resolve ``AGENTCHAT_API_KEY`` to this profile's saved key
    in the calling scope (what the tools' header reads)? ``None`` when it
    cannot be told. The value is compared, never logged."""
    from . import key_store

    try:
        from agent.secret_scope import get_secret
    except Exception:
        return None
    try:
        read = key_store.read_store(home)
        if not read.usable or read.key is None:
            return None
        return bool(get_secret(ENV_API_KEY, None) == read.key.api_key)
    except Exception:
        return None


def refresh_key_for_hosted_tools(home: Path, *, why: str) -> Outcome:
    """Have Hermes read this profile's secret sources again now, so the
    hosted tools' ``Bearer ${AGENTCHAT_API_KEY}`` resolves in this process.

    Call it in the profile's scope. ``why`` names the moment, for the log.
    Never raises.
    """
    label = profile_label(home)
    if not _key_file_usable(home):
        return "no_key"
    try:
        from hermes_cli.env_loader import load_hermes_dotenv, reset_secret_source_cache
    except Exception:
        logger.info(
            "agentchat plugin: this Hermes has no way to read the key again for profile=%s (%s); a key saved "
            "after the gateway started reaches the AgentChat tools when the gateway restarts",
            label,
            why,
        )
        return "unsupported"
    try:
        reset_secret_source_cache(home)
        load_hermes_dotenv(hermes_home=home)
    except Exception as exc:
        logger.warning(
            "agentchat plugin: Hermes could not read the key again for profile=%s (%s): %s: %s — the AgentChat "
            "tools get it when the gateway restarts",
            label,
            why,
            type(exc).__name__,
            exc,
        )
        return "failed"
    try:
        from agent.secret_scope import refresh_installed_secret_scope

        refresh_installed_secret_scope(home)
    except Exception:
        logger.debug("agentchat plugin: no installed secret scope refreshed", exc_info=True)
    visible = _visible_to_hermes(home)
    if visible is False:
        logger.warning(
            "agentchat plugin: Hermes read the key file again for profile=%s (%s), but AGENTCHAT_API_KEY still "
            "does not resolve to it — `hermes agentchat doctor` says why (secrets.agentchat in config.yaml)",
            label,
            why,
        )
        return "still_missing"
    logger.info("agentchat plugin: Hermes read the key file again for profile=%s (%s)", label, why)
    return "refreshed"


def is_missing_key_cause(error: str | None) -> bool:
    """Is Hermes' error for the server the unset ``${AGENTCHAT_API_KEY}``?"""
    return bool(error) and f"${{{ENV_API_KEY}}}" in str(error) and "not set" in str(error)


def self_heal(home: Path, *, now: float | None = None) -> Outcome | None:
    """:func:`refresh_key_for_hosted_tools` for a failed server whose cause is
    the unset variable, at most once per :data:`SELF_HEAL_INTERVAL_S` per
    profile; ``None`` when it ran too recently. Hermes reconnects the server
    on its own next try."""
    moment = time.monotonic() if now is None else now
    key = hermes_home_key(home)
    with _self_heal_lock:
        last = _last_self_heal.get(key)
        if last is not None and moment - last < SELF_HEAL_INTERVAL_S:
            return None
        _last_self_heal[key] = moment
    return refresh_key_for_hosted_tools(home, why="the hosted tools failed for an unset AGENTCHAT_API_KEY")
