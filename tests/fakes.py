"""A scripted adapter for tests only: exercises the harness without spending quota.

Scripts receive the prompt and the session, so they can also change files in
``session.options.cwd`` the way a real agent would.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncGenerator, Callable, Sequence
from dataclasses import asdict, dataclass, replace

from src.adapters.base import (
    AgentAdapter,
    AgentCapabilities,
    AgentEvent,
    AgentInfo,
    AuthOk,
    DoneEvent,
    ErrorEvent,
    ModelInfo,
    RawLineCallback,
    SessionEvent,
    SessionHandle,
    SessionOptions,
    TextEvent,
    Usage,
    is_terminal,
)

FakeScript = Callable[[str, SessionHandle], Sequence[AgentEvent]]


def echo_script(text: str, _session: SessionHandle) -> list[AgentEvent]:
    """Reply with the prompt itself."""
    return [
        TextEvent(f"echo: {text}"),
        DoneEvent("end_turn", f"echo: {text}", Usage(input_tokens=1, output_tokens=1)),
    ]


@dataclass(slots=True)
class FakePrompt:
    """A prompt the fake adapter received."""

    text: str
    session: SessionHandle


class FakeAdapter(AgentAdapter):
    """An adapter whose behaviour is scripted by the test.

    Parameters
    ----------
    agent_id
        The id it registers under.
    installed
        When false, :meth:`detect` reports the agent as not installed.
    info_overrides
        Fields replaced in the :class:`AgentInfo` returned by :meth:`detect`.
    script
        Produces the events for each prompt. Defaults to :func:`echo_script`.
    delay
        Seconds to wait before each scripted event, to test cancellation.
    """

    login_hint = "fake login"
    verified_version = "1.0.0"

    def __init__(
        self,
        agent_id: str = "fake",
        *,
        installed: bool = True,
        info_overrides: dict[str, object] | None = None,
        script: FakeScript = echo_script,
        delay: float = 0.0,
    ) -> None:
        self.id = agent_id
        self.display_name = f"Fake ({agent_id})"
        self.prompts: list[FakePrompt] = []
        self._installed = installed
        self._overrides = info_overrides or {}
        self._script = script
        self._delay = delay
        self._cancel_events: dict[SessionHandle, asyncio.Event] = {}

    async def detect(self) -> AgentInfo | None:
        """Return scripted discovery info."""
        if not self._installed:
            return None
        info = AgentInfo(
            id=self.id,
            display_name=self.display_name,
            binary_path=f"/usr/bin/{self.id}",
            version="1.0.0",
            auth=AuthOk("test"),
            models=(ModelInfo("fake-model"), ModelInfo("fake-small", efforts=("low",))),
            capabilities=AgentCapabilities(session_resume=True, effort_control=True),
            efforts=("low", "medium", "high", "turbo"),
            efforts_source="live",
        )
        return replace(info, **self._overrides)  # type: ignore[arg-type]

    async def start_session(self, options: SessionOptions) -> SessionHandle:
        """Create a session whose ID is only known once it starts, like most agents."""
        return SessionHandle(self.id, options)

    async def resume(self, agent_session_id: str, options: SessionOptions) -> SessionHandle:
        """Continue a session."""
        return SessionHandle(self.id, options, agent_session_id=agent_session_id, established=True)

    async def prompt(
        self, session: SessionHandle, text: str, on_raw: RawLineCallback | None = None
    ) -> AsyncGenerator[AgentEvent, None]:
        """Yield the scripted events, honouring cancellation between them."""
        self.prompts.append(FakePrompt(text, session))
        cancelled = self._cancel_events.setdefault(session, asyncio.Event())
        cancelled.clear()
        if session.agent_session_id is None:
            session.agent_session_id = f"fake-{uuid.uuid4()}"
        session.established = True
        yield SessionEvent(session.agent_session_id)
        for event in self._script(text, session):
            if self._delay:
                try:
                    async with asyncio.timeout(self._delay):
                        await cancelled.wait()
                except TimeoutError:
                    pass
            if cancelled.is_set():
                yield ErrorEvent("cancelled", cancelled=True)
                return
            if on_raw:
                on_raw(json.dumps(asdict(event)), "stdout")
            yield event
            if is_terminal(event):
                return
        yield ErrorEvent("fake script ended without a terminal event")

    async def cancel(self, session: SessionHandle) -> None:
        """Make the in-flight prompt end with a cancelled error."""
        self._cancel_events.setdefault(session, asyncio.Event()).set()


def request_of(text: str) -> str:
    """The request in a prompt, without the history openagent puts before it."""
    marker = "\nCurrent request:\n"
    return text.split(marker, 1)[1] if marker in text else text
