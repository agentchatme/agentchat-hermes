"""A restart asked of a person is said the way their own surface does it.

A Desktop user never switches to a terminal and a terminal user never switches to
Desktop (founder, Nov 29 2026). In a chat the surface is Hermes' fact
(``ctx.session_surface()``, a hook's ``platform``); anywhere else both ways are named.
"""
from __future__ import annotations

import types
from typing import TYPE_CHECKING

import pytest

from agentchatme_hermes import restart_words

if TYPE_CHECKING:
    from pathlib import Path

DESKTOP = 'choose "Restart gateway" in Hermes Desktop (Cmd+K; Ctrl+K on Windows and Linux)'


@pytest.mark.parametrize(
    ("surface", "said"),
    [
        ("desktop", DESKTOP),
        ("cli", "run `hermes -p default gateway restart`"),
        ("tui", "run `hermes -p default gateway restart`"),
        ("telegram", "send /restart in this chat"),
        ("discord", "send /restart in this chat"),
        ("acp", f"{DESKTOP}, or run `hermes -p default gateway restart` in a terminal"),
        ("local", f"{DESKTOP}, or run `hermes -p default gateway restart` in a terminal"),
        ("", f"{DESKTOP}, or run `hermes -p default gateway restart` in a terminal"),
        (None, f"{DESKTOP}, or run `hermes -p default gateway restart` in a terminal"),
    ],
)
def test_each_surface_hears_its_own_way(surface: str | None, said: str) -> None:
    assert restart_words.how(surface) == said


def test_nobody_is_told_reload_mcp() -> None:
    for surface in ("desktop", "cli", "telegram", None):
        assert "reload" not in restart_words.how(surface)


def test_a_named_profile_is_restarted_by_its_host_gateway(tmp_path: Path) -> None:
    """Hermes' default multiplexing: `hermes -p NAME gateway restart` only re-serves the
    profile and reloads no plugin; the host's restart does."""
    profile = tmp_path / ".hermes" / "profiles" / "growth"
    profile.mkdir(parents=True)
    assert restart_words.how("cli", home=profile) == "run `hermes -p default gateway restart`"


def test_only_a_standalone_profile_gets_its_own_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    profile = tmp_path / ".hermes" / "profiles" / "growth"
    profile.mkdir(parents=True)
    monkeypatch.setattr(restart_words, "_standalone", lambda home: True)
    assert restart_words.how("cli", home=profile) == "run `hermes -p growth gateway restart`"


def test_a_bound_surface_reaches_the_words_said_inside_the_call() -> None:
    assert restart_words.in_surface("desktop", restart_words.how) == DESKTOP
    assert restart_words.in_surface("cli", restart_words.how) == "run `hermes -p default gateway restart`"
    assert restart_words.how() == f"{DESKTOP}, or run `hermes -p default gateway restart` in a terminal", "unbound again after"


def test_the_surface_is_hermes_own_answer_or_unknown() -> None:
    assert restart_words.session_surface(types.SimpleNamespace(session_surface=lambda: "desktop")) == "desktop"
    assert restart_words.session_surface(types.SimpleNamespace(session_surface=lambda: "")) is None
    assert restart_words.session_surface(types.SimpleNamespace()) is None

    def broken() -> str:
        raise RuntimeError("no session")

    assert restart_words.session_surface(types.SimpleNamespace(session_surface=broken)) is None


def test_an_agentchat_reply_in_desktop_names_only_desktops_way(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """``/agentchat`` sent from Desktop while a yes waits for the gateway's restart."""
    from agentchatme_hermes import allow
    from agentchatme_hermes.profile_scope import ProfileScope

    monkeypatch.setattr(allow, "_read_command", lambda raw, *, scope: allow.restart_to_apply())
    scope = ProfileScope.capture(tmp_path)
    desktop = allow.run_command("", scope=scope, ask_choice=None, surface="desktop")
    terminal = allow.run_command("", scope=scope, ask_choice=None, surface="cli")
    assert DESKTOP in desktop and "hermes -p default gateway restart" not in desktop
    assert "run `hermes -p default gateway restart`" in terminal and "Hermes Desktop" not in terminal


@pytest.mark.parametrize(
    ("profile", "said"),
    [("agentchat", "hermes -p agentchat gateway restart"), ("agentchat-lab", "hermes -p agentchat-lab gateway restart")],
)
def test_a_profile_named_like_the_plugin_keeps_its_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, profile: str, said: str
) -> None:
    monkeypatch.setattr(restart_words, "_standalone", lambda home: True)
    home = tmp_path / ".hermes" / "profiles" / profile
    home.mkdir(parents=True)
    assert restart_words.command(home) == said


def test_the_profile_the_caller_runs_for_is_named_without_passing_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / ".hermes" / "profiles" / "growth"
    home.mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(restart_words, "_standalone", lambda home: True)
    assert restart_words.how("cli") == "run `hermes -p growth gateway restart`"
