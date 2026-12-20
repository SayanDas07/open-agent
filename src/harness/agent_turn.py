"""Bounded, checkpointed ACP prompts shared by exec and workflows."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Literal

from src.adapters.base import (
    AgentAdapter,
    AgentEvent,
    ContextEvent,
    DoneEvent,
    ErrorEvent,
    PermissionDeniedEvent,
    PermissionLevel,
    SessionEvent,
    SessionHandle,
    TextEvent,
    ToolCallEvent,
    Usage,
)
from src.config.settings import HarnessSettings, parse_settings
from src.harness.controls import TurnControls
from src.harness.memory import Memory
from src.harness.run_folder import RunFolder
from src.store.runs import FinalStatus
from src.store.store import Store

EventCallback = Callable[[AgentEvent], None]


@dataclass(frozen=True, slots=True)
class TurnOutcome:
    """Prompt result, bounded text, reported usage and refused tools."""

    status: FinalStatus
    output: str | None
    error: str | None
    usage: Usage | None
    denied: tuple[str, ...] = ()
    limited: bool = False
    compacted: int = 0
    """Turns of history openagent folded into its summary before this prompt."""


async def run_turn(
    adapter: AgentAdapter,
    handle: SessionHandle,
    prompt: str,
    *,
    store: Store,
    session_row_id: str,
    folder: RunFolder,
    node_id: str,
    raw_name: str,
    timeout: float,
    limits: HarnessSettings | None = None,
    on_event: EventCallback | None = None,
    stop: asyncio.Event | None = None,
    autocompact: bool | None = None,
    compact: bool = False,
    memory: Literal["openagent", "agent"] | None = None,
) -> TurnOutcome:
    """Run with one deadline covering attempts and backoff, preserving full events.

    ``memory`` overrides ``harness.memory`` for this turn. With ``openagent``
    the prompt goes to a fresh agent session together with the history
    openagent keeps (see :mod:`src.harness.memory`), and ``compact`` folds the
    whole history into its summary first. With ``agent`` the agent's own session
    continues; ``autocompact`` overrides ``harness.autocompact`` and ``compact``
    forces a rollover to a fresh session with excerpts. Every turn is recorded
    in openagent's history either way.

    Tool notifications are observations, not pre-execution permission gates.
    Retries are limited to read-only requests with no observed work and an
    explicitly retryable error. Editing prompts are never replayed here.
    """
    policy = limits or parse_settings("", "defaults").harness
    timeout = min(timeout, policy.max_runtime)
    controls = TurnControls(
        store, session_row_id, policy, policy.autocompact if autocompact is None else autocompact
    )
    owned = (memory or policy.memory) == "openagent"
    history = Memory(store, session_row_id, policy)
    stop = stop or asyncio.Event()
    texts = ""
    tools: list[str] = []
    compacted = 0
    denied: list[str] = []
    truncated = False

    def clip(text: str) -> str:
        nonlocal truncated
        if len(text) <= policy.capture_chars:
            return text
        truncated = True
        return text[: policy.capture_chars]

    def output(text: str | None = None) -> str | None:
        value = text[: policy.capture_chars] if text is not None else texts
        clipped = len(text) > policy.capture_chars if text is not None else truncated
        if clipped:
            value += f"\n[truncated; full output in {folder.events_path} and raw logs]"
        return value if text is not None else value or None

    def remember(answer: str) -> None:
        history.record(prompt, answer, tools)

    async def summarise(request: str) -> str | None:
        """Ask the agent, in a separate read-only session, for a summary."""
        if controls.reserve():
            return None
        options = replace(
            handle.options,
            permissions=PermissionLevel.READ,
            confirm=None,
            confirm_kinds=(),
            tools=(),
        )
        helper = await adapter.start_session(options)
        text = ""
        raw = folder.raw_logger(f"{raw_name}-compact")
        async with contextlib.aclosing(adapter.prompt(helper, request, raw)) as events:
            async for event in events:
                if isinstance(event, TextEvent):
                    text += event.chunk
                elif isinstance(event, DoneEvent):
                    usage = event.usage
                    if usage:
                        store.sessions.charge(
                            session_row_id,
                            tokens=(usage.input_tokens or 0) + (usage.output_tokens or 0),
                            usd=usage.cost_usd or 0.0,
                        )
                    return (event.result or text).strip() or None
                elif isinstance(event, ErrorEvent):
                    return None
        return None

    async def compact_history() -> None:
        nonlocal compacted
        fold, _ = history.split(force=compact)
        if not fold:
            return
        summary = await summarise(history.summary_prompt(fold))
        history.fold(fold, summary or history.fallback_summary(fold))
        compacted = len(fold)
        folder.log_event(
            node_id,
            {
                "type": "context_compacted",
                "turns": compacted,
                "by": "agent" if summary else "excerpts",
            },
        )

    async def consume() -> TurnOutcome:
        nonlocal texts
        was_established = handle.established
        if owned:
            if compact or history.due(prompt):
                await compact_history()
            handoff = None
            sent = history.compose(prompt)
        else:
            handoff = controls.handoff(prompt, force=compact) if handle.established else None
            sent = handoff or prompt
        for attempt in range(policy.transient_retries + 1):
            if problem := controls.reserve():
                folder.log_event(node_id, {"type": "harness_limit", "error": problem})
                if on_event:
                    on_event(ErrorEvent(problem))
                return TurnOutcome("failed", None, problem, None, limited=True)
            if handoff and attempt == 0:
                fresh = await adapter.start_session(handle.options)
                handle.established = fresh.established
                handle.agent_session_id = fresh.agent_session_id
                folder.log_event(node_id, {"type": "context_compacted"})
            if owned:
                # A fresh agent session every time: openagent carries the history.
                handle.established = False
                handle.agent_session_id = None
            elif attempt and not was_established:
                # A worker may accept session/new but not support session/load.
                handle.established = False
                handle.agent_session_id = None
            was_established = handle.established
            calls = repeats = 0
            previous: str | None = None
            worked = False
            terminal: DoneEvent | ErrorEvent | None = None
            context: ContextEvent | None = None
            raw = folder.raw_logger(f"{raw_name}-retry{attempt}" if attempt else raw_name)
            async with contextlib.aclosing(adapter.prompt(handle, sent, raw)) as events:
                async for event in events:
                    folder.log_event(node_id, event)
                    preview = event
                    problem = None
                    if isinstance(event, ContextEvent):
                        context = event
                    elif isinstance(event, SessionEvent):
                        store.sessions.set_agent_session_id(session_row_id, event.agent_session_id)
                    elif isinstance(event, TextEvent):
                        worked = True
                        available = policy.capture_chars - len(texts)
                        texts = clip(texts + ("\n" if texts else "") + event.chunk)
                        if not available:
                            continue
                        preview = replace(event, chunk=event.chunk[:available])
                    elif isinstance(event, ToolCallEvent):
                        worked = True
                        tools.append(event.title)
                        calls += 1
                        # Unknown inputs must not make different tools appear identical.
                        signature = (
                            json.dumps([event.title, event.detail], sort_keys=True, default=str)
                            if event.detail is not None
                            else None
                        )
                        digest = (
                            hashlib.sha256(signature.encode()).hexdigest() if signature else None
                        )
                        repeats = repeats + 1 if digest is not None and digest == previous else 1
                        previous = digest
                        if calls > policy.max_tool_calls:
                            problem = "tool-call budget exceeded; split the task into smaller nodes"
                        elif repeats >= policy.repeat_limit:
                            problem = "repeated identical tool calls; revise the task or strategy"
                        if len(event.title) > policy.capture_chars:
                            preview = replace(event, title=event.title[: policy.capture_chars])
                        if signature and len(signature) > policy.capture_chars:
                            preview = replace(
                                event,
                                title=event.title[: policy.capture_chars],
                                detail=signature[: policy.capture_chars],
                            )
                    elif isinstance(event, PermissionDeniedEvent):
                        worked = True
                        denied.append(event.tool[: policy.capture_chars])
                        detail = json.dumps(event.detail, default=str)
                        preview = replace(
                            event,
                            tool=denied[-1],
                            detail=(
                                detail[: policy.capture_chars]
                                if len(detail) > policy.capture_chars
                                else event.detail
                            ),
                        )
                    elif isinstance(event, DoneEvent | ErrorEvent):
                        terminal = event
                        if isinstance(event, DoneEvent):
                            problem = controls.checkpoint(
                                sent,
                                event.result or texts,
                                event.usage,
                                fresh=owned or handoff is not None,
                                context=context,
                                summarize=not owned,
                            )
                            if event.result is not None:
                                preview = replace(
                                    event, result=event.result[: policy.capture_chars]
                                )
                    if problem:
                        folder.log_event(node_id, {"type": "harness_limit", "error": problem})
                        if on_event:
                            on_event(ErrorEvent(problem))
                        done = isinstance(event, DoneEvent)
                        if worked or done:
                            remember(
                                (event.result or texts)
                                if isinstance(event, DoneEvent)
                                else f"{texts}\n[stopped by openagent: {problem}]".strip()
                            )
                        return TurnOutcome(
                            "failed",
                            output(),
                            problem,
                            event.usage if isinstance(event, DoneEvent) else None,
                            tuple(denied),
                            limited=True,
                            compacted=compacted,
                        )
                    if on_event and not isinstance(event, ErrorEvent):
                        on_event(preview)
                    if terminal is not None:
                        break
            if isinstance(terminal, DoneEvent):
                remember(terminal.result or texts)
                return TurnOutcome(
                    "succeeded",
                    output(terminal.result),
                    None,
                    terminal.usage,
                    tuple(denied),
                    compacted=compacted,
                )
            if (
                isinstance(terminal, ErrorEvent)
                and terminal.retryable
                and not terminal.cancelled
                and not worked
                and handle.options.permissions is PermissionLevel.READ
                and attempt < policy.transient_retries
            ):
                delay = min(policy.retry_backoff * 2**attempt, policy.retry_backoff_max)
                folder.log_event(
                    node_id, {"type": "transient_retry", "delay": delay, "attempt": attempt + 1}
                )
                await asyncio.sleep(delay)
                continue
            if on_event and isinstance(terminal, ErrorEvent):
                on_event(terminal)
            message = (
                terminal.message
                if terminal
                else "agent stream ended without a result; inspect raw logs"
            )
            if worked:
                remember(f"{texts}\n[did not finish: {message}]".strip())
            return TurnOutcome(
                "cancelled" if terminal and terminal.cancelled else "failed",
                output(),
                message,
                None,
                tuple(denied),
                compacted=compacted,
            )
        raise AssertionError("retry loop must return")

    if stop.is_set():
        return TurnOutcome("cancelled", None, "cancelled", None)
    worker = asyncio.create_task(consume())
    stopper = asyncio.create_task(stop.wait())
    try:
        done, _ = await asyncio.wait(
            {worker, stopper}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
        )
        if stopper in done or worker not in done:
            message = "cancelled" if stop.is_set() else f"timed out after {timeout:g}s"
            folder.log_event(node_id, {"type": "harness_limit", "error": message})
            return TurnOutcome(
                "cancelled" if stop.is_set() else "failed", output(), message, None, tuple(denied)
            )
        return worker.result()
    finally:
        stopper.cancel()
        if not worker.done():
            # Cancel concurrently: an adapter may wait for its generator to close.
            cancellation = asyncio.create_task(adapter.cancel(handle))
            worker.cancel()
            await asyncio.gather(worker, cancellation, return_exceptions=True)
        await asyncio.gather(stopper, return_exceptions=True)
