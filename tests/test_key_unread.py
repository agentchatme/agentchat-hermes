"""A running gateway that has not read the key saved after it loaded the plugin
(:mod:`agentchatme_hermes.key_unread`): the plugin says Hermes' own remedy and
never acts on Hermes (Nous review of 0.9.3). Hermes' real sequence, and that its
public ``plugins disable`` / ``enable`` bring the key in, is checked in
``test_hermes_contract.py``.
"""
from __future__ import annotations

import ast
import logging
from pathlib import Path
from typing import Any

import pytest
from fake_keys import api_key
from key_files import profile_home

import agentchatme_hermes
from agentchatme_hermes import credentials, hosted_tools, key_store, key_unread, placement

KEY = api_key("key_unread_value")
_BASE = "https://api.agentchat.me"


@pytest.fixture(autouse=True)
def _fresh_said() -> None:
    key_unread._unread_said.clear()
    key_unread._unmatched_said.clear()


@pytest.fixture
def home() -> Path:
    h = profile_home()
    h.mkdir(parents=True, exist_ok=True)
    return h


def _save(home: Path, key: str = KEY) -> None:
    key_store.write_store(home, api_key=key, handle="alice", api_base=_BASE)


def test_no_hermes_secret_loader_is_imported_anywhere() -> None:
    """R1: no ``hermes_cli.env_loader`` (nor any re-read of Hermes' sources) in the package."""
    package = Path(agentchatme_hermes.__file__).parent
    for path in package.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                assert node.module != "hermes_cli.env_loader", path.name
            if isinstance(node, ast.Import):
                assert all(alias.name != "hermes_cli.env_loader" for alias in node.names), path.name
            if isinstance(node, ast.Name):
                assert node.id not in ("load_hermes_dotenv", "reset_secret_source_cache"), path.name


@pytest.mark.parametrize("label", ["default", "research"])
def test_the_reload_is_two_of_hermes_own_commands_with_the_profile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, label: str
) -> None:
    """Always ``-p`` (a sticky active profile), never ``&&`` (Windows PowerShell 5.1), and what to
    do when ``enable`` did not finish (review of #88)."""
    monkeypatch.setattr(key_unread, "profile_label", lambda home: label)
    assert key_unread.reload_commands(tmp_path) == (
        f"hermes -p {label} plugins disable agentchat",
        f"hermes -p {label} plugins enable agentchat",
    )
    steps = key_unread.reload_steps(tmp_path)
    assert "&&" not in steps and f"`hermes -p {label} plugins enable agentchat`" in steps
    assert "run it again until it does" in steps


def test_missing_key_cause_by_hermes_class_then_words() -> None:
    assert key_unread.is_missing_key_cause("anything", "missing_credentials")
    hermes = "${AGENTCHAT_API_KEY} in url/headers is not set in this profile's .env or secret source"
    assert key_unread.is_missing_key_cause(hermes)
    assert key_unread.is_missing_key_cause(hermes, "transient")
    assert not key_unread.is_missing_key_cause("HTTP 401 Unauthorized")
    assert not key_unread.is_missing_key_cause("HTTP 401", "permanent")
    assert not key_unread.is_missing_key_cause("${OTHER_KEY} in url/headers is not set")
    assert not key_unread.is_missing_key_cause(None)


def _parked(error: str = "${AGENTCHAT_API_KEY} in url/headers is not set", cls: str | None = None) -> Any:
    return hosted_tools.ServerState(status="failed", error=error, failure_class=cls)


def test_an_unread_key_is_said_once_per_key_with_the_reload_and_never_acted_on(
    home: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _save(home)
    state = _parked(cls="missing_credentials")
    assert state.parked
    with caplog.at_level(logging.WARNING, logger="agentchatme_hermes.key_unread"):
        hosted_tools.say_failure(state)
        hosted_tools.say_failure(state)
    said = [r.getMessage() for r in caplog.records if "has not read the AgentChat key" in r.getMessage()]
    assert len(said) == 1
    assert "`hermes -p default plugins disable agentchat`, then `hermes -p default plugins enable agentchat`" in said[0]
    assert KEY not in said[0]
    caplog.clear()
    _save(home, api_key("key_unread_other"))
    with caplog.at_level(logging.WARNING, logger="agentchatme_hermes.key_unread"):
        hosted_tools.say_failure(state)
    assert any("has not read the AgentChat key" in r.getMessage() for r in caplog.records), "a new key is said again"


def test_no_key_in_the_file_is_not_an_unread_key(home: Path) -> None:
    assert not hosted_tools.key_unread(_parked(cls="missing_credentials"))
    assert "has not read" not in hosted_tools.describe_cause(_parked(cls="missing_credentials"))


def test_the_cause_names_the_reload_and_the_restart(home: Path) -> None:
    _save(home)
    text = hosted_tools.describe_cause(_parked(cls="missing_credentials"))
    assert "has not read the AgentChat key" in text
    assert "`hermes -p default plugins disable agentchat`, then `hermes -p default plugins enable agentchat`" in text
    assert "Restart gateway" in text and "hermes gateway restart" in text


def test_another_cause_keeps_hermes_words(home: Path, caplog: pytest.LogCaptureFixture) -> None:
    _save(home)
    state = _parked(error="HTTP 503", cls="transient")
    assert not hosted_tools.key_unread(state)
    assert "(HTTP 503)" in hosted_tools.describe_cause(state)
    with caplog.at_level(logging.INFO, logger="agentchatme_hermes.key_unread"):
        hosted_tools.say_failure(state)
    assert any("not an unread key" in r.getMessage() for r in caplog.records)


class TestKeyInUse:
    """After a save: a first key into a running gateway that held none says Hermes' reload."""

    @pytest.fixture(autouse=True)
    def _loads(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(placement, "gateway_cannot_load", lambda home: False)

    @pytest.mark.parametrize("runs", [True, None])
    def test_a_first_key_says_the_reload(self, home: Path, runs: Any) -> None:
        line = credentials.key_in_use_line(None, KEY, serving=False, runs=runs, home=home)
        assert line == credentials.reload_line(home)
        assert "plugins disable agentchat`, then `hermes -p default plugins enable agentchat`" in line
        assert "no restart" in line

    def test_no_gateway_says_start_one(self, home: Path) -> None:
        line = credentials.key_in_use_line(None, KEY, serving=False, runs=False, home=home)
        assert line == credentials.start_gateway_line(home)

    def test_the_same_key_again_needs_nothing(self, home: Path) -> None:
        assert credentials.key_in_use_line(KEY, KEY, serving=True, runs=True, home=home) == credentials.NO_RESTART_LINE
        assert credentials.key_in_use_line(KEY, KEY, serving=False, runs=True, home=home) == credentials.NO_RESTART_LINE

    def test_a_different_key_while_serving_is_still_a_restart(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("HERMES_SESSION_ID", raising=False)
        line = credentials.key_in_use_line(api_key("key_unread_old"), KEY, serving=True, runs=True, home=home)
        assert line == credentials.restart_hint(home)


def _allowed() -> Any:
    from unittest.mock import MagicMock

    return MagicMock(state="allowed", by_tier=True, gave_up=None, allowance=None, awaits_restart=None)


class TestTheGatewayHasNotReadTheKey:
    """Where the reload step was skipped, the gateway shows it, and the person's Allow, the
    reminder and the setup line say the step (review of #88, item 3)."""

    @pytest.fixture(autouse=True)
    def _hermes(self, monkeypatch: pytest.MonkeyPatch, home: Path) -> list[Any]:
        from agentchatme_hermes import leader_lock

        _save(home)
        state: list[Any] = [_parked(cls="missing_credentials")]
        monkeypatch.setattr(leader_lock, "is_hermes_gateway_process", lambda: True)
        monkeypatch.setattr(hosted_tools, "hosted_server_state", lambda entry=None: state[0])
        return state

    def test_in_the_gateway_hermes_status_decides(self, home: Path, _hermes: list[Any]) -> None:
        assert key_unread.gateway_has_not_read_key(home, api_base=_BASE)
        _hermes[0] = _parked(error="HTTP 503", cls="transient")
        assert not key_unread.gateway_has_not_read_key(home, api_base=_BASE)
        _hermes[0] = hosted_tools.ServerState(status="connected", tools=32)
        assert not key_unread.gateway_has_not_read_key(home, api_base=_BASE)

    def test_no_key_in_the_file_is_not_it(self, home: Path) -> None:
        key_store.delete_store(home)
        assert not key_unread.gateway_has_not_read_key(home, api_base=_BASE)

    @pytest.mark.parametrize(
        ("section", "expected"),
        [
            ({"status": "failed", "error": "x", "failure_class": "missing_credentials"}, True),
            ({"status": "failed", "error": "${AGENTCHAT_API_KEY} in url/headers is not set"}, True),
            ({"status": "failed", "error": "HTTP 401", "failure_class": "permanent"}, False),
            ({"status": "connected", "tools": 32}, False),
            (None, False),
        ],
    )
    def test_elsewhere_the_gateways_health_record_decides(
        self, monkeypatch: pytest.MonkeyPatch, home: Path, section: Any, expected: bool
    ) -> None:
        from agentchatme_hermes import leader_lock, ws_health

        monkeypatch.setattr(leader_lock, "is_hermes_gateway_process", lambda: False)
        record = {"worker": {"hosted_tools": section}} if section is not None else {"worker": {}}
        monkeypatch.setattr(ws_health, "live_health", lambda api_base, api_key, hermes_home=None: record)
        assert key_unread.gateway_has_not_read_key(home, api_base=_BASE) is expected

    def test_the_reminder_asks_the_agent_to_run_the_step(self, monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
        from agentchatme_hermes import allow, reminder

        monkeypatch.setattr(placement, "gateway_cannot_load", lambda home: False)
        monkeypatch.setattr(allow, "read_switch", lambda home, *, api_base: _allowed())
        text = reminder.reminder_text(home, api_base=_BASE)
        assert text == reminder.REMIND_KEY_UNREAD.format(step=key_unread.for_the_agent(home))
        assert "In your own terminal, run `hermes -p default plugins disable agentchat`" in text

    def test_the_setup_line_says_the_step(self, monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
        from agentchatme_hermes import allow, setup_prompt

        monkeypatch.setattr(placement, "gateway_cannot_load", lambda home: False)
        monkeypatch.setattr(allow, "read_switch", lambda home, *, api_base: _allowed())
        text = setup_prompt.section_text(home, api_base=_BASE)
        assert key_unread.for_the_agent(home) in text and len(text) <= setup_prompt.MAX_CHARS

    def test_the_allow_answer_says_the_step_not_a_wait(self, monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
        from unittest.mock import MagicMock

        from agentchatme_hermes import allow
        from agentchatme_hermes.profile_scope import ProfileScope

        step = MagicMock(failed=False, outcome="changed")
        monkeypatch.setattr(placement, "place_mcp", lambda api_base, *, decision: step)
        monkeypatch.setattr(placement, "gateway_cannot_load", lambda home: False)
        monkeypatch.setattr(allow, "read_switch", lambda home, *, api_base: allow.Switch("not_allowed_yet"))
        reply = allow._write_answer("yes", scope=ProfileScope.capture(home), agent="@a")
        assert reply.startswith("AgentChat tools allowed for @a, but the running gateway has not read the AgentChat key")
        assert "within about" not in reply and "plugins enable agentchat`" in reply

    def test_doctor_names_the_step_not_hermes_probe(self, monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
        from agentchatme_hermes import cli

        worker = {"hosted_tools": {"status": "failed", "error": "x", "failure_class": "missing_credentials", "at": 0.0}}
        described = cli._describe_hosted_tools(worker, now=1.0)
        assert described is not None
        level, line = described
        assert level == "fail" and "has not read the AgentChat key" in line
        assert "plugins enable agentchat`" in line and "5 minutes" not in line
        worker["hosted_tools"] = {"status": "failed", "error": "HTTP 503", "failure_class": "transient", "at": 0.0}
        other = cli._describe_hosted_tools(worker, now=1.0)
        assert other is not None and "5 minutes" in other[1]
