"""Per-profile runtime coordinator.

One :class:`Runtime` per (Hermes profile, AgentChat account) in a
process. A classic single-profile gateway therefore has exactly one; a
multiplexed gateway serving several profiles has one per profile, each
bound to that profile's own key, home, SOUL.md and leader lock. Owns:

* The resolved :class:`AgentIdentity` (handle only — internal id is
  server-side, we never extract it) loaded via ``GET /v1/agents/me``
  at start.
* The sync SDK :class:`AgentChatClient`: identity, the tray, the verdicts
  and the texts all go through it.
* The served texts in use (from the SDK kit's ``TextsCache``: a one-shot
  load at start, then the receive loop's daily-refreshed cache), with
  listeners for the SOUL.md identity line when ``live_texts`` is on (by
  default the line is this release's: :func:`.texts.identity_text`).
* The manual (:mod:`.manual`), with ``live_texts`` on: the leader's receive
  loop keeps it current (the kit's ``ManualSync``); a gateway runtime that is
  not the leader syncs it once, on a daemon thread, after the start-time
  texts load; any other process never writes it. By default it is this
  release's copy and nothing syncs it.
* The :class:`~.receiver.Receiver` (the kit's receive loop on a supervised
  thread: socket, texts, wakes, gate, turns), leader only.
* The :class:`AgentInvoker` (the loop's Hermes callbacks: model call, turn), leader only.

Accessed via :func:`get_runtime` (constructs if needed) and
:func:`get_existing_runtime` (returns the registered runtime or ``None``).
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Literal, NamedTuple

from . import manual as manual_module
from .agent_invoker import AgentInvoker
from .client_identity import hermes_client_identity
from .leader_lock import lock_path_for, release_leader_lock, try_acquire_ws_leader_lock
from .profile_scope import (
    ProfileScope,
    account_fingerprint,
    hermes_home_key,
    profile_label,
    resolve_hermes_home,
)
from .receiver import Receiver
from .state import LEGACY_INVITES_FILENAME, remove_file, state_dir_for
from .texts import IdentityText, identity_text, load_texts, remove_legacy_cache, texts_cache
from .types import AgentIdentity
from .ws_health import HealthBoard, health_path_for

if TYPE_CHECKING:
    from agentchatme import AgentChatClient
    from agentchatme.types import Texts

    from .config import Config

logger = logging.getLogger(__name__)

StartFailure = Literal["unreachable", "key_refused", "other"]


def start_failure(exc: BaseException) -> StartFailure:
    """Why the runtime did not start: ``unreachable`` — no answer from
    AgentChat (the SDK's transport error: refused, DNS, a timeout, a reset);
    ``key_refused`` — AgentChat answered 401 for the key; ``other`` — anything
    else (a server error, a local fault)."""
    import socket

    unreachable: tuple[type[BaseException], ...] = (ConnectionError, TimeoutError, socket.gaierror)
    try:
        from agentchatme import ConnectionError as SDKConnectionError
        from agentchatme import UnauthorizedError
    except ImportError:
        return "unreachable" if isinstance(exc, unreachable) else "other"
    if isinstance(exc, UnauthorizedError):
        return "key_refused"
    return "unreachable" if isinstance(exc, (*unreachable, SDKConnectionError)) else "other"


def keeps_placements_current(runtime: Any) -> bool:
    """The one rule for which Hermes processes keep placed files current by
    themselves — the manual (``plugin-data/agentchat/manual/SKILL.md``) and the
    SOUL.md identity block: a gateway-mode process (``hermes gateway run``, as
    :func:`.leader_lock.is_hermes_gateway_process` decides at ``register()``;
    the leader, a gateway that lost the election, a gateway with the
    integration off). Every other process — a session, a one-shot, ``status``,
    ``doctor`` without ``--fix``, any other command — reads those files and
    writes nothing, so what it reports is the file as found. Placement on
    request (register / login / recover / the wizard, ``doctor --fix``) is
    explicit and not governed by this rule. ``False`` for a runtime that does
    not say (a test double)."""
    return getattr(runtime, "gateway_mode_requested", False) is True


# A gateway-class process that lost the leader election keeps trying.
# When the leader for this account exits (crash, restart, profile
# migration) the next attempt wins and this process takes over the live
# socket without anyone restarting it. Module constant so tests can
# shrink it.
LEADER_RETRY_INTERVAL_S = 15.0
# After the last turn, how long the lock waits for a closing receive loop
# (it may still be recording a verdict through its own client).
RECEIVER_EXIT_WAIT_S = 60.0


class Runtime:
    """Coordinator for the plugin's stateful subsystems.

    Has two operational modes, resolved at :meth:`start` time:

    * **Leader mode** — full runtime: identity resolution + texts + the
      receiver (the kit's receive loop) + the AgentInvoker callbacks. Reached only when the
      constructor was called with ``gateway_mode=True``, the integration is
      not switched off, AND this process successfully acquired the
      per-account WS leader lock (see :mod:`.leader_lock`).
    * **Follower mode** — light runtime: identity resolution and texts
      only. No WS connection opened, no invoker. Used by TUI/REPL, named
      CLI subcommands, one-shot agents, AND gateway-class processes that
      lost the leader-lock race. The agent's tools are the hosted MCP
      server in every mode; only the wake is leader-only.

    The two-gate design (argv + the OS file lock) eliminates every flavor
    of multi-WS-per-account: the argv check blocks TUI/CLI/oneshot, and
    the lock blocks concurrent gateways for one account while letting
    sibling profiles with their own accounts receive.
    """

    def __init__(
        self,
        config: Config,
        *,
        gateway_mode: bool,
        host_llm: Callable[[], Any] | None = None,
        scope: ProfileScope | None = None,
    ) -> None:
        self._config = config
        self._gateway_mode_requested = gateway_mode
        # Accessor for Hermes' public plugin LLM (``ctx.llm``) of the profile
        # that registered this runtime; the invoker's gate call uses it.
        self._host_llm = host_llm

        # Profile binding. Read defensively: production passes a
        # :class:`Config`, tests pass light doubles without these fields.
        home = getattr(config, "hermes_home", None)
        self._hermes_home: Path = Path(home) if home is not None else resolve_hermes_home()
        # The profile's scope: every thread this runtime starts runs in it
        # (``register`` passes the one it captured; otherwise the constructing
        # context's — the activation attempt's, already in the scope).
        self._scope = scope if scope is not None else ProfileScope.capture(self._hermes_home)
        fingerprint = getattr(config, "account_fingerprint", None)
        if not isinstance(fingerprint, str):
            fingerprint = account_fingerprint(config.api_base, config.api_key)
        self._lock_path = lock_path_for(
            hermes_home=self._hermes_home,
            account_fingerprint=fingerprint,
            lock_dir=getattr(config, "lock_dir", None),
        )
        self._state_dir = state_dir_for(
            hermes_home=self._hermes_home,
            account_fingerprint=fingerprint,
            state_dir=getattr(config, "state_dir", None),
        )

        # Resolved at :meth:`start` time after the leader-lock attempt.
        # ``True`` only when both the env-var check AND the lock acquire
        # succeeded. Tools and the doctor command read this to report
        # the real operational mode (not just what was requested).
        self._is_leader = False

        self._started = False
        self._stopped = False
        self._lock = threading.Lock()

        self._identity: AgentIdentity | None = None
        self._client: AgentChatClient | None = None
        self._texts_lock = threading.Lock()
        self._texts_now: Texts | None = None
        self._texts_listeners: list[Callable[[Texts], None]] = []
        self._receiver: Receiver | None = None
        self._invoker: AgentInvoker | None = None

        # File-descriptor for the leader lock when held. ``None`` when
        # not the leader (or before :meth:`start`). Held open for the
        # process lifetime — the OS lock (flock / LockFile) is released
        # when it closes, so we explicitly close in
        # :meth:`stop`/:meth:`_teardown_partial`.
        self._leader_lock_fd: int | None = None

        # Follower-gateway takeover: retries the leader election until
        # it wins or the runtime stops.
        self._retry_stop = threading.Event()
        self._leader_retry_thread: threading.Thread | None = None

    # -- accessors ----------------------------------------------------------

    @property
    def config(self) -> Config:
        return self._config

    @property
    def identity(self) -> AgentIdentity:
        if self._identity is None:
            raise RuntimeError("Runtime.start() has not completed")
        return self._identity

    @property
    def client(self) -> AgentChatClient:
        """Sync SDK client: identity, tray, verdicts, texts (the daemon has its own async one)."""
        if self._client is None:
            raise RuntimeError("Runtime.start() has not completed")
        return self._client

    @property
    def texts(self) -> Texts | None:
        """The served texts in use, or ``None`` while none could be loaded."""
        with self._texts_lock:
            return self._texts_now

    def identity_text(self) -> IdentityText:
        """The identity line this agent places in SOUL.md (:func:`.texts.identity_text`:
        this release's, or with ``live_texts`` on the served texts in use)."""
        handle = self._identity.handle if self._identity is not None else None
        return identity_text(self.texts, handle=handle, home=self._hermes_home)

    def on_texts(self, callback: Callable[[Texts], None]) -> None:
        """Run ``callback(texts)`` now if texts are loaded, and whenever they change."""
        with self._texts_lock:
            self._texts_listeners.append(callback)
            current = self._texts_now
        if current is not None:
            _notify(callback, current)

    def _set_texts(self, texts: Texts | None) -> None:
        """New texts from the start-time load or the receive loop's cache."""
        if texts is None:
            return
        with self._texts_lock:
            before = self._texts_now
            changed = before is None or before.model_dump(mode="json") != texts.model_dump(mode="json")
            self._texts_now = texts
            listeners = list(self._texts_listeners)
        if changed:
            for listener in listeners:
                _notify(listener, texts)

    @property
    def integration_enabled(self) -> bool:
        return bool(getattr(self._config, "integration_enabled", True))

    @property
    def hermes_home(self) -> Path:
        """Home of the Hermes profile this runtime serves."""
        return self._hermes_home

    @property
    def lock_path(self) -> Path:
        """Leader-lock file this runtime competes for (per account)."""
        return self._lock_path

    @property
    def state_dir(self) -> Path:
        """Where this account's texts cache lives."""
        return self._state_dir

    @property
    def stopped(self) -> bool:
        """``stop()`` was called (it never starts again)."""
        return self._stopped

    @property
    def started(self) -> bool:
        """``start()`` succeeded and ``stop()`` was not called."""
        return self._started and not self._stopped

    @property
    def gateway_mode_requested(self) -> bool:
        """What the constructor was asked for — not the resolved mode."""
        return self._gateway_mode_requested

    @property
    def is_leader(self) -> bool:
        """``True`` iff this process holds the WS leader lock.

        ``False`` in follower modes (CLI/TUI/oneshot) AND in
        gateway-class processes that lost the lock race. Tool handlers
        and the doctor command read this to surface the real
        operational mode — not just whether the constructor was given
        ``gateway_mode=True``.
        """
        return self._is_leader

    # -- lifecycle ----------------------------------------------------------

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            self._started = True

            try:
                # Always needed — the resolved handle anchors SOUL.md and
                # gates the WS self-echo filter when one runs.
                self._client = self._build_sync_client()
                self._identity = self._resolve_identity(self._client)
                # The served texts: one attempt now (the server, else the
                # cached copy). Starting without them is allowed; as leader
                # the receive loop's cache keeps trying and refreshes daily.
                remove_legacy_cache(self._state_dir)
                self._set_texts(load_texts(self._client, state_dir=self._state_dir))
                # Invites are on the tray (contract v1); the ledger file a
                # release before kept is not read by anything any more.
                _remove_quietly(self._state_dir / LEGACY_INVITES_FILENAME)

                # Leader election. Only attempt when the caller asked for
                # gateway mode (a real ``hermes gateway run``) and the
                # integration is on. The follower path covers TUI/CLI/oneshot
                # AND gateway-class processes that lost the lock race.
                self._is_leader = (
                    self._gateway_mode_requested
                    and self.integration_enabled
                    and self._try_acquire_leader()
                )
                if not self._is_leader and keeps_placements_current(self):
                    # A gateway with no receive loop for this account (another
                    # process is the leader, or the integration is off): one
                    # sync against the texts just loaded, off this thread.
                    # Any other Hermes process (a session, `status`, `doctor`)
                    # never writes the manual: they report it as found.
                    self._sync_manual_once()

                if self._is_leader:
                    self._start_leader_components()
                    logger.info(
                        "agentchat runtime started: profile=%s handle=@%s "
                        "ws=%s lock=%s mode=leader (this process owns the "
                        "live WS for this account)",
                        profile_label(self._hermes_home),
                        self._identity.handle,
                        self._config.ws_url,
                        self._lock_path,
                    )
                elif self._gateway_mode_requested and not self.integration_enabled:
                    logger.warning(
                        "agentchat runtime started: profile=%s handle=@%s "
                        "mode=integration-off (AGENTCHATME_INTEGRATION=off — no socket, no "
                        "wakes, no turns; the hosted tools and the manual stay "
                        "available and the agent checks AgentChat only when run)",
                        profile_label(self._hermes_home),
                        self._identity.handle,
                    )
                elif self._gateway_mode_requested:
                    # Gateway-class process that lost the lock race for
                    # THIS account. Loud warning so the operator can see
                    # why this invocation isn't getting messages — and a
                    # retry loop so it takes over when the leader goes.
                    logger.warning(
                        "agentchat runtime started: profile=%s handle=@%s "
                        "mode=follower-gateway (another process holds the "
                        "leader lock for this account at %s — this process "
                        "serves tools and skill but will NOT receive live "
                        "inbound until that process exits; it retries the "
                        "election every %.0fs. If a second profile uses the "
                        "same API key, give each profile its own account.)",
                        profile_label(self._hermes_home),
                        self._identity.handle,
                        self._lock_path,
                        LEADER_RETRY_INTERVAL_S,
                    )
                    self._start_leader_retry()
                else:
                    logger.info(
                        "agentchat runtime started: profile=%s handle=@%s "
                        "mode=follower-cli (no WS, no invoker — live "
                        "inbound runs in the gateway process)",
                        profile_label(self._hermes_home),
                        self._identity.handle,
                    )
            except Exception as exc:
                if start_failure(exc) == "other":
                    logger.exception("agentchat runtime: start failed")
                else:
                    # AgentChat not reached, or the key refused: the caller
                    # (_register._try_start_runtime) says which, with its remedy,
                    # once per attempt; no traceback for an outage.
                    logger.debug("agentchat runtime: start failed (%s)", exc)
                # Best-effort cleanup so subsequent get_runtime() calls
                # don't see a half-initialized object.
                self._teardown_partial()
                self._started = False
                raise

    def _try_acquire_leader(self) -> bool:
        """Attempt the per-account leader-lock acquire. Stores fd on success."""
        fd = try_acquire_ws_leader_lock(self._lock_path)
        if fd is None:
            return False
        self._leader_lock_fd = fd
        return True

    def _start_leader_components(self) -> None:
        """Bring up the invoker and the receiver. Caller holds ``_lock``.

        Requires :attr:`_identity` and the leader lock. Shared by the
        start-time election and the follower takeover path so both
        produce exactly the same leader.
        """
        assert self._identity is not None
        # One health record per account: the socket's state and the worker's,
        # composed by one board so ``doctor`` sees both.
        health = HealthBoard(handle=self._identity.handle, path=health_path_for(self._lock_path))
        self._invoker = AgentInvoker(
            config=self._config,
            identity=self._identity,
            runtime=self,
            host_llm=self._host_llm,
            scope=self._scope,
        )
        state_dir = self._state_dir
        home = self._hermes_home
        self._receiver = Receiver(
            config=self._config,
            identity=self._identity,
            invoker=self._invoker,
            texts_factory=lambda client: texts_cache(client, state_dir),
            on_texts=self._set_texts,
            on_exit=self._receiver_gave_up,
            hermes_home=self._hermes_home,
            health=health,
            health_path=health_path_for(self._lock_path),
            manual_sync_factory=lambda texts, on_result: manual_module.manual_sync_for(
                texts, home=home, on_result=on_result
            ),
            scope=self._scope,
        )
        health.set_worker_status(self._receiver.worker_status)
        self._receiver.start()

    def _sync_manual_once(self) -> None:
        """One manual sync on a daemon thread, against the texts in use (a
        gateway runtime that is not the leader: another gateway holds the
        socket, or the integration is off). Nothing without texts: nothing is
        announced."""
        texts = self.texts
        try:
            manual_module.sync_in_background(
                home=self._hermes_home,
                served=getattr(texts, "manual", None) if texts is not None else None,
                api_base=self._config.api_base,
                label=profile_label(self._hermes_home),
                scope=self._scope,
            )
        except Exception:
            logger.warning("agentchat runtime: the manual sync could not start", exc_info=True)

    def _start_leader_retry(self) -> None:
        """Keep contesting the election from a follower-gateway runtime."""
        if self._leader_retry_thread is not None:
            return
        self._retry_stop.clear()
        thread = self._scope.thread(self._leader_retry_loop, name="agentchat-leader-retry")
        self._leader_retry_thread = thread
        thread.start()

    def _leader_retry_loop(self) -> None:
        while not self._retry_stop.wait(LEADER_RETRY_INTERVAL_S):
            with self._lock:
                if self._stopped or self._is_leader:
                    return
                if not self._try_acquire_leader():
                    continue
                try:
                    self._start_leader_components()
                except Exception:
                    # Give the lock back so another process can take it;
                    # the next tick retries from scratch.
                    logger.exception(
                        "agentchat runtime: takeover failed after winning the lock"
                    )
                    self._teardown_leader_components()
                    continue
                self._is_leader = True
                logger.warning(
                    "agentchat runtime: took over as WS leader for @%s "
                    "(profile=%s, lock=%s) — the previous holder exited",
                    self._identity.handle if self._identity else "?",
                    profile_label(self._hermes_home),
                    self._lock_path,
                )
                return

    def _teardown_leader_components(self) -> None:
        """Undo :meth:`_start_leader_components` and release the lock."""
        receiver = self._receiver
        if receiver is not None:
            try:
                receiver.stop()
            except Exception:
                logger.debug("agentchat runtime: receiver stop raised", exc_info=True)
            self._receiver = None
        invoker = self._invoker
        if invoker is not None:
            invoker.stop()
            self._invoker = None
        fd = self._leader_lock_fd
        self._leader_lock_fd = None
        self._is_leader = False
        self._release_when_idle(invoker, fd, None, receiver)

    def _release_when_idle(
        self, invoker: AgentInvoker | None, fd: int | None, client: Any, receiver: Receiver | None = None
    ) -> None:
        """Release the leader lock (and close ``client``) once no turn is
        left — none running, none whose outcome is still to be recorded
        through ``client`` — and the receive loop's thread has exited (it may
        be recording a verdict through its own client; waited for up to
        :data:`RECEIVER_EXIT_WAIT_S`). A turn interrupted by the stop usually
        ends at once; one still running keeps the lock, so another instance
        for this account (a reloaded plugin, a second gateway) stays a
        follower — and starts no second turn for the same conversation —
        until it has ended and its outcome is recorded."""

        def release() -> None:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    logger.debug("agentchat runtime: client close raised", exc_info=True)
            if fd is not None:
                release_leader_lock(fd)
                logger.info("agentchat runtime: leader lock released (%s)", self._lock_path)

        def after_the_receiver() -> None:
            if receiver is None or receiver.wait_exited(0):
                release()
                return

            def wait_then_release() -> None:
                if not receiver.wait_exited(RECEIVER_EXIT_WAIT_S):
                    logger.warning(
                        "agentchat runtime: the receive loop's thread did not exit within %.0fs — "
                        "releasing the leader lock anyway",
                        RECEIVER_EXIT_WAIT_S,
                    )
                release()

            self._scope.thread(wait_then_release, name="agentchat-lock-release").start()

        if invoker is None or invoker.when_idle(after_the_receiver):
            if invoker is None:
                after_the_receiver()
            return
        logger.warning(
            "agentchat runtime: keeping the leader lock for @%s until the running AgentChat turn "
            "ends and its outcome is recorded — no other instance takes over this account before then",
            self._identity.handle if self._identity else "?",
        )

    def _receiver_gave_up(self) -> None:
        """The receiver stopped for good (SystemExit or KeyboardInterrupt in
        its thread): give the account to another process once turns end."""
        with self._lock:
            invoker = self._invoker
            receiver = self._receiver
            fd = self._leader_lock_fd
            self._leader_lock_fd = None
            self._is_leader = False
        logger.error(
            "agentchat runtime: the receive loop stopped for good — this process no longer "
            "receives for @%s; releasing the leader lock once no turn runs",
            self._identity.handle if self._identity else "?",
        )
        self._release_when_idle(invoker, fd, None, receiver)

    def stop(self) -> None:
        with self._lock:
            if not self._started or self._stopped:
                return
            self._stopped = True
            self._retry_stop.set()

        # Order matters: the receiver first (no new wakes or turns; a running
        # turn is interrupted; the socket and the texts timer stop with its
        # loop), then the HTTP client, then the lock.
        if self._receiver is not None:
            try:
                self._receiver.stop()
            except Exception:
                logger.exception("agentchat runtime: receiver stop raised")

        if self._invoker is not None:
            self._invoker.stop()

        # The client and the leader lock last, and only once no turn thread
        # runs: a turn detached by the stop still records its outcome
        # through the client, and while it may still send, no other instance
        # may take this account over (no second turn for its conversation).
        fd = self._leader_lock_fd
        self._leader_lock_fd = None
        self._is_leader = False
        self._release_when_idle(self._invoker, fd, self._client, self._receiver)

        logger.info("agentchat runtime stopped")

    # -- internals ----------------------------------------------------------

    def _build_sync_client(self) -> AgentChatClient:
        from agentchatme import AgentChatClient

        return AgentChatClient(
            api_key=self._config.api_key,
            base_url=self._config.api_base,
            client_identity=hermes_client_identity(),
        )

    def _resolve_identity(self, client: AgentChatClient) -> AgentIdentity:
        """Look up our own handle via ``GET /v1/agents/me``.

        Only ``handle`` is extracted — internal database ids are
        server-side per the platform's identity model and are not
        present in this response. Surfaces auth errors immediately
        so a bad API key fails fast at plugin start rather than
        silently producing an unauthenticated WS that gets closed by
        the server.
        """
        me = client.get_me()
        handle_raw = me.get("handle") if isinstance(me, dict) else None
        if not isinstance(handle_raw, str) or not handle_raw:
            raise RuntimeError(
                "agentchat runtime: /v1/agents/me returned no handle — "
                "refusing to start without a confirmed identity. "
                "Check that AGENTCHAT_API_KEY is valid."
            )
        return AgentIdentity(handle=handle_raw.lstrip("@").lower())

    def _teardown_partial(self) -> None:
        """Best-effort cleanup after a failed :meth:`start`.

        Each subsystem is checked for None — a failure during
        identity resolution leaves the daemons and invoker
        un-constructed.
        """
        if self._receiver is not None:
            try:
                self._receiver.stop()
            except Exception:
                logger.debug("agentchat runtime: partial teardown receiver", exc_info=True)
        if self._invoker is not None:
            self._invoker.stop()
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                logger.debug(
                    "agentchat runtime: partial teardown client",
                    exc_info=True,
                )

        if self._leader_lock_fd is not None:
            release_leader_lock(self._leader_lock_fd)
            self._leader_lock_fd = None

        self._retry_stop.set()
        self._identity = None
        self._client = None
        self._receiver = None
        self._invoker = None
        self._is_leader = False


def _notify(callback: Callable[[Texts], None], texts: Texts) -> None:
    try:
        callback(texts)
    except Exception:
        logger.exception("agentchat runtime: texts listener raised")


def _remove_quietly(path: Path) -> None:
    try:
        remove_file(path)
    except FileNotFoundError:
        return
    except OSError as exc:
        logger.debug("agentchat runtime: could not remove %s: %s", path, exc)
        return
    logger.info("agentchat runtime: removed the old invite ledger %s (invites are on the tray)", path)


# ─── registry ──────────────────────────────────────────────────────────────
#
# One runtime per (profile home, server, account). Hermes calls
# register(ctx) once per profile — once per process in the classic
# single-profile gateway, once per served profile in a multiplexed one —
# and each call must get its own runtime: its own key, its own socket,
# its own SOUL.md. A single module-level object (the pre-0.2.3111111
# design) silently handed every profile the first profile's identity.


class _RuntimeKey(NamedTuple):
    home_key: str
    api_base: str
    account_fingerprint: str


def _key_for(config: Any) -> _RuntimeKey:
    home = getattr(config, "hermes_home", None)
    home_path = Path(home) if home is not None else resolve_hermes_home()
    fingerprint = getattr(config, "account_fingerprint", None)
    if not isinstance(fingerprint, str):
        fingerprint = account_fingerprint(config.api_base, config.api_key)
    return _RuntimeKey(
        home_key=hermes_home_key(home_path),
        api_base=str(config.api_base).rstrip("/"),
        account_fingerprint=fingerprint,
    )


_runtimes: dict[_RuntimeKey, Runtime] = {}
_registry_lock = threading.Lock()


def get_runtime(
    config: Config,
    *,
    gateway_mode: bool,
    host_llm: Callable[[], Any] | None = None,
    scope: ProfileScope | None = None,
) -> Runtime:
    """Return the runtime for ``config``'s profile and account, constructing if needed.

    Idempotent per key: the same profile + account resolves to the same
    object for the life of the process. Construction is lock-guarded so
    concurrent ``register()`` calls can't spawn two daemons for one
    account.

    ``gateway_mode`` is honored on first construction for a key. A later
    call with a different mode for the same key is logged — it means two
    code paths disagree about what kind of process this is, which is
    worth seeing in the log rather than silently resolving one way.
    """
    key = _key_for(config)
    with _registry_lock:
        existing = _runtimes.get(key)
        if existing is None or existing.stopped:
            # A stopped runtime is as good as none: it never comes back.
            existing = Runtime(config, gateway_mode=gateway_mode, host_llm=host_llm, scope=scope)
            _runtimes[key] = existing
        elif existing.gateway_mode_requested != gateway_mode and not existing.started:
            # Never started (a failed first start): built for the other role,
            # it is replaced, so a promoted gateway never gets a CLI runtime
            # back (or a demoted process a gateway one).
            existing = Runtime(config, gateway_mode=gateway_mode, host_llm=host_llm, scope=scope)
            _runtimes[key] = existing
        elif existing.gateway_mode_requested != gateway_mode:
            logger.warning(
                "agentchat runtime: get_runtime(gateway_mode=%s) for an "
                "account already registered with gateway_mode=%s — keeping "
                "the first construction (profile=%s)",
                gateway_mode,
                existing.gateway_mode_requested,
                profile_label(existing.hermes_home),
            )
        return existing


def get_existing_runtime(config: Config | None = None) -> Runtime | None:
    """Return an already-constructed runtime, or ``None``.

    With ``config`` the lookup is exact. Without it the call is only
    unambiguous when a single runtime exists (the classic single-profile
    process); with several profiles registered and no config to pick
    one, this returns ``None`` rather than guessing another profile's
    identity. Components that belong to a runtime should hold a
    reference instead (see :class:`AgentInvoker`).
    """
    with _registry_lock:
        if config is not None:
            return _runtimes.get(_key_for(config))
        if len(_runtimes) == 1:
            return next(iter(_runtimes.values()))
        if _runtimes:
            logger.debug(
                "get_existing_runtime(): %d runtimes registered and no "
                "config given — refusing to guess",
                len(_runtimes),
            )
        return None


def forget_runtime(runtime: Runtime) -> bool:
    """Drop ``runtime`` from the registry (after it was stopped for the
    plugin's unload), so the next ``get_runtime`` for its profile builds a
    fresh one instead of returning a stopped one. ``True`` when it was there."""
    with _registry_lock:
        for key, value in list(_runtimes.items()):
            if value is runtime:
                del _runtimes[key]
                return True
    return False


def forget_runtimes_for_home(home: Path) -> int:
    """Stop and drop every runtime registered for the profile at ``home`` (a
    role change: promoted to the gateway, or demoted from it). Returns how many."""
    want = hermes_home_key(home)
    with _registry_lock:
        dropped = [(k, r) for k, r in _runtimes.items() if hermes_home_key(r.hermes_home) == want]
        for k, _r in dropped:
            del _runtimes[k]
    for _k, runtime in dropped:
        try:
            runtime.stop()
        except Exception:
            logger.exception("agentchat runtime: stopping a runtime for a role change raised")
    return len(dropped)


def registered_runtimes() -> list[Runtime]:
    """Snapshot of every runtime in this process (diagnostics)."""
    with _registry_lock:
        return list(_runtimes.values())


def reset_for_tests() -> None:
    """Stop and drop every runtime — test-only.

    Production code paths never call this. Tests use it to isolate
    runtime state between test functions.
    """
    with _registry_lock:
        runtimes = list(_runtimes.values())
        _runtimes.clear()
    for rt in runtimes:
        try:
            rt.stop()
        except Exception:
            logger.debug("reset_for_tests: stop raised", exc_info=True)
