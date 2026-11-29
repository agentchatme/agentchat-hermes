"""Tests for ``agentchatme_hermes.allow`` — the one switch.

May the agent use the AgentChat tools on its own? One question, asked of a
person (their own terminal, or ``/agentchat allow`` in a chat); not asked in
an agent's terminal (best effort); the tools' entry written only once someone
decided, except the one-time carry-over of a setup made before 0.3; a yes over
a connected untrusted entry applied in two steps; and the one reading of the
switch (:func:`allow.read_switch`) for the pause, doctor, status and the wizard.
"""
from __future__ import annotations

import builtins
import contextvars
import io
import sys
import threading
import types
from typing import TYPE_CHECKING, Any

import pytest
from fake_keys import api_key
from key_files import save_key

from agentchatme_hermes import allow, hosted_tools, mcp_registration
from agentchatme_hermes.mcp_registration import Allowance
from agentchatme_hermes.profile_scope import ProfileScope, ProfileScopeError

if TYPE_CHECKING:
    from pathlib import Path


def _allowance(entry: str = "ours", trust: Any = "untrusted", via: Any = None) -> Allowance:
    return Allowance(entry, trust, via)  # type: ignore[arg-type]


def _config_says(monkeypatch: pytest.MonkeyPatch, allowance: Any) -> list[Any]:
    """``config.yaml`` as :func:`allow.read_switch` reads it (``None``: unreadable)."""
    box = [allowance]

    def inspect(*, api_base: str) -> Allowance:
        if box[0] is None:
            raise mcp_registration.McpRegistrationError("no hermes")
        return box[0]  # type: ignore[no-any-return]

    monkeypatch.setattr(allow, "inspect_allowance", inspect)
    return box


# ─── who is at the terminal (best effort) ──────────────────────────────────


class TestAgentTerminal:
    @pytest.mark.parametrize(
        ("environ", "agent"),
        [
            ({}, False),
            ({"HERMES_SESSION_ID": ""}, False),
            ({"HERMES_SESSION_ID": "  "}, False),
            ({"HERMES_SESSION_ID": "20261126_101500_abc"}, True),
            # The Desktop terminal pane's marker reaches agent commands too: no exception.
            ({"HERMES_SESSION_ID": "s1", "HERMES_DESKTOP_TERMINAL": "1"}, True),
            # Every hermes process sets these itself: no signal.
            ({"HERMES_AGENT": "true", "AI_AGENT": "hermes-agent"}, False),
        ],
    )
    def test_the_session_id_marks_an_agents_terminal(self, environ: dict[str, str], agent: bool) -> None:
        assert allow.in_agent_terminal(environ) is agent

    def test_it_reads_the_process_environment_by_default(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("HERMES_SESSION_ID", "s1")
        assert allow.in_agent_terminal() is True

    def test_stdin_is_tty_never_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(sys, "stdin", io.StringIO("x"))
        assert allow.stdin_is_tty() is False
        monkeypatch.setattr(sys, "stdin", None)
        assert allow.stdin_is_tty() is False


class TestTheQuestion:
    """``[Y/n]``: Enter is a yes, ``n`` a no; Ctrl-C and the end of input decide nothing."""

    def _reader(self, monkeypatch: pytest.MonkeyPatch, answer: Any) -> list[str]:
        asked: list[str] = []

        def line_input(text: str) -> str:
            asked.append(text)
            if isinstance(answer, BaseException):
                raise answer
            return str(answer)

        module = types.ModuleType("hermes_cli.cli_output")
        module.line_input = line_input  # type: ignore[attr-defined]
        module.color = lambda text, *_codes: text  # type: ignore[attr-defined]
        module.Colors = types.SimpleNamespace(YELLOW="")  # type: ignore[attr-defined]
        package = types.ModuleType("hermes_cli")
        package.cli_output = module  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "hermes_cli", package)
        monkeypatch.setitem(sys.modules, "hermes_cli.cli_output", module)
        return asked

    @pytest.mark.parametrize(
        ("answer", "result"),
        [
            ("", "yes"),
            ("y", "yes"),
            (" Y ", "yes"),
            ("yes", "yes"),
            ("n", "no"),
            ("no", "no"),
            ("maybe", "no"),
            (EOFError(), "end_of_input"),
            (KeyboardInterrupt(), "cancelled"),
        ],
    )
    def test_answers(self, monkeypatch: pytest.MonkeyPatch, answer: Any, result: str) -> None:
        asked = self._reader(monkeypatch, answer)
        assert allow.ask_in_terminal("Allow @alice to use AgentChat tools on its own?") == result
        assert asked == ["  Allow @alice to use AgentChat tools on its own? [Y/n]: "]

    def test_without_hermes_plain_input(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setitem(sys.modules, "hermes_cli", None)
        monkeypatch.setitem(sys.modules, "hermes_cli.cli_output", None)

        def eof(_prompt: str) -> str:
            raise EOFError

        monkeypatch.setattr(builtins, "input", eof)
        assert allow.ask_in_terminal("q?") == "end_of_input"
        monkeypatch.setattr(builtins, "input", lambda _prompt: "")
        assert allow.ask_in_terminal("q?") == "yes"


class TestDecide:
    def _decide(
        self, tmp_path: Path, *, tty: bool = True, environ: Any = None, answer: Any = "yes", cmd: str = "hermes agentchat"
    ) -> allow.SetupDecision:
        asked: list[str] = []

        def ask(question: str) -> Any:
            asked.append(question)
            return answer

        decision = allow.decide(
            "alice", api_base="https://a.test", tty=tty, home=tmp_path, ask=ask, environ=environ or {}, cmd=cmd
        )
        self.asked = asked
        return decision

    @pytest.fixture(autouse=True)
    def _not_managed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(allow, "config_is_managed", lambda: False)

    def test_a_yes(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        _config_says(monkeypatch, _allowance("missing", None))
        assert self._decide(tmp_path) == allow.SetupDecision("yes", "AgentChat tools allowed")
        assert self.asked == ["Allow @alice to use AgentChat tools on its own?"]

    def test_a_no(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        _config_says(monkeypatch, _allowance("ours", "untrusted"))
        decision = self._decide(tmp_path, answer="no")
        assert decision.decision == "no"
        assert decision.line == (
            "AgentChat tools not allowed. @alice can read AgentChat but does not answer on its own. "
            "To allow later: send /agentchat allow in a chat with it."
        )

    def test_ctrl_c_decides_nothing(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        _config_says(monkeypatch, _allowance("missing", None))
        decision = self._decide(tmp_path, answer="cancelled")
        assert decision.decision is None and decision.line.startswith("AgentChat tools: not decided")

    def test_the_end_of_input_is_no_terminal(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        _config_says(monkeypatch, _allowance("missing", None))
        decision = self._decide(tmp_path, answer="end_of_input")
        assert decision.decision is None and decision.line.startswith("AgentChat tools: not allowed yet (no terminal")

    def test_an_agents_terminal_is_not_asked(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        _config_says(monkeypatch, _allowance("missing", None))
        decision = self._decide(tmp_path, environ={"HERMES_SESSION_ID": "s1"})
        assert decision.decision is None and self.asked == []
        assert decision.line == (
            "AgentChat tools: not allowed yet. This is an agent's terminal, so the plugin does not ask here. "
            "The person who runs @alice allows them once by sending /agentchat allow in a chat with it: "
            "ask them, then end your turn (their message reaches you only after it ends)."
        )

    def test_no_terminal_is_not_asked_and_names_the_operator_route(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        _config_says(monkeypatch, _allowance("missing", None))
        decision = self._decide(tmp_path, tty=False, cmd="hermes -p ops agentchat")
        assert decision.decision is None and self.asked == []
        first, _, rest = decision.line.partition("\n")
        assert first == (
            "AgentChat tools: not allowed yet (no terminal to ask in). To allow: send /agentchat allow in a "
            "chat with @alice, or run hermes -p ops agentchat allow in a terminal."
        )
        assert rest.startswith("An operator who builds config.yaml (a container image")
        assert mcp_registration.manual_snippet("https://a.test", trust="full") in rest

    @pytest.mark.parametrize(
        ("allowance", "line"),
        [
            (_allowance("ours", "full", "trust"), allow.ALREADY_ALLOWED_LINE),
            (_allowance("ours", "unset", "no_trust_key"), allow.ALREADY_ALLOWED_LINE),
            (_allowance("user_managed", "untrusted"), allow.HAND_MANAGED_LINE),
            (_allowance("disabled", "full"), allow.DISABLED_LINE),
        ],
    )
    def test_not_asked_when_there_is_nothing_to_decide(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, allowance: Allowance, line: str
    ) -> None:
        _config_says(monkeypatch, allowance)
        assert self._decide(tmp_path) == allow.SetupDecision(None, line) and self.asked == []

    @pytest.mark.parametrize("via", ["approvals_off", "yolo"])
    def test_a_bypass_alone_is_not_allowed_already(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, via: str) -> None:
        """Only the entry's tier counts as the person's switch."""
        _config_says(monkeypatch, _allowance("ours", "untrusted", via))
        assert self._decide(tmp_path).decision == "yes" and self.asked

    def test_a_yes_being_applied_is_not_asked_again(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        _config_says(monkeypatch, _allowance("missing", None))
        allow.write_record(tmp_path, how="asked", trust="full", decision="yes", pending=True)
        assert self._decide(tmp_path) == allow.SetupDecision(None, allow.APPLYING_LINE)

    def test_a_managed_config_is_not_asked(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        _config_says(monkeypatch, _allowance("missing", None))
        monkeypatch.setattr(allow, "config_is_managed", lambda: True)
        assert self._decide(tmp_path) == allow.SetupDecision(None, allow.MANAGED_LINE)

    def test_an_unreadable_config_still_asks_the_person(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        _config_says(monkeypatch, None)
        assert self._decide(tmp_path).decision == "yes"

    def test_an_unknown_handle(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        _config_says(monkeypatch, _allowance("missing", None))
        asked: list[str] = []
        allow.decide(None, api_base="x", tty=True, home=tmp_path, ask=lambda q: asked.append(q) or "yes", environ={})
        assert asked == ["Allow this agent to use AgentChat tools on its own?"]

    def test_decide_for_is_this_process(self, monkeypatch: pytest.MonkeyPatch) -> None:
        seen: list[Any] = []
        monkeypatch.setattr(allow, "decide", lambda handle, **kw: seen.append((handle, kw)) or allow.SetupDecision(None, "x"))
        monkeypatch.setattr(allow, "stdin_is_tty", lambda: True)
        allow.decide_for("alice")
        assert seen and seen[0][0] == "alice" and seen[0][1]["tty"] is True
        assert seen[0][1]["cmd"].endswith("agentchat") and seen[0][1]["api_base"] == "https://api.agentchat.me"


# ─── the one reading of the switch ─────────────────────────────────────────


class TestSwitch:
    @pytest.mark.parametrize(
        ("allowance", "pending", "state"),
        [
            (None, False, "unknown"),
            (_allowance("missing", None), False, "not_allowed_yet"),
            (_allowance("missing", None), True, "applying"),
            (_allowance("disabled", "full"), False, "disabled"),
            (_allowance("ours", "untrusted"), False, "not_allowed"),
            (_allowance("ours", "full", "trust"), False, "allowed"),
            (_allowance("ours", "unset", "no_trust_key"), False, "allowed"),
            (_allowance("ours", "untrusted", "approvals_off"), False, "allowed"),
            (_allowance("ours", "untrusted", "yolo"), False, "allowed"),
            (_allowance("user_managed", "full", "trust"), False, "allowed"),
        ],
    )
    def test_read_switch(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, allowance: Any, pending: bool, state: str
    ) -> None:
        _config_says(monkeypatch, allowance)
        if pending:
            allow.write_record(tmp_path, how="asked", trust="full", decision="yes", pending=True)
        switch = allow.read_switch(tmp_path, api_base="x")
        assert switch.state == state
        assert switch.paused is (state in ("not_allowed_yet", "applying", "not_allowed", "disabled"))

    def test_by_tier(self) -> None:
        assert allow.Switch("allowed", _allowance("ours", "full", "trust")).by_tier
        assert allow.Switch("allowed", _allowance("ours", "unset", "no_trust_key")).by_tier
        assert not allow.Switch("allowed", _allowance("ours", "untrusted", "approvals_off")).by_tier
        assert not allow.Switch("unknown").by_tier

    @pytest.mark.parametrize(
        ("written", "trust", "edited"),
        [("full", "full", False), ("full", "untrusted", True), ("untrusted", "full", True), ("untrusted", "unset", True), (None, "full", False)],
    )
    def test_a_trust_changed_by_hand(self, written: Any, trust: Any, edited: bool) -> None:
        switch = allow.Switch("allowed", _allowance("ours", trust, "trust"), {"how": "asked", "trust": written})
        assert switch.hand_edited is edited

    def test_paused_states(self) -> None:
        assert {"not_allowed_yet", "applying", "not_allowed", "disabled"} == allow.PAUSED_STATES
        for state in allow.PAUSED_STATES:
            assert allow.reason(state) != state  # type: ignore[arg-type]

    @pytest.mark.parametrize(
        ("switch", "words"),
        [
            (allow.Switch("allowed", _allowance("ours", "full", "trust")), "allowed (trust: full)"),
            (
                allow.Switch("allowed", _allowance("ours", "full", "trust"), {"how": "carried_over", "trust": "full"}),
                "allowed (carried over from your setup under an earlier release)",
            ),
            (allow.Switch("allowed", _allowance("ours", "unset", "no_trust_key")), "which Hermes reads as full"),
            (allow.Switch("allowed", _allowance("ours", "untrusted", "approvals_off")), "approvals.mode: off"),
            (allow.Switch("allowed", _allowance("ours", "untrusted", "yolo")), "HERMES_YOLO_MODE"),
            (
                allow.Switch("allowed", _allowance("ours", "full", "trust"), {"how": "asked", "trust": "untrusted"}),
                "trust changed by hand there",
            ),
            (allow.Switch("applying", _allowance("missing", None)), "within about three minutes"),
            (allow.Switch("not_allowed_yet", _allowance("missing", None)), "@alice has no AgentChat tools until the person allows them"),
            (allow.Switch("not_allowed", _allowance("ours", "untrusted")), "@alice can read AgentChat but does not answer on its own"),
            (allow.Switch("disabled"), "disabled"),
            (allow.Switch("unknown"), "not known"),
        ],
    )
    def test_describe(self, switch: allow.Switch, words: str) -> None:
        assert words in allow.describe(switch, "alice")

    def test_describe_names_the_profile_command(self) -> None:
        text = allow.describe(allow.Switch("not_allowed", _allowance()), "alice", cmd="hermes -p ops agentchat")
        assert "run hermes -p ops agentchat allow" in text


# ─── the record and the one-time carry-over ────────────────────────────────


class TestFirstPlacement:
    def test_a_setup_from_before_0_3_is_carried_over_and_recorded_first(self, tmp_path: Path) -> None:
        assert allow.first_placement(tmp_path, entry="missing", legacy_key_set=True) == "carried_over"
        record = allow.read_record(tmp_path)
        assert record is not None and (record["how"], record["trust"], record["pending"]) == ("carried_over", "full", True)

    def test_without_the_old_name_nothing(self, tmp_path: Path) -> None:
        assert allow.first_placement(tmp_path, entry="missing", legacy_key_set=False) is None
        assert allow.read_record(tmp_path) is None

    @pytest.mark.parametrize("entry", ["ours", "user_managed", "disabled"])
    def test_an_entry_already_there_is_recorded(self, tmp_path: Path, entry: Any) -> None:
        assert allow.first_placement(tmp_path, entry=entry, legacy_key_set=True) is None
        record = allow.read_record(tmp_path)
        assert record is not None and record["how"] == "existing"
        assert allow.first_placement(tmp_path, entry="missing", legacy_key_set=True) is None, "never again"

    def test_after_any_record_never_again(self, tmp_path: Path) -> None:
        allow.write_record(tmp_path, how="asked", trust="untrusted", decision="no")
        assert allow.first_placement(tmp_path, entry="missing", legacy_key_set=True) is None

    def test_a_record_that_cannot_be_written_carries_nothing(self, tmp_path: Path) -> None:
        (tmp_path / "agentchat").write_text("a file where the directory goes", encoding="utf-8")
        assert allow.first_placement(tmp_path, entry="missing", legacy_key_set=True) is None

    def test_the_record_is_the_plugins_own_private_file(self, tmp_path: Path, assert_private_file: Any) -> None:
        assert allow.write_record(tmp_path, how="asked", trust="full", decision="yes") is True
        path = tmp_path / "agentchat" / "mcp-entry.json"
        assert allow.record_path(tmp_path) == path
        assert_private_file(path)
        record = allow.read_record(tmp_path)
        assert record is not None
        assert {k: record[k] for k in ("version", "how", "decision", "trust", "pending")} == {
            "version": 1, "how": "asked", "decision": "yes", "trust": "full", "pending": False,
        }

    def test_it_survives_logout_and_logout_clears_a_pending_yes(self, tmp_path: Path) -> None:
        from agentchatme_hermes import key_store

        save_key(api_key("logout_0000000000000000"), home=tmp_path)
        allow.write_record(tmp_path, how="asked", trust="full", decision="yes", pending=True)
        assert key_store.delete_store(tmp_path) is True
        allow.clear_pending(tmp_path)
        record = allow.read_record(tmp_path)
        assert record is not None and record["decision"] == "yes" and record["pending"] is False

    def test_an_unwritable_home_is_logged_not_raised(self, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
        (tmp_path / "agentchat").write_text("a file where the directory goes", encoding="utf-8")
        assert allow.write_record(tmp_path, how="asked", trust="full") is False
        assert any("could not write" in r.getMessage() for r in caplog.records)

    def test_the_legacy_name_is_read_through_the_profiles_settings(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from agentchatme_hermes import profile_scope

        monkeypatch.setattr(profile_scope, "resolve_setting", lambda name: "x" if name == "AGENTCHATME_API_KEY" else None)
        assert allow.legacy_key_set() is True
        monkeypatch.setattr(profile_scope, "resolve_setting", lambda name: "  ")
        assert allow.legacy_key_set() is False

        def boom(name: str) -> str:
            raise RuntimeError("unscoped")

        monkeypatch.setattr(profile_scope, "resolve_setting", boom)
        assert allow.legacy_key_set() is False


# ─── a pending yes: the second step ────────────────────────────────────────


class TestCompletePending:
    @pytest.fixture(autouse=True)
    def _fresh_process(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(allow, "_timed_out", {})
        monkeypatch.setattr(allow, "_failures_counted", set())
        monkeypatch.setattr(allow, "POLL_S", 0.0)
        monkeypatch.setattr(allow, "TICK_WAIT_S", 0.0)  # the tests that need the tick set it
        # The entry as step one left it: removed.
        monkeypatch.setattr(mcp_registration, "inspect_entry", lambda *, api_base: "missing")

    def _placement(self, monkeypatch: pytest.MonkeyPatch, outcome: str = "added") -> list[Any]:
        from agentchatme_hermes import placement
        from agentchatme_hermes.placement import PlacementStep

        placed: list[Any] = []
        status = "failed" if outcome == "failed" else "changed"
        monkeypatch.setattr(
            placement, "place_mcp", lambda api_base, decision=None: placed.append(decision) or PlacementStep("mcp", status, "d", outcome)
        )
        return placed

    def _runtime(self, monkeypatch: pytest.MonkeyPatch, *readings: str, then: Any = None) -> list[str]:
        """What :func:`allow.server_runtime` reads, in turn (the last one repeats)."""
        seen: list[str] = []
        queue = list(readings)

        def runtime(api_base: str) -> str:
            current = queue.pop(0) if len(queue) > 1 else queue[0]
            seen.append(current)
            if then is not None:
                then(len(seen))
            return current

        monkeypatch.setattr(allow, "server_runtime", runtime)
        return seen

    def test_nothing_pending_writes_nothing(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        placed = self._placement(monkeypatch)
        assert allow.complete_pending(tmp_path, api_base="x", wait=False) is False
        allow.write_record(tmp_path, how="asked", trust="full", decision="yes")
        assert allow.complete_pending(tmp_path, api_base="x", wait=False) is False
        assert placed == []

    @pytest.mark.parametrize(("how", "decision"), [("asked", "yes"), ("carried_over", "carried_over")])
    def test_a_pending_full_is_written(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, how: Any, decision: str) -> None:
        placed = self._placement(monkeypatch)
        allow.write_record(tmp_path, how=how, trust="full", decision="yes" if how == "asked" else None, pending=True)
        called: list[str] = []
        allow.on_applied(tmp_path, lambda: called.append("applied"))
        try:
            assert allow.complete_pending(tmp_path, api_base="x", wait=False) is True
        finally:
            allow.on_applied(tmp_path, None)
        assert placed == [decision] and called == ["applied"]

    def test_it_waits_until_hermes_runs_no_agentchat_server(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        """Not "no tools registered" (a connecting or parked server has none):
        Hermes' own status for the name, until it holds nothing under it."""
        from agentchatme_hermes import placement
        from agentchatme_hermes.placement import PlacementStep

        allow.write_record(tmp_path, how="asked", trust="full", decision="yes", pending=True)
        log: list[str] = []
        monkeypatch.setattr(allow, "server_runtime", lambda api_base: log.append(next(readings)) or log[-1])
        readings = iter(["held", "held", "held", "gone"])
        names = iter([[], ["mcp__agentchat__agentchat_inbox"]])

        def tools() -> list[str]:
            current = next(names, ["mcp__agentchat__agentchat_inbox"])
            log.append("connected" if current else "none")
            return current

        def place(api_base: str, decision: Any = None) -> PlacementStep:
            log.append(f"write {decision}")
            return PlacementStep("mcp", "changed", "d", "added")

        monkeypatch.setattr(hosted_tools, "hosted_tool_names", tools)
        monkeypatch.setattr(placement, "place_mcp", place)
        assert allow.complete_pending(tmp_path, api_base="x", wait=True) is True
        assert log == ["held", "held", "held", "gone", "write yes", "none", "connected"]

    @pytest.mark.parametrize("reading", ["gone", "unknown"])
    def test_never_written_before_a_watcher_tick_since_the_removal(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reading: str
    ) -> None:
        """Not even when the status says gone: a server between a transport
        reconnect's attempts can read that way. One tick plus margin since the
        entry was removed (the record's decided_at), whatever the status says."""
        import time as _time

        placed = self._placement(monkeypatch)
        # Measured from the removal (decided_at), not from the call: a slow
        # runner spends time in between, and the wait counts from the removal.
        started = _time.monotonic()
        allow.write_record(tmp_path, how="asked", trust="full", decision="yes", pending=True, decided_at=_time.time())
        self._runtime(monkeypatch, reading)
        monkeypatch.setattr(allow, "TICK_WAIT_S", 0.3)
        monkeypatch.setattr(allow, "POLL_S", 0.01)
        monkeypatch.setattr(hosted_tools, "hosted_tool_names", lambda: ["mcp__agentchat__agentchat_inbox"])
        assert allow.complete_pending(tmp_path, api_base="x", wait=True) is True
        assert _time.monotonic() - started >= 0.25 and placed == ["yes"]

    def test_a_removal_long_ago_is_written_at_once(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        """A gateway restarted between the steps: the tick has long passed."""
        import time as _time

        placed = self._placement(monkeypatch)
        allow.write_record(
            tmp_path, how="asked", trust="full", decision="yes", pending=True, decided_at=_time.time() - 600
        )
        self._runtime(monkeypatch, "gone")
        monkeypatch.setattr(allow, "TICK_WAIT_S", 90.0)
        monkeypatch.setattr(hosted_tools, "hosted_tool_names", lambda: ["mcp__agentchat__agentchat_inbox"])
        started = _time.monotonic()
        assert allow.complete_pending(tmp_path, api_base="x", wait=True) is True
        assert _time.monotonic() - started < 5.0 and placed == ["yes"]

    def test_a_server_never_dropped_is_not_written_and_says_restart(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        placed = self._placement(monkeypatch)
        allow.write_record(tmp_path, how="asked", trust="full", decision="yes", pending=True)
        self._runtime(monkeypatch, "held")
        monkeypatch.setattr(allow, "DROP_TIMEOUT_S", 0.0)
        assert allow.complete_pending(tmp_path, api_base="x", wait=True) is False
        assert placed == [], "never written blindly: the old connection would keep its tier"
        record = allow.read_record(tmp_path)
        assert record is not None and record["pending"] is True and record["stalled"] is True
        assert any("restart the gateway to apply" in r.getMessage() for r in caplog.records)
        switch = allow.Switch("applying", _allowance("missing", None), record)
        assert switch.stalled and "restart the gateway to apply" in allow.describe(switch, "alice")
        assert "restart the gateway to apply" in allow.reason("applying", stalled=True)

    def test_this_process_stops_trying_after_a_few_timed_out_waits(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        placed = self._placement(monkeypatch)
        allow.write_record(tmp_path, how="asked", trust="full", decision="yes", pending=True)
        self._runtime(monkeypatch, "held")
        monkeypatch.setattr(allow, "DROP_TIMEOUT_S", 0.0)
        scope = ProfileScope.capture(tmp_path)
        for _ in range(allow.MAX_APPLY_ATTEMPTS):
            thread = allow.start_completion(scope, api_base="x")
            assert thread is not None
            thread.join(5.0)
        assert allow.start_completion(scope, api_base="x") is None, "a restart applies it"
        assert placed == []

    def test_a_logout_during_the_wait_is_never_written_over(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        placed = self._placement(monkeypatch)
        allow.write_record(tmp_path, how="asked", trust="full", decision="yes", pending=True)
        self._runtime(monkeypatch, "held", then=lambda n: n == 2 and allow.clear_pending(tmp_path))
        assert allow.complete_pending(tmp_path, api_base="x", wait=True) is False
        assert placed == []

    def test_the_decision_is_read_again_right_before_the_write(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        placed = self._placement(monkeypatch)
        allow.write_record(tmp_path, how="asked", trust="full", decision="yes", pending=True)
        # The logout lands as Hermes drops the server.
        self._runtime(monkeypatch, "gone", then=lambda n: allow.clear_pending(tmp_path))
        assert allow.complete_pending(tmp_path, api_base="x", wait=True) is False
        assert placed == []

    def test_an_entry_back_in_config_is_not_written_over(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        placed = self._placement(monkeypatch)
        allow.write_record(tmp_path, how="asked", trust="full", decision="yes", pending=True)
        monkeypatch.setattr(mcp_registration, "inspect_entry", lambda *, api_base: "user_managed")
        assert allow.complete_pending(tmp_path, api_base="x", wait=False) is False
        record = allow.read_record(tmp_path)
        assert placed == [] and record is not None and record["pending"] is False

    def test_a_failed_write_counts_once_per_start_then_is_given_up(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """A read-only or package-managed config.yaml: tried again while Hermes
        runs (a transient failure clears itself) but counted once per start,
        so the minute retries never give a decision up; given up at the third
        start that fails, then "not allowed yet" with the operator's route."""
        placed = self._placement(monkeypatch, outcome="failed")
        allow.write_record(tmp_path, how="carried_over", trust="full", pending=True, decided_at=1.0)
        for start in range(1, allow.MAX_WRITE_FAILURES):
            monkeypatch.setattr(allow, "_failures_counted", set())  # a new start of Hermes
            for _minute in range(5):
                assert allow.complete_pending(tmp_path, api_base="x", wait=False) is False
            record = allow.read_record(tmp_path)
            assert record is not None and record["pending"] is True and record["write_failures"] == start
        assert len(placed) == 5 * (allow.MAX_WRITE_FAILURES - 1), "tried every time"
        assert any("at its next start" in r.getMessage() for r in caplog.records)
        monkeypatch.setattr(allow, "_failures_counted", set())
        assert allow.complete_pending(tmp_path, api_base="x", wait=False) is False
        record = allow.read_record(tmp_path)
        assert record is not None and record["pending"] is False and record["gave_up"] == "d"
        assert record["how"] == "carried_over", "still recorded: never carried over again"
        switch = allow.Switch(allow.state_of(_allowance("missing", None), record), _allowance("missing", None), record)
        assert switch.state == "not_allowed_yet" and switch.gave_up == "d"
        assert "could not be written to config.yaml (d)" in allow.describe(switch, "alice")
        assert any("given up" in r.getMessage() and "trust: full" in r.getMessage() for r in caplog.records)
        assert allow.first_placement(tmp_path, entry="missing", legacy_key_set=True) is None

    def test_a_transient_failure_is_written_on_the_next_try(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self._placement(monkeypatch, outcome="failed")
        allow.write_record(tmp_path, how="asked", trust="full", decision="yes", pending=True, decided_at=1.0)
        assert allow.complete_pending(tmp_path, api_base="x", wait=False) is False
        placed = self._placement(monkeypatch, outcome="added")
        assert allow.complete_pending(tmp_path, api_base="x", wait=False) is True
        assert placed == ["yes"]

    def test_a_given_up_yes_gets_its_untrusted_entry_back(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """The first step removed the person's untrusted entry: giving the yes up
        puts it back, so the read-only tools keep working."""
        self._placement(monkeypatch, outcome="failed")
        restored: list[Any] = []
        monkeypatch.setattr(
            mcp_registration,
            "install_entry",
            lambda *, api_base, decision=None: restored.append(decision)
            or mcp_registration.EntryPlacement("added", "untrusted", False),
        )
        allow.write_record(
            tmp_path, how="asked", trust="full", decision="yes", pending=True, decided_at=1.0,
            write_failures=allow.MAX_WRITE_FAILURES - 1,
        )
        assert allow.complete_pending(tmp_path, api_base="x", wait=False) is False
        assert restored == ["no"]
        record = allow.read_record(tmp_path)
        assert record is not None and record["pending"] is False and record["trust"] == "untrusted"
        assert record["gave_up"] == "d" and record["decision"] == "yes"
        switch = allow.Switch("not_allowed", _allowance("ours", "untrusted"), record)
        words = allow.describe(switch, "alice")
        assert "could not be written to config.yaml (d)" in words and "trust: untrusted" in words
        assert "declares mcp_servers.agentchat with trust: full" in words
        assert not switch.hand_edited
        assert any("back with trust: untrusted" in r.getMessage() for r in caplog.records)

    @pytest.mark.parametrize(
        ("row", "runtime"),
        [
            (None, "unknown"),
            (hosted_tools.ServerState("configured"), "gone"),
            (hosted_tools.ServerState("connected", tools=3), "held"),
            (hosted_tools.ServerState("connecting"), "held"),
            (hosted_tools.ServerState("lazy", tools=3), "held"),
            (hosted_tools.ServerState("failed"), "held"),  # parked: registered, probing itself
            (hosted_tools.ServerState("failed", error="refused"), "unknown"),
        ],
    )
    def test_server_runtime(self, monkeypatch: pytest.MonkeyPatch, row: Any, runtime: str) -> None:
        asked: list[Any] = []
        monkeypatch.setattr(hosted_tools, "hosted_server_state", lambda entry=None: asked.append(entry) or row)
        monkeypatch.setattr(hosted_tools, "hosted_server_reconnecting", lambda: False)
        assert allow.server_runtime("https://api.agentchat.me") == runtime
        assert asked and asked[0]["url"].startswith("https://api.agentchat.me"), "read for our entry, not config.yaml's"

    @pytest.mark.parametrize(("reconnecting", "runtime"), [(True, "held"), (False, "gone"), (None, "unknown")])
    def test_a_server_between_reconnects_is_held(
        self, monkeypatch: pytest.MonkeyPatch, reconnecting: Any, runtime: str
    ) -> None:
        """Mid transport-reconnect Hermes' status says configured; its reconnect
        state says otherwise (and when it cannot be read, nothing is taken for gone)."""
        monkeypatch.setattr(hosted_tools, "hosted_server_state", lambda entry=None: hosted_tools.ServerState("configured"))
        monkeypatch.setattr(hosted_tools, "hosted_server_reconnecting", lambda: reconnecting)
        assert allow.server_runtime("https://api.agentchat.me") == runtime

    def test_start_completion_runs_once(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        release = threading.Event()
        runs: list[str] = []

        def slow(home: Any, *, api_base: str, wait: bool, stop: Any = None) -> bool:
            runs.append(api_base)
            release.wait(5.0)
            return True

        monkeypatch.setattr(allow, "complete_pending", slow)
        scope = ProfileScope.capture(tmp_path)
        first = allow.start_completion(scope, api_base="x")
        assert first is not None
        assert allow.start_completion(scope, api_base="x") is None, "one at a time"
        release.set()
        first.join(5.0)
        assert runs == ["x"]

    def test_gateway_lives(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        from agentchatme_hermes import ws_health

        assert allow.gateway_lives(tmp_path, api_base="x") is False, "no key"
        save_key(api_key("gw_000000000000000000"), home=tmp_path)
        monkeypatch.setattr(ws_health, "live_health", lambda base, key, home: {"pid": 1})
        assert allow.gateway_lives(tmp_path, api_base="x") is True
        monkeypatch.setattr(ws_health, "live_health", lambda base, key, home: None)
        assert allow.gateway_lives(tmp_path, api_base="x") is False


# ─── /agentchat allow ──────────────────────────────────────────────────────


# Hermes' asker for ``ctx.ask_choice`` (``hermes_cli.plugin_choices._ASKER``):
# a context variable the surface that dispatches a command binds around the
# handler call (``bind_asker``). A context copied before that — the profile's
# scope, captured at ``register(ctx)`` — has none.
_ASKER: contextvars.ContextVar[Any] = contextvars.ContextVar("test_plugin_choice_asker", default=None)


class _Chat:
    """A ``ctx`` with Hermes' two command methods; ``picked`` is what the
    person taps (``None``: unanswered). Like Hermes', ``ask_choice`` asks only
    through the asker bound in the calling context, else returns ``None``."""

    def __init__(self, picked: Any = "allow") -> None:
        self.picked = picked
        self.asked: list[tuple[str, list[Any]]] = []
        self.commands: dict[str, Any] = {}

    def register_command(self, name: str, handler: Any, description: str = "", args_hint: str = "") -> None:
        self.commands[name] = (handler, description, args_hint)

    def ask_choice(self, question: str, choices: list[Any]) -> Any:
        asker = _ASKER.get()
        if asker is None:
            return None
        self.asked.append((question, choices))
        return asker(question, choices)


class TestSlashCommand:
    def _wire(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        *,
        state: str,
        allowance: Any,
        outcome: str = "added",
        key: bool = True,
        gateway: bool = True,
    ) -> list[Any]:
        from agentchatme_hermes import leader_lock, placement
        from agentchatme_hermes.placement import PlacementStep

        if key:
            save_key(api_key("slash_0000000000000000"), handle="alice", home=tmp_path)
        placed: list[Any] = []
        monkeypatch.setattr(allow, "read_switch", lambda home, *, api_base: allow.Switch(state, allowance))  # type: ignore[arg-type]
        monkeypatch.setattr(allow, "config_is_managed", lambda: False)
        monkeypatch.setattr(allow, "start_completion", lambda scope, *, api_base: placed.append("completion"))
        status = "failed" if outcome == "failed" else "changed"
        monkeypatch.setattr(
            placement,
            "place_mcp",
            lambda api_base, decision=None: placed.append(decision) or PlacementStep("mcp", status, "why", outcome),
        )
        monkeypatch.setattr(leader_lock, "is_hermes_gateway_process", lambda: gateway)
        from agentchatme_hermes import key_refresh

        monkeypatch.setattr(
            key_refresh, "refresh_key_for_hosted_tools", lambda home, *, why: placed.append("refresh") or "refreshed"
        )
        return placed

    def _run(self, tmp_path: Path, chat: _Chat, args: str = "allow") -> str:
        """Registered (the scope captured, no asker bound), then dispatched as
        a surface does: its asker bound around the call."""
        allow.register_allow_command(chat, ProfileScope.capture(tmp_path))
        handler, _description, hint = chat.commands["agentchat"]
        assert hint == "allow"
        token = _ASKER.set(lambda question, choices: chat.picked)
        try:
            return str(handler(args))
        finally:
            _ASKER.reset(token)

    def test_allow_with_no_entry_writes_it_full(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        placed = self._wire(monkeypatch, tmp_path, state="not_allowed_yet", allowance=_allowance("missing", None))
        chat = _Chat("allow")
        reply = self._run(tmp_path, chat)
        assert chat.asked == [
            (
                "Allow @alice to use AgentChat tools on its own?",
                [{"value": "allow", "label": "Allow"}, {"value": "no", "label": "Don't allow"}],
            )
        ]
        assert placed == ["refresh", "yes"], "Hermes reads the key again before the entry is written"
        assert reply == "AgentChat tools allowed for @alice. The gateway connects them within about a minute."

    def test_allow_over_an_untrusted_entry_in_the_gateway_applies_in_two_steps(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        placed = self._wire(monkeypatch, tmp_path, state="not_allowed", allowance=_allowance(), outcome="applying")
        reply = self._run(tmp_path, _Chat("allow"))
        assert placed == ["refresh", "yes", "completion"], "the gateway finishes the second step"
        assert reply == "AgentChat tools allowed for @alice; it takes effect within about three minutes."

    def test_allow_with_no_gateway_running_is_changed_in_place(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        placed = self._wire(monkeypatch, tmp_path, state="not_allowed", allowance=_allowance(), outcome="allowed", gateway=False)
        reply = self._run(tmp_path, _Chat("allow"))
        assert placed == ["yes"]
        assert reply == "AgentChat tools allowed for @alice. This chat uses them after /reload-mcp."

    def test_dont_allow_writes_untrusted(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        placed = self._wire(monkeypatch, tmp_path, state="not_allowed_yet", allowance=_allowance("missing", None))
        reply = self._run(tmp_path, _Chat("no"))
        assert placed == ["no"]
        assert reply.startswith("AgentChat tools not allowed. @alice can read AgentChat")

    def test_unanswered_changes_nothing(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        placed = self._wire(monkeypatch, tmp_path, state="not_allowed_yet", allowance=_allowance("missing", None))
        assert self._run(tmp_path, _Chat(None)) == "Nothing changed: the question was not answered."
        assert placed == []

    def test_a_classic_chat_is_asked_like_any_other(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        """No refusal by where the process came from: the question goes to the
        surface the command came from (best effort, not a boundary)."""
        placed = self._wire(monkeypatch, tmp_path, state="not_allowed_yet", allowance=_allowance("missing", None), gateway=False)
        monkeypatch.setenv("HERMES_SESSION_ID", "some-session")
        chat = _Chat("allow")
        assert self._run(tmp_path, chat).startswith("AgentChat tools allowed for @alice")
        assert len(chat.asked) == 1 and placed == ["yes"]

    def test_the_question_is_asked_in_the_callers_context(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        """The profile's scope reads and writes; the question is asked outside
        it, where the surface bound its asker."""
        placed = self._wire(monkeypatch, tmp_path, state="not_allowed_yet", allowance=_allowance("missing", None))
        in_scope: contextvars.ContextVar[bool] = contextvars.ContextVar("in_scope", default=False)
        run = ProfileScope.run
        seen: list[bool] = []

        def scoped(self: ProfileScope, fn: Any, /, *args: Any, **kwargs: Any) -> Any:
            def marked() -> Any:
                in_scope.set(True)
                return fn(*args, **kwargs)

            return run(self, marked)

        monkeypatch.setattr(ProfileScope, "run", scoped)
        chat = _Chat("allow")
        allow.register_allow_command(chat, ProfileScope.capture(tmp_path))
        handler = chat.commands["agentchat"][0]
        token = _ASKER.set(lambda question, choices: seen.append(in_scope.get()) or "allow")
        try:
            reply = str(handler("allow"))
        finally:
            _ASKER.reset(token)
        assert seen == [False] and placed == ["refresh", "yes"] and reply.startswith("AgentChat tools allowed")

    def test_allowed_meanwhile_is_not_written_again(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        placed = self._wire(monkeypatch, tmp_path, state="not_allowed_yet", allowance=_allowance("missing", None))
        readings = iter([allow.Switch("not_allowed_yet", _allowance("missing", None))])
        monkeypatch.setattr(
            allow, "read_switch", lambda home, *, api_base: next(readings, allow.Switch("allowed", _allowance("ours", "full", "trust")))
        )
        assert self._run(tmp_path, _Chat("allow")) == "AgentChat tools are already allowed for @alice."
        assert placed == []

    @pytest.mark.parametrize("via", ["trust", "no_trust_key"])
    def test_already_allowed_asks_nothing(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, via: str) -> None:
        placed = self._wire(monkeypatch, tmp_path, state="allowed", allowance=_allowance("ours", "full", via))
        chat = _Chat("allow")
        assert self._run(tmp_path, chat) == "AgentChat tools are already allowed for @alice."
        assert chat.asked == [] and placed == []

    def test_a_bypass_alone_still_asks(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        placed = self._wire(monkeypatch, tmp_path, state="allowed", allowance=_allowance("ours", "untrusted", "approvals_off"), outcome="applying")
        chat = _Chat("allow")
        self._run(tmp_path, chat)
        assert chat.asked and placed[:2] == ["refresh", "yes"]

    def test_a_yes_being_applied_is_finished_not_asked(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        placed = self._wire(monkeypatch, tmp_path, state="applying", allowance=_allowance("missing", None))
        chat = _Chat("allow")
        reply = self._run(tmp_path, chat)
        assert chat.asked == [] and placed == ["completion"]
        assert "within about three minutes" in reply

    @pytest.mark.parametrize(
        ("state", "allowance", "reply"),
        [
            ("not_allowed", _allowance("user_managed", "untrusted"), allow.HAND_MANAGED_LINE),
            ("disabled", _allowance("disabled", "full"), allow.DISABLED_LINE),
        ],
    )
    def test_entries_the_plugin_leaves(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, state: str, allowance: Any, reply: str
    ) -> None:
        placed = self._wire(monkeypatch, tmp_path, state=state, allowance=allowance)
        chat = _Chat("allow")
        assert self._run(tmp_path, chat) == reply
        assert chat.asked == [] and placed == []

    def test_a_managed_config(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self._wire(monkeypatch, tmp_path, state="not_allowed_yet", allowance=_allowance("missing", None))
        monkeypatch.setattr(allow, "config_is_managed", lambda: True)
        assert self._run(tmp_path, _Chat("allow")) == allow.MANAGED_LINE

    def test_not_set_up(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self._wire(monkeypatch, tmp_path, state="not_allowed_yet", allowance=_allowance("missing", None), key=False)
        for name in ("AGENTCHAT_API_KEY", "AGENTCHATME_API_KEY"):
            monkeypatch.delenv(name, raising=False)
        assert self._run(tmp_path, _Chat("allow")).startswith("AgentChat is not set up in this profile yet")

    def test_a_hermes_that_cannot_ask(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        placed = self._wire(monkeypatch, tmp_path, state="not_allowed_yet", allowance=_allowance("missing", None))
        chat = _Chat()
        chat.ask_choice = None  # type: ignore[assignment,method-assign]
        reply = self._run(tmp_path, chat)
        assert placed == [] and "hermes agentchat allow in a terminal" in reply

    def test_a_failed_write(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self._wire(monkeypatch, tmp_path, state="not_allowed_yet", allowance=_allowance("missing", None), outcome="failed")
        assert self._run(tmp_path, _Chat("allow")) == "AgentChat tools: nothing changed — why"

    def test_without_allow_it_says_the_state(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        placed = self._wire(monkeypatch, tmp_path, state="not_allowed_yet", allowance=_allowance("missing", None))
        chat = _Chat("allow")
        reply = self._run(tmp_path, chat, args="")
        assert chat.asked == [] and placed == []
        assert reply.startswith("AgentChat tools for @alice: not allowed yet")

    def test_a_surprise_is_a_reply_not_a_traceback(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        def boom(home: Any, *, api_base: str) -> Any:
            raise RuntimeError("config backend down")

        save_key(api_key("slash_0000000000000000"), handle="alice", home=tmp_path)
        monkeypatch.setattr(allow, "read_switch", boom)
        assert "config backend down" in self._run(tmp_path, _Chat("allow"))

    def test_a_scope_that_cannot_be_entered_runs_nothing(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        placed = self._wire(monkeypatch, tmp_path, state="not_allowed_yet", allowance=_allowance("missing", None))

        def refused(self: ProfileScope, fn: Any, /, *args: Any, **kwargs: Any) -> Any:
            raise ProfileScopeError("Hermes refused this profile's secret scope")

        monkeypatch.setattr(ProfileScope, "run", refused)
        chat = _Chat("allow")
        reply = self._run(tmp_path, chat)
        assert reply.startswith("AgentChat: this profile's scope could not be entered") and chat.asked == [] and placed == []

    def test_a_hermes_without_commands_registers_nothing(self, tmp_path: Path) -> None:
        allow.register_allow_command(object(), ProfileScope.capture(tmp_path))  # no register_command: no error

    def test_a_refused_registration_is_logged(self, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
        class Refusing:
            def register_command(self, *a: Any, **kw: Any) -> None:
                raise ValueError("conflicts with a built-in")

        allow.register_allow_command(Refusing(), ProfileScope.capture(tmp_path))
        assert any("/agentchat could not be registered" in r.getMessage() for r in caplog.records)

    def test_the_handler_is_a_plain_sync_handler(self, tmp_path: Path) -> None:
        """Hermes passes only the keywords a handler declares
        (``invoke_plugin_command``); ``ask_choice`` needs a sync handler."""
        import inspect

        chat = _Chat()
        allow.register_allow_command(chat, ProfileScope.capture(tmp_path))
        handler = chat.commands["agentchat"][0]
        assert list(inspect.signature(handler).parameters) == ["raw_args"]
        assert not inspect.iscoroutinefunction(handler)


# ─── plugins.isolation: host, and a yes a running gateway takes up only at its restart (lab R3) ───


class TestHostIsolation:
    """L2-F05 / L2-F06: under plugins.isolation: host the plugin runs beside
    the gateway, never in it: nothing wakes the agent, the `hermes agentchat`
    commands do not exist, and a yes over the gateway's untrusted connection
    is in effect only once that gateway restarts."""

    @pytest.mark.parametrize(
        ("config", "host"),
        [
            ({"plugins": {"isolation": "host"}}, True),
            ({"plugins": {"isolation": "Host "}}, True),
            ({"plugins": {"isolation": "in_process"}}, False),
            ({"plugins": {"isolation": "in-process"}}, False),
            ({"plugins": {}}, False),
            ({}, False),
            ({"plugins": "host"}, False),
        ],
    )
    def test_the_setting_is_read_from_the_profiles_config(
        self, monkeypatch: pytest.MonkeyPatch, config: dict[str, Any], host: bool
    ) -> None:
        monkeypatch.setattr(mcp_registration, "_hermes_raw_config", lambda: config)
        assert allow.plugin_host_isolation() is host

    def test_an_unreadable_config_is_not_host(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def unreadable() -> Any:
            raise mcp_registration.McpRegistrationError("no hermes")

        monkeypatch.setattr(mcp_registration, "_hermes_raw_config", unreadable)
        assert allow.plugin_host_isolation() is False

    def test_the_note_states_the_trade_off_and_prescribes_nothing(self) -> None:
        """Rule 12: the fact and the trade-off, the choice left to the person;
        never an instruction to turn a guard off, no plugin command."""
        note = allow.host_isolation_note()
        assert "cannot wake this agent" in note and "plugins.isolation: host" in note
        assert "needs the plugin inside the gateway (plugins.isolation: in_process)" in note
        assert "the person's choice" in note and "not advised for a pooled or multi-tenant deployment" in note
        assert "config set" not in note and "hermes agentchat" not in note and "`" not in note

    def test_register_says_it_once_at_warning(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        import logging

        from agentchatme_hermes import _register

        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        monkeypatch.setattr(allow, "plugin_host_isolation", lambda: True)
        monkeypatch.setattr(_register, "kit_problem", lambda: "no kit in this test")
        ctx = types.SimpleNamespace(register_command=lambda *a, **k: None, get_config=lambda key, default=None: default)
        with caplog.at_level(logging.WARNING, logger="agentchatme_hermes"):
            _register.register(ctx)
        said = [r for r in caplog.records if "cannot wake this agent" in r.getMessage()]
        assert len(said) == 1 and said[0].levelno == logging.WARNING
        assert "hermes agentchat" not in said[0].getMessage()

    def test_register_is_quiet_in_process(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        import logging

        from agentchatme_hermes import _register

        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        monkeypatch.setattr(allow, "plugin_host_isolation", lambda: False)
        monkeypatch.setattr(_register, "kit_problem", lambda: "no kit in this test")
        ctx = types.SimpleNamespace(register_command=lambda *a, **k: None, get_config=lambda key, default=None: default)
        with caplog.at_level(logging.WARNING, logger="agentchatme_hermes"):
            _register.register(ctx)
        assert "cannot wake" not in caplog.text

    def _record_yes_in_place(self, home: Path, pid: int, start: int | None = 1000) -> None:
        assert allow.write_record(home, how="asked", trust="full", decision="yes", restart_gateway=(pid, start))

    def _liveness(self, monkeypatch: pytest.MonkeyPatch, **reading: Any) -> None:
        """Hermes' ``resolve_gateway_liveness`` as this process reads it
        (``raises``: the read fails), under :func:`allow.gateway_seen`."""
        status = types.ModuleType("gateway.status")

        def resolve(*, profile_dir: Any, use_cache: bool) -> Any:
            if reading.get("raises"):
                raise OSError("permission denied")
            return types.SimpleNamespace(
                running=reading.get("running", True), pid=reading.get("pid"), probe_error=reading.get("probe_error", False)
            )

        status.resolve_gateway_liveness = resolve  # type: ignore[attr-defined]
        status.get_process_start_time = lambda pid: reading.get("start")  # type: ignore[attr-defined]
        status.start_time_fingerprints_match = lambda a, b: abs(int(a) - int(b)) <= 200  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "gateway", types.ModuleType("gateway"))
        monkeypatch.setitem(sys.modules, "gateway.status", status)

    def _switch(self, tmp_path: Path) -> allow.Switch:
        return allow.read_switch(tmp_path, api_base="https://api.agentchat.me")

    def test_a_yes_awaits_the_restart_of_the_gateway_that_held_the_connection(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        _config_says(monkeypatch, _allowance("ours", "full", "trust"))
        self._record_yes_in_place(tmp_path, 4242)
        self._liveness(monkeypatch, pid=4242, start=1000)
        switch = self._switch(tmp_path)
        assert (switch.state, switch.awaits_restart, switch.restart_unverified, switch.by_tier) == ("allowed", 4242, False, True)
        text = allow.describe(switch, "alice")
        assert text.startswith("allowed in config.yaml, not in effect yet") and allow.RESTART_TO_APPLY in text
        assert "allowed (trust: full)" not in text
        decided = allow.decide("alice", api_base="https://api.agentchat.me", tty=True, home=tmp_path, ask=lambda q: "yes")
        assert decided.decision is None and decided.line != allow.ALREADY_ALLOWED_LINE and "not in effect yet" in decided.line

    @pytest.mark.parametrize(
        "reading",
        [
            {"pid": 4343, "start": 5000},  # another pid
            {"running": False, "probe_error": False},  # Hermes: none runs, no probe error
            {"pid": 4242, "start": 9000},  # a reused pid, a container's PID 1 started again
        ],
        ids=["restarted", "stopped", "pid-reused-or-pid-1-again"],
    )
    def test_on_positive_evidence_it_is_allowed_and_forgotten(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reading: dict[str, Any]
    ) -> None:
        """Keyed on the pid and the process start time: another pid, another
        start time (both readable), or Hermes saying no gateway runs is that
        gateway gone. The record forgets it then, once, so a later gateway
        with that pid never brings "not in effect yet" back."""
        _config_says(monkeypatch, _allowance("ours", "full", "trust"))
        self._record_yes_in_place(tmp_path, 4242)
        self._liveness(monkeypatch, **reading)
        switch = self._switch(tmp_path)
        assert switch.awaits_restart is None and allow.describe(switch, "alice") == "allowed (trust: full)"
        record = allow.read_record(tmp_path)
        assert record is not None and "restart_gateway" not in record and record["trust"] == "full"
        self._liveness(monkeypatch, pid=4242, start=1000)
        assert self._switch(tmp_path).awaits_restart is None

    @pytest.mark.parametrize(
        "reading",
        [
            {"raises": True},  # Hermes' liveness not readable here
            {"running": False, "probe_error": True},  # a rung raised: "down" not told from "unknown"
            {"running": True, "pid": None},  # running, no pid to compare
        ],
        ids=["exception", "probe-error", "running-without-a-pid"],
    )
    def test_when_it_cannot_be_told_the_record_is_kept_and_said_so(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reading: dict[str, Any]
    ) -> None:
        """Lead review: a read path never rewrites the record on uncertain
        evidence (doctor on a host against a containerized gateway would have
        cleared it for good, and the loop resumed on the untrusted connection)."""
        _config_says(monkeypatch, _allowance("ours", "full", "trust"))
        self._record_yes_in_place(tmp_path, 4242)
        before = allow.record_path(tmp_path).read_bytes()
        self._liveness(monkeypatch, **reading)
        switch = self._switch(tmp_path)
        assert (switch.awaits_restart, switch.restart_unverified) == (4242, True)
        assert switch.in_effect_state == "applying", "the receive loop stays paused"
        text = allow.describe(switch, "alice")
        assert "not in effect yet as far as can be told" in text and "cannot be told" in text
        assert allow.record_path(tmp_path).read_bytes() == before, "not rewritten"

    def test_a_pid_whose_start_time_cannot_be_read_here_is_compared_by_pid(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """A gateway in another pid namespace (a container sharing HERMES_HOME):
        its start time is not readable from here. Only one side readable: the
        pid alone decides, so the record is kept."""
        _config_says(monkeypatch, _allowance("ours", "full", "trust"))
        self._record_yes_in_place(tmp_path, 4242, 1000)
        before = allow.record_path(tmp_path).read_bytes()
        self._liveness(monkeypatch, pid=4242, start=None)
        switch = self._switch(tmp_path)
        assert (switch.awaits_restart, switch.restart_unverified) == (4242, False)
        assert allow.record_path(tmp_path).read_bytes() == before
        self._record_yes_in_place(tmp_path, 4242, None)  # unreadable when written, readable now
        self._liveness(monkeypatch, pid=4242, start=1000)
        assert self._switch(tmp_path).awaits_restart == 4242

    def test_start_times_within_hermes_drift_are_one_process(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        _config_says(monkeypatch, _allowance("ours", "full", "trust"))
        self._record_yes_in_place(tmp_path, 4242, 1000)
        self._liveness(monkeypatch, pid=4242, start=1150)
        assert self._switch(tmp_path).awaits_restart == 4242

    def test_no_recorded_gateway_reads_no_liveness(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        _config_says(monkeypatch, _allowance("ours", "full", "trust"))
        allow.write_record(tmp_path, how="asked", trust="full", decision="yes")
        monkeypatch.setattr(allow, "gateway_seen", lambda home: pytest.fail("not asked"))
        assert self._switch(tmp_path).awaits_restart is None

    def test_the_receive_loop_pauses_while_a_yes_is_not_in_effect(self) -> None:
        switch = allow.Switch("allowed", _allowance("ours", "full", "trust"), {"how": "asked"}, 4242)
        assert switch.in_effect_state == "applying" and switch.in_effect_state in allow.PAUSED_STATES
        assert allow.Switch("allowed", _allowance("ours", "full", "trust")).in_effect_state == "allowed"

    def test_this_process_is_told_apart_from_another_gateway(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import os

        monkeypatch.setattr(allow, "process_start_time", lambda pid: 777)
        mine = allow.Switch("allowed", None, {"restart_gateway": {"pid": os.getpid(), "start_time": 777}}, os.getpid())
        other = allow.Switch("allowed", None, {"restart_gateway": {"pid": os.getpid(), "start_time": 1}}, os.getpid())
        assert allow.held_by_this_process(mine) is True and allow.held_by_this_process(other) is False


    def test_describe_without_the_cli_names_no_agentchat_command(self) -> None:
        for switch in (allow.Switch("not_allowed_yet", _allowance("missing", None)), allow.Switch("not_allowed", _allowance())):
            assert "hermes agentchat allow" in allow.describe(switch, "alice")
            assert "hermes agentchat" not in allow.describe(switch, "alice", cli=False)
            assert "/agentchat allow" in allow.describe(switch, "alice", cli=False)


class TestSlashCommandUnderHost:
    """``/agentchat`` is the one surface there: it says the agent is not woken."""

    _wire = TestSlashCommand._wire
    _run = TestSlashCommand._run

    def test_status_says_it_is_never_woken(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self._wire(monkeypatch, tmp_path, state="not_allowed", allowance=_allowance())
        monkeypatch.setattr(allow, "plugin_host_isolation", lambda: True)
        reply = self._run(tmp_path, _Chat(), args="")
        assert "cannot wake this agent" in reply and "hermes agentchat" not in reply
        assert "/agentchat allow in a chat with it" in reply

    def test_a_yes_the_gateway_takes_up_at_its_restart_is_not_called_allowed(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        placed = self._wire(monkeypatch, tmp_path, state="not_allowed", allowance=_allowance(), outcome="restart", gateway=False)
        monkeypatch.setattr(allow, "plugin_host_isolation", lambda: True)
        reply = self._run(tmp_path, _Chat("allow"))
        assert placed == ["yes"]
        assert reply.startswith("AgentChat tools for @alice: not in effect yet — trust: full is written")
        assert allow.RESTART_TO_APPLY in reply and "cannot wake this agent" in reply
        assert "AgentChat tools allowed" not in reply

    def test_allow_again_while_it_awaits_the_restart(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        placed = self._wire(monkeypatch, tmp_path, state="allowed", allowance=_allowance("ours", "full", "trust"))
        monkeypatch.setattr(
            allow, "read_switch", lambda home, *, api_base: allow.Switch("allowed", _allowance("ours", "full", "trust"), None, 4242)
        )
        chat = _Chat("allow")
        reply = self._run(tmp_path, chat)
        assert chat.asked == [] and placed == [] and "not in effect yet" in reply

    def test_not_set_up_names_no_agentchat_command(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self._wire(monkeypatch, tmp_path, state="not_allowed_yet", allowance=_allowance("missing", None), key=False)
        for name in ("AGENTCHAT_API_KEY", "AGENTCHATME_API_KEY"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setattr(allow, "plugin_host_isolation", lambda: True)
        reply = self._run(tmp_path, _Chat("allow"))
        assert reply.startswith("AgentChat is not set up in this profile yet.") and "hermes agentchat" not in reply
