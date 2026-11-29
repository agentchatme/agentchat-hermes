"""The process Hermes' gateway record names is the gateway, however it was started.

Hermes Desktop, Nov 29 2026: "Restart gateway" ran ``hermes gateway restart --interrupt``,
whose process became the gateway itself. The plugin registered there as a CLI follower
(argv is not ``gateway run``), the racing ``gateway run`` that took the leader lock exited,
and nothing held the socket: the agent was deaf. Hermes' own gateway record
(``<home>/gateway.pid``) names the process that runs the gateway; a process it names is a
candidate, a child of the gateway (it inherits ``_HERMES_GATEWAY=1``) never is.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from agentchatme_hermes import _register, leader_lock
from agentchatme_hermes import runtime as runtime_mod

if TYPE_CHECKING:
    from pathlib import Path


def _record(home: Path, **fields: Any) -> None:
    body = {"pid": os.getpid(), "kind": "hermes-gateway", "argv": ["hermes", "gateway", "restart"], "start_time": None}
    body.update(fields)
    (home / "gateway.pid").write_text(json.dumps(body), encoding="utf-8")


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / ".hermes"
    h.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(h))
    monkeypatch.setattr(sys, "argv", ["hermes", "gateway", "restart", "--interrupt"])
    monkeypatch.setenv("_HERMES_GATEWAY", "1")
    return h


@pytest.mark.parametrize(
    "argv",
    [
        ["hermes", "gateway", "restart", "--interrupt"],
        ["hermes", "gateway", "run", "--quiet"],
        ["hermes", "gateway", "run", "--replace"],
        ["python", "-m", "hermes_cli.main", "--profile", "default", "gateway", "run"],
    ],
    ids=["restart", "run", "replace", "ensure"],
)
def test_the_record_decides_whatever_the_argv(home: Path, monkeypatch: pytest.MonkeyPatch, argv: list[str]) -> None:
    monkeypatch.setattr(sys, "argv", argv)
    assert leader_lock.is_hermes_gateway_process() is False, "not named yet (Hermes writes it after discovery)"
    _record(home)
    assert leader_lock.is_hermes_gateway_process() is True


@pytest.mark.parametrize(
    ("fields", "role"),
    [
        ({"pid": "parent"}, "other"),  # another, live, process is the gateway (a child of it reads this)
        ({"kind": "something-else"}, "unknown"),
        ({"start_time": -5}, "unknown"),  # a stale record whose pid this process reused: never "other"
    ],
    ids=["other-pid", "other-kind", "stale-start-time"],
)
def test_a_record_that_does_not_name_this_process_leaves_it_a_follower(
    home: Path, monkeypatch: pytest.MonkeyPatch, fields: dict[str, Any], role: str
) -> None:
    monkeypatch.setattr(leader_lock, "_own_start_time", lambda pid: 1234)
    _record(home, **{k: (os.getppid() if v == "parent" else v) for k, v in fields.items()})
    assert leader_lock.gateway_record_role() == role
    assert leader_lock.is_hermes_gateway_process() is False


def test_a_child_with_the_gateway_marker_is_never_a_candidate(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """October 2026: children inherit _HERMES_GATEWAY=1. The record names the gateway's pid, not theirs."""
    monkeypatch.setattr(sys, "argv", ["hermes", "gateway", "run"])
    _record(home, pid=os.getpid() + 1)
    assert leader_lock.is_hermes_gateway_process() is False


def test_a_named_profile_is_served_by_the_roots_gateway(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / ".hermes"
    profile = root / "profiles" / "growth"
    profile.mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(profile))
    _record(root)
    assert leader_lock.is_hermes_gateway_process() is True


def test_an_unreadable_record_is_unknown(home: Path) -> None:
    (home / "gateway.pid").write_text("4242\n", encoding="utf-8")
    assert leader_lock.gateway_record_role() == "unknown"
    assert leader_lock.is_hermes_gateway_process() is False


class _Watcher(_register.ActivationWatcher):
    def __init__(self, home: Path) -> None:
        super().__init__(hermes_home=home, profile="default", gateway_mode=False)
        self.attempts: list[bool] = []

    def try_activate(self) -> str:
        self.attempts.append(self.gateway_mode)
        return "active"


def _wait(predicate: Any, timeout: float = 10.0) -> bool:
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_the_role_follows_the_record_both_ways(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_register, "ROLE_CHECK_S", 0.05)
    watcher = _Watcher(home)
    assert watcher.attempt() == "active" and watcher.attempts == [False]
    thread = _register.watch_role(watcher)
    _record(home)  # Hermes names this process (after plugin discovery)
    assert _wait(lambda: watcher.gateway_mode), "promoted"
    assert _wait(lambda: watcher.attempts == [False, True]), "attempted again as the gateway"
    _record(home, pid=os.getppid())  # another, live, gateway replaced this one
    assert _wait(lambda: not watcher.gateway_mode), "demoted"
    (home / "gateway.pid").unlink()  # no record: nothing changes
    watcher.close()
    thread.join(5.0)
    assert not thread.is_alive()


def test_an_unloaded_plugin_is_not_promoted(home: Path) -> None:
    watcher = _Watcher(home)
    watcher.close()
    _record(home)
    assert watcher.promote_to_gateway() is False


# ─── review of #83: the real runtime registry across a role change ──────────
# A gateway's first attempt runs before Hermes writes its record (CLI mode). If
# that start fails (no network at boot), the never-started CLI runtime must not
# come back to the promoted gateway; and the mirror for a demotion.

class _Client:
    def __init__(self, fails: list[bool]) -> None:
        self._fails = fails

    def get_me(self) -> dict[str, Any]:
        if self._fails and self._fails.pop(0):
            raise ConnectionError("network not up yet")
        return {"handle": "ops"}

    def close(self) -> None:
        pass


def _setup(monkeypatch: pytest.MonkeyPatch, tmp_path: Any, fails: list[bool]) -> tuple[Any, list[bool]]:
    """The real runtime and registry; the network (get_me) and the leader's components stood in."""
    home = tmp_path / ".hermes"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    cfg = SimpleNamespace(
        api_base="https://api.example.test",
        api_key="ac_live_" + "x" * 40,
        hermes_home=home,
        account_fingerprint="fp1",
        ws_url="wss://api.example.test/ws",
        integration_enabled=True,
        lock_dir=None,
        state_dir=None,
        api_key_source="env",
        key_notes=(),
    )
    monkeypatch.setattr(_register, "load_config", lambda *, hermes_home=None: cfg)
    monkeypatch.setattr(runtime_mod.Runtime, "_build_sync_client", lambda self: _Client(fails))
    monkeypatch.setattr(runtime_mod, "load_texts", lambda client, state_dir: None)
    leaders: list[bool] = []
    monkeypatch.setattr(runtime_mod.Runtime, "_start_leader_components", lambda self: leaders.append(True))
    monkeypatch.setattr(runtime_mod.Runtime, "_sync_manual_once", lambda self: None)
    for name in (
        "_reconcile_soul_anchor_when_texts_arrive",
        "_reconcile_key_store",
        "_reconcile_secrets_block",
        "_reconcile_mcp_registration",
    ):
        monkeypatch.setattr(_register, name, lambda *_a: None)
    monkeypatch.setattr(_register.ActivationWatcher, "_key_arrived_late", lambda self: None)
    return home, leaders


def test_promotion_after_a_failed_first_start_gets_a_gateway_runtime(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """register() in a gateway before Hermes wrote gateway.pid: CLI mode; that first
    start fails (no network at boot). Then the record names this process."""
    home, leaders = _setup(monkeypatch, tmp_path, fails=[True])
    try:
        watcher = _register.ActivationWatcher(hermes_home=home, profile="default", gateway_mode=False)
        assert watcher.attempt() == "failed"
        assert runtime_mod.registered_runtimes() == [], "a runtime that never started leaves the registry"
        monkeypatch.setattr(watcher, "start", lambda: None)
        assert watcher.promote_to_gateway() is True
        rt = watcher.runtime
        assert rt is not None and rt.gateway_mode_requested is True
        assert rt.is_leader and leaders == [True]
        watcher.close()
    finally:
        runtime_mod.reset_for_tests()


def test_demotion_after_a_failed_gateway_start_never_holds_the_socket(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    home, leaders = _setup(monkeypatch, tmp_path, fails=[True])
    try:
        watcher = _register.ActivationWatcher(hermes_home=home, profile="default", gateway_mode=True)
        assert watcher.attempt() == "failed"
        assert watcher.demote_to_follower() is True
        assert watcher.attempt() == "active"
        rt = watcher.runtime
        assert rt is not None and not rt.is_leader and leaders == [], "a process the record does not name holds no socket"
        watcher.close()
    finally:
        runtime_mod.reset_for_tests()


def test_role_thread_promotion_after_a_failed_first_start(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    home, leaders = _setup(monkeypatch, tmp_path, fails=[True])
    monkeypatch.setattr(_register, "ROLE_CHECK_S", 0.05)
    try:
        watcher = _register.ActivationWatcher(hermes_home=home, profile="default", gateway_mode=False)
        thread = _register.watch_role(watcher)
        assert watcher.attempt() == "failed"  # register()'s own attempt, CLI mode, network not up
        _record(home)
        assert _wait(lambda: watcher.runtime is not None and watcher.gateway_mode)
        rt = watcher.runtime
        leading = rt is not None and rt.is_leader
        watcher.close()
        thread.join(5)
        assert leading and leaders == [True], "the gateway Hermes names holds the socket"
    finally:
        runtime_mod.reset_for_tests()


def test_a_dead_retry_loop_is_started_again(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_register, "ACTIVATION_RETRY_S", 0.01)
    watcher = _register.ActivationWatcher(hermes_home=home, profile="default", gateway_mode=True)
    monkeypatch.setattr(watcher, "attempt", lambda: "closed")
    watcher.start()
    assert watcher._thread is not None
    watcher._thread.join(5.0)
    first = watcher._thread
    watcher.start()
    assert watcher._thread is not first, "a loop that ended runs again"
    watcher._thread.join(5.0)
    watcher.close()


def test_promotion_places_what_the_gateway_places(home: Path) -> None:
    watcher = _Watcher(home)
    placed: list[bool] = []
    watcher.on_promoted = lambda: placed.append(True)
    assert watcher.promote_to_gateway() is True
    assert placed == [True]
    watcher.close()


def test_no_record_falls_back_to_hermes_runtime_status(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Hermes #110166: a live gateway whose gateway.pid was unlinked is still named by its
    runtime status record; the plugin reads it the way Hermes does (stood in here: the real
    check needs a live gateway command line, proven in the lab)."""
    monkeypatch.setattr(leader_lock, "_state_record_pid", lambda h: os.getpid())
    assert leader_lock.gateway_record_role() == "me"
    monkeypatch.setattr(leader_lock, "_state_record_pid", lambda h: os.getppid())
    assert leader_lock.gateway_record_role() == "other"
    _record(home)
    assert leader_lock.gateway_record_role() == "me", "a gateway.pid, when there is one, decides"


def test_a_start_time_this_process_cannot_read_is_not_me(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(leader_lock, "_own_start_time", lambda pid: None)
    _record(home, start_time=12345)
    assert leader_lock.gateway_record_role() == "unknown", "fail closed"



# ─── review of #84: role changes racing an attempt, register() without network ─

class _Blocking:
    """get_me blocks until ``go`` is set, then answers (or raises when ``fail``)."""

    def __init__(self, entered: threading.Event, go: threading.Event, fail: bool = False) -> None:
        self.entered, self.go, self.fail = entered, go, fail

    def get_me(self) -> dict[str, Any]:
        self.entered.set()
        assert self.go.wait(10)
        if self.fail:
            raise ConnectionError("network not up yet")
        return {"handle": "ops"}

    def close(self) -> None:
        pass


class _Fast:
    def get_me(self) -> dict[str, Any]:
        return {"handle": "ops"}

    def close(self) -> None:
        pass



class _Fast:
    def get_me(self) -> dict[str, Any]:
        return {"handle": "ops"}

    def close(self) -> None:
        pass


def _setup_with(monkeypatch: pytest.MonkeyPatch, tmp_path: Any, client_factory: Any) -> tuple[Any, list[bool]]:
    home, leaders = _setup(monkeypatch, tmp_path, fails=[])
    monkeypatch.setattr(runtime_mod.Runtime, "_build_sync_client", lambda self: client_factory())
    return home, leaders


def test_R1_promote_while_a_cli_start_is_in_flight(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    """A CLI-mode attempt is in get_me when the role thread promotes; get_me then answers."""
    entered, go = threading.Event(), threading.Event()
    calls = {"n": 0}

    def factory() -> Any:
        calls["n"] += 1
        return _Blocking(entered, go) if calls["n"] == 1 else _Fast()

    home, _leaders = _setup_with(monkeypatch, tmp_path, factory)
    loops: list[bool] = []
    try:
        watcher = _register.ActivationWatcher(hermes_home=home, profile="default", gateway_mode=False)
        monkeypatch.setattr(watcher, "start", lambda: loops.append(True))
        cli = threading.Thread(target=watcher.attempt)
        cli.start()
        assert entered.wait(5)
        promo = threading.Thread(target=watcher.promote_to_gateway)
        promo.start()
        time.sleep(0.3)
        go.set()
        cli.join(5)
        promo.join(5)
        rt = watcher.runtime
        assert rt is not None and rt.is_leader, "promoted gateway holds no socket and runs no retry loop"
    finally:
        runtime_mod.reset_for_tests()


def test_R2_demote_between_get_runtime_and_start(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    """A gateway-mode attempt got its runtime from the registry; the role thread demotes before start()."""
    home, _leaders = _setup_with(monkeypatch, tmp_path, _Fast)
    got, go = threading.Event(), threading.Event()
    real_get = runtime_mod.get_runtime

    def get_runtime(*a: Any, **k: Any) -> Any:
        rt = real_get(*a, **k)
        got.set()
        assert go.wait(5)
        return rt

    monkeypatch.setattr(runtime_mod, "get_runtime", get_runtime)
    try:
        watcher = _register.ActivationWatcher(hermes_home=home, profile="default", gateway_mode=True)
        attempt = threading.Thread(target=watcher.attempt)
        attempt.start()
        assert got.wait(5)
        assert watcher.demote_to_follower() is True
        go.set()
        attempt.join(5)
        rt = watcher.runtime
        assert not (rt is not None and rt.is_leader), "a demoted process holds the socket, outside the registry"
    finally:
        if watcher.runtime is not None:
            watcher.runtime.stop()
        runtime_mod.reset_for_tests()


def test_R3_demote_while_a_gateway_start_is_in_flight(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    """The long window: demotion while start() is in get_me (holding the runtime's lock)."""
    entered, go = threading.Event(), threading.Event()
    home, _leaders = _setup_with(monkeypatch, tmp_path, lambda: _Blocking(entered, go))
    try:
        watcher = _register.ActivationWatcher(hermes_home=home, profile="default", gateway_mode=True)
        attempt = threading.Thread(target=watcher.attempt)
        attempt.start()
        assert entered.wait(5)
        demote = threading.Thread(target=watcher.demote_to_follower)
        demote.start()
        time.sleep(0.3)
        go.set()
        attempt.join(5)
        demote.join(5)
        rt = watcher.runtime
        assert not (rt is not None and rt.is_leader)
    finally:
        runtime_mod.reset_for_tests()


def test_register_makes_no_network_call(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    """Hermes abandons a register() past 10 s and disposes its registrations (the
    watcher closes, deaf for the process's life). With AgentChat answering only
    after a while, register() returns within its budget and the activation thread
    starts AgentChat when the answer comes."""
    entered, go = threading.Event(), threading.Event()
    home, _leaders = _setup_with(monkeypatch, tmp_path, lambda: _Blocking(entered, go))
    monkeypatch.setattr(_register, "FIRST_ATTEMPT_WAIT_S", 0.2)
    monkeypatch.setattr(_register, "resolve_hermes_home", lambda: home)
    watchers: list[Any] = []
    monkeypatch.setattr(_register, "_close_on_unload", lambda ctx, watcher: watchers.append(watcher))
    monkeypatch.setattr(_register, "watch_role", lambda watcher: None)
    ctx = SimpleNamespace(
        register_cli_command=lambda *a, **k: None, register_skill=lambda *a, **k: None, get_config=lambda k, d=None: d
    )
    try:
        started = time.monotonic()
        _register.register(ctx)
        assert time.monotonic() - started < 2.0, "register() did not wait on the network"
        (watcher,) = watchers
        assert entered.wait(5) and watcher.runtime is None
        go.set()
        assert watcher.first_attempt_done.wait(5) and watcher.runtime is not None
        watcher.close()
    finally:
        runtime_mod.reset_for_tests()


def test_an_unreachable_agentchat_is_retried_at_most_a_minute_apart(tmp_path: Any) -> None:
    home = tmp_path / ".hermes"
    watcher = _register.ActivationWatcher(hermes_home=home, profile="default", gateway_mode=True)
    watcher._failures = 8
    _register._last_start_failure[_register.hermes_home_key(home)] = "unreachable"
    try:
        assert watcher.next_delay() == _register.UNREACHABLE_RETRY_MAX_S
    finally:
        _register._last_start_failure.pop(_register.hermes_home_key(home), None)
    assert watcher.next_delay() == _register.ACTIVATION_RETRY_MAX_S
    watcher.close()


def test_a_stopped_runtime_is_never_handed_back(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    _home, _leaders = _setup_with(monkeypatch, tmp_path, _Fast)
    try:
        cfg = _register.load_config(hermes_home=None)
        first = runtime_mod.get_runtime(cfg, gateway_mode=False)
        first.start()
        first.stop()
        assert runtime_mod.get_runtime(cfg, gateway_mode=False) is not first
    finally:
        runtime_mod.reset_for_tests()


def test_a_record_from_another_pid_namespace_says_nothing(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Hermes' docker-compose runs the gateway and the dashboard in containers on one volume:
    the same pid in another namespace is not this process."""
    monkeypatch.setattr(leader_lock, "_own_pid_namespace", lambda: "pid:[4026531836]")
    _record(home, pidns="pid:[4026532999]")
    assert leader_lock.gateway_record_role() == "unknown"
    _record(home, pidns="pid:[4026531836]")
    assert leader_lock.gateway_record_role() == "me"
