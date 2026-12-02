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
Only in that case, once per setup and in ``doctor``: AgentChat reaches the agent only
while that gateway runs (it stops about 10 minutes after the last Hermes window
closes, unless a scheduled job or other work keeps it running), and Hermes' own
``hermes gateway install`` keeps it reachable when Hermes is closed. Once per setup
means the person's Allow (``/agentchat allow``, ``hermes agentchat allow``), or, where
the tools are already allowed when setup finishes (the person's own terminal, the
wizard, a login into an allowed profile), the sign-up, login or recover output. Never a
reminder, never in the setup line, never pushed: the plugin installs nothing and
starts nothing (Nous review), and the choice is the person's.

How it is told
──────────────
Every fact is Hermes' own record or setting, read only; nothing is guessed from a
process list, and the plugin starts no process. All of these must hold, or nothing is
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
2. Nothing that keeps that gateway up for good, as Hermes' idle check counts it
   (``gateway/run_idle_exit.py`` ``busy_reason``): no messaging platform in its
   runtime record (``platforms`` empty but for ``local``) or enabled in its
   ``config.yaml`` (a ``<platform>`` block at the top level, under ``platforms``,
   ``gateway.platforms`` or ``gateway``, with ``enabled`` on: ``_messaging_busy``), and
   no runnable job in the ``cron/jobs.json`` of a home it serves (enabled, not paused,
   not completed or failed: ``_cron_busy`` with ``cron/jobs.py`` ``is_job_runnable`` /
   ``is_terminal_job``; a file that cannot be read counts as one). Work that comes and
   goes (due kanban tasks, a heartbeat, a loop, a handoff, a turn) is not read: the
   words say "unless a scheduled job or other work keeps it running".
3. ``gateway.unmanaged_idle_exit_seconds`` is absent (Hermes' default, 600) or a
   number above 0.
4. Hermes records no service install for that home
   (``gateway.service_install_choice`` is not ``install``; ``hermes gateway
   install`` writes it, ``hermes_cli/gateway.py`` ``_cmd_install``).

The settings in 2 to 4 are read with Hermes' public behavioral read,
``hermes_cli.config.load_config`` (defaults, the managed overlay, ``${VAR}``
expansion), when the gateway's home is the profile's own. For a named profile that the
default profile's gateway serves, Hermes has no public read of another home's config
(binding another home moves or refuses the profile's scope), so the root's
``config.yaml`` is read as written with ``read_user_config_raw(<root>/config.yaml)``,
that one file only, and a package-managed install says nothing.

``doctor`` also says it with no gateway running, from the newest record a gateway of
the profile left: ``gateway_state.json`` ``stopped`` with Hermes' idle-exit reason
(``auto-started gateway idle…``, ``IDLE_EXIT_STOP_PREFIX``, which Hermes' own
reconnecting client reads the same way), plus 1's ``argv`` and 2 to 4.

Known limits: Hermes reads the setting when the gateway starts and again while it
runs, so a gateway started while it was 0 never arms the idle exit, and one set back
above 0 afterwards (with that gateway still running) is said to stop when it will not,
until it restarts. A plugin platform enabled only by a token in the environment shows
once its adapter has started (its runtime record entry).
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
# Hermes' cron states that never run again (``cron/jobs.py`` ``is_terminal_job``).
_TERMINAL_JOB_STATES = frozenset({"completed", "error"})
_ON = frozenset({"true", "yes", "on", "1"})
# What the idle check counts that the plugin does not read (see the module docstring, 2).
UNLESS = "unless a scheduled job or other work keeps it running"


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
    """Said to the person: the Allow's answer, setup at their own terminal, the wizard."""
    return (
        f"AgentChat can reach {who} only while Hermes' gateway runs, and Hermes started this one from a chat: it "
        f"stops by itself {_after(gateway.seconds)} after the last Hermes window closes, {UNLESS}. Messages sent "
        f"while it is stopped wait, and {who} answers them when Hermes is open again. To keep {who} reachable "
        f"when Hermes is closed, run `{install_command(gateway)}` once (Hermes' own background service)."
    )


def for_the_agent(gateway: IdleGateway) -> str:
    """Said in the agent's own terminal (setup output it relays): the facts first, the ask last,
    so no instruction reads as a heading to repeat (lab, 2026-12-01)."""
    return (
        "AgentChat can reach you only while Hermes' gateway runs, and Hermes started this one from a chat: it "
        f"stops by itself {_after(gateway.seconds)} after the last Hermes window closes, {UNLESS}. Messages sent "
        "while it is stopped wait, and you answer them when Hermes is open again. To keep you reachable when "
        f"Hermes is closed, your person can run `{install_command(gateway)}` once (Hermes' own background "
        "service); that is their choice, so never run it yourself. Tell them this once, in your own words."
    )


def tools_allowed(home: Path) -> bool:
    """Are the AgentChat tools allowed for ``home``'s profile (or a yes being applied)? Where they
    are not yet, the person's Allow is still to come, and it says the note: setup output does not
    say it too (once per setup, review of #90)."""
    from . import allow

    try:
        return allow.read_switch(home, api_base=allow._api_base(home)).state in ("allowed", "applying")
    except Exception:
        logger.debug("idle_gateway: the tools switch was not read", exc_info=True)
        return False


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
            f"AgentChat reaches {who} only while Hermes' gateway runs: the one serving this profile "
            f"(pid {gateway.pid}) was started by a Hermes chat (gateway run {IDLE_EXIT_FLAG}) and stops by itself "
            f"{_after(gateway.seconds)} after the last Hermes window closes ({SETTING}: {gateway.seconds:g}), "
            f"{UNLESS}. Messages sent while it is stopped wait on AgentChat and are answered when Hermes opens "
            f"again. To stay reachable when Hermes is closed, {remedy}"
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


def _hermes_config() -> tuple[Any, Any, Any]:
    """Hermes' public config reads (``hermes_cli.config``): ``load_config`` (the behavioral read of
    the profile in scope), ``is_managed``, and ``read_user_config_raw`` (a ``config.yaml`` as
    written, at a path)."""
    from hermes_cli.config import is_managed, load_config, read_user_config_raw

    return load_config, is_managed, read_user_config_raw


def _gateway_config(gateway_home: Path) -> dict[str, Any] | None:
    """The settings of the home that owns the gateway (the module docstring says which read).
    ``None`` when they cannot be read."""
    from .key_store import same_home
    from .profile_scope import resolve_hermes_home

    load_config, is_managed, read_user_config_raw = _hermes_config()
    if same_home(gateway_home, resolve_hermes_home()):
        config = load_config()
    elif is_managed():
        return None
    else:
        config = read_user_config_raw(gateway_home / "config.yaml")
    return config if isinstance(config, dict) else None


def _idle_seconds(config: dict[str, Any]) -> float | None:
    """The idle exit Hermes applies for these settings (``gateway/run_idle_exit.py``
    ``idle_exit_seconds``): absent is Hermes' default; a number above 0 is itself. ``None``: 0 or
    below (off), or a value that cannot be told."""
    section = config.get("gateway")
    if section is None:
        section = {}
    if not isinstance(section, dict):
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


def _service_recorded(config: dict[str, Any]) -> bool:
    section = config.get("gateway")
    return isinstance(section, dict) and section.get("service_install_choice") == "install"


def _on(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value == 1
    return isinstance(value, str) and value.strip().lower() in _ON


def _platform_names() -> frozenset[str]:
    """Hermes' messaging platforms (``gateway.config.Platform``, public), ``local`` aside; this
    release's list where Hermes cannot be read."""
    from .restart_words import MESSAGING_PLATFORMS

    names = set(MESSAGING_PLATFORMS) | {"api_server", "webhook", "msgraph_webhook", "wecom_callback", "relay"}
    try:
        from gateway.config import Platform  # type: ignore[import-not-found]

        names |= {str(member.value) for member in Platform}
    except Exception:
        logger.debug("idle_gateway: Hermes' platform list not read", exc_info=True)
    return frozenset(name for name in names if name not in _NOT_MESSAGING)


def _platform_enabled(config: dict[str, Any]) -> bool:
    """A messaging platform turned on in these settings: a block for it at the top level, under
    ``platforms``, ``gateway.platforms`` or ``gateway`` (where Hermes' loader merges them from,
    ``gateway/config_loader.py``) with ``enabled`` on."""
    names = _platform_names()
    section = config.get("gateway")
    gateway: dict[str, Any] = section if isinstance(section, dict) else {}
    blocks: list[Any] = [config.get(name) for name in names] + [gateway.get(name) for name in names]
    for parent in (config.get("platforms"), gateway.get("platforms")):
        if isinstance(parent, dict):
            blocks += [block for name, block in parent.items() if str(name).strip().lower() not in _NOT_MESSAGING]
    return any(isinstance(block, dict) and _on(block.get("enabled")) for block in blocks)


def _served_homes(gateway_home: Path, runtime: dict[str, Any]) -> list[Path] | None:
    """The homes the gateway serves: its own, and the profiles its runtime record names
    (``served_profiles``; ``default`` is the root). ``None`` when a name cannot be a profile's."""
    from .profile_scope import PROFILES_DIRNAME, hermes_root_of

    root = hermes_root_of(gateway_home)
    homes = [gateway_home]
    served = runtime.get("served_profiles") or []
    if not isinstance(served, list):
        return None
    for name in served:
        text = str(name).strip()
        if not text or "/" in text or "\\" in text or text.startswith("."):
            return None
        where = root if text == "default" else root / PROFILES_DIRNAME / text
        if where not in homes:
            homes.append(where)
    return homes


def _job_keeps_running(job: Any) -> bool:
    """Hermes' cron counts this job (``is_job_runnable`` and not ``is_terminal_job``)."""
    if not isinstance(job, dict):
        return True  # not a record the plugin can read: counted
    state = str(job.get("state") or "").strip()
    paused = state == "paused" or bool(job.get("paused_at"))
    return bool(job.get("enabled", True)) and not paused and job.get("state") not in _TERMINAL_JOB_STATES


def _jobs_keep_running(homes: list[Path]) -> bool:
    """A runnable cron job in any of ``homes`` (``<home>/cron/jobs.json``, a plain read of Hermes'
    file; a file that is there but cannot be read counts as one)."""
    from .state import read_json

    for home in homes:
        path = home / "cron" / "jobs.json"
        if not path.exists():
            continue
        data = read_json(path)
        jobs = data.get("jobs") if isinstance(data, dict) else data
        if not isinstance(jobs, list):
            return True
        if any(_job_keeps_running(job) for job in jobs):
            return True
    return False


def _stops_when_idle(gateway_home: Path, runtime: dict[str, Any]) -> float | None:
    """Facts 2 to 4 for the gateway of ``gateway_home`` whose runtime record is ``runtime``: the
    idle exit in seconds when nothing keeps that gateway up for good, else ``None``."""
    if not _no_messaging(runtime):
        return None
    config = _gateway_config(gateway_home)
    if config is None or _service_recorded(config) or _platform_enabled(config):
        return None
    seconds = _idle_seconds(config)
    if seconds is None:
        return None
    homes = _served_homes(gateway_home, runtime)
    if homes is None or _jobs_keep_running(homes):
        return None
    return seconds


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
        if not runtime_names or runtime is None or not _started_by_a_chat(runtime):
            return None
        seconds = _stops_when_idle(where, runtime)
        return IdleGateway(home=where, seconds=seconds, pid=pid) if seconds is not None else None
    return None


def _updated(record: dict[str, Any]) -> float:
    """When Hermes last wrote ``record`` (``updated_at``, ISO 8601); oldest when unreadable."""
    from datetime import datetime

    value = record.get("updated_at")
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return float("-inf")


def _find_stopped(home: Path) -> IdleGateway | None:
    from .allow import gateway_seen
    from .key_store import same_home

    if _this_gateway() is not None or gateway_seen(home) != "stopped":
        return None
    records: list[tuple[float, Path, dict[str, Any]]] = []
    for where in _homes(home):
        runtime = _read(where / "gateway_state.json")
        if runtime is None or runtime.get("kind") != _RECORD_KIND:
            continue
        stamped = runtime.get("hermes_home")
        if isinstance(stamped, str) and stamped and not same_home(Path(stamped), where):
            continue
        records.append((_updated(runtime), where, runtime))
    if not records:
        return None
    # The newest record is the last gateway's: an old one a named profile's own gateway left never
    # hides the newer one of the root's gateway that served it since (review of #90).
    _when, where, runtime = max(records, key=lambda found: found[0])
    reason = runtime.get("exit_reason")
    if runtime.get("gateway_state") != "stopped" or not (
        isinstance(reason, str) and reason.startswith(IDLE_EXIT_STOP_PREFIX)
    ):
        return None
    if not _started_by_a_chat(runtime):
        return None
    seconds = _stops_when_idle(where, runtime)
    return IdleGateway(home=where, seconds=seconds, pid=None) if seconds is not None else None
