"""The plugin never signals, starts or restarts the gateway (Nous review of 0.9.3, ask R2).

Wherever a restart is needed it tells the person, in their surface's words (restart_words).
Checked on the package's own source: no signal is sent, no process is killed, and no
`hermes gateway` lifecycle command is run.
"""
from __future__ import annotations

import ast
from pathlib import Path

import agentchatme_hermes

_PACKAGE = Path(agentchatme_hermes.__file__).parent


def _sources() -> list[tuple[Path, ast.AST]]:
    return [(path, ast.parse(path.read_text(encoding="utf-8"))) for path in sorted(_PACKAGE.rglob("*.py"))]


def test_no_signal_is_sent_and_no_process_killed() -> None:
    """``os.kill(pid, 0)`` (a liveness probe that sends nothing) is the only kill call."""
    offenders = []
    for path, tree in _sources():
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in ("SIGUSR1", "SIGTERM", "SIGHUP", "SIGKILL", "killpg"):
                offenders.append(f"{path.name}:{node.lineno} .{node.attr}")
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "kill":
                probe = len(node.args) == 2 and isinstance(node.args[1], ast.Constant) and node.args[1].value == 0
                if not probe:
                    offenders.append(f"{path.name}:{node.lineno} kill")
    assert offenders == []


def test_no_gateway_lifecycle_command_is_run() -> None:
    """Strings naming a lifecycle command appear only in words said to a person, never in a
    command line the plugin builds (a list of argv items)."""
    offenders = []
    for path, tree in _sources():
        for node in ast.walk(tree):
            if isinstance(node, ast.List):
                items = [elt.value for elt in node.elts if isinstance(elt, ast.Constant) and isinstance(elt.value, str)]
                if "gateway" in items and {"restart", "ensure", "start", "stop", "run"} & set(items):
                    offenders.append(f"{path.name}:{node.lineno} {items}")
    assert offenders == []
    assert not (_PACKAGE / "gateway_restart.py").exists() and not (_PACKAGE / "restart_helper.py").exists()
