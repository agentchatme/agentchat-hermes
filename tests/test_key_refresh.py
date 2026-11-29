"""Hermes reads the key file again in a running gateway (:mod:`agentchatme_hermes.key_refresh`).

Hermes is not installed in the unit suite: ``hermes_cli.env_loader`` and
``agent.secret_scope`` are stood in by doubles that record the calls. The
real Hermes sequence (a per-profile load first, then the fix) is checked in
``test_hermes_contract.py``.
"""
from __future__ import annotations

import os
import sys
import types
from typing import TYPE_CHECKING, Any

import pytest
from fake_keys import api_key
from hermes_doubles import FakeSecretScope

from agentchatme_hermes import key_refresh, key_store
from agentchatme_hermes.config import ENV_API_KEY

if TYPE_CHECKING:
    from pathlib import Path

KEY = api_key("key_refresh_value")


class FakeEnvLoader:
    """``hermes_cli.env_loader``'s two calls; ``load`` puts the key file's key
    into the process environment, as Hermes' load does with the source on."""

    def __init__(self, home: Path, *, fail: Exception | None = None, supplies: bool = True) -> None:
        self.home = home
        self.calls: list[tuple[str, str]] = []
        self.fail = fail
        self.supplies = supplies

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        module = types.ModuleType("hermes_cli.env_loader")
        module.reset_secret_source_cache = self.reset  # type: ignore[attr-defined]
        module.load_hermes_dotenv = self.load  # type: ignore[attr-defined]
        package = sys.modules.get("hermes_cli") or types.ModuleType("hermes_cli")
        monkeypatch.setitem(sys.modules, "hermes_cli", package)
        monkeypatch.setattr(package, "env_loader", module, raising=False)
        monkeypatch.setitem(sys.modules, "hermes_cli.env_loader", module)

    def reset(self, hermes_home: Any = None) -> None:
        self.calls.append(("reset", str(hermes_home)))

    def load(self, hermes_home: Any = None, **_: Any) -> list[Any]:
        self.calls.append(("load", str(hermes_home)))
        if self.fail is not None:
            raise self.fail
        if self.supplies:
            read = key_store.read_store(self.home)
            if read.usable and read.key is not None:
                os.environ[ENV_API_KEY] = read.key.api_key
        return []


@pytest.fixture(autouse=True)
def _no_key_in_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_API_KEY, "")
    monkeypatch.delenv(ENV_API_KEY)
    key_refresh._heals.clear()
    key_refresh._unmatched_said.clear()
    # The process's own home (or a multiplexed process): Hermes' load may run here.
    monkeypatch.setattr(key_refresh, "_may_load_here", lambda home: True)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    h = tmp_path / "hermes-home"
    h.mkdir()
    return h


def _save(home: Path) -> None:
    key_store.write_store(home, api_key=KEY, handle="alice", api_base="https://api.agentchat.me")


def test_reads_the_sources_again_for_this_home_only_and_folds_them_into_a_bound_scope(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _save(home)
    loader = FakeEnvLoader(home)
    loader.install(monkeypatch)
    scope = FakeSecretScope()
    scope.install(monkeypatch)
    assert key_refresh.refresh_key_for_hosted_tools(home, why="test") == "refreshed"
    assert loader.calls == [("reset", str(home)), ("load", str(home))]
    assert os.environ[ENV_API_KEY] == KEY


def test_nothing_happens_without_a_key_file(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    loader = FakeEnvLoader(home)
    loader.install(monkeypatch)
    assert key_refresh.refresh_key_for_hosted_tools(home, why="test") == "no_key"
    assert loader.calls == []


def test_a_hermes_without_the_loader_is_unsupported(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _save(home)
    monkeypatch.setitem(sys.modules, "hermes_cli.env_loader", None)
    assert key_refresh.refresh_key_for_hosted_tools(home, why="test") == "unsupported"


def test_a_failing_load_is_said_and_never_raises(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _save(home)
    FakeEnvLoader(home, fail=RuntimeError("boom")).install(monkeypatch)
    assert key_refresh.refresh_key_for_hosted_tools(home, why="test") == "failed"


def test_a_load_that_still_leaves_the_variable_unresolved_is_said(
    home: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The source off (no ``secrets.agentchat``): Hermes read nothing for it."""
    _save(home)
    FakeEnvLoader(home, supplies=False).install(monkeypatch)
    FakeSecretScope().install(monkeypatch)
    assert key_refresh.refresh_key_for_hosted_tools(home, why="test") == "still_missing"
    assert "doctor" in caplog.text
    assert KEY not in caplog.text


def test_the_cause_is_hermes_own_words_for_the_unset_variable() -> None:
    hermes = (
        "MCP server 'agentchat': ${AGENTCHAT_API_KEY} in url/headers is not set in this profile's .env or secret "
        "source"
    )
    assert key_refresh.is_missing_key_cause(hermes)
    assert not key_refresh.is_missing_key_cause("HTTP 401 Unauthorized")
    assert not key_refresh.is_missing_key_cause("${OTHER_KEY} in url/headers is not set")
    assert not key_refresh.is_missing_key_cause(None)


def test_the_self_heal_runs_at_most_once_per_interval(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _save(home)
    loader = FakeEnvLoader(home)
    loader.install(monkeypatch)
    FakeSecretScope().install(monkeypatch)
    assert key_refresh.self_heal(home, now=1000.0) == "refreshed"
    monkeypatch.delenv(ENV_API_KEY)  # Hermes lost it again
    assert key_refresh.self_heal(home, now=1000.0 + key_refresh.SELF_HEAL_INTERVAL_S - 1) is None
    assert key_refresh.self_heal(home, now=1000.0 + key_refresh.SELF_HEAL_INTERVAL_S) == "refreshed"
    assert [c for c, _ in loader.calls] == ["reset", "load", "reset", "load"]


def test_already_resolved_nothing_of_hermes_is_touched(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review item 1: a reset drops the home's record of other sources' values (a vault's
    placeholder would stick): only the stuck case resets."""
    _save(home)
    loader = FakeEnvLoader(home)
    loader.install(monkeypatch)
    FakeSecretScope().install(monkeypatch)
    monkeypatch.setenv(ENV_API_KEY, KEY)
    assert key_refresh.refresh_key_for_hosted_tools(home, why="test") == "visible"
    assert loader.calls == []


def test_a_per_profile_load_slipping_in_is_read_again_once(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review item 2: Hermes' reset and load are not one step; the first read may lose."""
    _save(home)
    loader = FakeEnvLoader(home)
    loads = iter([False, True])
    real = loader.load

    def load(hermes_home: Any = None, **kw: Any) -> list[Any]:
        loader.supplies = next(loads)
        return real(hermes_home, **kw)

    loader.install(monkeypatch)
    monkeypatch.setattr(sys.modules["hermes_cli.env_loader"], "load_hermes_dotenv", load)
    FakeSecretScope().install(monkeypatch)
    assert key_refresh.refresh_key_for_hosted_tools(home, why="test") == "refreshed"
    assert [c for c, _ in loader.calls] == ["reset", "load", "reset", "load"]


def test_a_heal_that_cannot_help_backs_off_and_says_so(
    home: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Review item 3: no WARNING every 5 minutes forever; an unsupported Hermes is said at WARNING."""
    import logging

    _save(home)
    monkeypatch.setitem(sys.modules, "hermes_cli.env_loader", None)
    FakeSecretScope().install(monkeypatch)
    with caplog.at_level(logging.WARNING, logger="agentchatme_hermes.key_refresh"):
        assert key_refresh.self_heal(home, now=0.0) == "unsupported"
    assert any("no way to read it again" in r.getMessage() for r in caplog.records)
    first = key_refresh.SELF_HEAL_INTERVAL_S
    assert key_refresh.self_heal(home, now=first) is None, "the interval doubled"
    assert key_refresh.self_heal(home, now=2 * first) == "unsupported"
    assert key_refresh._heals[key_refresh.hermes_home_key(home)].interval == min(4 * first, key_refresh.SELF_HEAL_MAX_INTERVAL_S)


def test_another_home_in_a_single_profile_process_is_not_loaded(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review item 4: Hermes' load for a home that is not the process's own would put that
    home's whole .env into this process's environment."""
    _save(home)
    loader = FakeEnvLoader(home)
    loader.install(monkeypatch)
    FakeSecretScope().install(monkeypatch)
    monkeypatch.setattr(key_refresh, "_may_load_here", lambda h: False)
    assert key_refresh.refresh_key_for_hosted_tools(home, why="test") == "unsupported"
    assert loader.calls == []


def test_hermes_own_failure_class_decides_before_its_words() -> None:
    assert key_refresh.is_missing_key_cause("anything", "missing_credentials")
    # Another taxonomy's class (Hermes' _classify_mcp_failure): its words decide.
    assert key_refresh.is_missing_key_cause("${AGENTCHAT_API_KEY} in url/headers is not set", "transient")
    assert not key_refresh.is_missing_key_cause("HTTP 401", "permanent")
