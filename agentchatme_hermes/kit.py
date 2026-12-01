"""Is the SDK kit (``agentchatme.integration``) installed?

Receiving is the kit's receive loop, so an ``agentchatme`` older than the
release that ships it leaves the plugin unable to receive. That must be
loud: ``register()`` logs one ERROR naming the requirement and keeps the CLI
(``hermes agentchat doctor`` reports the same) instead of failing quietly.
"""
from __future__ import annotations

import importlib
import json
import os
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# The agentchatme release this package needs: the floor of the one declaration
# in pyproject.toml, which Hermes installs. ``agentchatme.integration`` (contract
# v1) shipped in 1.3.0; 1.3.3 is the kit that acks a system notice without
# starting a cycle and anchors a card without a preview at its last message;
# 1.4.0 adds ``agentchatme.integration.account``, the sign-up helper the
# wizard and the register / login / recover subcommands run on; 1.5.0 is the
# kit with could not process (the gate-chunk split, the failure report,
# ``check_runtime``, ``TurnEnd`` / ``RunEnd`` ``timed_out``), which the
# receiver passes and the invoker builds: an older kit would refuse them and
# the receive loop could not start (:func:`kit_problem` checks that by
# capability); 1.6.1 is the ``ManualSync`` that retries while the manual is not
# the served one (5 min doubling to 1 h), so a failed download does not wait
# for the next texts change (:func:`manual_retry_problem`, a doctor warning);
# 1.8.0 is the strict identity-block rule (``anchor.owner`` / ``decide`` /
# ``follow``) the SOUL.md refresh and ``doctor`` run on
# (:func:`.soul_anchor.anchor_kit_problem`, a doctor warning).
KIT_MIN_VERSION = "1.8.0"
KIT_REQUIREMENT = f"agentchatme>={KIT_MIN_VERSION}"
# pyproject.toml's ``[project].dependencies`` entry, exactly (a test keeps the two
# identical): what the pip command below installs.
SDK_REQUIREMENT = f"{KIT_REQUIREMENT},<2"
_MANUAL_RETRY_FLOOR = (1, 6, 1)
# The repo a git install clones, when Hermes' install record names no source.
_REPO_URL = "https://github.com/agentchatme/agentchat-hermes.git"
# The branch the release workflow moves to each release once it is published,
# and the repository's default branch: what `hermes plugins install` without
# --ref clones, and what `hermes plugins update` then pulls. An install made
# while `main` was the default follows `main` (Hermes' update pulls the branch
# the checkout is on) until it is installed again.
RELEASE_BRANCH = "stable"
_WORK_BRANCH = "main"


def kit_problem() -> str | None:
    """``None`` when the kit imports; otherwise what to tell the operator."""
    try:
        integration = importlib.import_module("agentchatme.integration")
    except ImportError as exc:
        return (
            f"the installed agentchatme ({installed_sdk_version()}) has no agentchatme.integration "
            f"— agentchatme-hermes needs {KIT_REQUIREMENT} to receive. {sdk_update_sentence()} ({exc})"
        )
    if not _has_could_not_process(integration):
        return (
            f"the installed agentchatme ({installed_sdk_version()}) has a kit without could not "
            f"process (no check_runtime on its ReceiveLoop) — agentchatme-hermes needs "
            f"{KIT_REQUIREMENT} to receive. {sdk_update_sentence()}"
        )
    return None


def _restart_how() -> str:
    from . import restart_words

    return restart_words.how()


def sdk_update_sentence(then: str | None = None) -> str:
    """``Run `<command>` and <then>.``: :func:`sdk_update_command` in a sentence (by default, then
    restart the gateway, said both ways: :mod:`.restart_words`)."""
    if then is None:
        from . import restart_words

        then = "restart the gateway (" + restart_words.how() + ")"
    return f"Run `{sdk_update_command()}` and {then}."


def sdk_update_command() -> str:
    """The one command that installs :data:`SDK_REQUIREMENT` the way this copy
    of the plugin was installed. Never raises.

    - A directory install (``hermes plugins install``, from Hermes' plugin
      catalog or from git): Hermes installs the dependency pyproject.toml
      declares, at install, reinstall and update, after a yes (``--yes-deps``),
      and leaves the plugin disabled on a no; the plugin installs nothing
      itself. ``hermes plugins update <directory>``, in the profile whose
      ``plugins/`` holds the directory (a catalog install re-pins to the
      catalog's pin); a git copy pinned with ``--ref``, which ``update``
      refuses, or one that follows ``main``, is installed again at the newest
      release (:func:`newest_release_command`).
    - A pip install: ``python -m pip install -U`` in the environment that runs
      Hermes (:data:`sys.executable`).
    """
    try:
        from_hermes, directory = _install_source()
    except Exception:
        from_hermes, directory = False, None
    if not from_hermes:
        return f"{_quoted(sys.executable)} -m pip install -U {_quoted(SDK_REQUIREMENT, always=True)}"
    if directory is None:
        from .profile_scope import profile_label, resolve_hermes_home

        return f"hermes -p {profile_label(resolve_hermes_home())} plugins update agentchat"
    install = git_install(directory)
    if install is not None and (install.pinned or install.branch == _WORK_BRANCH):
        return newest_release_command(install)
    return f"{_hermes_for(directory)} plugins update {directory.name}"


@dataclass(frozen=True)
class GitInstall:
    """A directory plugin Hermes installed from git, outside its catalog: its
    install record (``plugins/.install-metadata.json``) and the branch its
    checkout is on."""

    directory: Path
    source: str
    pinned: bool
    revision: str
    branch: str | None


def git_install(directory: Path) -> GitInstall | None:
    """The git install at ``directory``, or ``None``: no install record (a
    copy left there), or a catalog install (``hermes plugins update`` re-pins
    those). Never raises."""
    record = _install_record(directory)
    if not record or _catalog_name(record) is not None:
        return None
    source, revision = record.get("source"), record.get("revision")
    return GitInstall(
        directory=directory,
        source=source if isinstance(source, str) and source else _REPO_URL,
        pinned=record.get("pinned") is True,
        revision=revision.lower() if isinstance(revision, str) else "",
        branch=checkout_branch(directory),
    )


def checkout_branch(directory: Path) -> str | None:
    """The branch the git checkout at ``directory`` is on, from ``.git/HEAD``
    (no git needed); ``None`` when it is detached (an install with ``--ref``),
    not a checkout, or unreadable."""
    try:
        head = (directory / ".git" / "HEAD").read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    prefix = "ref: refs/heads/"
    return (head[len(prefix):] or None) if head.startswith(prefix) else None


def newest_release_command(install: GitInstall) -> str:
    """The one command that installs the newest release over ``install``.

    Hermes replaces the plugin's code and keeps the profile's state: the key
    file, ``config.yaml`` (the plugin's settings, the hosted tools' entry and
    its Allow) and ``SOUL.md`` live outside the directory, and a reinstall of
    the same source carries the user's files in the directory over. Without
    ``--ref`` Hermes clones the default branch (``stable``) and the copy
    follows it, so ``hermes plugins update`` brings each release after. A
    pinned copy stays pinned (a reinstall of the same source without
    ``--ref`` keeps the old pin): ``--ref`` gets the commit ``stable`` points
    at, looked up when the command runs."""
    ref = f" --ref {_newest_release_ref(install.source)}" if install.pinned else ""
    return f"{_hermes_for(install.directory)} plugins install {_quoted(install.source)} --force{ref} --yes-deps"


def _newest_release_ref(source: str, *, windows: bool | None = None) -> str:
    """Shell text that becomes the newest release's full commit SHA when the
    command runs (``--ref`` takes nothing else): PowerShell on Windows, a
    POSIX shell elsewhere."""
    windows = os.name == "nt" if windows is None else windows
    lookup = f"git ls-remote {_quoted(source)} refs/heads/{RELEASE_BRANCH}"
    if windows:
        return f'$(({lookup}).Split("`t")[0])'
    return f'"$({lookup} | cut -f1)"'


def git_install_phrase(install: GitInstall | None) -> str:
    """What ``doctor`` says about where a directory plugin came from, in the
    parentheses after its path."""
    if install is None:
        return "a git clone or a copy left there, not a PyPI release"
    if install.pinned:
        at = f" at {install.revision[:8]}" if len(install.revision) == 40 else ""
        return (
            f"a git install pinned with --ref{at}, not a PyPI release; `hermes plugins update` does not "
            f"move a pin: `{newest_release_command(install)}` installs the newest release"
        )
    if install.branch == RELEASE_BRANCH:
        return (
            f"a git install that follows the {RELEASE_BRANCH} branch, AgentChat's releases; "
            f"`{_hermes_for(install.directory)} plugins update {install.directory.name}` brings the newest"
        )
    if install.branch is not None:
        return f"a git install that follows the {install.branch} branch, not a PyPI release"
    return "a git install, not a PyPI release"


def git_install_warning(install: GitInstall | None) -> str | None:
    """``doctor``'s warning for a copy that follows ``main``: an install made
    while ``main`` was the repository's default branch keeps pulling it."""
    if install is None or install.pinned or install.branch != _WORK_BRANCH:
        return None
    return (
        f"this copy follows the {_WORK_BRANCH} branch: changes merged between AgentChat's releases, "
        f"before they are released. To follow the releases (the {RELEASE_BRANCH} branch): "
        f"`{newest_release_command(install)}`, then restart the gateway ({_restart_how()}); "
        "the key, the settings and the Allow stay"
    )


def _hermes_for(directory: Path) -> str:
    """``hermes -p <profile>`` for the profile whose ``plugins/`` holds ``directory``, ``-p default``
    included: Hermes reads a sticky ``active_profile`` when no ``-p`` is given."""
    from .profile_scope import profile_label

    return f"hermes -p {profile_label(directory.parent.parent)}"


def _catalog_name(record: dict[str, Any]) -> str | None:
    """The catalog entry an install record names (its ``catalog`` block, or
    the top-level ``catalog_name`` of earlier Hermes), or ``None``."""
    block = record.get("catalog")
    name = block.get("name") if isinstance(block, dict) else record.get("catalog_name")
    return name if isinstance(name, str) and name else None


def _quoted(arg: str, *, always: bool = False) -> str:
    """``arg`` as one word for the person's shell: POSIX quoting, or on
    Windows double quotes (``cmd`` and PowerShell both take them; a
    requirement's ``<`` / ``>`` must never reach ``cmd`` bare)."""
    if os.name != "nt":
        return shlex.quote(arg)
    return f'"{arg}"' if always or any(char in arg for char in " \t&()^|<>") else arg


def _install_source() -> tuple[bool, Path | None]:
    """Whether Hermes installed this code (``hermes plugins install``), and
    from which plugin directory (``None`` when it cannot be found).

    Hermes imports a directory plugin as ``hermes_plugins.<slug>``
    (``hermes_cli/plugins_loader.py``), so this module's name says it was
    loaded from ``<home>/plugins/<directory>/``. A profile that enables the
    installed plugin without its own directory runs the package Hermes'
    package manager installed, editable, from a snapshot of the directory
    (``…/plugin-sources/<member key>/``): the directory is the one whose
    member key matches, in the default profile or one under ``profiles/``.
    Anything else is a pip install."""
    package_root = Path(__file__).resolve().parent.parent
    if __name__.startswith("hermes_plugins."):
        return True, package_root
    if package_root.parent.name != "plugin-sources":
        return False, None
    from .cli import _agentchat_directories, _hermes_member_key, _profiles_with_a_git_copy
    from .profile_scope import resolve_hermes_home

    for home in _profiles_with_a_git_copy(resolve_hermes_home()):
        for directory in _agentchat_directories(home / "plugins"):
            if _hermes_member_key(directory) == package_root.name:
                return True, directory
    return True, None


def _install_record(directory: Path) -> dict[str, Any]:
    """Hermes' installer-owned record of ``directory``
    (``plugins/.install-metadata.json``, keyed by the directory's name);
    ``{}`` when it cannot be read."""
    try:
        record = json.loads((directory.parent / ".install-metadata.json").read_text(encoding="utf-8-sig"))[
            directory.name
        ]
    except Exception:
        return {}
    return record if isinstance(record, dict) else {}


def _has_could_not_process(integration: object) -> bool:
    """Whether the kit's ``ReceiveLoop`` takes ``check_runtime`` (1.5.0):
    the receiver passes it, so an older kit's loop would refuse to start."""
    import inspect

    loop = getattr(integration, "ReceiveLoop", None)
    if loop is None:
        return False
    try:
        return "check_runtime" in inspect.signature(loop).parameters
    except (TypeError, ValueError):
        return False


def manual_retry_problem() -> str | None:
    """``None`` when the installed kit's ``ManualSync`` retries while the
    manual is stale (1.6.1); otherwise what ``doctor`` says. Not a reason to
    stop receiving: the manual is still synced at start and on every texts
    change."""
    installed = installed_sdk_version()
    parsed = _release(installed)
    if parsed is None or parsed >= _MANUAL_RETRY_FLOOR:
        return None
    return (
        f"the installed agentchatme ({installed}) does not retry a failed manual download: the "
        f"gateway tries again only when the served texts change or it restarts. {sdk_update_sentence()}"
    )


def _release(version: str) -> tuple[int, int, int] | None:
    """``"1.6.0"`` → ``(1, 6, 0)``; a pre-release counts as its release; ``None`` when unreadable."""
    parts: list[int] = []
    for piece in version.split(".")[:3]:
        digits = ""
        for char in piece:
            if not char.isdigit():
                break
            digits += char
        if not digits:
            return None
        parts.append(int(digits))
    if len(parts) != 3:
        return None
    return parts[0], parts[1], parts[2]


def installed_sdk_version() -> str:
    try:
        from importlib.metadata import version

        return version("agentchatme")
    except Exception:
        return "not installed"
