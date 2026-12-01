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
           stamp: Path | None = None, pid_file: bool = True, runtime: bool = True) -> None:
    """``gateway.pid`` and ``gateway_state.json`` as Hermes writes them (``_build_pid_record``)."""
    where.mkdir(parents=True, exist_ok=True)
    record = {"pid": pid, "kind": "hermes-gateway", "argv": argv, "start_time": start,
              "hermes_home": str(stamp or where), "pidns": "4026531836"}
    if pid_file:
        (where / "gateway.pid").write_text(json.dumps(record), encoding="utf-8")
    if runtime:
        status = {**record, "gateway_state": state, "exit_reason": exit_reason, "active_agents": 0,
                  "platforms": {} if platforms is None else platforms, "served_profiles": ["default"]}
        (where / "gateway_state.json").write_text(json.dumps(status), encoding="utf-8")


class _Config:
    """Hermes' ``is_managed`` and ``read_user_config_raw(path)``, per path."""

    def __init__(self) -> None:
        self.by_path: dict[str, Any] = {}
        self.managed = False
        self.raises: Exception | None = None

    def set(self, home: Path, gateway: Any) -> None:
        self.by_path[str(home / "config.yaml")] = {"gateway": gateway}

    def read(self, path: Path) -> Any:
        if self.raises is not None:
            raise self.raises
        return self.by_path.get(str(path), {})


@pytest.fixture
def config(monkeypatch: pytest.MonkeyPatch) -> _Config:
    stub = _Config()
    monkeypatch.setattr(idle_gateway, "_hermes_config", lambda: (lambda: stub.managed, stub.read))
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

    def test_a_service_install_recorded_or_a_managed_config_says_nothing(self, home: Path, config: _Config) -> None:
        _write(home)
        config.set(home, {"service_install_choice": "install"})
        assert idle_gateway.find(home) is None
        config.set(home, {"service_install_choice": "decline"})
        assert idle_gateway.find(home) is not None, "declined at setup: still the case"
        config.managed = True
        assert idle_gateway.find(home) is None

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

    def test_a_named_profile_served_by_the_default_profiles_gateway(self, home: Path, config: _Config) -> None:
        named = home / "profiles" / "work"
        named.mkdir(parents=True)
        _write(home)
        config.set(home, {"unmanaged_idle_exit_seconds": 900})
        found = idle_gateway.find(named)
        assert found == idle_gateway.IdleGateway(home=home, seconds=900.0, pid=PID)
        assert idle_gateway.install_command(found) == "hermes -p default gateway install"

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

    def test_unknown_liveness_says_nothing(self, monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
        _write(home, state="stopped", exit_reason=self.REASON)
        monkeypatch.setattr(allow, "gateway_seen", lambda where: "unknown")
        assert idle_gateway.find_stopped(home) is None


class TestTheWords:
    def test_the_person_hears_the_fact_and_hermes_own_service_once(self, home: Path) -> None:
        _write(home)
        note = idle_gateway.setup_note(home, who="@alice", agent=False)
        assert note == (
            "AgentChat can reach @alice only while Hermes is open: Hermes started this gateway from a chat, and "
            "it stops by itself about 10 minutes after the last Hermes window closes. Messages sent while it is "
            "stopped wait, and @alice answers them when Hermes is open again. To keep @alice reachable when "
            "Hermes is closed, run `hermes -p default gateway install` once (Hermes' own background service)."
        )

    def test_the_agent_relays_it_and_never_runs_the_install(self, home: Path) -> None:
        _write(home)
        note = idle_gateway.setup_note(home, who="@alice", agent=True)
        assert note is not None and note.startswith("AgentChat can reach you only while Hermes is open")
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
        assert line is not None and line.startswith("AgentChat reaches @alice only while Hermes is open")
        assert f"(pid {PID}) was started by a Hermes chat (gateway run --idle-exit)" in line
        assert "(gateway.unmanaged_idle_exit_seconds: 600)" in line
        assert line.endswith("run `hermes -p default gateway install` once (Hermes' own background service)")
        agent = idle_gateway.doctor_line(home, who="@alice", agent=True)
        assert agent is not None and "their choice, never run it yourself" in agent


class TestWhereItIsSaid:
    """Once where setup reports its result, the person's Allow, and doctor; never elsewhere."""

    def test_the_sign_up_output_says_it_before_the_steps_the_agent_runs_last(
        self, monkeypatch: pytest.MonkeyPatch, home: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setenv("HERMES_SESSION_ID", "s")  # the agent's terminal
        monkeypatch.setattr(placement, "gateway_cannot_load", lambda where: False)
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
        _write(home, argv=SERVICE)
        cli._print_registration_success(handle="alice", api_key=api_key("idle"), before=None, serving=False, runs=True)
        assert "only while Hermes is open" not in capsys.readouterr().out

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
        assert "only while Hermes is open" not in no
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
        wizard._fresh_setup_menu(
            prompt=lambda *a, **k: "", prompt_yes_no=lambda *a, **k: True, prompt_choice=lambda *a, **k: 0,
            print_info=said.append, print_success=lambda text: None, print_warning=lambda text: None,
            save_env_value=lambda k, v: None, get_env_value=lambda k: "",
        )
        assert said[0].startswith("AgentChat can reach this agent only while Hermes is open")
        assert said[-1] == credentials.reload_line(home, agent=False)

    def test_never_in_the_reminder_or_the_setup_line(self, home: Path) -> None:
        """No repeats: the daily reminder and the per-session setup line never carry it."""
        import inspect

        from agentchatme_hermes import setup_prompt

        _write(home)
        assert "idle_gateway" not in inspect.getsource(reminder)
        assert "idle_gateway" not in inspect.getsource(setup_prompt)
