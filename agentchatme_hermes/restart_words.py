"""How a person restarts the gateway, in the words of the surface they use.

A Desktop user never switches to a terminal, and a terminal user never
switches to Desktop, so a restart we ask of a person is said the way their
own surface does it:

* Hermes Desktop: the command menu's "Restart gateway" (Cmd+K; Ctrl+K on
  Windows and Linux). Desktop's label (``apps/desktop/src/i18n/en.ts``
  ``restartGateway``) runs ``hermes --profile <p> gateway restart``
  (``apps/desktop/electron/main.ts`` ``restartLocalGatewayOwner``).
* a terminal chat (``cli``, ``tui``): ``hermes gateway restart``
  (``hermes -p NAME gateway restart`` for a named profile).
* a messaging chat (Telegram, Discord, …): ``/restart``, Hermes' gateway
  command (``hermes_cli/commands.py`` ``CommandDef("restart")``, v0.23.2 to
  ``main``).

The surface is a fact Hermes gives, never a guess: in a chat, the calling
session's surface (``ctx.session_surface()``, public since v0.23.2:
``hermes_cli/plugin_session.py`` ``session_surface``), the ``platform`` a
``pre_llm_call`` hook is passed, or the ``platform`` of the session info a
prompt section is rendered with (``agent/system_prompt.py``
``_plugin_session_info``). Everywhere else — log lines, ``doctor``, the
output of a command an agent runs, the after-install note — nothing says
which surface the person uses: one gateway per host serves Desktop and
terminal chats alike (Desktop attaches with ``hermes gateway ensure``), so
both the Desktop and the terminal ways are named.

A chat's command reply is rendered in the profile's scope
(:class:`.profile_scope.ProfileScope`), not the caller's context, so the
surface is carried in explicitly: :func:`in_surface` binds it around one call.
"""
from __future__ import annotations

import contextvars
from typing import TYPE_CHECKING, Callable, Literal, TypeVar

if TYPE_CHECKING:
    from pathlib import Path

T = TypeVar("T")

Kind = Literal["desktop", "terminal", "messaging", "unknown"]

TERMINAL_SURFACES = frozenset({"cli", "tui"})
# The chat platforms of Hermes' gateway (gateway/config.py ``Platform``) and the
# person-chat platform plugins, where Hermes' ``/restart`` command runs.
MESSAGING_PLATFORMS = frozenset({
    "telegram", "discord", "whatsapp", "whatsapp_cloud", "slack", "signal", "mattermost", "matrix",
    "email", "sms", "dingtalk", "feishu", "wecom", "weixin", "bluebubbles", "qqbot",
    "google_chat", "irc", "line", "simplex", "teams", "photon", "yuanbao", "ntfy",
})

DESKTOP_HOW = 'choose "Restart gateway" in Hermes Desktop (Cmd+K; Ctrl+K on Windows and Linux)'
MESSAGING_HOW = "send /restart in this chat"

_surface: contextvars.ContextVar[str | None] = contextvars.ContextVar("agentchat_restart_surface", default=None)


def kind_of(surface: str | None) -> Kind:
    """Which way to restart, from the surface Hermes named; ``unknown`` for
    anything else (``acp``, ``local``, the API server, a new platform)."""
    name = (surface or "").strip().lower()
    if name == "desktop":
        return "desktop"
    if name in TERMINAL_SURFACES:
        return "terminal"
    if name in MESSAGING_PLATFORMS:
        return "messaging"
    return "unknown"


def command(home: Path | None = None) -> str:
    """The restart that reloads this profile's plugins. Under Hermes' default
    multiplexing one host gateway serves every profile, and ``hermes -p NAME
    gateway restart`` only unserves and re-serves the profile (no plugin
    reload: ``hermes_cli/gateway_profile_lifecycle.py``), so it is ``hermes
    gateway restart`` — the host's, the default profile's, spelled ``hermes -p default gateway
    restart`` so a sticky ``active_profile`` cannot turn it into another profile's. Only a profile that opted out of the host
    (``gateway.standalone: true``, Hermes' ``profile_is_standalone``) runs its
    own gateway: ``hermes -p NAME gateway restart``. ``home`` defaults to the
    profile the caller runs for (Hermes' ``get_hermes_home``)."""
    from .profile_scope import profile_label, resolve_hermes_home

    try:
        where = home if home is not None else resolve_hermes_home()
        label = profile_label(where)
    except Exception:
        return "hermes -p default gateway restart"
    if label == "default" or not _standalone(where):
        return "hermes -p default gateway restart"  # the host's, named: a sticky active profile is ignored
    return f"hermes -p {label} gateway restart"


def _standalone(home: Path) -> bool:
    """Hermes' own answer (``hermes_cli.profiles.profile_is_standalone``); a Hermes
    without it serves every profile from the host gateway."""
    try:
        from hermes_cli.profiles import profile_is_standalone
    except Exception:
        return False
    try:
        return bool(profile_is_standalone(home))
    except Exception:
        return False


def how(surface: str | None = None, *, home: Path | None = None) -> str:
    """How the person restarts the gateway, for their surface: ``surface``
    when given, else the one :func:`in_surface` bound, else both ways."""
    kind = kind_of(surface if surface is not None else _surface.get())
    cmd = command(home)
    if kind == "desktop":
        return DESKTOP_HOW
    if kind == "terminal":
        return f"run `{cmd}`"
    if kind == "messaging":
        return MESSAGING_HOW
    return f"{DESKTOP_HOW}, or run `{cmd}` in a terminal"


def in_surface(surface: str | None, fn: Callable[..., T], /, *args: object, **kwargs: object) -> T:
    """Call ``fn`` with ``surface`` bound for :func:`how`."""
    token = _surface.set(surface)
    try:
        return fn(*args, **kwargs)
    finally:
        _surface.reset(token)


def session_surface(ctx: object) -> str | None:
    """``ctx.session_surface()`` where Hermes has it; ``None`` when unknown."""
    read = getattr(ctx, "session_surface", None)
    if not callable(read):
        return None
    try:
        value = read()
    except Exception:
        return None
    return value if isinstance(value, str) and value else None
