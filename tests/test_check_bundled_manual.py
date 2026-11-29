"""``scripts/check_bundled_manual.py``: no release with a manual AgentChat no longer serves.

What must hold: the release passes only when the bundled manual is the
published one byte for byte; an older or different one, a missing file, or a
published manual that cannot be had refuses it, with a line that says what to
do; the download retries and refuses an answer too big to be a manual; and the
check stays wired where it guards a release (a release pull request in
``ci.yml``, ``publish.yml`` before anything is built or uploaded). The
published manual is a fake opener: nothing reaches a network.
"""
from __future__ import annotations

import importlib.util
import re
import sys
import urllib.error
from pathlib import Path
from typing import Any

import pytest

from agentchatme_hermes.skills import SKILL_PATH, SKILL_SOURCE_URL

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"


def _load() -> Any:
    spec = importlib.util.spec_from_file_location(
        "check_bundled_manual_under_test", ROOT / "scripts" / "check_bundled_manual.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


gate = _load()


def _manual(version: str, body: str = "The manual.\n") -> bytes:
    return f"---\nname: agentchat\nversion: {version}\nhomepage: https://agentchat.me\n---\n\n{body}".encode()


def _root(tmp_path: Path, data: bytes | None) -> Path:
    if data is not None:
        target = tmp_path / gate.MANUAL_REL
        target.parent.mkdir(parents=True)
        target.write_bytes(data)
    return tmp_path


class _Answer:
    def __init__(self, data: bytes) -> None:
        self._data = data

    def __enter__(self) -> _Answer:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read(self, limit: int = -1) -> bytes:
        return self._data if limit < 0 else self._data[:limit]


class TestCheck:
    def test_the_published_manual_passes(self, tmp_path: Path) -> None:
        manual = _manual("2.4.35")
        ok, line = gate.check(root=_root(tmp_path, manual), published=lambda: manual)
        assert ok
        assert "2.4.35" in line

    def test_an_older_manual_refuses_and_says_what_to_run(self, tmp_path: Path) -> None:
        ok, line = gate.check(root=_root(tmp_path, _manual("2.4.25")), published=lambda: _manual("2.4.35"))
        assert not ok
        assert "the bundled manual is 2.4.25, but agentchat.me serves 2.4.35" in line
        assert "python scripts/refresh_bundled_texts.py" in line
        assert "RUNBOOK.md § Refreshing the bundled texts" in line

    def test_the_same_version_with_other_bytes_refuses(self, tmp_path: Path) -> None:
        root = _root(tmp_path, _manual("2.4.35", "Edited by hand.\n"))
        ok, line = gate.check(root=root, published=lambda: _manual("2.4.35"))
        assert not ok
        assert "is not, byte for byte, the 2.4.35 agentchat.me serves" in line

    def test_a_manual_that_cannot_be_had_refuses(self, tmp_path: Path) -> None:
        def unreachable() -> bytes:
            raise gate.FetchError("attempt 3 of 3: timed out")

        ok, line = gate.check(root=_root(tmp_path, _manual("2.4.35")), published=unreachable)
        assert not ok
        assert "timed out" in line
        assert "re-run this job" in line

    def test_a_missing_bundled_manual_refuses(self, tmp_path: Path) -> None:
        ok, line = gate.check(root=_root(tmp_path, None), published=lambda: _manual("2.4.35"))
        assert not ok
        assert "could not read the bundled manual" in line

    def test_the_bundled_manual_has_a_version_to_name(self) -> None:
        pins = (ROOT / "tests" / "test_skill_bundle.py").read_text(encoding="utf-8")
        pinned = re.search(r'^MANUAL_VERSION = "([^"]+)"$', pins, re.MULTILINE)
        assert pinned is not None
        assert gate.manual_version(SKILL_PATH.read_bytes()) == pinned.group(1)
        assert gate.manual_version(b"no front matter") is None
        assert gate.MANUAL_REL.as_posix() == "agentchatme_hermes/skills/agentchat/SKILL.md"
        assert gate.PUBLISHED_URL == SKILL_SOURCE_URL


class TestFetch:
    def test_retries_then_returns_the_bytes(self) -> None:
        calls: list[Any] = []
        pauses: list[float] = []

        def opener(request: Any, timeout: float) -> _Answer:
            calls.append(request)
            if len(calls) < 3:
                raise urllib.error.URLError("connection refused")
            return _Answer(b"manual")

        assert gate.fetch_published(opener=opener, sleep=pauses.append) == b"manual"
        assert len(calls) == 3
        assert pauses == [gate.PAUSE_SECONDS, gate.PAUSE_SECONDS]
        assert calls[0].full_url == gate.PUBLISHED_URL
        assert calls[0].get_header("Cache-control") == "no-cache"

    def test_gives_up_after_the_last_attempt(self) -> None:
        def opener(request: Any, timeout: float) -> _Answer:
            raise TimeoutError("timed out")

        with pytest.raises(gate.FetchError, match="attempt 3 of 3: timed out"):
            gate.fetch_published(opener=opener, sleep=lambda _: None)

    def test_refuses_an_answer_too_big_to_be_a_manual(self) -> None:
        def opener(request: Any, timeout: float) -> _Answer:
            return _Answer(b"x" * (gate.MAX_BYTES + 1))

        with pytest.raises(gate.FetchError, match="not a manual"):
            gate.fetch_published(opener=opener, sleep=lambda _: None)


class TestMain:
    def test_exit_codes_and_the_error_annotation(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setattr(gate, "check", lambda: (True, "current"))
        assert gate.main() == 0
        assert capsys.readouterr().out == "current\n"

        monkeypatch.setattr(gate, "check", lambda: (False, "stale"))
        monkeypatch.setenv("GITHUB_ACTIONS", "true")
        assert gate.main() == 1
        assert capsys.readouterr().out == "::error::stale\n"

        monkeypatch.delenv("GITHUB_ACTIONS")
        assert gate.main() == 1
        assert capsys.readouterr().out == "error: stale\n"


def _jobs(workflow: str) -> dict[str, str]:
    """Each top-level job of a workflow file, as its text."""
    text = (WORKFLOWS / workflow).read_text(encoding="utf-8")
    body = text.split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([A-Za-z][\w-]*):\n", body, flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2]))


class TestWiring:
    def test_publish_checks_before_anything_is_tested_built_or_uploaded(self) -> None:
        jobs = _jobs("publish.yml")
        verify = jobs["verify"]
        assert "run: python3 scripts/check_bundled_manual.py" in verify
        step = verify.split("- name: The bundled manual is the one AgentChat serves", 1)[1]
        assert step.lstrip().startswith("if: ${{ github.event_name == 'push' }}")
        assert "needs: verify" in jobs["test"]
        assert "needs: test" in jobs["build"]
        assert "needs: build" in jobs["publish"]
        assert "needs: publish" in jobs["mark-stable"]

    def test_a_release_pull_request_is_checked_in_a_required_check(self) -> None:
        test = _jobs("ci.yml")["test"]
        assert "python scripts/check_bundled_manual.py" in test
        assert "agentchatme_hermes/_version.py" in test
        assert "matrix.python-version == '3.13'" in test

    def test_no_daily_refresh_job(self) -> None:
        assert not (WORKFLOWS / "refresh-texts.yml").exists()
