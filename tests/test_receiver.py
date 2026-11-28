"""Tests for ``agentchatme_hermes.receiver`` — the kit's receive loop, hosted.

What must hold:

* the socket is the SDK's ``RealtimeClient`` as shipped: acks on receipt,
  the ``ack`` / ``heartbeat`` / ``rewake`` capabilities, Hermes' identity;
* the wedge guard replaces a socket that stays down, but never while the
  SDK waits out a delay the server asked for or retries after an auth
  rejection; a server that does not take ``rewake`` is said once;
* a crashed loop is rebuilt with backoff, and the health record says so;
* wired end to end (the real ``ReceiveLoop``, ``TextsCache`` and socket
  class, a fake API): a wake runs a cycle, a Hermes turn, the D5 record.
"""
from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest
from agentchatme import RealtimeClient
from fake_keys import api_key

from agentchatme_hermes import hosted_tools as hosted_tools_module
from agentchatme_hermes import receiver as receiver_module
from agentchatme_hermes import turn_runner as turn_runner_module
from agentchatme_hermes.agent_invoker import AgentInvoker
from agentchatme_hermes.receiver import _DISCONNECTED_RESTART_AFTER_S, Receiver, _restart_after_s
from agentchatme_hermes.texts import texts_cache
from agentchatme_hermes.types import AgentIdentity
from agentchatme_hermes.ws_health import HealthBoard, read_ws_health

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


def _config(**extra: Any) -> Any:
    return SimpleNamespace(
        api_key=api_key("receiver"),
        api_base="https://api.example.test",
        ws_url="wss://api.example.test",
        **extra,
    )


def _receiver(tmp_path: Path, invoker: Any = None, *, config: Any = None, **kwargs: Any) -> Receiver:
    inv = invoker or AgentInvoker(config=SimpleNamespace(), identity=AgentIdentity(handle="me"), runtime=SimpleNamespace())
    return Receiver(
        config=config or _config(),
        identity=AgentIdentity(handle="me"),
        invoker=inv,
        texts_factory=lambda client: texts_cache(client, tmp_path),
        **kwargs,
    )


class TestSocket:
    def test_the_sdk_socket_as_shipped(self, tmp_path: Path) -> None:
        receiver = _receiver(tmp_path)
        http = object()
        receiver._http = http  # type: ignore[assignment]
        rt = receiver._build_realtime_client()
        assert type(rt) is RealtimeClient, "no subclass, no patched seam"
        assert rt._opts.ack_on_receipt is True
        assert rt._opts.client is http, "the SDK drains and gap-fills through the HTTP client"
        assert rt._opts.client_identity.name == "hermes"
        assert {"heartbeat", "rewake"} <= set(rt._advertised_capabilities())

    def test_the_wedge_guard_waits_out_the_servers_delay(self) -> None:
        assert _restart_after_s(SimpleNamespace(state="backoff", rate_limited_ms=None)) == _DISCONNECTED_RESTART_AFTER_S
        assert _restart_after_s(SimpleNamespace(state="backoff", rate_limited_ms=600_000)) >= 600 * 1.1 + _DISCONNECTED_RESTART_AFTER_S
        assert _restart_after_s(SimpleNamespace(state="blocked", rate_limited_ms=None)) == float("inf")
        assert _restart_after_s(SimpleNamespace(state="backoff", rate_limited_ms=True)) == _DISCONNECTED_RESTART_AFTER_S

    async def test_a_socket_down_too_long_reaches_the_supervisor(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        receiver = _receiver(tmp_path)
        receiver._rt = SimpleNamespace(is_connected=False, state="backoff", rate_limited_ms=None)  # type: ignore[assignment]
        receiver._disconnected_since = 0.0
        monkeypatch.setattr(receiver_module, "_HEARTBEAT_INTERVAL_S", 0.0)
        monkeypatch.setattr(receiver_module.time, "monotonic", lambda: 151.0)
        with pytest.raises(RuntimeError, match="stayed disconnected"):
            await receiver._heartbeat_loop()

    async def test_not_while_the_server_asked_for_a_delay(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        receiver = _receiver(tmp_path)
        receiver._rt = SimpleNamespace(is_connected=False, state="backoff", rate_limited_ms=600_000)  # type: ignore[assignment]
        receiver._disconnected_since = 0.0
        ticks = {"n": 0}

        async def sleep(_s: float) -> None:
            ticks["n"] += 1
            if ticks["n"] > 2:
                raise asyncio.CancelledError

        monkeypatch.setattr(receiver_module.asyncio, "sleep", sleep)
        monkeypatch.setattr(receiver_module.time, "monotonic", lambda: 400.0)
        await receiver._heartbeat_loop()  # returns on cancel: no RuntimeError at 400 s

    def test_missing_rewake_is_said_once(self, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
        receiver = _receiver(tmp_path)
        receiver._rt = SimpleNamespace(capabilities=frozenset({"ack"}))  # type: ignore[assignment]
        with caplog.at_level(logging.WARNING, logger="agentchatme_hermes.receiver"):
            receiver._on_connect()
            receiver._on_connect()
        assert sum("rewake" in r.getMessage() for r in caplog.records) == 1
        caplog.clear()
        quiet = _receiver(tmp_path)
        quiet._rt = SimpleNamespace(capabilities=frozenset({"ack", "rewake"}))  # type: ignore[assignment]
        with caplog.at_level(logging.WARNING, logger="agentchatme_hermes.receiver"):
            quiet._on_connect()
        assert not [r for r in caplog.records if "rewake" in r.getMessage()]


class TestEvents:
    def test_cycle_and_outcome_events_are_logged_without_content(self, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
        receiver = _receiver(tmp_path)
        summary = SimpleNamespace(outcome="decided", cards=2, invites=0, reply=1, dismiss=1, defer=0, turns_started=1, turns_queued=0, turns_refused=0, paced=0, held_by_turns=0, failure=None)
        with caplog.at_level(logging.INFO, logger="agentchatme_hermes.receiver"):
            receiver._on_event({"type": "wake", "source": "wake_frame", "reason": "unanswered"})
            receiver._on_event({"type": "cycle", "summary": summary})
            receiver._on_event({"type": "turn_outcome", "outcome": SimpleNamespace(reason="answer_sent", action="record_reply"), "recorded": True})
            receiver._on_event({"type": "error", "error": RuntimeError("tray 503")})
        text = " ".join(r.getMessage() for r in caplog.records)
        assert "wake — wake_frame unanswered" in text and "cycle decided" in text and "answer_sent" in text
        assert receiver._last_error == "tray 503"


class TestCouldNotProcess:
    """The kit's could-not-process counts and the server's pauses, in the
    health record (``worker.loop.could_not_process``) that status and doctor
    read; the report logged with ids and the answer only."""

    @staticmethod
    def _report(conversation_id: str, action: str, paused_until: str | None = None, error: str | None = None) -> dict[str, Any]:
        return {
            "type": "processing_failure", "kind": "turn", "conversation_id": conversation_id,
            "through_message_id": "msg_9", "outcome": "failed", "evidence": "other_run_completed",
            "action": action, "attempts": 2, "hidden_message_ids": [], "paused_until": paused_until, "error": error,
        }

    def test_a_paused_answer_is_kept_until_it_ends_and_another_answer_drops_it(self, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
        receiver = _receiver(tmp_path)
        future = "2099-01-01T00:00:00.000Z"
        with caplog.at_level(logging.INFO, logger="agentchatme_hermes.receiver"):
            receiver._on_event(self._report("conv_bad", "paused", future))
            receiver._on_event(self._report("conv_old", "paused", "2020-01-01T00:00:00.000Z"))
            receiver._on_event(self._report("conv_x", "paused", future, error="503 upstream"))
        paused = receiver.worker_status()["loop"]["could_not_process"]["paused"]
        assert paused == [{"conversation_id": "conv_bad", "until": future}], "an ended pause and a failed report are not shown"
        text = " ".join(r.getMessage() for r in caplog.records)
        assert "could not process — reported conv=conv_bad" in text and f"until {future}" in text
        assert "the report for conv=conv_x" in text and "503 upstream" in text
        receiver._on_event(self._report("conv_bad", "retry"))
        assert receiver.worker_status()["loop"]["could_not_process"]["paused"] == [], "it went again: no longer paused"

    def test_recent_trouble_is_timed_for_doctor(self, tmp_path: Path) -> None:
        receiver = _receiver(tmp_path)
        before = time.time()
        receiver._on_event(self._report("conv_x", "none", error="503 upstream"))
        receiver._on_event({"type": "runtime_check", "ok": False, "detail": "the model answered with no text"})
        receiver._on_event({"type": "cycle", "summary": SimpleNamespace(outcome="decided", split_stopped=True, failure=None)})
        section = receiver.worker_status()["loop"]["could_not_process"]
        assert section["last_report_error_at"] >= before and section["last_split_stopped_at"] >= before
        assert section["last_runtime_check"]["ok"] is False and section["last_runtime_check"]["detail"] == "the model answered with no text"

    def test_the_kits_counts_go_to_the_health_record_and_survive_a_restart(self, tmp_path: Path) -> None:
        receiver = _receiver(tmp_path)
        counters = {
            "processing_failures": 3, "failures_reported": 2, "failure_report_errors": 1, "failures_waiting": 1,
            "reruns": 1, "runtime_checks_ok": 1, "runtime_checks_failed": 0, "gate_splits": 1,
            "split_calls_ok": 1, "split_calls_failed": 1, "splits_stopped": 0,
            "failure_actions": {"retry": 1, "hidden": 1}, "turns_active": 0,
        }
        receiver._receive_loop = SimpleNamespace(  # type: ignore[assignment]
            status=lambda: SimpleNamespace(last_cycle=None, recent_cycles=[], counters=counters, coalescer={"state": "idle"}, socket=None)
        )
        section = receiver.worker_status()["loop"]["could_not_process"]
        assert section["failures_reported"] == 2 and section["failure_actions"] == {"retry": 1, "hidden": 1}
        assert section["split_calls_failed"] == 1 and section["paused"] == []
        assert "turns_active" not in section
        receiver._receive_loop = None
        assert receiver.worker_status()["loop"]["could_not_process"]["failures_reported"] == 2, "kept across a restart"

    def test_the_runtime_check_reaches_the_loop(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        import agentchatme

        monkeypatch.setattr(agentchatme, "AsyncAgentChatClient", _AsyncApi)
        passed = _deadlines(monkeypatch)
        inv = AgentInvoker(config=SimpleNamespace(), identity=AgentIdentity(handle="me"), runtime=SimpleNamespace())
        receiver = _receiver(tmp_path, inv)
        _offline(receiver, monkeypatch)
        receiver.start()
        try:
            assert _until(lambda: receiver._receive_loop is not None)
        finally:
            receiver.stop()
        assert passed["check_runtime"] == inv.check_runtime


class TestSupervision:
    def test_a_crashed_loop_is_rebuilt_and_the_health_record_says_so(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        board = HealthBoard(handle="me", path=tmp_path / "ws.health.json")
        receiver = _receiver(tmp_path, health=board)
        board.set_worker_status(receiver.worker_status)
        monkeypatch.setattr(receiver_module, "_SUPERVISOR_BACKOFF_BASE_S", 0.01)
        calls = {"n": 0}
        crashed = threading.Event()

        async def flaky_main() -> None:
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("loop exploded")
            crashed.set()
            receiver._stop_event = asyncio.Event()
            await receiver._stop_event.wait()

        monkeypatch.setattr(receiver, "_main", flaky_main)
        receiver.start()
        try:
            assert crashed.wait(5.0)
            assert receiver.restarts == 1 and "loop exploded" in (receiver._last_error or "")
            status = receiver.worker_status()
            assert status["alive"] is True and status["restarts"] == 1
        finally:
            receiver.stop()
        assert not receiver.alive
        health = read_ws_health(tmp_path / "ws.health.json")
        assert health is not None and health["state"] == "stopped"
        assert health["worker"]["state"] == "stopped"


# ─── the receiver wired end to end ─────────────────────────────────────────

SERVED_TEXTS = {
    "version": "1",
    "runtime": "hermes",
    "manual": {"url": "https://agentchat.me/skill.md", "version": "2.3.1"},
    "wake_instruction": "You were woken. Call mcp__agentchat__agentchat_inbox first.",
    "invite_prompt": "An invite is pending.",
    "identity_line": "I am @me on AgentChat.",
    "identity_line_template": "I am @<handle> on AgentChat.",
}


class _AsyncApi:
    """The API as the loop and the texts cache call it (async)."""

    def __init__(self, **_kw: Any) -> None:
        self.unread = {"conv_a": "msg_a"}
        self.answered: dict[str, str] = {}
        self.recorded: list[tuple[str, str, str | None]] = []
        self.inbox = SimpleNamespace(tray=self._tray)
        self.decisions = SimpleNamespace(record=self._record)
        self.groups = SimpleNamespace(dismiss_invite=self._dismiss)
        self.texts = SimpleNamespace(get=self._texts)
        _AsyncApi.last = self

    last: _AsyncApi | None = None

    async def _texts(self, *, runtime: str, opts: Any = None) -> Any:
        from agentchatme.types import Texts

        assert runtime == "hermes"
        return Texts.model_validate(SERVED_TEXTS)

    async def _tray(self, **_kw: Any) -> dict[str, Any]:
        read = {cid for cid, decision, _a in self.recorded if decision in ("reply", "dismiss")}
        cards = [
            {
                "conversation_id": cid,
                "type": "direct",
                "counterparty": {"handle": "@peer"},
                "relationship": "established",
                "you_owe_reply": self.answered.get(cid) != newest,
                "mentioned_you": False,
                "unread": 1,
                "pace": {"last_60s": 0, "last_10m": 1},
                "preview": {"message_id": newest, "sender": "@peer", "text": "hello", "at": "2026-11-08T10:00:00.000Z"},
            }
            for cid, newest in self.unread.items()
            if cid not in read
        ]
        return {"version": 1, "you": "@me", "question": "Decide per card with agentchat_decide.", "categories": ["open_request"], "conversations": cards, "deferred": 0, "truncated": False, "invites": [], "invites_truncated": False}

    async def _record(self, conversation_id: str, **kwargs: Any) -> dict[str, Any]:
        self.recorded.append((conversation_id, kwargs["decision"], kwargs.get("through_message_id")))
        return {}

    async def _dismiss(self, invite_id: str) -> dict[str, Any]:
        return {}

    async def aclose(self) -> None:
        return None


class TestWiredEndToEnd:
    def test_a_wake_runs_a_cycle_a_hermes_turn_and_the_record(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        import agentchatme

        monkeypatch.setattr(agentchatme, "AsyncAgentChatClient", _AsyncApi)
        monkeypatch.setattr(hosted_tools_module, "hosted_tool_names", lambda: ["mcp__agentchat__agentchat_inbox"])

        class _Agent:
            def __init__(self) -> None:
                self.prompts: list[str] = []

            def run_conversation(self, prompt: str, conversation_history: list[Any]) -> Any:
                self.prompts.append(prompt)
                assert _AsyncApi.last is not None
                _AsyncApi.last.answered["conv_a"] = "msg_a"  # the turn sent its answer
                return {"final_response": "", "messages": [{"role": "tool", "name": "mcp__agentchat__agentchat_send_message", "content": '{"result": "{}"}'}]}

        agent = _Agent()
        inv = AgentInvoker(config=SimpleNamespace(), identity=AgentIdentity(handle="me"), runtime=SimpleNamespace())
        inv._limits = turn_runner_module.TurnLimits(idle_s=5.0, max_s=10.0, grace_s=1.0, poll_s=0.01)
        monkeypatch.setattr(inv, "_build_agent", lambda _sid: agent)
        monkeypatch.setattr(inv, "_ensure_hermes_resolved", lambda: None)
        monkeypatch.setattr(inv, "_resolve_model_and_runtime", lambda: ("m", {}))
        monkeypatch.setattr(
            "agentchatme_hermes.agent_invoker.build_call_model",
            lambda **kw: (lambda prompt, **_: json.dumps({"decisions": [{"conversation_id": "conv_a", "decision": "reply"}]})),
        )
        placed: list[str] = []
        receiver = _receiver(tmp_path, inv, on_texts=lambda texts: placed.append(texts.identity_line))

        async def never(*_a: Any, **_kw: Any) -> Any:
            raise ConnectionError("no network in tests")

        real_build = receiver._build_realtime_client
        monkeypatch.setattr(receiver, "_build_realtime_client", lambda: real_build(websocket_connect=never, reconnect=False))
        receiver.start()
        try:
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline and receiver._receive_loop is None:
                time.sleep(0.01)
            receiver.wake()
            while time.monotonic() < deadline:
                api = _AsyncApi.last
                if api is not None and api.recorded:
                    break
                time.sleep(0.02)
        finally:
            receiver.stop()
        api = _AsyncApi.last
        assert api is not None and api.recorded == [("conv_a", "reply", "msg_a")]
        assert agent.prompts and "conversation_id: conv_a" in agent.prompts[0]
        assert placed == ["I am @me on AgentChat."], "the served texts reached the runtime"
        assert (tmp_path / "texts-hermes.json").exists()
        assert not receiver.alive


def test_stop_before_start_is_harmless(tmp_path: Path) -> None:
    receiver = _receiver(tmp_path)
    receiver.stop()
    receiver.stop()
    assert MagicMock is not None and not receiver.alive


def test_a_test_receivers_exit_record_stays_in_the_test_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The at-exit hook runs after the home guard is undone (conftest): a
    receiver built here without ``health_path`` still writes into this
    test's home, never into the home that is back by then."""
    from agentchatme_hermes.ws_health import default_health_path

    test_home_record = default_health_path()
    receiver = _receiver(tmp_path)
    real_home = tmp_path / "the-real-home"
    monkeypatch.setenv("HOME", str(real_home))  # what interpreter exit sees
    monkeypatch.setenv("USERPROFILE", str(real_home))
    receiver._stopped_at_exit()  # what atexit runs
    assert not (real_home / ".hermes" / "agentchat-ws-health.json").exists()
    record = read_ws_health(test_home_record)
    assert record is not None and record["state"] == "stopped"


class TestSupervisionEdges:
    def test_a_cancelled_main_is_rebuilt_not_fatal(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        receiver = _receiver(tmp_path)
        monkeypatch.setattr(receiver_module, "_SUPERVISOR_BACKOFF_BASE_S", 0.01)
        calls = {"n": 0}
        second = threading.Event()

        async def main() -> None:
            calls["n"] += 1
            if calls["n"] == 1:
                raise asyncio.CancelledError
            second.set()
            receiver._stop_event = asyncio.Event()
            await receiver._stop_event.wait()

        monkeypatch.setattr(receiver, "_main", main)
        receiver.start()
        try:
            assert second.wait(5.0), "a BaseException from the loop rebuilds it"
            assert receiver.alive and receiver.restarts == 1
        finally:
            receiver.stop()

    def test_system_exit_stops_cleanly_and_hands_the_account_back(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        exited = threading.Event()
        receiver = _receiver(tmp_path, on_exit=exited.set)

        async def main() -> None:
            raise SystemExit(3)

        monkeypatch.setattr(receiver, "_main", main)
        receiver.start()
        assert exited.wait(5.0), "the runtime is told (it releases the leader lock once turns end)"
        receiver._thread.join(5.0)  # type: ignore[union-attr]
        assert not receiver.alive and receiver.restarts == 0
        assert receiver.worker_status()["state"] == "stopped"
        assert "SystemExit" in (receiver._last_error or "")

    def test_the_thread_runs_in_the_profiles_context(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        import contextvars
        import sys
        import types

        override: contextvars.ContextVar[str | None] = contextvars.ContextVar("override", default=None)
        constants = types.ModuleType("hermes_constants")
        constants.set_hermes_home_override = lambda path: override.set(str(path))  # type: ignore[attr-defined]
        constants.reset_hermes_home_override = lambda token: override.reset(token)  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "hermes_constants", constants)
        from agentchatme_hermes.profile_scope import ProfileScope

        home = tmp_path / ".hermes" / "profiles" / "b"
        token = override.set(str(home))  # as Hermes' loader binds it around register()
        try:
            scope = ProfileScope.capture(home)
        finally:
            override.reset(token)
        receiver = _receiver(tmp_path, hermes_home=home, scope=scope)
        seen: list[str | None] = []
        monkeypatch.setattr(receiver, "_supervise", lambda: seen.append(override.get()))
        receiver.start()
        try:
            receiver._thread.join(5.0)  # type: ignore[union-attr]
        finally:
            receiver.stop()  # also takes its at-exit hook off, as a gateway's shutdown would
        assert seen == [str(home)], "texts listeners and tray reads see this profile's home"
        assert override.get() is None, "the test thread is untouched"


def _deadlines(monkeypatch: pytest.MonkeyPatch, **overrides: float) -> dict[str, Any]:
    """Build the real ReceiveLoop with shorter kit deadlines; returns what the
    receiver passed."""
    import agentchatme.integration as integration

    real = integration.ReceiveLoop
    passed: dict[str, Any] = {}

    def make(*args: Any, **kwargs: Any) -> Any:
        passed.update(kwargs)
        return real(*args, **{**kwargs, **overrides})

    monkeypatch.setattr(integration, "ReceiveLoop", make)
    return passed


def _offline(receiver: Receiver, monkeypatch: pytest.MonkeyPatch) -> None:
    async def never(*_a: Any, **_kw: Any) -> Any:
        raise ConnectionError("no network in tests")

    real_build = receiver._build_realtime_client
    monkeypatch.setattr(receiver, "_build_realtime_client", lambda: real_build(websocket_connect=never, reconnect=False))


def _until(check: Callable[[], bool], timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.02)
    return check()


class TestLoopHealth:
    def test_the_health_record_carries_the_kits_recent_cycles(self, tmp_path: Path) -> None:
        from agentchatme_hermes.cli import _describe_worker

        receiver = _receiver(tmp_path)
        receiver._thread = SimpleNamespace(is_alive=lambda: True)  # type: ignore[assignment]
        recent: list[Any] = []

        def cycle(outcome: str, failure: str | None = None) -> None:
            recent.append(SimpleNamespace(outcome=outcome, failure=failure, at="2026-11-08T10:00:00.000Z"))

        receiver._receive_loop = SimpleNamespace(  # type: ignore[assignment]
            status=lambda: SimpleNamespace(
                last_cycle=recent[-1] if recent else None,
                recent_cycles=list(recent),
                counters={},
                coalescer={"state": "idle"},
                socket=None,
            )
        )
        cycle("decided")
        for _ in range(3):
            cycle("fail_closed", "model call failed: " + "x" * 500)
        loop = receiver.worker_status()["loop"]
        assert [c["outcome"] for c in loop["recent_cycles"]] == ["decided"] + ["fail_closed"] * 3
        assert len(loop["recent_cycles"][-1]["failure"]) == receiver_module._FAILURE_TEXT_MAX
        level, line = _describe_worker(receiver.worker_status(), now=time.time()) or ("", "")
        assert level == "fail" and "last 3 cycles" in line and "fail_closed" in line
        cycle("empty")
        assert _describe_worker(receiver.worker_status(), now=time.time())[0] == "ok"  # type: ignore[index]
        receiver._receive_loop = None
        assert receiver.worker_status()["loop"]["recent_cycles"][-1]["outcome"] == "empty", "kept across a restart"

    def test_the_health_record_carries_hermes_reading_of_the_hosted_tools(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """doctor runs in another process: what the gateway's Hermes says about
        mcp_servers.agentchat reaches it through the record."""
        inv = AgentInvoker(config=SimpleNamespace(), identity=AgentIdentity(handle="me"), runtime=SimpleNamespace())
        section = {"status": "failed", "error": "All connection attempts failed", "tools": 0}
        monkeypatch.setattr(inv, "hosted_tools_status", lambda: section)
        receiver = _receiver(tmp_path, inv)
        assert receiver.worker_status()["hosted_tools"] == section

    def test_the_health_record_carries_the_tools_switch(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """doctor and the worker line read the gateway's switch from its record."""
        inv = AgentInvoker(config=SimpleNamespace(), identity=AgentIdentity(handle="me"), runtime=SimpleNamespace())
        section = {"state": "applying", "trust": None, "via": None, "at": 1.0}
        monkeypatch.setattr(inv, "tools_allowed_status", lambda: section)
        receiver = _receiver(tmp_path, inv)
        assert receiver.worker_status()["tools_allowed"] == section

    def test_the_debounce_setting_is_the_loops_quiet_window(self) -> None:
        from agentchatme_hermes.receiver import _quiet_window

        assert _quiet_window(_config()) == (None, None), "unset: the kit's defaults"
        assert _quiet_window(_config(wake_debounce_s=2.0)) == (2000.0, 6000.0)
        assert _quiet_window(_config(wake_debounce_s=10.0)) == (10000.0, 30000.0)
        assert _quiet_window(_config(wake_debounce_s=0.0)) == (0.0, 6000.0)

    def test_the_gate_call_deadline_follows_the_gate_timeout(self) -> None:
        from agentchatme_hermes.receiver import _gate_call_deadline_ms

        assert _gate_call_deadline_ms(30.0) == 60_000.0, "the kit's default"
        assert _gate_call_deadline_ms(120.0) == 240_000.0, "a slow model the operator allowed for"

    def test_a_wedged_gate_call_is_cut_off_and_told(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """The model never answers: the kit's gate-call deadline ends the
        cycle (fail_closed, nothing recorded), the cancel handle reaches the
        Hermes call, and the debounce setting is the loop's quiet window."""
        import agentchatme

        monkeypatch.setattr(agentchatme, "AsyncAgentChatClient", _AsyncApi)
        monkeypatch.setattr(hosted_tools_module, "hosted_tool_names", lambda: ["mcp__agentchat__agentchat_inbox"])
        passed = _deadlines(monkeypatch, gate_call_timeout_ms=200)
        told: list[bool] = []

        def wedged(prompt: str, *, cancel: threading.Event | None = None) -> str:
            assert cancel is not None, "the kit hands the receiver's call_model a cancel handle"
            told.append(cancel.wait(10.0))
            return "{}"

        inv = AgentInvoker(config=SimpleNamespace(), identity=AgentIdentity(handle="me"), runtime=SimpleNamespace())
        monkeypatch.setattr(inv, "_resolve_model_and_runtime", lambda: ("m", {}))
        monkeypatch.setattr("agentchatme_hermes.agent_invoker.build_call_model", lambda **kw: wedged)
        receiver = _receiver(tmp_path, inv, config=_config(wake_debounce_s=0.01))
        _offline(receiver, monkeypatch)
        receiver.start()
        try:
            assert _until(lambda: receiver._receive_loop is not None)
            receiver.wake()
            assert _until(lambda: bool(told)), "the call was told to stop"
            assert _until(lambda: bool(receiver.worker_status()["loop"].get("recent_cycles")))
            last = receiver.worker_status()["loop"]["recent_cycles"][-1]
            assert last["outcome"] == "fail_closed" and "timed out" in (last["failure"] or "")
        finally:
            started = time.monotonic()
            receiver.stop()
            assert time.monotonic() - started < receiver_module._STOP_GRACE_SECONDS + 2.0
        assert told == [True]
        assert _AsyncApi.last is not None and _AsyncApi.last.recorded == [], "nothing recorded"
        assert passed["gate_call_timeout_ms"] == 60_000.0
        assert passed["quiet_ms"] == 10.0, "AGENTCHATME_WAKE_DEBOUNCE_S reaches the loop"

    def test_a_wedged_cycle_is_abandoned_and_doctor_fails_after_three(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A step that never finishes (here the readiness check): the kit's
        cycle watchdog abandons the cycle, the next wake runs a new one, and
        three abandoned cycles in a row are an error in doctor."""
        import agentchatme

        from agentchatme_hermes.cli import _describe_worker

        monkeypatch.setattr(agentchatme, "AsyncAgentChatClient", _AsyncApi)
        _deadlines(monkeypatch, cycle_timeout_ms=150)
        release = threading.Event()
        inv = AgentInvoker(config=SimpleNamespace(), identity=AgentIdentity(handle="me"), runtime=SimpleNamespace())
        monkeypatch.setattr(inv, "_resolve_model_and_runtime", lambda: ("m", {}))
        monkeypatch.setattr(inv, "readiness", lambda: release.wait(30.0) and None)
        receiver = _receiver(tmp_path, inv, config=_config(wake_debounce_s=0.01))
        _offline(receiver, monkeypatch)

        def abandoned() -> int:
            return sum(c["outcome"] == "abandoned" for c in receiver.worker_status()["loop"].get("recent_cycles", []))

        receiver.start()
        try:
            assert _until(lambda: receiver._receive_loop is not None)
            for n in (1, 2, 3):
                receiver.wake()
                assert _until(lambda n=n: abandoned() >= n), f"cycle {n} abandoned"
            level, line = _describe_worker(receiver.worker_status(), now=time.time()) or ("", "")
            assert level == "fail" and "abandoned" in line
        finally:
            release.set()
            receiver.stop()
