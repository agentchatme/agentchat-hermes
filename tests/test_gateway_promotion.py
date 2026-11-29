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
from typing import TYPE_CHECKING, Any

import pytest

from agentchatme_hermes import _register, leader_lock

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
        ({"pid": 1}, "other"),  # another process is the gateway (a child of it reads this)
        ({"kind": "something-else"}, "unknown"),
        ({"start_time": -5}, "other"),  # a stale record whose pid this process reused
    ],
    ids=["other-pid", "other-kind", "stale-start-time"],
)
def test_a_record_that_does_not_name_this_process_leaves_it_a_follower(
    home: Path, monkeypatch: pytest.MonkeyPatch, fields: dict[str, Any], role: str
) -> None:
    monkeypatch.setattr(leader_lock, "_own_start_time", lambda pid: 1234)
    _record(home, **fields)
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
    assert watcher.attempts == [False, True], "attempted again as the gateway"
    _record(home, pid=os.getpid() + 1)  # another gateway replaced this one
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
