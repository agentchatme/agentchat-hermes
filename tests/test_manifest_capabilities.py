"""The capabilities both plugin.yaml files declare are what ``register()`` registers.

Hermes' ``hermes plugins validate`` (the plugin catalog's pinned-source check)
runs ``register()`` against a recording context and fails a plugin that
registers a hook, tool or middleware its manifest's ``provides_hooks``,
``provides_tools`` or ``provides_middleware`` does not list: 0.9.0 added the
``pre_llm_call`` reminder without declaring it, and the catalog refused the
release. Here ``register()`` runs against a recording context in each kind of
process it loads in (a gateway or not; with the SDK's kit or without; no key,
so it stops before any runtime, as in Hermes' probe), and the names it
registers must be exactly the ones declared: an undeclared one fails as in
Hermes, and a declared one nothing registers fails too, so the list cannot go
stale. tests/test_hermes_contract.py checks that Hermes reads these lists as
:func:`declared` does.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

_REPO = Path(__file__).resolve().parents[1]
MANIFESTS = ("plugin.yaml", "agentchatme_hermes/plugin.yaml")
# The ctx method each manifest list answers for, as Hermes' probe records them.
KINDS = {
    "provides_hooks": "register_hook",
    "provides_tools": "register_tool",
    "provides_middleware": "register_middleware",
}


def declared(manifest: str, key: str) -> list[str]:
    """A top-level list in ``manifest`` (block ``- item`` lines or ``[a, b]``), or ``[]``."""
    lines = manifest.splitlines()
    for index, line in enumerate(lines):
        found = re.match(rf"^{re.escape(key)}:[ \t]*(.*?)[ \t]*$", line)
        if not found:
            continue
        rest = found.group(1)
        if rest.startswith("["):
            return [item.strip().strip("'\"") for item in rest.strip("[]").split(",") if item.strip()]
        items = []
        for following in lines[index + 1 :]:
            item = re.match(r"^[ \t]+-[ \t]+(\S+)[ \t]*$", following)
            if not item:
                break
            items.append(item.group(1).strip("'\""))
        return items
    return []


def _names(method: MagicMock) -> set[str]:
    """The name each call of a recorded ``ctx.register_*`` method registered."""
    names = set()
    for call in method.call_args_list:
        name = call.args[0] if call.args else next(
            (call.kwargs[k] for k in ("name", "hook_name", "tool_name") if k in call.kwargs), None
        )
        assert isinstance(name, str), f"{call} names nothing this test can read"
        names.add(name)
    return names


def _registered(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, set[str]]:
    """Every hook, tool and middleware ``register()`` registers, across the processes it loads in."""
    from agentchatme_hermes import _register

    found: dict[str, set[str]] = {key: set() for key in KINDS}
    for gateway in (False, True):
        for kit in (True, False):
            with monkeypatch.context() as patch:
                home = tmp_path / f"gateway-{gateway}-kit-{kit}" / ".hermes"
                patch.setattr(_register, "resolve_hermes_home", lambda home=home: home)
                patch.setattr(_register, "_is_gateway_context", lambda ctx, gateway=gateway: gateway)
                watcher = MagicMock()
                watcher.return_value.attempt.return_value = "unconfigured"
                patch.setattr(_register, "ActivationWatcher", watcher)
                if not kit:
                    patch.setitem(sys.modules, "agentchatme.integration", None)
                ctx = MagicMock()
                ctx.get_config.side_effect = lambda key, default=None: default
                _register.register(ctx)
                for key, method in KINDS.items():
                    found[key] |= _names(getattr(ctx, method))
    return found


def test_both_manifests_declare_the_same_capabilities() -> None:
    lists = {
        relative: {key: declared((_REPO / relative).read_text(encoding="utf-8"), key) for key in KINDS}
        for relative in MANIFESTS
    }
    assert lists[MANIFESTS[0]] == lists[MANIFESTS[1]]


def test_register_registers_exactly_what_the_manifest_declares(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    manifest = (_REPO / "plugin.yaml").read_text(encoding="utf-8")
    registered = _registered(monkeypatch, tmp_path)
    for key in KINDS:
        assert set(declared(manifest, key)) == registered[key], (
            f"plugin.yaml {key} must name exactly what register() registers "
            "(hermes plugins validate fails an undeclared one)"
        )
    assert "pre_llm_call" in registered["provides_hooks"], "the reminder registers its hook"


@pytest.mark.parametrize(
    ("text", "items"),
    [
        ("provides_hooks:\n  - pre_llm_call\n  - post_tool_call\nnext: 1\n", ["pre_llm_call", "post_tool_call"]),
        ("provides_hooks: [pre_llm_call, 'post_tool_call']\n", ["pre_llm_call", "post_tool_call"]),
        ("provides_hooks: []\n", []),
        ("name: x\n", []),
    ],
)
def test_declared_reads_both_list_forms(text: str, items: list[str]) -> None:
    assert declared(text, "provides_hooks") == items
