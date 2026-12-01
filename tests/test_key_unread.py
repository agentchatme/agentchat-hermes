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
# The real gate, before the fixture below stands it in.
_SOURCE_ON = key_unread.source_on
_BASE = "https://api.agentchat.me"


@pytest.fixture(autouse=True)
def _fresh_said(monkeypatch: pytest.MonkeyPatch) -> None:
    key_unread._unread_said.clear()
    key_unread._unmatched_said.clear()
    # secrets.agentchat is the plugin's unless a test says otherwise (the unit suite has no Hermes config IO).
    monkeypatch.setattr(key_unread, "source_on", lambda: True)


def _hermes_reads(monkeypatch: pytest.MonkeyPatch, value: Any) -> None:
    """Hermes' own value of the variable, as :func:`.key_unread.hermes_reads_key` reads it."""
    monkeypatch.setattr(key_unread, "hermes_reads_key", lambda home: value)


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
    steps = key_unread.reload_steps(tmp_path, agent=True)
    assert "&&" not in steps and f"`hermes -p {label} plugins enable agentchat`" in steps
    assert "run it once more; if it still does not, tell your person what it printed" in steps
    assert "a gateway restart Hermes asks for is your person's" in steps


def test_the_words_for_the_agent_end_with_what_is_its_persons_and_a_persons_do_not(tmp_path: Path) -> None:
    """Review of 0.9.4: the reload words are shared with surfaces the person reads (the wizard's
    line, the Allow's answer, doctor at their terminal), where "tell your person" is wrong."""
    for_person = key_unread.reload_steps(tmp_path, agent=False)
    assert "`hermes -p default plugins enable agentchat` (if that does not say the plugin is enabled, run it once more)" in for_person
    assert "your person" not in for_person and "tell" not in for_person
    assert "your person" not in key_unread.for_the_person(tmp_path)
    assert "tell your person what it printed" in key_unread.for_the_agent(tmp_path)
    assert "tell your person what it printed" in key_unread.remedy(tmp_path, agent=True)
    assert "your person" not in key_unread.remedy(tmp_path, agent=False)
    assert "your person" not in credentials.reload_line(tmp_path, agent=False)
    assert "tell your person what it printed" in credentials.reload_line(tmp_path, agent=True)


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


class TestTheFailedServer:
    """Hermes failed the hosted tools for the unset variable: why, by Hermes' own value (review of #88)."""

    def test_unread_is_said_once_per_key_with_the_reload_and_never_acted_on(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        _save(home)
        _hermes_reads(monkeypatch, False)
        state = _parked()
        assert hosted_tools.missing_key(state) == "unread"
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

    def test_read_already_says_hermes_retries_and_nothing_to_run(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Hermes read the key after the step, but its failed connect waits out its cooldown (30 s
        doubling to 600 s): the agent is not told to reload again."""
        _save(home)
        _hermes_reads(monkeypatch, True)
        state = _parked()
        assert hosted_tools.missing_key(state) == "read"
        text = hosted_tools.describe_cause(state)
        assert key_unread.RETRY_WORDS in text and "plugins enable" not in text
        with caplog.at_level(logging.INFO, logger="agentchatme_hermes.key_unread"):
            hosted_tools.say_failure(state)
        assert not any("has not read" in r.getMessage() for r in caplog.records)

    def test_a_source_that_is_off_points_at_the_secrets_line(self, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        _save(home)
        _hermes_reads(monkeypatch, False)
        monkeypatch.setattr(key_unread, "source_on", lambda: False)
        state = _parked()
        assert hosted_tools.missing_key(state) == "source_off"
        text = hosted_tools.describe_cause(state)
        assert hosted_tools.SOURCE_OFF_WORDS in text and "plugins enable" not in text

    def test_no_key_in_the_file_is_not_a_missing_key(self, home: Path) -> None:
        assert hosted_tools.missing_key(_parked()) is None
        assert "has not read" not in hosted_tools.describe_cause(_parked())

    def test_the_cause_names_the_reload_and_the_restart(self, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        _save(home)
        _hermes_reads(monkeypatch, False)
        monkeypatch.delenv("HERMES_SESSION_ID", raising=False)
        text = hosted_tools.describe_cause(_parked())
        assert "has not read the AgentChat key" in text
        assert "`hermes -p default plugins disable agentchat`, then `hermes -p default plugins enable agentchat`" in text
        assert "or restart the gateway:" in text and "Restart gateway" in text

    def test_in_an_agents_terminal_the_restart_is_asked_of_the_person(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _save(home)
        _hermes_reads(monkeypatch, False)
        monkeypatch.setenv("HERMES_SESSION_ID", "s")
        text = hosted_tools.describe_cause(_parked())
        assert "or ask your person to" in text and "or restart the gateway:" not in text
        parked = hosted_tools.describe_cause(_parked(error="HTTP 503", cls="transient"))
        assert "ask your person to" in parked

    def test_another_cause_keeps_hermes_words(self, home: Path, caplog: pytest.LogCaptureFixture) -> None:
        _save(home)
        state = _parked(error="HTTP 503", cls="transient")
        assert hosted_tools.missing_key(state) is None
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
        assert line == credentials.reload_line(home, agent=False)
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
    """Hermes' own value of the variable decides, known before Hermes tries the entry and right after
    it has read the key (review of #88, items 1 and 2)."""

    @pytest.fixture(autouse=True)
    def _gateway(self, monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
        from agentchatme_hermes import leader_lock

        _save(home)
        monkeypatch.setattr(leader_lock, "is_hermes_gateway_process", lambda: True)
        _hermes_reads(monkeypatch, False)

    def test_in_the_gateway_hermes_own_value_decides(self, monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
        assert key_unread.gateway_has_not_read_key(home, api_base=_BASE)
        _hermes_reads(monkeypatch, True)
        assert not key_unread.gateway_has_not_read_key(home, api_base=_BASE)
        _hermes_reads(monkeypatch, None)
        assert not key_unread.gateway_has_not_read_key(home, api_base=_BASE), "not known: nothing said"

    def test_in_the_gateway_hermes_status_is_read_first_as_the_health_writer_does(
        self, monkeypatch: pytest.MonkeyPatch, home: Path
    ) -> None:
        """Review of 0.9.4: Hermes' status read loads the MCP config, its own secret load included,
        so the variable is compared as Hermes would read it now, not as of its last load."""
        order: list[str] = []
        monkeypatch.setattr(hosted_tools, "hosted_server_state", lambda entry=None: order.append("status"))
        monkeypatch.setattr(key_unread, "hermes_reads_key", lambda where: order.append("read") or False)
        assert key_unread.gateway_has_not_read_key(home, api_base=_BASE)
        assert order == ["status", "read"]

    def test_not_ours_or_no_key_is_never_unread(self, monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
        monkeypatch.setattr(key_unread, "source_on", lambda: False)
        assert not key_unread.gateway_has_not_read_key(home, api_base=_BASE)
        monkeypatch.setattr(key_unread, "source_on", lambda: True)
        key_store.delete_store(home)
        assert not key_unread.gateway_has_not_read_key(home, api_base=_BASE)

    @pytest.mark.parametrize(("section", "expected"), [({"key_read": False}, True), ({"key_read": True}, False),
                                                       ({"status": "failed"}, False), (None, False)])
    def test_elsewhere_the_gateways_health_record_decides(
        self, monkeypatch: pytest.MonkeyPatch, home: Path, section: Any, expected: bool
    ) -> None:
        from agentchatme_hermes import leader_lock, ws_health

        monkeypatch.setattr(leader_lock, "is_hermes_gateway_process", lambda: False)
        record = {"worker": {"hosted_tools": section}} if section is not None else {"worker": {}}
        monkeypatch.setattr(ws_health, "live_health", lambda api_base, api_key, hermes_home=None: record)
        assert key_unread.gateway_has_not_read_key(home, api_base=_BASE) is expected

    def test_the_health_record_carries_the_reading(self, monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
        from agentchatme_hermes import agent_invoker

        assert agent_invoker._key_read_here(home) is False
        _hermes_reads(monkeypatch, True)
        assert agent_invoker._key_read_here(home) is True
        monkeypatch.setattr(key_unread, "source_on", lambda: False)
        assert agent_invoker._key_read_here(home) is None

    def test_the_reminder_asks_the_agent_to_run_the_step(self, monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
        from agentchatme_hermes import allow, reminder

        monkeypatch.setattr(placement, "gateway_cannot_load", lambda home: False)
        monkeypatch.setattr(allow, "read_switch", lambda home, *, api_base: _allowed())
        found = reminder.reminder_for(home, api_base=_BASE)
        assert found == (reminder.KEY_UNREAD_SLOT, reminder.REMIND_KEY_UNREAD.format(step=key_unread.for_the_agent(home)))
        assert "In your own terminal, run `hermes -p default plugins disable agentchat`" in found[1]

    def test_the_unread_reminder_has_its_own_daily_slot(self, monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
        """An Allow reminder earlier that day does not silence it, and it is itself once a day."""
        from agentchatme_hermes import allow, reminder

        monkeypatch.setattr(placement, "gateway_cannot_load", lambda home: False)
        monkeypatch.setattr(allow, "read_switch", lambda home, *, api_base: _allowed())
        assert reminder._claim(home, reminder.PERSON_SLOT) is True  # the Allow reminder, this morning
        first = reminder._due(home)
        assert first is not None and "plugins disable agentchat" in first
        assert reminder._due(home) is None, "once a day"

    def test_the_setup_line_says_the_step_in_a_person_session_only(
        self, monkeypatch: pytest.MonkeyPatch, home: Path
    ) -> None:
        from agentchatme_hermes import allow, setup_prompt

        monkeypatch.setattr(placement, "gateway_cannot_load", lambda home: False)
        monkeypatch.setattr(allow, "read_switch", lambda home, *, api_base: _allowed())
        text = setup_prompt.section_text(home, api_base=_BASE, platform="desktop")
        assert key_unread.for_the_agent(home) in text and len(text) <= setup_prompt.MAX_CHARS
        for platform in (None, "cron", "api_server", "agentchat", "subagent"):
            assert setup_prompt.section_text(home, api_base=_BASE, platform=platform) == "", platform

    def test_the_first_allow_says_the_step_before_hermes_tried_the_entry(
        self, monkeypatch: pytest.MonkeyPatch, home: Path
    ) -> None:
        """Hermes has not tried the new entry yet (no failure to read): its own value says it."""
        from unittest.mock import MagicMock

        from agentchatme_hermes import allow
        from agentchatme_hermes.profile_scope import ProfileScope

        step = MagicMock(failed=False, outcome="changed")
        monkeypatch.setattr(placement, "place_mcp", lambda api_base, *, decision: step)
        monkeypatch.setattr(placement, "gateway_cannot_load", lambda home: False)
        monkeypatch.setattr(allow, "read_switch", lambda home, *, api_base: allow.Switch("not_allowed_yet"))
        monkeypatch.setattr(hosted_tools, "hosted_server_state", lambda entry=None: hosted_tools.ServerState("missing"))
        reply = allow._write_answer("yes", scope=ProfileScope.capture(home), agent="@a")
        assert reply.startswith("AgentChat tools allowed for @a, but the running gateway has not read the AgentChat key")
        assert "within about" not in reply and "plugins enable agentchat`" in reply
        _hermes_reads(monkeypatch, True)
        assert "within about a minute" in allow._write_answer("yes", scope=ProfileScope.capture(home), agent="@a")

    def test_doctor_by_the_gateways_reading(self, monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
        from agentchatme_hermes import cli

        monkeypatch.delenv("HERMES_SESSION_ID", raising=False)

        def line(**extra: Any) -> tuple[str, str]:
            section = {"status": "failed", "error": "${AGENTCHAT_API_KEY} in url/headers is not set", "at": 0.0, **extra}
            described = cli._describe_hosted_tools({"hosted_tools": section}, now=1.0)
            assert described is not None
            return described

        level, text = line(key_read=False)
        assert level == "fail" and "has not read the AgentChat key" in text and "plugins enable agentchat`" in text
        assert "5 minutes" not in text
        level, text = line(key_read=True)
        assert level == "warn" and key_unread.RETRY_WORDS in text and "plugins enable" not in text
        monkeypatch.setattr(key_unread, "source_on", lambda: False)
        level, text = line(key_read=None)
        assert level == "fail" and hosted_tools.SOURCE_OFF_WORDS in text
        other = cli._describe_hosted_tools({"hosted_tools": {"status": "failed", "error": "HTTP 503", "at": 0.0}}, now=1.0)
        assert other is not None and "5 minutes" in other[1]


@pytest.mark.parametrize(
    ("block", "on"),
    [
        ({"enabled": True, "api_key_env": "AGENTCHAT_API_KEY"}, True),
        ({"enabled": True}, True),  # incomplete: the source still supplies the key
        ({"enabled": True, "api_key_env": "OTHER_NAME"}, True),  # another name only changes the scrub
        ({"enabled": False, "api_key_env": "AGENTCHAT_API_KEY"}, False),
        ({"enabled": "yes"}, False),
        (None, False),
    ],
)
def test_the_unread_check_follows_the_source_being_on_not_the_blocks_owner(
    monkeypatch: pytest.MonkeyPatch, block: Any, on: bool
) -> None:
    """Review of 0.9.4: an "incomplete" block, or one naming another variable, still supplies the key."""
    from agentchatme_hermes import secrets_registration

    config: dict[str, Any] = {} if block is None else {"secrets": {"agentchat": block}}
    monkeypatch.setattr(secrets_registration, "_config_io", lambda: (lambda: config, None, lambda: False))
    assert _SOURCE_ON() is on
