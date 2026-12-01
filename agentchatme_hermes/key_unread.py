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
key-in-use line: :func:`reload_steps`); a gateway restart does the same.

Where it was skipped, the gateway shows it: Hermes fails the hosted tools for
the unset variable while the key file holds a key
(:func:`gateway_has_not_read_key`). Then the person's Allow, the once-a-day
reminder, the setup line, ``doctor`` and the gateway log say the step.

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


def reload_commands(home: Path) -> tuple[str, str]:
    """Hermes' own commands that make the running gateway load the plugin again, for ``home``'s
    profile: an ``enable`` of a plugin already enabled changes nothing, so it is disabled first.
    Always with ``-p``: a sticky active profile would otherwise point them at another profile.
    Two commands, never joined with ``&&`` (Windows PowerShell 5.1 cannot parse it)."""
    hermes = f"hermes -p {profile_label(home)}"
    return f"{hermes} plugins disable {PLUGIN_NAME}", f"{hermes} plugins enable {PLUGIN_NAME}"


def reload_steps(home: Path, *, agent: bool) -> str:
    """The step in words: the two commands, and what to do when the second did not finish (each is
    a full Hermes transaction; AgentChat stays off between them). ``agent``: the words are for the
    agent, who runs them in its own terminal, so they end with what is its person's (what it could
    not finish, a restart Hermes asks for); a person reading them (the wizard, the Allow's answer,
    doctor at their terminal) is not told to tell their person."""
    off, on = reload_commands(home)
    again = f"run `{off}`, then `{on}` (if that does not say the plugin is enabled, run it once more"
    if agent:
        return again + (
            "; if it still does not, tell your person what it printed; a gateway restart Hermes asks for is "
            "your person's)"
        )
    return again + ")"


def remedy(home: Path, *, agent: bool | None = None) -> str:
    """What brings the key in, said where it is missing (doctor, the log). In an agent's own terminal
    the restart is asked of the person (``agent``; read from the process when not given)."""
    from . import restart_words

    if agent is None:
        from .allow import in_agent_terminal

        agent = in_agent_terminal()
    restart = (
        f"or ask your person to {restart_words.how(home=home)}" if agent
        else f"or restart the gateway: {restart_words.how(home=home)}"
    )
    tail = f". {_run_as_printed()}" if agent else ""
    return (
        f"{reload_steps(home, agent=agent)}: Hermes loads the plugin again and reads the key, with no restart; "
        f"{restart}{tail}"
    )


def _run_as_printed() -> str:
    from .signup_steps import RUN_AS_PRINTED

    return RUN_AS_PRINTED


# Hermes has the key now, but a connect it failed earlier waits out Hermes' own cooldown (30 s,
# doubling to 600 s): nothing to run (review of #88).
RETRY_WORDS = (
    "Hermes has read the AgentChat key now; it connects the AgentChat tools at its next retry, within about "
    "10 minutes. Nothing to run"
)


def for_the_agent(home: Path) -> str:
    """The step said to the agent (the setup line, the reminder): it runs Hermes' commands itself."""
    from . import restart_words

    return (
        "The running gateway has not read your AgentChat key (it was saved after the gateway loaded the "
        "plugin), so the gateway cannot connect your AgentChat tools and AgentChat messages that wake you go "
        f"unanswered. In your own terminal, {reload_steps(home, agent=True)}: Hermes loads the plugin again and reads the "
        "key, with no restart and no turn stopped. If you cannot run them, ask your person to "
        f"{restart_words.how(home=home)}. {_run_as_printed()}"
    )


def for_the_person(home: Path) -> str:
    """The step said to the person (the Allow's answer): the agent can run it, or they restart."""
    from . import restart_words

    return (
        "the running gateway has not read the AgentChat key yet (it was saved after the gateway loaded the "
        f"plugin), so it cannot connect them: your agent can {reload_steps(home, agent=False)} (no restart), or "
        f"{restart_words.how(home=home)}"
    )


def source_on() -> bool:
    """``secrets.agentchat`` in the profile's config.yaml (the one in scope) turns the key source on
    (``enabled: true``, whoever wrote the block): then Hermes reads the hosted tools' key from the
    key file. Not only the plugin's own block: one without ``api_key_env``, or naming another
    variable there (which only changes what Hermes strips from the agent's commands), supplies the
    key all the same. Otherwise the secrets line (doctor) says what is wrong, not this module."""
    try:
        from .secrets_registration import inspect_source_enabled

        return inspect_source_enabled()
    except Exception:
        return False


def hermes_reads_key(home: Path) -> bool | None:
    """Does Hermes resolve ``AGENTCHAT_API_KEY`` to this profile's saved key, in the calling scope
    (public ``agent.secret_scope.get_secret``)? Called in the profile's :class:`.ProfileScope`: in a
    single-profile gateway that is the process environment, what Hermes' MCP reconnect reads; in a
    multiplexed one, the profile's own scope. Compared by fingerprint, never logged. ``None`` when
    it cannot be told (no Hermes, no key in the file)."""
    from . import key_store

    try:
        from agent.secret_scope import get_secret
    except Exception:
        return None
    try:
        read = key_store.read_store(home)
        if not read.usable or read.key is None:
            return None
        value = get_secret(ENV_API_KEY, None)
        return bool(value) and key_store.fingerprint(str(value)) == key_store.fingerprint(read.key.api_key)
    except Exception:
        return None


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


def gateway_has_not_read_key(home: Path, *, api_base: str) -> bool:
    """Has the gateway serving ``home``'s profile not read the saved key for the hosted tools? Only
    with the key source on (:func:`source_on`) and a key in the file. In the gateway process,
    Hermes' own value of the variable (:func:`hermes_reads_key`; call it in the profile's scope),
    read right after Hermes' status of the hosted tools, in the health writer's order
    (:meth:`.agent_invoker.AgentInvoker.hosted_tools_status`): that status read loads the MCP
    config the way Hermes does, its own secret load included (``tools.mcp_tool_config
    ._load_mcp_config``), so the answer is Hermes' now, not as of its last load up to a minute
    ago. Elsewhere (a terminal chat, a CLI), the gateway's health record, where the gateway
    publishes that reading every minute (``hosted_tools.key_read``). Known before Hermes tries the
    tools' entry, and right after it has read the key, whatever its retry cooldown. Reads only;
    never raises."""
    try:
        if not key_file_holds_key(home) or not source_on():
            return False
        from .leader_lock import is_hermes_gateway_process

        if is_hermes_gateway_process():
            from .hosted_tools import hosted_server_state

            hosted_server_state()
            return hermes_reads_key(home) is False
        return gateway_key_read(home, api_base=api_base) is False
    except Exception:
        logger.debug("agentchat plugin: the unread-key check raised", exc_info=True)
        return False


def gateway_key_read(home: Path, *, api_base: str) -> bool | None:
    """The running gateway's own reading, from its health record while it lives (``None``: no
    record, or one from a plugin that does not publish it)."""
    from .config import resolve_key
    from .ws_health import live_health

    key = resolve_key(home).api_key
    health = live_health(api_base, key, home) if key else None
    worker = health.get("worker") if isinstance(health, dict) else None
    section = worker.get("hosted_tools") if isinstance(worker, dict) else None
    read = section.get("key_read") if isinstance(section, dict) else None
    return read if isinstance(read, bool) else None
