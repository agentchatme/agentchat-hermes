"""A gateway a Hermes chat started, which stops by itself once Hermes is closed
(:mod:`agentchatme_hermes.idle_gateway`): said only then, from Hermes' own records.

Hermes is not installed in the unit suite: its records are written here the way
``gateway/status.py`` writes them, its liveness answer and its config reader are
stood in. ``test_hermes_contract.py`` runs the same detection against a gateway
Hermes itself starts.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest
from fake_keys import api_key
from key_files import profile_home, save_key

from agentchatme_hermes import (
    allow,
    cli,
    credentials,
    idle_gateway,
    leader_lock,
    placement,
    reminder,
    wizard,
)

PID, START = 4242, 1_000_000
# What spawn_unmanaged_gateway runs, as the gateway records it (``--profile default`` is
# stripped by Hermes' _apply_profile_override before argv is recorded).
CHAT_STARTED = ["/home/u/.hermes/hermes-agent/hermes_cli/main.py", "gateway", "run", "--quiet", "--idle-exit"]
SERVICE = ["/home/u/.hermes/hermes-agent/hermes_cli/main.py", "gateway", "run"]
DESKTOP = ["/home/u/.hermes/hermes-agent/hermes_cli/main.py", "gateway", "run", "--quiet"]


def _write(where: Path, *, argv: list[str] = CHAT_STARTED, platforms: Any = None, state: str = "running",
           exit_reason: str | None = None, pid: int = PID, start: int | None = START,
           stamp: Path | None = None, pid_file: bool = True, runtime: bool = True,
           served: Any = None, updated_at: str = "2026-12-01T22:00:00+00:00") -> None:
    """``gateway.pid`` and ``gateway_state.json`` as Hermes writes them (``_build_pid_record``)."""
    where.mkdir(parents=True, exist_ok=True)
    record = {"pid": pid, "kind": "hermes-gateway", "argv": argv, "start_time": start,
              "hermes_home": str(stamp or where), "pidns": "4026531836"}
    if pid_file:
        (where / "gateway.pid").write_text(json.dumps(record), encoding="utf-8")
    if runtime:
        status = {**record, "gateway_state": state, "exit_reason": exit_reason, "active_agents": 0,
                  "platforms": {} if platforms is None else platforms,
                  "served_profiles": ["default"] if served is None else served, "updated_at": updated_at}
        (where / "gateway_state.json").write_text(json.dumps(status), encoding="utf-8")


def _jobs(where: Path, *jobs: Any, raw: str | None = None) -> None:
    """``<home>/cron/jobs.json`` as Hermes' cron store keeps it (``{"jobs": [...]}``)."""
    (where / "cron").mkdir(parents=True, exist_ok=True)
    (where / "cron" / "jobs.json").write_text(
        raw if raw is not None else json.dumps({"jobs": list(jobs)}), encoding="utf-8"
    )


class _Config:
    """Hermes' ``load_config`` (the profile in scope), ``is_managed`` and
    ``read_user_config_raw(path)``, per path; which one was used is kept."""

    def __init__(self) -> None:
        self.by_path: dict[str, Any] = {}
        self.managed = False
        self.raises: Exception | None = None
        self.used: list[str] = []

    def set(self, home: Path, gateway: Any = None, **top: Any) -> None:
        self.by_path[str(home / "config.yaml")] = {**({"gateway": gateway} if gateway is not None else {}), **top}

    def read(self, path: Path) -> Any:
        self.used.append(f"raw {path}")
        if self.raises is not None:
            raise self.raises
        return self.by_path.get(str(path), {})

    def load(self) -> Any:
        from agentchatme_hermes.profile_scope import resolve_hermes_home

        path = resolve_hermes_home() / "config.yaml"
        self.used.append(f"load {path}")
        if self.raises is not None:
            raise self.raises
        return self.by_path.get(str(path), {})


@pytest.fixture
def config(monkeypatch: pytest.MonkeyPatch) -> _Config:
    stub = _Config()
    monkeypatch.setattr(idle_gateway, "_hermes_config", lambda: (stub.load, lambda: stub.managed, stub.read))
    return stub


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, config: _Config) -> Path:
    """The default profile, with a live gateway Hermes names (pid, start time); not this process."""
    h = profile_home()
    h.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(allow, "gateway_seen", lambda where: (PID, START))
    monkeypatch.setattr(leader_lock, "is_hermes_gateway_process", lambda: False)
    return h


class TestTheCase:
    def test_a_gateway_a_chat_started_is_found_with_hermes_default(self, home: Path) -> None:
        _write(home)
        found = idle_gateway.find(home)
        assert found == idle_gateway.IdleGateway(home=home, seconds=600.0, pid=PID)
        assert idle_gateway.install_command(found) == "hermes -p default gateway install"

    @pytest.mark.parametrize("argv", [SERVICE, DESKTOP, [*SERVICE, "--replace"], ["-c", "gateway", "run"]])
    def test_a_service_desktop_or_hand_run_gateway_is_never_it(self, home: Path, argv: list[str]) -> None:
        """A service unit, Desktop's ``gateway ensure`` (``gateway run --quiet``) and a gateway run by
        hand never carry ``--idle-exit``."""
        _write(home, argv=argv)
        assert idle_gateway.find(home) is None
        assert idle_gateway.setup_note(home, who="@a") is None
        assert idle_gateway.doctor_line(home, who="@a") is None

    @pytest.mark.parametrize(
        ("platforms", "found"),
        [({}, True), ({"local": {"state": "connected"}}, True), ({"telegram": {"state": "connected"}}, False),
         ({"work:discord": {"state": "retrying"}}, False), ({"api_server": {"state": "connected"}}, False),
         ("odd", False), (None, True)],
    )
    def test_a_messaging_platform_keeps_the_gateway_up_so_nothing_is_said(
        self, home: Path, platforms: Any, found: bool
    ) -> None:
        _write(home, platforms=platforms)
        assert (idle_gateway.find(home) is not None) is found

    @pytest.mark.parametrize(
        ("value", "seconds"),
        [(None, 600.0), (600, 600.0), (300, 300.0), (1.5, 1.5), ("120", 120.0), (0, None), (-5, None),
         ("${IDLE}", None), (False, None), (True, None), ([600], None)],
    )
    def test_the_idle_exit_setting(self, home: Path, config: _Config, value: Any, seconds: float | None) -> None:
        _write(home)
        config.set(home, {} if value is None else {"unmanaged_idle_exit_seconds": value})
        found = idle_gateway.find(home)
        assert (found.seconds if found is not None else None) == seconds

    def test_the_profiles_own_settings_are_hermes_behavioral_read(self, home: Path, config: _Config) -> None:
        """Review of #90: ``load_config`` for the home in scope, never the raw reader, and a
        package-managed install is read that way too (its overlay is part of the read)."""
        _write(home)
        config.managed = True
        assert idle_gateway.find(home) is not None
        assert config.used and all(used.startswith("load ") for used in config.used)

    def test_a_service_install_recorded_says_nothing(self, home: Path, config: _Config) -> None:
        _write(home)
        config.set(home, {"service_install_choice": "install"})
        assert idle_gateway.find(home) is None
        config.set(home, {"service_install_choice": "decline"})
        assert idle_gateway.find(home) is not None, "declined at setup: still the case"

    def test_an_unreadable_config_says_nothing_and_never_raises(self, home: Path, config: _Config) -> None:
        _write(home)
        config.raises = ValueError("bad yaml")
        assert idle_gateway.find(home) is None
        config.raises = None
        config.by_path[str(home / "config.yaml")] = {"gateway": "odd"}
        assert idle_gateway.find(home) is None

    @pytest.mark.parametrize(
        "change",
        [{"pid": PID + 1}, {"start": START + 10_000}, {"stamp": Path("/elsewhere/.hermes")}, {"runtime": False},
         {"pid_file": False, "runtime": False}],
    )
    def test_records_that_are_not_the_live_gateways_say_nothing(self, home: Path, change: dict[str, Any]) -> None:
        _write(home, **change)
        assert idle_gateway.find(home) is None

    def test_the_runtime_record_alone_is_enough(self, home: Path) -> None:
        """Hermes keeps a launch-service gateway whose ``gateway.pid`` was unlinked (#110166)."""
        _write(home, pid_file=False)
        assert idle_gateway.find(home) is not None

    def test_a_pid_record_without_the_flag_wins_over_a_runtime_record_with_it(self, home: Path) -> None:
        _write(home, argv=SERVICE, runtime=False)
        _write(home, pid_file=False)
        assert idle_gateway.find(home) is None

    @pytest.mark.parametrize("seen", ["stopped", "unknown"])
    def test_no_live_gateway_is_never_the_live_case(self, monkeypatch: pytest.MonkeyPatch, home: Path, seen: str) -> None:
        _write(home)
        monkeypatch.setattr(allow, "gateway_seen", lambda where: seen)
        assert idle_gateway.find(home) is None

    def test_in_the_gateway_itself_this_process_is_the_gateway(
        self, monkeypatch: pytest.MonkeyPatch, home: Path
    ) -> None:
        import os

        monkeypatch.setattr(leader_lock, "is_hermes_gateway_process", lambda: True)
        monkeypatch.setattr(allow, "process_start_time", lambda pid: START)
        monkeypatch.setattr(allow, "gateway_seen", lambda where: pytest.fail("not asked inside the gateway"))
        _write(home, pid=os.getpid())
        assert idle_gateway.find(home) == idle_gateway.IdleGateway(home=home, seconds=600.0, pid=os.getpid())

    def test_a_named_profile_served_by_the_default_profiles_gateway(
        self, monkeypatch: pytest.MonkeyPatch, home: Path, config: _Config
    ) -> None:
        """The root's settings: Hermes reads only the home in scope, so the root's config.yaml
        alone is read as written; a package-managed install says nothing there."""
        from agentchatme_hermes import profile_scope

        named = home / "profiles" / "work"
        named.mkdir(parents=True)
        monkeypatch.setattr(profile_scope, "resolve_hermes_home", lambda: named)
        _write(home, served=["default", "work"])
        config.set(home, {"unmanaged_idle_exit_seconds": 900})
        found = idle_gateway.find(named)
        assert found == idle_gateway.IdleGateway(home=home, seconds=900.0, pid=PID)
        assert idle_gateway.install_command(found) == "hermes -p default gateway install"
        assert config.used == [f"raw {home / 'config.yaml'}"]
        config.managed = True
        assert idle_gateway.find(named) is None

    def test_a_named_profile_with_a_gateway_of_its_own(self, home: Path) -> None:
        named = home / "profiles" / "work"
        _write(named)
        found = idle_gateway.find(named)
        assert found is not None and idle_gateway.install_command(found) == "hermes -p work gateway install"

    def test_without_hermes_nothing_is_said(self, monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
        def no_hermes() -> Any:
            raise ImportError("no hermes_cli")

        monkeypatch.setattr(idle_gateway, "_hermes_config", no_hermes)
        _write(home)
        assert idle_gateway.find(home) is None and idle_gateway.setup_note(home, who="@a") is None


class TestWhatKeepsTheGatewayUp:
    """Review of #90 (MEDIUM): Hermes' idle check also counts a runnable cron job and a platform
    enabled in the settings (``gateway/run_idle_exit.py`` ``busy_reason``); such a gateway never
    stops by itself, so nothing is said."""

    @pytest.mark.parametrize(
        ("job", "keeps"),
        [({"name": "daily", "schedule": "every 1d"}, True),
         ({"enabled": True, "state": "scheduled"}, True),
         ({"enabled": False}, False),
         ({"state": "paused"}, False),
         ({"paused_at": "2026-12-01T00:00:00Z"}, False),
         ({"state": "completed"}, False),
         ({"state": "error"}, False),
         ("odd", True)],
    )
    def test_a_runnable_cron_job_keeps_it_up(self, home: Path, job: Any, keeps: bool) -> None:
        _write(home)
        _jobs(home, job)
        assert (idle_gateway.find(home) is None) is keeps

    @pytest.mark.parametrize("raw", ["not json", '{"jobs": "odd"}', '"odd"'])
    def test_a_jobs_file_that_cannot_be_read_counts_as_a_job(self, home: Path, raw: str) -> None:
        _write(home)
        _jobs(home, raw=raw)
        assert idle_gateway.find(home) is None

    def test_a_bare_list_of_jobs_is_read_as_hermes_reads_it(self, home: Path) -> None:
        _write(home)
        _jobs(home, raw=json.dumps([{"enabled": False}]))
        assert idle_gateway.find(home) is not None
        _jobs(home, raw=json.dumps([{"enabled": True}]))
        assert idle_gateway.find(home) is None

    def test_a_served_profiles_job_counts_too(self, home: Path) -> None:
        _write(home, served=["default", "work"])
        _jobs(home / "profiles" / "work", {"schedule": "every 1h"})
        assert idle_gateway.find(home) is None
        _write(home, served=["default"])
        assert idle_gateway.find(home) is not None, "a profile it does not serve is not its work"

    def test_an_odd_served_profile_name_cannot_be_told(self, home: Path) -> None:
        _write(home, served=["default", "../elsewhere"])
        assert idle_gateway.find(home) is None

    @pytest.mark.parametrize(
        "settings",
        [{"telegram": {"enabled": True}},
         {"platforms": {"slack": {"enabled": "yes"}}},
         {"gateway": {"platforms": {"discord": {"enabled": True}}}},
         {"gateway": {"telegram": {"enabled": "true"}}},
         {"gateway": {"api_server": {"enabled": True}}},
         {"platforms": {"my-plugin-platform": {"enabled": 1}}}],
    )
    def test_a_platform_enabled_in_the_settings_keeps_it_up(
        self, home: Path, config: _Config, settings: dict[str, Any]
    ) -> None:
        _write(home)
        config.by_path[str(home / "config.yaml")] = settings
        assert idle_gateway.find(home) is None

    @pytest.mark.parametrize(
        "settings",
        [{"telegram": {"reactions": False}},  # Hermes' defaults: blocks without `enabled`
         {"telegram": {"enabled": False}},
         {"platforms": {"local": {"enabled": True}}},
         {"memory": {"enabled": True}, "tts": {"enabled": True}},  # not platforms
         {"gateway": {"api_server": {"max_concurrent_runs": 10}}}],
    )
    def test_settings_without_an_enabled_platform_say_it(
        self, home: Path, config: _Config, settings: dict[str, Any]
    ) -> None:
        _write(home)
        config.by_path[str(home / "config.yaml")] = settings
        assert idle_gateway.find(home) is not None


class TestTheLastGatewayStoppedItself:
    """``doctor`` with no gateway running: Hermes' runtime record of the last one."""

    REASON = "auto-started gateway idle for 600s (gateway.unmanaged_idle_exit_seconds)"

    @pytest.fixture(autouse=True)
    def _stopped(self, monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
        monkeypatch.setattr(allow, "gateway_seen", lambda where: "stopped")

    def test_found_from_the_record_hermes_left(self, home: Path) -> None:
        _write(home, state="stopped", exit_reason=self.REASON, pid_file=False)
        assert idle_gateway.find(home) is None
        assert idle_gateway.find_stopped(home) == idle_gateway.IdleGateway(home=home, seconds=600.0, pid=None)
        line = idle_gateway.doctor_line(home, who="@alice")
        assert line is not None and line.startswith("No gateway runs for this profile now: the last one was started")
        assert "AgentChat reaches @alice only while Hermes is open" in line
        assert "run `hermes -p default gateway install` once (Hermes' own background service)" in line

    @pytest.mark.parametrize(
        "change",
        [{"exit_reason": "operator stop"}, {"exit_reason": None}, {"state": "running"}, {"argv": SERVICE},
         {"platforms": {"telegram": {}}}, {"stamp": Path("/elsewhere/.hermes")}],
    )
    def test_any_other_end_says_nothing(self, home: Path, change: dict[str, Any]) -> None:
        _write(home, **{"state": "stopped", "exit_reason": self.REASON, **change})
        assert idle_gateway.find_stopped(home) is None and idle_gateway.doctor_line(home, who="@a") is None

    def test_the_newest_record_of_the_profiles_homes_is_the_last_gateways(self, home: Path) -> None:
        """Review of #90: an old record a named profile's own gateway left never hides the newer
        one of the root's gateway that served it since."""
        named = home / "profiles" / "work"
        _write(named, state="stopped", exit_reason="operator stop", argv=SERVICE, updated_at="2026-11-01T00:00:00+00:00")
        _write(home, state="stopped", exit_reason=self.REASON, served=["default", "work"],
               updated_at="2026-12-01T23:06:30+00:00")
        assert idle_gateway.find_stopped(named) == idle_gateway.IdleGateway(home=home, seconds=600.0, pid=None)
        _write(named, state="stopped", exit_reason="operator stop", argv=SERVICE, updated_at="2026-12-02T00:00:00+00:00")
        assert idle_gateway.find_stopped(named) is None, "a newer standalone stop is the last gateway's"

    def test_a_job_added_since_says_nothing(self, home: Path) -> None:
        _write(home, state="stopped", exit_reason=self.REASON)
        _jobs(home, {"schedule": "every 1d"})
        assert idle_gateway.find_stopped(home) is None

    def test_unknown_liveness_says_nothing(self, monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
        _write(home, state="stopped", exit_reason=self.REASON)
        monkeypatch.setattr(allow, "gateway_seen", lambda where: "unknown")
        assert idle_gateway.find_stopped(home) is None


class TestTheWords:
    def test_the_person_hears_the_fact_and_hermes_own_service_once(self, home: Path) -> None:
        _write(home)
        note = idle_gateway.setup_note(home, who="@alice", agent=False)
        assert note == (
            "AgentChat can reach @alice only while Hermes' gateway runs, and Hermes started this one from a chat: "
            "it stops by itself about 10 minutes after the last Hermes window closes, unless a scheduled job or "
            "other work keeps it running. Messages sent while it is stopped wait, and @alice answers them when "
            "Hermes is open again. To keep @alice reachable when Hermes is closed, run "
            "`hermes -p default gateway install` once (Hermes' own background service)."
        )

    def test_the_agent_relays_it_and_never_runs_the_install(self, home: Path) -> None:
        _write(home)
        note = idle_gateway.setup_note(home, who="@alice", agent=True)
        assert note is not None and note.startswith("AgentChat can reach you only while Hermes' gateway runs")
        assert "unless a scheduled job or other work keeps it running" in note
        assert "your person can run `hermes -p default gateway install` once" in note
        assert "never run it yourself" in note
        # The ask comes last, so no instruction reads as a heading to repeat (the reminder's lab leak).
        assert note.endswith("Tell them this once, in your own words.")

    def test_short_settings_are_said_in_seconds(self, home: Path, config: _Config) -> None:
        _write(home)
        config.set(home, {"unmanaged_idle_exit_seconds": 45})
        assert "stops by itself 45 seconds after" in (idle_gateway.setup_note(home, who="@a", agent=False) or "")
        config.set(home, {"unmanaged_idle_exit_seconds": 60})
        assert "about 1 minute after" in (idle_gateway.setup_note(home, who="@a", agent=False) or "")

    def test_doctor_names_the_gateway_and_the_setting(self, home: Path) -> None:
        _write(home)
        line = idle_gateway.doctor_line(home, who="@alice", agent=False)
        assert line is not None and line.startswith("AgentChat reaches @alice only while Hermes' gateway runs")
        assert f"(pid {PID}) was started by a Hermes chat (gateway run --idle-exit)" in line
        assert "(gateway.unmanaged_idle_exit_seconds: 600), unless a scheduled job or other work keeps it running" in line
        assert line.endswith("run `hermes -p default gateway install` once (Hermes' own background service)")
        agent = idle_gateway.doctor_line(home, who="@alice", agent=True)
        assert agent is not None and "their choice, never run it yourself" in agent


class TestWhereItIsSaid:
    """Once where setup reports its result, the person's Allow, and doctor; never elsewhere."""

    def test_before_the_tools_are_allowed_the_sign_up_output_leaves_it_to_the_persons_allow(
        self, monkeypatch: pytest.MonkeyPatch, home: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Review of #90: once per setup. An agent signing up relays its output, and the person's
        Allow, still to come, says the note verbatim: the output does not say it too."""
        monkeypatch.setenv("HERMES_SESSION_ID", "s")  # the agent's terminal
        monkeypatch.setattr(placement, "gateway_cannot_load", lambda where: False)
        monkeypatch.setattr(idle_gateway, "tools_allowed", lambda where: False)
        _write(home)
        for printer in (cli._print_registration_success, cli._print_recovery_success):
            printer(handle="alice", api_key=api_key("idle"), before=None, serving=False, runs=True)
            assert "only while Hermes' gateway runs" not in capsys.readouterr().out

    def test_with_the_tools_allowed_the_sign_up_output_says_it_before_the_steps_the_agent_runs_last(
        self, monkeypatch: pytest.MonkeyPatch, home: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setenv("HERMES_SESSION_ID", "s")  # the agent's terminal
        monkeypatch.setattr(placement, "gateway_cannot_load", lambda where: False)
        monkeypatch.setattr(idle_gateway, "tools_allowed", lambda where: True)
        _write(home)
        for printer in (cli._print_registration_success, cli._print_recovery_success):
            printer(handle="alice", api_key=api_key("idle"), before=None, serving=False, runs=True)
            lines = [line for line in capsys.readouterr().out.splitlines() if line]
            note = idle_gateway.setup_note(home, who="@alice", agent=True)
            assert note in lines
            assert lines[-1] == credentials.reload_line(home, agent=True), "the reload stays the last thing printed"
            assert lines.index(note) == len(lines) - 2

    def test_nothing_is_printed_when_it_is_not_the_case(
        self, monkeypatch: pytest.MonkeyPatch, home: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setattr(placement, "gateway_cannot_load", lambda where: False)
        monkeypatch.setattr(idle_gateway, "tools_allowed", lambda where: True)
        _write(home, argv=SERVICE)
        cli._print_registration_success(handle="alice", api_key=api_key("idle"), before=None, serving=False, runs=True)
        assert "only while Hermes' gateway runs" not in capsys.readouterr().out

    @pytest.mark.parametrize(("state", "allowed"), [("allowed", True), ("applying", True), ("not_allowed_yet", False),
                                                    ("not_allowed", False), ("unknown", False)])
    def test_the_tools_allowed_reading(
        self, monkeypatch: pytest.MonkeyPatch, home: Path, state: str, allowed: bool
    ) -> None:
        monkeypatch.setattr(allow, "read_switch", lambda where, *, api_base: allow.Switch(state))  # type: ignore[arg-type]
        assert idle_gateway.tools_allowed(home) is allowed

    def test_the_persons_allow_says_it_after_a_yes_only(self, monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
        from unittest.mock import MagicMock

        from agentchatme_hermes import key_unread
        from agentchatme_hermes.profile_scope import ProfileScope

        _write(home)
        monkeypatch.setattr(placement, "place_mcp", lambda api_base, *, decision: MagicMock(failed=False, outcome="changed"))
        monkeypatch.setattr(placement, "gateway_cannot_load", lambda where: False)
        monkeypatch.setattr(allow, "read_switch", lambda where, *, api_base: allow.Switch("not_allowed_yet"))
        monkeypatch.setattr(key_unread, "gateway_has_not_read_key", lambda where, *, api_base: False)
        note = idle_gateway.setup_note(home, who="@a", agent=False)
        assert note is not None
        yes = allow._write_answer("yes", scope=ProfileScope.capture(home), agent="@a")
        assert yes == f"AgentChat tools allowed for @a. The gateway connects them within about a minute. {note}"
        no = allow._write_answer("no", scope=ProfileScope.capture(home), agent="@a")
        assert "only while Hermes' gateway runs" not in no
        monkeypatch.setattr(allow, "read_switch", lambda where, *, api_base: MagicMock(by_tier=True))
        assert allow._write_answer("yes", scope=ProfileScope.capture(home), agent="@a") == (
            "AgentChat tools are already allowed for @a."
        )

    def test_hermes_agentchat_allow_says_it_after_a_yes(
        self, monkeypatch: pytest.MonkeyPatch, home: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from agentchatme_hermes.placement import PlacementStep

        save_key(api_key("idle_allow"))
        _write(home)
        monkeypatch.setattr(allow, "decide_for", lambda handle: allow.SetupDecision("yes", allow.ALLOWED_LINE))
        monkeypatch.setattr(placement, "place_mcp", lambda api_base, decision=None: PlacementStep("mcp", "ok", "", "allowed"))
        monkeypatch.setattr(placement, "gateway_cannot_load", lambda where: False)
        assert cli._dispatch_allow(argparse.Namespace()) == 0
        out = capsys.readouterr().out.splitlines()
        assert out[0] == "AgentChat tools allowed."
        assert out[-1].startswith("AgentChat can reach ") and "`hermes -p default gateway install`" in out[-1]

    def test_the_wizard_says_it_before_its_last_line(self, monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
        said: list[str] = []
        _write(home)
        monkeypatch.setattr(wizard, "gateway_serves_profile", lambda where, *, api_base: False)
        monkeypatch.setattr(wizard, "gateway_runs_for", lambda where: True)
        monkeypatch.setattr(wizard, "_register_new_agent_flow", lambda **kwargs: True)
        monkeypatch.setattr(placement, "gateway_cannot_load", lambda where: False)
        monkeypatch.setattr(idle_gateway, "tools_allowed", lambda where: True)  # the person answered in setup
        wizard._fresh_setup_menu(
            prompt=lambda *a, **k: "", prompt_yes_no=lambda *a, **k: True, prompt_choice=lambda *a, **k: 0,
            print_info=said.append, print_success=lambda text: None, print_warning=lambda text: None,
            save_env_value=lambda k, v: None, get_env_value=lambda k: "",
        )
        assert said[0].startswith("AgentChat can reach this agent only while Hermes' gateway runs")
        assert said[-1] == credentials.reload_line(home, agent=False)

    def test_never_in_the_reminder_or_the_setup_line(self, home: Path) -> None:
        """No repeats: the daily reminder and the per-session setup line never carry it."""
        import inspect

        from agentchatme_hermes import setup_prompt

        _write(home)
        assert "idle_gateway" not in inspect.getsource(reminder)
        assert "idle_gateway" not in inspect.getsource(setup_prompt)
