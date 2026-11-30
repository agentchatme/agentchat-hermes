"""A running gateway that has not read the AgentChat key saved after it loaded the plugin.

Why it happens
──────────────
Hermes reads a profile's secret sources (this plugin's key file:
:mod:`.key_source`) once per process and profile home. Two of its paths share
that one mark: the process-wide load, which puts the key into the process
environment, and the per-profile load, which keeps a per-profile copy and
leaves the environment as it is. A gateway that was already running when the
agent signed up (a first install: the plugin loaded with no key, the key file
came later) reads the key with whichever load runs first after the save. When
the per-profile load runs first (a Hermes Desktop session read does), a
single-profile gateway's MCP reconnect, which reads the process environment,
fails with ``${AGENTCHAT_API_KEY} in url/headers is not set`` until Hermes
reads the sources again.

What brings it back
───────────────────
Hermes reads the sources again after every plugin discovery
(``website/docs/developer-guide/secret-source-plugin.md``), and its public
``hermes plugins disable`` / ``hermes plugins enable`` make a running gateway
discover the plugin again now (``hermes_cli/plugins_activation.py``
``reload_running_gateway``; v0.23.2 and later). That is the setup step an
agent runs after signing up into a running gateway (``after-install.md``, the
key-in-use line: :func:`reload_command`); a gateway restart does the same.

The plugin itself only tells: it never reads Hermes' sources again, and never
reloads, signals or restarts the gateway (Nous review of 0.9.3). Hermes has no
public call that re-reads a profile's sources; the upstream ask is in
``docs/hermes-coupling.md``.
"""
from __future__ import annotations

import logging
import threading
from typing import TYPE_CHECKING

from .config import ENV_API_KEY
from .manual import PLUGIN_NAME
from .profile_scope import hermes_home_key, profile_label

if TYPE_CHECKING:
    from pathlib import Path

logger = logging.getLogger(__name__)

MISSING_CREDENTIALS = "missing_credentials"

_said_lock = threading.Lock()
_unread_said: set[tuple[str, str | None]] = set()
_unmatched_said: set[str] = set()


def reload_command(home: Path) -> str:
    """Hermes' own commands that make the running gateway load the plugin again, for ``home``'s
    profile: an ``enable`` of a plugin already enabled changes nothing, so it is disabled first."""
    label = profile_label(home)
    hermes = "hermes" if label == "default" else f"hermes -p {label}"
    return f"{hermes} plugins disable {PLUGIN_NAME} && {hermes} plugins enable {PLUGIN_NAME}"


def remedy(home: Path) -> str:
    """What brings the key in, said where it is missing (doctor, the log)."""
    from . import restart_words

    return (
        f"run `{reload_command(home)}` (Hermes loads the plugin again and reads the key; no restart), "
        f"or restart the gateway: {restart_words.how(home=home)}"
    )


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


def key_file_holds_key(home: Path) -> bool:
    from . import key_store

    try:
        return key_store.read_store(home).usable
    except Exception:
        return False


def _key_fingerprint(home: Path) -> str | None:
    """The key file's key, fingerprinted (never the key): a new key is said again."""
    from . import key_store

    try:
        read = key_store.read_store(home)
        return key_store.fingerprint(read.key.api_key) if read.usable and read.key is not None else None
    except Exception:
        return None


def say_unread(home: Path) -> None:
    """The hosted tools failed for the unset variable while the key file holds a key: said at
    WARNING once per profile and key, with what brings it in."""
    said = (hermes_home_key(home), _key_fingerprint(home))
    with _said_lock:
        if said in _unread_said:
            return
        _unread_said.add(said)
    logger.warning(
        "agentchat plugin: the running gateway has not read the AgentChat key for profile=%s (it was saved after "
        "the gateway loaded the plugin), so the AgentChat tools cannot connect: %s",
        profile_label(home),
        remedy(home),
    )


def say_unmatched(error: str | None) -> None:
    """A failed server whose cause is not the unset variable: said once per
    cause, so a Hermes that words it differently shows in the log."""
    text = str(error or "no error given")
    with _said_lock:
        if text in _unmatched_said:
            return
        _unmatched_said.add(text)
    logger.info("agentchat plugin: the hosted tools failed (%s); not an unread key", text)
