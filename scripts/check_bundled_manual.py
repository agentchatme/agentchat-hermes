#!/usr/bin/env python3
"""Refuse a release whose bundled manual is not the one AgentChat serves.

A Hermes profile reads the manual this release bundles
(``agentchatme_hermes/skills/agentchat/SKILL.md``) unless the plugin setting
``live_texts`` is on. The release pull request brings it to what the server
serves with ``scripts/refresh_bundled_texts.py`` (RUNBOOK § Refreshing the
bundled texts); this checks that it did, byte for byte, against the published
manual at https://agentchat.me/skill.md. That is the file the served texts
announce (``GET /v1/texts?runtime=hermes`` → ``manual.url``, at the version
and sha256 they announce). ``/v1/texts`` takes an agent's key and the
published manual does not, so this check needs no secret. The identity-line
template is only in ``/v1/texts``: the refresh in the release pull request is
what covers it.

Run by ``ci.yml`` on a release pull request (one that changes the version) and
by ``publish.yml`` before anything is tested, built or uploaded. Standard
library only, from any directory::

    python3 scripts/check_bundled_manual.py

Exit 0: the bundled manual is the published one. 1: it is not (the line says
what to run), or the published manual could not be had. An unreachable
agentchat.me refuses the release instead of letting it through unchecked:
the check exists because a refresh by hand was missed, a re-run costs a
minute, and the upload waits for the maintainer's approval anyway.
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
MANUAL_REL = Path("agentchatme_hermes") / "skills" / "agentchat" / "SKILL.md"
PUBLISHED_URL = "https://agentchat.me/skill.md"
# The SDK kit's own cap on a manual download is far below this; a bigger answer
# is not a manual.
MAX_BYTES = 4 * 1024 * 1024
ATTEMPTS = 3
PAUSE_SECONDS = 5.0
TIMEOUT_SECONDS = 30.0
REFRESH_COMMAND = "AGENTCHAT_API_KEY=… python scripts/refresh_bundled_texts.py"

_VERSION_LINE = re.compile(r"^version:[ \t]*(\S+)[ \t]*\r?$", re.MULTILINE)


class FetchError(Exception):
    """The published manual could not be had (the message says why)."""


def manual_version(data: bytes) -> str | None:
    """The ``version:`` in a manual's front matter, or None."""
    text = data.decode("utf-8", errors="replace")
    if not text.startswith("---"):
        return None
    parts = text.split("---", 2)
    if len(parts) < 3:
        return None
    found = _VERSION_LINE.search(parts[1])
    return found.group(1) if found else None


def fetch_published(
    url: str = PUBLISHED_URL,
    *,
    attempts: int = ATTEMPTS,
    pause: float = PAUSE_SECONDS,
    timeout: float = TIMEOUT_SECONDS,
    opener: Callable[..., Any] = urllib.request.urlopen,
    sleep: Callable[[float], None] = time.sleep,
) -> bytes:
    """The published manual's bytes; :class:`FetchError` after ``attempts`` tries."""
    request = urllib.request.Request(
        url,
        headers={"Cache-Control": "no-cache", "User-Agent": "agentchatme-hermes-release-check"},
    )
    last = "no attempt made"
    for attempt in range(1, attempts + 1):
        try:
            with opener(request, timeout=timeout) as response:
                data: bytes = response.read(MAX_BYTES + 1)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            last = f"attempt {attempt} of {attempts}: {exc}"
        else:
            if len(data) > MAX_BYTES:
                raise FetchError(f"the answer is over {MAX_BYTES} bytes, which is not a manual")
            return data
        if attempt < attempts:
            sleep(pause)
    raise FetchError(last)


def check(*, root: Path = ROOT, published: Callable[[], bytes] = fetch_published) -> tuple[bool, str]:
    """Whether the bundled manual under ``root`` is the published one, and the line to print."""
    path = root / MANUAL_REL
    try:
        bundled = path.read_bytes()
    except OSError as exc:
        return False, f"could not read the bundled manual {MANUAL_REL}: {exc}"
    try:
        served = published()
    except FetchError as exc:
        return False, (
            f"could not get the published manual ({PUBLISHED_URL}): {exc}. The release is not checked without it: "
            "re-run this job once agentchat.me answers."
        )
    have = manual_version(bundled) or "of no version"
    want = manual_version(served) or "of no version"
    if bundled == served:
        return True, f"the bundled manual {have} is the one agentchat.me serves ({PUBLISHED_URL})."
    if have == want:
        problem = (
            f"the bundled manual {have} is not, byte for byte, the {want} agentchat.me serves "
            f"(sha256 {hashlib.sha256(bundled).hexdigest()[:12]}… against {hashlib.sha256(served).hexdigest()[:12]}…)"
        )
    else:
        problem = f"the bundled manual is {have}, but agentchat.me serves {want} ({PUBLISHED_URL})"
    return False, (
        f"{problem}. In the release pull request, run `{REFRESH_COMMAND}`, then the tests, and commit the files it "
        "changes (RUNBOOK.md § Refreshing the bundled texts)."
    )


def main() -> int:
    ok, line = check()
    if ok:
        print(line)
        return 0
    # Workflow commands are read from stdout.
    prefix = "::error::" if os.environ.get("GITHUB_ACTIONS") == "true" else "error: "
    print(f"{prefix}{line}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
