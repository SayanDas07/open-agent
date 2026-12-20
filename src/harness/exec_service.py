"""Run one agent node outside a workflow (``openagent exec``).

It creates a run, a named session and a node run, streams the agent's events to
the event log and to the caller (see :func:`run_turn`), and checkpoints the
agent's session ID so the conversation can be continued later. Workflows reuse
the same pieces per node.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from src.adapters.base import (
    AdapterRegistry,
    AgentAdapter,
    AgentEvent,
    AuthLoggedOut,
    AuthUnknown,
    Confirm,
    PermissionLevel,
    SessionOptions,
    Usage,
)
from src.config.settings import HarnessSettings, parse_settings
from src.discovery.service import AgentStatus, DiscoveryService
from src.harness.agent_turn import TurnOutcome, run_turn
from src.harness.run_folder import RunFolder, new_run_id
from src.store.runs import FinalStatus
from src.store.store import Store
from src.utils.clock import utc_now
from src.utils.errors import UserError, unknown_agent

NODE_ID = "main"
"""The node id a single-node run records."""

SESSION_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

EventCallback = Callable[[AgentEvent], None]
WarningCallback = Callable[[str], None]


@dataclass(frozen=True, slots=True)
class SessionRef:
    """Points at a session of an earlier run: ``<run-id>[:<name>]``."""

    run_id: str
    name: str

    @classmethod
    def parse(cls, text: str, default_name: str) -> SessionRef:
        """Parse ``run-id`` or ``run-id:name``.

        Raises
        ------
        UserError
            If the text is malformed.
        """
        run_id, _, name = text.partition(":")
        name = name or default_name
        if not run_id or not SESSION_NAME_PATTERN.fullmatch(name):
            raise UserError(f'invalid session reference "{text}" (expected <run-id>[:<name>])')
        return cls(run_id, name)


@dataclass(frozen=True, slots=True)
class ExecRequest:
    """What to run.

    Attributes
    ----------
    effort
        One of the agent's own effort levels (see ``openagent models <agent>``).
    continue_session
        Continue this earlier session instead of starting a new one.
    timeout
        Seconds before the agent is stopped.
    """

    agent: str
    prompt: str
    cwd: Path
    permissions: PermissionLevel
    timeout: float
    session_name: str
    model: str | None = None
    effort: str | None = None
    continue_session: SessionRef | None = None


@dataclass(frozen=True, slots=True)
class ExecResult:
    """How a single-node run ended."""

    run_id: str
    status: FinalStatus
    session_name: str
    agent_session_id: str | None
    output: str | None
    error: str | None
    usage: Usage | None
    run_dir: Path


async def ready_agent(
    discovery: DiscoveryService, adapter: AgentAdapter, warn: WarningCallback | None
) -> AgentStatus:
    """Return the agent's status, refusing agents that are missing or logged out.

    Raises
    ------
    UserError
        If the agent is not installed or not logged in.
    """
    status = await discovery.get(adapter.id)
    if status is None or not status.ready:
        # The cache may be stale (installed or logged in since); look again.
        status = await discovery.get(adapter.id, refresh=True)
    if status is None or not status.installed:
        raise UserError(f"{adapter.display_name} is not installed (looked for it on PATH)")
    if isinstance(status.auth, AuthLoggedOut):
        raise UserError(f"{status.display_name} is not logged in; run: {status.login_hint}")
    if isinstance(status.auth, AuthUnknown) and warn:
        warn(f"{status.display_name}: login not confirmed ({status.auth.reason})")
    return status


def check_model_and_effort(
    status: AgentStatus, model: str | None, effort: str | None, warn: WarningCallback | None
) -> None:
    """Refuse a model or effort level the agent does not offer.

    Raises
    ------
    UserError
        With the valid choices listed.
    """
    if model is not None and not status.accepts_model(model):
        models = ", ".join(m.id for m in status.models)
        raise UserError(
            f'{status.display_name} has no model "{model}". Known: {models}. '
            f"Add new models under [[agents.{status.id}.models]] in config.toml."
        )
    if model is not None and not status.models and warn:
        warn(f"{status.display_name} cannot list its models; passing {model!r} unchecked")
    if effort is not None:
        allowed = status.efforts_for(model)
        if not allowed:
            raise UserError(f"{status.display_name} has no effort setting")
        if effort not in allowed:
            target = f'model "{model}"' if model else status.display_name
            raise UserError(
                f'effort "{effort}" is not supported by {target}; '
                f"choose one of: {', '.join(allowed)}"
            )


class ExecService:
    """Runs single agent nodes."""

    def __init__(
        self,
        registry: AdapterRegistry,
        discovery: DiscoveryService,
        store: Store,
        runs_dir: Path,
        new_id: Callable[[], str] = new_run_id,
        harness: HarnessSettings | None = None,
    ) -> None:
        self._registry = registry
        self._discovery = discovery
        self._store = store
        self._runs_dir = runs_dir
        self._new_id = new_id
        self._harness = harness or parse_settings("", "defaults").harness

    async def preflight(
        self, request: ExecRequest, warn: WarningCallback | None = None
    ) -> tuple[AgentAdapter, str | None]:
        """Check everything that can be checked before anything runs.

        Returns
        -------
        tuple
            The adapter, and the agent session ID to continue (if any).

        Raises
        ------
        UserError
            If the agent, model, effort, directory or session is not usable.
        """
        adapter = self._registry.get(request.agent)
        if adapter is None:
            raise unknown_agent(request.agent, list(self._registry))
        if not request.prompt.strip():
            raise UserError("the prompt is empty")
        if not SESSION_NAME_PATTERN.fullmatch(request.session_name):
            raise UserError(
                f'invalid session name "{request.session_name}" '
                "(letters, digits, _ and -, up to 64 characters)"
            )
        if not request.cwd.is_dir():
            raise UserError(f"working directory does not exist: {request.cwd}")

        status = await ready_agent(self._discovery, adapter, warn)
        check_model_and_effort(status, request.model, request.effort, warn)
        return adapter, self._resolve_continued_session(request)

    def _resolve_continued_session(self, request: ExecRequest) -> str | None:
        ref = request.continue_session
        if ref is None:
            return None
        if self._store.runs.get(ref.run_id) is None:
            raise UserError(f'no run "{ref.run_id}"')
        session = self._store.sessions.find(ref.run_id, ref.name)
        if session is None:
            names = ", ".join(s.name for s in self._store.sessions.list_by_run(ref.run_id))
            raise UserError(f'run {ref.run_id} has no session "{ref.name}" (sessions: {names})')
        if self._harness.memory == "openagent":
            # openagent carries the history itself: any agent can continue it.
            return None
        if session.agent != request.agent:
            raise UserError(
                f"session {ref.run_id}:{ref.name} belongs to {session.agent}, not {request.agent}"
            )
        if not session.agent_session_id:
            raise UserError(f"session {ref.run_id}:{ref.name} never started, so it cannot continue")
        return session.agent_session_id

    async def execute(
        self,
        request: ExecRequest,
        *,
        on_event: EventCallback | None = None,
        confirm: Confirm | None = None,
        warn: WarningCallback | None = None,
        stop: asyncio.Event | None = None,
    ) -> ExecResult:
        """Run the node to completion.

        Parameters
        ----------
        request
            What to run.
        on_event
            Receives every agent event as it arrives.
        warn
            Receives non-fatal warnings.
        stop
            Setting this event cancels the agent cleanly.

        Raises
        ------
        UserError
            From :meth:`preflight`, before any run is created.
        """
        adapter, continue_id = await self.preflight(request, warn)
        run_id = self._new_id()
        options = SessionOptions(
            cwd=request.cwd,
            permissions=request.permissions,
            model=request.model,
            effort=request.effort,
            label=f"openagent {run_id} {request.session_name}",
            confirm=confirm,
            confirm_kinds=self._harness.confirm.kinds(request.permissions),
            tool_capture_chars=self._harness.capture_chars,
        )
        try:
            handle = (
                await adapter.resume(continue_id, options)
                if continue_id
                else await adapter.start_session(options)
            )
        except ValueError as error:
            raise UserError(str(error)) from error
        folder = RunFolder.create(self._runs_dir, run_id)

        session_id = str(uuid.uuid4())
        now = utc_now()
        with self._store.transaction():
            self._store.runs.create(run_id, _run_input(request), str(request.cwd), now)
            self._store.sessions.create(
                session_id, run_id, request.session_name, adapter.id, handle.agent_session_id, now
            )
            if ref := request.continue_session:
                previous = self._store.sessions.find(ref.run_id, ref.name)
                if previous:
                    self._store.sessions.save_memory(
                        session_id, *self._store.sessions.memory(previous.id)
                    )
                    self._store.sessions.save_history_summary(
                        session_id, self._store.sessions.history_summary(previous.id)
                    )
                    self._store.turns.copy(previous.id, session_id)
            node_run_id = self._store.node_runs.start(
                run_id,
                NODE_ID,
                agent=adapter.id,
                model=request.model,
                effort=request.effort,
                permissions=request.permissions,
                session_id=session_id,
                started_at=now,
            )
        folder.log_event(
            NODE_ID,
            {
                "type": "node_started",
                "round": 0,
                "attempt": 1,
                "agent": adapter.id,
                "model": request.model,
                "effort": request.effort,
                "permissions": request.permissions.value,
                "session": request.session_name,
                "continued_from": continue_id,
            },
        )

        try:
            outcome = await run_turn(
                adapter,
                handle,
                request.prompt,
                store=self._store,
                session_row_id=session_id,
                folder=folder,
                node_id=NODE_ID,
                raw_name=f"{NODE_ID}-1",
                timeout=request.timeout,
                limits=self._harness,
                on_event=on_event,
                stop=stop,
            )
        except BaseException as error:
            # Never leave a run marked "running" behind.
            interrupted = isinstance(error, asyncio.CancelledError | KeyboardInterrupt)
            outcome = TurnOutcome(
                "cancelled" if interrupted else "failed",
                None,
                "interrupted" if interrupted else f"internal error: {error!r}",
                None,
            )
            self._record_end(run_id, node_run_id, session_id, folder, outcome)
            raise
        self._record_end(run_id, node_run_id, session_id, folder, outcome)

        return ExecResult(
            run_id=run_id,
            status=outcome.status,
            session_name=request.session_name,
            agent_session_id=handle.agent_session_id,
            output=outcome.output,
            error=outcome.error,
            usage=outcome.usage,
            run_dir=folder.root,
        )

    def _record_end(
        self,
        run_id: str,
        node_run_id: int,
        session_id: str,
        folder: RunFolder,
        outcome: TurnOutcome,
    ) -> None:
        ended = utc_now()
        with self._store.transaction():
            self._store.node_runs.finish(
                node_run_id,
                outcome.status,
                ended,
                output={"text": outcome.output} if outcome.output is not None else None,
                usage=outcome.usage,
                error=outcome.error,
            )
            self._store.sessions.touch(session_id, ended)
            self._store.runs.finish(run_id, outcome.status, ended, outcome.error)
        if outcome.output:
            folder.write_artifact(NODE_ID, "result.md", outcome.output)
        folder.log_event(
            NODE_ID, {"type": "node_finished", "status": outcome.status, "error": outcome.error}
        )


def _run_input(request: ExecRequest) -> dict[str, object]:
    return {
        "kind": "exec",
        "agent": request.agent,
        "prompt": request.prompt,
        "model": request.model,
        "effort": request.effort,
        "permissions": request.permissions.value,
        "session": request.session_name,
        "continue_session": (
            f"{request.continue_session.run_id}:{request.continue_session.name}"
            if request.continue_session
            else None
        ),
    }
