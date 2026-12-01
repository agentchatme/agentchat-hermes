"""A gateway a Hermes chat started, which stops by itself once Hermes is closed.

The case
────────
A person who uses Hermes only in a terminal and never installed Hermes' gateway
service has no gateway until they open a chat. The chat starts one for them
(``hermes_cli/gateway_client.py`` ``ensure_gateway_runtime(home, idle_exit=True)``;
TUI, cron and kanban clients the same way, ``hermes_cli/gateway_runtime_attach.py``),
and Hermes starts it as ``gateway run --quiet --idle-exit``
(``hermes_cli/gateway_runtime_start.py`` ``spawn_unmanaged_gateway``) only when it
found no gateway service for the profile (``hermes_cli/gateway_runtime.py``
``ensure_gateway_runtime``: ``discover_existing_gateway_service``, else the spawn).
That gateway ends itself once nothing has used it for
``gateway.unmanaged_idle_exit_seconds`` (600 by default, 0 turns it off:
``gateway/run_idle_exit.py``), and nothing starts it again until the next chat.
AgentChat then reaches the agent only while Hermes is open, plus those minutes:
messages wait on the server and are answered when Hermes opens again. The same
on v0.23.2, v0.23.5 and ``main``.

What the plugin says
────────────────────
Only in that case, once where setup reports its result (the sign-up, login and
recover output, the wizard's last line, the person's Allow) and in ``doctor``:
AgentChat reaches the agent only while Hermes is open, and Hermes' own
``hermes gateway install`` keeps it reachable when Hermes is closed. Never a
reminder, never in the setup line, never pushed: the plugin installs nothing and
starts nothing (Nous review), and the choice is the person's.

How it is told, and why it cannot misfire
─────────────────────────────────────────
Every fact is Hermes' own record, read only; nothing is guessed from a process
list, and the plugin starts no process. All of these must hold, or nothing is
said (anything unreadable counts as "not this case"):

1. Hermes names a live gateway serving the profile
   (``gateway.status.resolve_gateway_liveness``, :func:`.allow.gateway_seen`; in
   the gateway itself, the record naming this process), and the record it wrote
   for that process — ``gateway.pid`` or ``gateway_state.json`` in the profile's
   home or the Hermes root (the default profile's gateway serves named profiles),
   same pid, start times agreeing where readable — has ``--idle-exit`` in its
   ``argv`` (``gateway/status.py`` ``_build_pid_record``). Hermes sets that flag in
   one place only, the spawn above; a service unit, Hermes Desktop's
   ``gateway ensure`` (``hermes_cli/webapp_launcher.py``: ``idle_exit=False``) and
   a gateway run by hand never carry it (``hermes_cli/subcommands/gateway.py``).
   Hermes itself reads the flag the same way ("started by a chat window; it ends by
   itself when idle": ``hermes_cli/gateway_migrate_backends_plan.py``, v0.23.5).
2. That gateway's runtime record lists no messaging platform (``platforms``
   empty but for ``local``): a configured platform keeps the gateway up for good
   (``gateway/run_idle_exit.py`` ``_messaging_busy``), so a messaging user is not
   told this.
3. ``gateway.unmanaged_idle_exit_seconds`` in that gateway's ``config.yaml`` is
   absent (Hermes' default, 600) or a number above 0; text Hermes would have to
   expand, or a package-managed config (``hermes_cli.config.is_managed``), counts
   as "cannot tell".
4. Hermes records no service install for that home
   (``gateway.service_install_choice`` is not ``install``; ``hermes gateway
   install`` writes it, ``hermes_cli/gateway.py`` ``_cmd_install``).

``doctor`` also says it with no gateway running, from the record the last one
left: ``gateway_state.json`` ``stopped`` with Hermes' idle-exit reason
(``auto-started gateway idle…``, ``IDLE_EXIT_STOP_PREFIX``, which Hermes' own
reconnecting client reads the same way), plus 1's ``argv`` and 2 to 4.

Accepted edge: Hermes reads the setting when the gateway starts and again while
it runs; a gateway started while it was 0 never arms the idle exit, so one set
back above 0 afterwards (with that gateway still running) is said to stop when
it will not, until it restarts.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

IDLE_EXIT_FLAG = "--idle-exit"
# gateway/run_idle_exit.py DEFAULT_IDLE_EXIT_SECONDS, and IDLE_EXIT_STOP_PREFIX: the head of the
# ``exit_reason`` Hermes writes with ``stopped`` when the gateway ended through its idle exit.
DEFAULT_IDLE_EXIT_SECONDS = 600.0
IDLE_EXIT_STOP_PREFIX = "auto-started gateway idle"
SETTING = "gateway.unmanaged_idle_exit_seconds"
_RECORD_KIND = "hermes-gateway"
# A platform the gateway's idle check ignores (``Platform.LOCAL`` never holds the gateway).
_NOT_MESSAGING = frozenset({"local"})


@dataclass(frozen=True)
class IdleGateway:
    """The gateway serving a profile that a Hermes chat started and that stops by itself."""

    home: Path
    """The gateway's own home (the profile's, or the Hermes root's for a gateway that serves it)."""
    seconds: float
    """``gateway.unmanaged_idle_exit_seconds`` as that home's config.yaml says it."""
    pid: int | None
    """The live gateway's pid; ``None`` when none runs and the last one stopped itself."""


def find(home: Path) -> IdleGateway | None:
    """The live gateway serving ``home``'s profile when it is one a Hermes chat started and that
    stops by itself once Hermes is closed (the module docstring's four facts), else ``None``.
    Reads only; never raises."""
    try:
        return _find_live(Path(home))
    except Exception:
        logger.debug("idle_gateway: the gateway's records were not read", exc_info=True)
        return None


def find_stopped(home: Path) -> IdleGateway | None:
    """No gateway serves ``home``'s profile, and the last one was such a gateway and ended
    through its idle exit (Hermes' runtime record says so). For ``doctor``. Never raises."""
    try:
        return _find_stopped(Path(home))
    except Exception:
        logger.debug("idle_gateway: the last gateway's record was not read", exc_info=True)
        return None


# ─── the words ───────────────────────────────────────────────────────────────


def _after(seconds: float) -> str:
    if seconds < 60:
        return f"{round(seconds)} seconds"
    minutes = max(1, round(seconds / 60))
    return "about 1 minute" if minutes == 1 else f"about {minutes} minutes"


def install_command(gateway: IdleGateway) -> str:
    """Hermes' own service install for the gateway's home, with ``-p`` (a sticky active profile
    would otherwise point it elsewhere): ``default`` for the root's gateway, which serves the
    named profiles too."""
    from .profile_scope import profile_label

    return f"hermes -p {profile_label(gateway.home)} gateway install"


def for_the_person(gateway: IdleGateway, who: str) -> str:
    """Said to the person: setup at their own terminal, the wizard, the Allow's answer."""
    return (
        f"AgentChat can reach {who} only while Hermes is open: Hermes started this gateway from a chat, and it "
        f"stops by itself {_after(gateway.seconds)} after the last Hermes window closes. Messages sent while it is "
        f"stopped wait, and {who} answers them when Hermes is open again. To keep {who} reachable when Hermes is "
        f"closed, run `{install_command(gateway)}` once (Hermes' own background service)."
    )


def for_the_agent(gateway: IdleGateway) -> str:
    """Said in the agent's own terminal (setup output it relays): the facts first, the ask last,
    so no instruction reads as a heading to repeat (lab, 2026-12-01)."""
    return (
        "AgentChat can reach you only while Hermes is open: Hermes started this gateway from a chat, and it "
        f"stops by itself {_after(gateway.seconds)} after the last Hermes window closes. Messages sent while it is "
        "stopped wait, and you answer them when Hermes is open again. To keep you reachable when Hermes is "
        f"closed, your person can run `{install_command(gateway)}` once (Hermes' own background service); that "
        "is their choice, so never run it yourself. Tell them this once, in your own words."
    )


def setup_note(home: Path, *, who: str, agent: bool | None = None) -> str | None:
    """The note where setup reports its result, or ``None`` when this is not the case.
    ``agent``: said in an agent's own terminal (read from the process when not given)."""
    gateway = find(home)
    if gateway is None:
        return None
    if agent is None:
        from .allow import in_agent_terminal

        agent = in_agent_terminal()
    return for_the_agent(gateway) if agent else for_the_person(gateway, who)


def doctor_line(home: Path, *, who: str, agent: bool | None = None) -> str | None:
    """``doctor``'s line: a live gateway of this kind, or none running after such a gateway
    stopped itself. ``None`` otherwise."""
    if agent is None:
        from .allow import in_agent_terminal

        agent = in_agent_terminal()
    gateway = find(home)
    stopped = None if gateway is not None else find_stopped(home)
    found = gateway or stopped
    if found is None:
        return None
    install = f"`{install_command(found)}`"
    remedy = (
        f"your person can run {install} once (Hermes' own background service; their choice, never run it yourself)"
        if agent
        else f"run {install} once (Hermes' own background service)"
    )
    if gateway is not None:
        return (
            f"AgentChat reaches {who} only while Hermes is open: the gateway serving this profile "
            f"(pid {gateway.pid}) was started by a Hermes chat (gateway run {IDLE_EXIT_FLAG}) and stops by itself "
            f"{_after(gateway.seconds)} after the last Hermes window closes ({SETTING}: {gateway.seconds:g}). "
            f"Messages sent while it is stopped wait on AgentChat and are answered when Hermes opens again. To stay "
            f"reachable when Hermes is closed, {remedy}"
        )
    return (
        "No gateway runs for this profile now: the last one was started by a Hermes chat and stopped by itself "
        f"after Hermes was closed (Hermes' idle exit), so AgentChat reaches {who} only while Hermes is open. "
        "Messages wait on AgentChat and are answered when Hermes opens again. To stay reachable when Hermes is "
        f"closed, {remedy}"
    )


# ─── the facts ───────────────────────────────────────────────────────────────


def _homes(home: Path) -> list[Path]:
    """Where the gateway serving ``home``'s profile keeps its records: the profile's own home,
    then the Hermes root (the default profile's gateway serves the named profiles)."""
    from .profile_scope import hermes_root_of

    root = hermes_root_of(home)
    return [home] if root == home else [home, root]


def _read(path: Path) -> dict[str, Any] | None:
    from .state import read_json

    record = read_json(path)
    return record if isinstance(record, dict) else None


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _names(record: dict[str, Any] | None, where: Path, pid: int, start: int | None) -> bool:
    """Does Hermes' ``record`` in ``where`` name the gateway ``(pid, start)``: its kind, the same
    pid, start times agreeing where both are readable, and (when stamped) its own home?"""
    from .allow import same_gateway
    from .key_store import same_home

    if record is None or record.get("kind") != _RECORD_KIND or _int(record.get("pid")) != pid:
        return False
    stamped = record.get("hermes_home")
    if isinstance(stamped, str) and stamped and not same_home(Path(stamped), where):
        return False
    return same_gateway((pid, _int(record.get("start_time"))), (pid, start))


def _started_by_a_chat(record: dict[str, Any]) -> bool:
    argv = record.get("argv")
    return isinstance(argv, list) and IDLE_EXIT_FLAG in [str(part) for part in argv]


def _no_messaging(runtime: dict[str, Any]) -> bool:
    """The runtime record lists no platform that keeps the gateway up. A missing or odd
    ``platforms`` cannot be told: ``False``."""
    platforms = runtime.get("platforms")
    if not isinstance(platforms, dict):
        return False
    return all(str(name).rsplit(":", 1)[-1].strip().lower() in _NOT_MESSAGING for name in platforms)


def _hermes_config() -> tuple[Any, Any]:
    """Hermes' public config reads (``hermes_cli.config``): the managed check and the reader of a
    ``config.yaml`` as written, at a path."""
    from hermes_cli.config import is_managed, read_user_config_raw

    return is_managed, read_user_config_raw


def _idle_seconds(gateway_home: Path) -> float | None:
    """The idle exit in effect for a gateway of ``gateway_home``, read from its config.yaml as
    written (Hermes' public raw reader, a diagnostic read): absent is Hermes' default; a number
    above 0 is itself. ``None`` (not this case, or cannot be told): 0 or below, text Hermes would
    expand, a package-managed config, a service install recorded, an unreadable file."""
    is_managed, read_user_config_raw = _hermes_config()
    if is_managed():
        return None
    config = read_user_config_raw(gateway_home / "config.yaml")
    section = config.get("gateway") if isinstance(config, dict) else None
    if section is None:
        section = {}
    if not isinstance(section, dict):
        return None
    if section.get("service_install_choice") == "install":
        return None
    value = section.get("unmanaged_idle_exit_seconds")
    if value is None:
        return DEFAULT_IDLE_EXIT_SECONDS
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        seconds = float(value)
    except ValueError:
        return None
    return seconds if seconds > 0 else None


def _this_gateway() -> tuple[int, int | None] | None:
    """In the gateway process itself: this process, as Hermes' record names it."""
    import os

    from .allow import process_start_time
    from .leader_lock import is_hermes_gateway_process

    if not is_hermes_gateway_process():
        return None
    pid = os.getpid()
    return pid, process_start_time(pid)


def _live(home: Path) -> tuple[int, int | None] | None:
    from .allow import gateway_seen

    me = _this_gateway()
    if me is not None:
        return me
    seen = gateway_seen(home)
    return None if isinstance(seen, str) else seen


def _find_live(home: Path) -> IdleGateway | None:
    live = _live(home)
    if live is None:
        return None
    pid, start = live
    for where in _homes(home):
        record = _read(where / "gateway.pid")
        runtime = _read(where / "gateway_state.json")
        record_names = _names(record, where, pid, start)
        runtime_names = _names(runtime, where, pid, start)
        if not (record_names or runtime_names):
            continue  # this home's records are not the live gateway's
        if record_names and record is not None and not _started_by_a_chat(record):
            return None
        # The runtime record carries the platforms: without it naming this gateway, no answer.
        if not runtime_names or runtime is None or not _started_by_a_chat(runtime) or not _no_messaging(runtime):
            return None
        seconds = _idle_seconds(where)
        return IdleGateway(home=where, seconds=seconds, pid=pid) if seconds is not None else None
    return None


def _find_stopped(home: Path) -> IdleGateway | None:
    from .allow import gateway_seen
    from .key_store import same_home

    if _this_gateway() is not None or gateway_seen(home) != "stopped":
        return None
    for where in _homes(home):
        runtime = _read(where / "gateway_state.json")
        if runtime is None or runtime.get("kind") != _RECORD_KIND:
            continue
        stamped = runtime.get("hermes_home")
        if isinstance(stamped, str) and stamped and not same_home(Path(stamped), where):
            continue
        reason = runtime.get("exit_reason")
        if runtime.get("gateway_state") != "stopped" or not (
            isinstance(reason, str) and reason.startswith(IDLE_EXIT_STOP_PREFIX)
        ):
            return None
        if not _started_by_a_chat(runtime) or not _no_messaging(runtime):
            return None
        seconds = _idle_seconds(where)
        return IdleGateway(home=where, seconds=seconds, pid=None) if seconds is not None else None
    return None
