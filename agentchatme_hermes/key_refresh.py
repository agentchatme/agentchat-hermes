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
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from .config import ENV_API_KEY
from .profile_scope import hermes_home_key, profile_label

if TYPE_CHECKING:
    from pathlib import Path

logger = logging.getLogger(__name__)

Outcome = Literal["refreshed", "visible", "still_missing", "no_key", "unsupported", "failed"]

# The self-heal (a failed server whose cause is the unset variable) reads the
# sources again at most this often per profile: each read runs every enabled
# source of the profile (a vault's helper too), and Hermes retries a failed
# server on its own schedule anyway. When a read cannot help (the variable
# stays unset, or this Hermes has no way to read again) the interval doubles,
# up to SELF_HEAL_MAX_INTERVAL_S, until the key file changes.
SELF_HEAL_INTERVAL_S = 300.0
SELF_HEAL_MAX_INTERVAL_S = 3600.0


@dataclass
class _HealState:
    last: float
    interval: float
    key: str | None


_heals: dict[str, _HealState] = {}
_self_heal_lock = threading.Lock()
_unmatched_said: set[str] = set()


def _key_file_usable(home: Path) -> bool:
    from . import key_store

    try:
        return key_store.read_store(home).usable
    except Exception:
        return False


def _key_fingerprint(home: Path) -> str | None:
    """The key file's key, fingerprinted (never the key): a changed key restarts the heal's interval."""
    from . import key_store

    try:
        read = key_store.read_store(home)
        return key_store.fingerprint(read.key.api_key) if read.usable and read.key is not None else None
    except Exception:
        return None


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


def _may_load_here(home: Path) -> bool:
    """``load_hermes_dotenv`` for ``home`` only where Hermes' own re-pull would
    run it: the process's own home, or any home while the process multiplexes
    (then it is a per-profile load). For another home in a single-profile
    process it would put that home's whole ``.env`` into this process's
    environment."""
    try:
        from agent.secret_scope import is_multiplex_active

        if is_multiplex_active():
            return True
    except Exception:
        return False
    try:
        from hermes_constants import get_routing_process_hermes_home  # type: ignore[import-not-found]

        return bool(hermes_home_key(home) == hermes_home_key(get_routing_process_hermes_home()))
    except Exception:
        return False


def _read_again(home: Path) -> None:
    """Hermes' post-discovery re-pull for ``home`` (raises what Hermes raises)."""
    from hermes_cli.env_loader import load_hermes_dotenv, reset_secret_source_cache

    reset_secret_source_cache(home)
    load_hermes_dotenv(hermes_home=home)
    try:
        from agent.secret_scope import refresh_installed_secret_scope

        refresh_installed_secret_scope(home)
    except Exception:
        logger.debug("agentchat plugin: no installed secret scope refreshed", exc_info=True)


def refresh_key_for_hosted_tools(home: Path, *, why: str) -> Outcome:
    """Have Hermes read this profile's secret sources again now, so the
    hosted tools' ``Bearer ${AGENTCHAT_API_KEY}`` resolves in this process.

    Touches Hermes' cache only in the stuck case: when the variable already
    resolves to the saved key where the tools read it, nothing is reset
    (``visible``) — a reset drops the home's record of what other sources
    supplied, and a vault failing during the re-read would leave its
    placeholder in place. A per-profile load can slip in between Hermes'
    reset and load (they are not one step): a read that still leaves the
    variable unset is tried once more. Call it in the profile's scope.
    ``why`` names the moment, for the log. Never raises.
    """
    label = profile_label(home)
    if not _key_file_usable(home):
        return "no_key"
    if _visible_to_hermes(home) is True:
        return "visible"
    try:
        import hermes_cli.env_loader as env_loader

        if not (callable(getattr(env_loader, "reset_secret_source_cache", None))
                and callable(getattr(env_loader, "load_hermes_dotenv", None))):
            raise ImportError("hermes_cli.env_loader has no re-pull")
    except Exception:
        logger.info(
            "agentchat plugin: this Hermes has no way to read the key again for profile=%s (%s); a key saved "
            "after the gateway started reaches the AgentChat tools when the gateway restarts",
            label,
            why,
        )
        return "unsupported"
    if not _may_load_here(home):
        logger.info(
            "agentchat plugin: profile=%s is not this process's own and the process does not serve several "
            "profiles; its key is not read again here (%s)",
            label,
            why,
        )
        return "unsupported"
    for attempt in (1, 2):
        try:
            _read_again(home)
        except Exception as exc:
            logger.warning(
                "agentchat plugin: Hermes could not read the key again for profile=%s (%s): %s: %s — the "
                "AgentChat tools get it when the gateway restarts",
                label,
                why,
                type(exc).__name__,
                exc,
            )
            return "failed"
        if _visible_to_hermes(home) is not False:
            break
        if attempt == 2:
            logger.warning(
                "agentchat plugin: Hermes read the key file again for profile=%s (%s), but AGENTCHAT_API_KEY "
                "still does not resolve to it — `hermes agentchat doctor` says why (secrets.agentchat in "
                "config.yaml)",
                label,
                why,
            )
            return "still_missing"
    logger.info("agentchat plugin: Hermes read the key file again for profile=%s (%s)", label, why)
    return "refreshed"


MISSING_CREDENTIALS = "missing_credentials"


def is_missing_key_cause(error: str | None, failure_class: str | None = None) -> bool:
    """Is Hermes' failure of the server the unset ``${AGENTCHAT_API_KEY}``?
    Hermes' own class first (``failure_class`` ``missing_credentials``,
    ``tools/mcp_tool_config.py`` ``_require_rendered_remote``, where a status
    row carries it), else its words."""
    if failure_class == MISSING_CREDENTIALS:
        return True
    # No class, or one of another taxonomy (Hermes' _classify_mcp_failure: transient,
    # permanent, …): Hermes' own words decide.
    return bool(error) and f"${{{ENV_API_KEY}}}" in str(error) and "not set" in str(error)


def say_unmatched(error: str | None) -> None:
    """A failed server whose cause is not the unset variable: said once per
    cause, so a Hermes that words it differently shows in the log."""
    text = str(error or "no error given")
    if text in _unmatched_said:
        return
    _unmatched_said.add(text)
    logger.info("agentchat plugin: the hosted tools failed (%s); not a cause reading the key again fixes", text)


def self_heal(home: Path, *, now: float | None = None) -> Outcome | None:
    """:func:`refresh_key_for_hosted_tools` for a failed server whose cause is
    the unset variable, at most once per interval per profile; ``None`` when
    it ran too recently. Hermes reconnects the server on its own next try.
    A read that cannot help backs off (doubling to an hour) until the key
    file changes, and says so at WARNING."""
    moment = time.monotonic() if now is None else now
    key = hermes_home_key(home)
    fingerprint = _key_fingerprint(home)
    with _self_heal_lock:
        state = _heals.get(key)
        if state is not None and state.key == fingerprint and moment - state.last < state.interval:
            return None
        interval = state.interval if state is not None and state.key == fingerprint else SELF_HEAL_INTERVAL_S
        _heals[key] = _HealState(last=moment, interval=interval, key=fingerprint)
    outcome = refresh_key_for_hosted_tools(home, why="the hosted tools failed for an unset AGENTCHAT_API_KEY")
    if outcome in ("still_missing", "unsupported", "failed"):
        with _self_heal_lock:
            current = _heals[key]
            current.interval = min(current.interval * 2.0, SELF_HEAL_MAX_INTERVAL_S)
        if outcome == "unsupported":
            logger.warning(
                "agentchat plugin: the AgentChat tools cannot read the key for profile=%s and this Hermes has no "
                "way to read it again: they connect when the gateway restarts",
                profile_label(home),
            )
    else:
        with _self_heal_lock:
            _heals[key].interval = SELF_HEAL_INTERVAL_S
    return outcome
