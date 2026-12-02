"""doctor's last-resort gateway check counts only this OS user's processes.

On a machine several people share, another account's ``hermes gateway`` never
serves this profile, so it must not make doctor say the gateway runs.
"""
from __future__ import annotations

import os
import sys
import types
from typing import TYPE_CHECKING, Any

from agentchatme_hermes import cli

if TYPE_CHECKING:
    import pytest


class _Proc:
    def __init__(self, pid: int, cmdline: list[str], username: str) -> None:
        self.info: dict[str, Any] = {"pid": pid, "name": "python3", "cmdline": cmdline, "username": username}


def _fake_psutil(procs: list[_Proc], me: str) -> types.ModuleType:
    mod = types.ModuleType("psutil")

    class NoSuchProcess(Exception):
        pass

    class AccessDenied(Exception):
        pass

    class Process:
        def __init__(self, pid: int) -> None:
            self.pid = pid

        def username(self) -> str:
            return me

    def process_iter(attrs: list[str]) -> list[_Proc]:
        assert "username" in attrs
        return procs

    mod.NoSuchProcess = NoSuchProcess  # type: ignore[attr-defined]
    mod.AccessDenied = AccessDenied  # type: ignore[attr-defined]
    mod.Process = Process  # type: ignore[attr-defined]
    mod.process_iter = process_iter  # type: ignore[attr-defined]
    return mod


GATEWAY = ["/home/x/.hermes/tools/python3", "-m", "hermes_cli.main", "gateway", "run", "--quiet"]


def test_another_users_gateway_does_not_count(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "psutil", _fake_psutil([_Proc(4242, GATEWAY, "someone-else")], "me"))
    assert cli._other_gateway_running() is False


def test_this_users_gateway_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "psutil", _fake_psutil([_Proc(4242, GATEWAY, "me")], "me"))
    assert cli._other_gateway_running() is True


def test_own_process_is_never_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "psutil", _fake_psutil([_Proc(os.getpid(), GATEWAY, "me")], "me"))
    assert cli._other_gateway_running() is False


def test_unknown_own_user_reads_as_not_running(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _fake_psutil([_Proc(4242, GATEWAY, "me")], "me")

    class Broken:
        def __init__(self, pid: int) -> None:
            raise RuntimeError("no access")

    mod.Process = Broken  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psutil", mod)
    assert cli._other_gateway_running() is False
