"""One chat conversation with one agent, independent of the screen.

A conversation is recorded like ``openagent exec``: one run with one named session,
and one node run per prompt, so ``/usage``, ``openagent runs`` and
``openagent exec --continue-session RUN:main`` all see it.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from src.adapters.base import (
    AgentCommandsEvent,
    AgentEvent,
    Confirm,
    ContextEvent,
    SessionHandle,
    SessionOptions,
    Usage,
)
from src.discovery.service import AgentStatus
from src.harness.agent_turn import TurnOutcome, run_turn
from src.harness.exec_service import check_model_and_effort, ready_agent
from src.harness.memory import Memory
from src.harness.run_folder import RunFolder, new_run_id
from src.tui.modes import Mode
from src.utils.clock import utc_now
from src.utils.errors import UserError, unknown_agent

if TYPE_CHECKING:
    from src.cli.context import AppContext

NODE_ID = "chat"
SESSION_NAME = "main"

MemoryMode = Literal["openagent", "agent"]
EventCallback = Callable[[AgentEvent], None]
WarningCallback = Callable[[str], None]


@dataclass(slots=True)
class Totals:
    """What this conversation used, as the agent reported it."""

    prompts: int = 0
    input: int = 0
    output: int = 0
    cached: int = 0
    cost: float = 0.0
    context_used: int | None = None
    context_size: int | None = None

    def add(self, usage: Usage | None) -> None:
        """Count one prompt's reported usage."""
        self.prompts += 1
        if usage is not None:
            self.input += usage.input_tokens or 0
            self.output += usage.output_tokens or 0
            self.cached += usage.cache_read_tokens or 0
            self.cost += usage.cost_usd or 0.0


@dataclass(slots=True)
class _Conversation:
    run_id: str
    folder: RunFolder
    session_row: str
    handle: SessionHandle | None = None
    turns: int = 0


@dataclass(slots=True)
class ChatSession:
    """The state behind the chat screen."""

    app: AppContext
    cwd: Path
    mode: Mode
    agent: AgentStatus | None = None
    model: str | None = None
    memory: MemoryMode = "openagent"
    """Who keeps the conversation's memory (see ``harness.memory``)."""
    autocompact: bool = False
    pending_compact: bool = False
    agent_commands: tuple[str, ...] = ()
    """Commands the agent offers; only :meth:`compact` uses them."""
    totals: Totals = field(default_factory=Totals)
    _conversation: _Conversation | None = None

    async def open(self, agent_id: str | None, warn: WarningCallback | None = None) -> AgentStatus:
        """Pick an agent and start a fresh conversation with it.

        Raises
        ------
        UserError
            If there are no agents, or the agent is unknown, missing or logged out.
        """
        known = list(self.app.registry)
        chosen = agent_id or self.app.settings.chat.agent or (known[0] if known else None)
        if chosen is None:
            raise UserError("no agents yet; add one with `openagent agents add NAME -- COMMAND`")
        adapter = self.app.registry.get(chosen)
        if adapter is None:
            raise unknown_agent(chosen, known)
        status = await ready_agent(self.app.discovery, adapter, warn)
        self.finish()
        self.agent, self.model = status, None
        self.agent_commands = ()
        self.totals = Totals()
        return status

    def finish(self) -> None:
        """End the current conversation (its run is recorded as succeeded)."""
        if self._conversation is not None:
            self.app.store.runs.finish(self._conversation.run_id, "succeeded", utc_now())
            self._conversation = None
        self.totals = Totals()
        self.pending_compact = False

    @property
    def run_id(self) -> str | None:
        """The run recording this conversation, once the first prompt is sent."""
        return self._conversation.run_id if self._conversation else None

    def set_model(self, model: str) -> None:
        """Use ``model`` from the next prompt on.

        Raises
        ------
        UserError
            If the agent does not offer it.
        """
        if self.agent is None:
            raise UserError("no agent")
        check_model_and_effort(self.agent, model, None, None)
        self.model = model

    async def use_model(
        self, agent_id: str, model: str, warn: WarningCallback | None = None
    ) -> None:
        """Use ``model`` of ``agent_id``; another agent starts a new conversation.

        Raises
        ------
        UserError
            If the agent cannot be used or does not offer the model. The current
            agent and conversation are then kept.
        """
        if self.agent is None or agent_id != self.agent.id:
            status = await self.app.discovery.get(agent_id)
            if status is not None:
                check_model_and_effort(status, model, None, None)
            await self.open(agent_id, warn)
        self.set_model(model)

    def history(self) -> tuple[int, int, int]:
        """Return openagent's history: turns kept in full, their tokens, the budget."""
        if self._conversation is None:
            return 0, 0, 0
        memory = Memory(self.app.store, self._conversation.session_row, self.app.settings.harness)
        return len(memory.turns()), memory.tokens(), memory.budget()

    def compact(self) -> Literal["openagent", "agent", "rollover"]:
        """Compact the conversation.

        With openagent's memory, the next prompt first folds the history into
        openagent's summary (``openagent``). Otherwise: ``agent`` when the agent
        offers its own ``compact`` command (the caller sends ``/compact`` to it),
        else the next prompt starts a fresh session carrying excerpts
        (``rollover``).
        """
        if self.memory == "openagent":
            self.pending_compact = True
            return "openagent"
        if "compact" in self.agent_commands:
            return "agent"
        self.pending_compact = True
        return "rollover"

    def _ensure_conversation(self) -> _Conversation:
        if self._conversation is not None:
            return self._conversation
        if self.agent is None:
            raise UserError("no agent")
        app = self.app
        run_id = new_run_id()
        folder = RunFolder.create(app.paths.runs_dir, run_id)
        session_row = str(uuid.uuid4())
        now = utc_now()
        with app.store.transaction():
            app.store.runs.create(
                run_id, {"kind": "chat", "agent": self.agent.id}, str(self.cwd), now
            )
            app.store.sessions.create(session_row, run_id, SESSION_NAME, self.agent.id, None, now)
        self._conversation = _Conversation(run_id, folder, session_row)
        return self._conversation

    async def send(
        self,
        text: str,
        *,
        on_event: EventCallback | None = None,
        confirm: Confirm | None = None,
        stop: asyncio.Event | None = None,
    ) -> TurnOutcome:
        """Send one prompt in the current mode and stream its events.

        Raises
        ------
        UserError
            If no agent is open.
        """
        if self.agent is None:
            raise UserError("no agent")
        app, agent = self.app, self.agent
        adapter = app.registry[agent.id]
        conversation = self._ensure_conversation()
        harness = app.settings.harness
        options = SessionOptions(
            cwd=self.cwd,
            permissions=self.mode.level,
            model=self.model,
            label=f"openagent {conversation.run_id} {SESSION_NAME}",
            confirm=confirm,
            confirm_kinds=harness.confirm.kinds(self.mode.level),
            tool_capture_chars=harness.capture_chars,
        )
        if conversation.handle is None:
            conversation.handle = await adapter.start_session(options)
        else:
            conversation.handle.options = options

        def observe(event: AgentEvent) -> None:
            if isinstance(event, ContextEvent):
                self.totals.context_used, self.totals.context_size = event.used, event.size
            elif isinstance(event, AgentCommandsEvent):
                self.agent_commands = event.names
            if on_event:
                on_event(event)

        row = app.store.node_runs.start(
            conversation.run_id,
            NODE_ID,
            agent=agent.id,
            model=self.model,
            effort=None,
            permissions=self.mode.level,
            session_id=conversation.session_row,
            started_at=utc_now(),
            loop_round=conversation.turns,
        )
        compact, self.pending_compact = self.pending_compact, False
        outcome = await run_turn(
            adapter,
            conversation.handle,
            text,
            store=app.store,
            session_row_id=conversation.session_row,
            folder=conversation.folder,
            node_id=NODE_ID,
            raw_name=f"{NODE_ID}-{conversation.turns}",
            timeout=app.settings.exec.timeout,
            limits=harness,
            on_event=observe,
            stop=stop,
            autocompact=self.autocompact,
            compact=compact,
            memory=self.memory,
        )
        conversation.turns += 1
        app.store.node_runs.finish(
            row,
            outcome.status,
            utc_now(),
            output={"text": outcome.output} if outcome.output is not None else None,
            usage=outcome.usage,
            error=outcome.error,
        )
        app.store.sessions.touch(conversation.session_row, utc_now())
        self.totals.add(outcome.usage)
        return outcome
