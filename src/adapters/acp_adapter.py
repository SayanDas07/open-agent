"""Generic adapter for agents that speak the Agent Client Protocol (ACP).

ACP is JSON-RPC 2.0 over the agent's stdin/stdout. One server process runs per
prompt: ``initialize``, then ``session/new`` (or ``session/load`` to continue),
optional ``session/set_config_option`` calls for model, effort and mode, then
``session/prompt``. While the prompt runs, the agent streams ``session/update``
notifications and may ask ``session/request_permission``, which is answered
from the profile's permission level by tool kind.

This is the only adapter: openagent drives every agent over ACP. The protocol is
standard, so nothing here is specific to one agent; the profile (written by
``openagent agents add``) says how to start the server and how permission levels
map onto it.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import re
import sys
from collections.abc import AsyncGenerator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from src.adapters.acp_probe import (
    AcpOption,
    AcpProbeError,
    AcpVersionError,
    acp_handshake,
    session_options,
)
from src.adapters.base import (
    MODEL_ID_PATTERN,
    SESSION_ID_PATTERN,
    AgentAdapter,
    AgentCapabilities,
    AgentCommandsEvent,
    AgentEvent,
    AgentInfo,
    AuthOk,
    AuthStatus,
    AuthUnknown,
    ContextEvent,
    DoneEvent,
    ErrorEvent,
    ModelInfo,
    PermissionDeniedEvent,
    PermissionLevel,
    RawLineCallback,
    SessionEvent,
    SessionHandle,
    SessionOptions,
    TextEvent,
    ToolCallEvent,
    Usage,
    is_valid_effort_name,
)
from src.adapters.jsonrpc import AcpError, ConnectionLostError, JsonRpcConnection
from src.adapters.outdated import AgentRef, UpdateAdvice, protocol_problem
from src.adapters.process import ProcessExit, terminate_tree, worker_env
from src.adapters.profile import Profile, render_args
from src.discovery.executables import find_executable

_SESSION_ID = re.compile(SESSION_ID_PATTERN)
_MODEL_ID = re.compile(MODEL_ID_PATTERN)


def check_session_id(value: str) -> str:
    """Return ``value`` if it is a safe session id.

    Raises
    ------
    ValueError
        If it could be mistaken for a flag or contains unexpected characters.
    """
    if not _SESSION_ID.fullmatch(value):
        raise ValueError(f"invalid session id: {value!r}")
    return value


def check_options(options: SessionOptions) -> None:
    """Validate values that end up in protocol messages or on the command line.

    Raises
    ------
    ValueError
        If the model or effort is not shaped like an identifier.
    """
    if options.model is not None and not _MODEL_ID.fullmatch(options.model):
        raise ValueError(f"invalid model name: {options.model!r}")
    if options.effort is not None and not is_valid_effort_name(options.effort):
        raise ValueError(f"invalid effort level: {options.effort!r}")


def exit_message(name: str, exit_: ProcessExit) -> str:
    """Describe how an agent process ended without reporting a result."""
    if exit_.spawn_error:
        return f"failed to start {name}: {exit_.spawn_error}"
    detail = f": {exit_.stderr_tail}" if exit_.stderr_tail else ""
    if exit_.signal_name:
        return f"{name} was terminated by {exit_.signal_name}{detail}"
    if exit_.exit_code:
        return f"{name} exited with code {exit_.exit_code}{detail}"
    return f"{name} ended without reporting a result{detail}"


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


@dataclass(slots=True)
class _Turn:
    """State of one prompt in flight."""

    events: asyncio.Queue[AgentEvent | None] = field(default_factory=asyncio.Queue)
    text: list[str] = field(default_factory=list)
    message: list[str] = field(default_factory=list)
    message_length: int = 0
    retained: int = 0
    tool_ids: set[str] = field(default_factory=set)
    tool_kinds: dict[str, str] = field(default_factory=dict)
    """Kind of each tool call, from its notifications: permission requests may omit it."""
    pending_tools: dict[str, ToolCallEvent] = field(default_factory=dict)
    """Calls announced but not started: some agents send the input only when they start."""
    denied: int = 0
    loading: bool = False
    cancel_requested: bool = False
    session_id: str | None = None
    conn: JsonRpcConnection | None = None
    proc: asyncio.subprocess.Process | None = None
    done: asyncio.Event = field(default_factory=asyncio.Event)

    def flush(self) -> None:
        if self.message:
            chunk = "".join(self.message)
            self.message.clear()
            self.message_length = 0
            if chunk.strip():
                self.events.put_nowait(TextEvent(chunk))

    def start_tool(self, tool_id: str, details: Mapping[str, Any]) -> None:
        """Report a pending tool call, with the title and input known by now."""
        call = self.pending_tools.pop(tool_id, None)
        if call is None:
            return
        self.flush()
        title, detail = details.get("title"), details.get("rawInput")
        self.events.put_nowait(
            ToolCallEvent(
                str(title) if title else call.title, call.detail if detail is None else detail
            )
        )

    def finish(self) -> None:
        """Report what is still held back when the turn ends."""
        for tool_id in list(self.pending_tools):
            self.start_tool(tool_id, {})
        self.flush()


class AcpAdapter(AgentAdapter):
    """Drives an ACP agent server, one process per prompt."""

    def __init__(
        self,
        profile: Profile,
        *,
        binary: str | None,
        env: Mapping[str, str],
        probe_timeout: float,
        kill_grace: float,
        advice: UpdateAdvice | None = None,
    ) -> None:
        self.profile = profile
        self.id = profile.id
        self.display_name = profile.display_name
        self.login_hint = profile.login_hint
        self.verified_version = profile.verified_version
        self._binary = binary or profile.binary
        self._base_env = dict(env)
        self._env = worker_env(env, profile.env.drop)
        self._probe_timeout = probe_timeout
        self._kill_grace = kill_grace
        self._acp = profile.acp
        self._turns: dict[SessionHandle, _Turn] = {}
        self._advice = advice or UpdateAdvice()
        self._ref = AgentRef(
            profile.id,
            (profile.binary, *profile.command.base),
            profile.display_name,
            profile.verified_version,
        )

    def _find_binary(self) -> str | None:
        return find_executable(self._binary, self._env.get("PATH"))

    def _session_env(self, options: SessionOptions) -> dict[str, str]:
        extra = self.profile.permissions[options.permissions].env
        return worker_env(self._base_env, self.profile.env.drop, extra)

    async def detect(self) -> AgentInfo | None:
        """Ask the agent for its version over ACP; ``None`` when not installed.

        Models and effort levels come from the profile (a snapshot taken when
        the agent was added), so detection never creates a session.
        """
        binary_path = self._find_binary()
        if binary_path is None:
            return None
        models = tuple(
            ModelInfo(m.id, efforts=m.efforts, source="profile", description=m.description)
            for m in self.profile.models
        )
        auth: AuthStatus
        args = render_args(self.profile.command.base, {})
        try:
            info = await acp_handshake(
                binary_path,
                args,
                env=self._env,
                cwd=Path.home(),
                timeout=self._probe_timeout,
                grace=self._kill_grace,
                open_session=False,
            )
        except AcpVersionError as error:
            problem = protocol_problem(error.reported, self._acp.protocol_version, self._ref)
            version, auth, can_load = None, AuthUnknown(problem or str(error)), False
        except AcpProbeError as error:
            reason = self._advice.annotate(f"ACP handshake failed: {error}", self._ref)
            version, auth, can_load = None, AuthUnknown(reason), False
        else:
            version, auth, can_load = info.version, AuthOk(None), info.load_session
        return AgentInfo(
            id=self.id,
            display_name=self.display_name,
            binary_path=binary_path,
            version=version,
            auth=auth,
            models=models,
            capabilities=AgentCapabilities(
                session_resume=can_load, effort_control=bool(self.profile.efforts)
            ),
            efforts=self.profile.efforts,
            efforts_source="profile",
        )

    async def start_session(self, options: SessionOptions) -> SessionHandle:
        """Create a handle; the agent reports the session id when the prompt starts."""
        check_options(options)
        return SessionHandle(self.id, options)

    async def resume(self, agent_session_id: str, options: SessionOptions) -> SessionHandle:
        """Create a handle that continues an existing session (``session/load``)."""
        check_options(options)
        return SessionHandle(
            self.id, options, agent_session_id=check_session_id(agent_session_id), established=True
        )

    def _server_args(self, session: SessionHandle) -> list[str]:
        options = session.options
        values = {"model": options.model}
        args = [*render_args(self.profile.command.base, values)]
        args += render_args(self.profile.permissions[options.permissions].args, values)
        if self._acp.model_via == "args":
            args += render_args(self.profile.command.model, values)
        return args

    async def prompt(
        self, session: SessionHandle, text: str, on_raw: RawLineCallback | None = None
    ) -> AsyncGenerator[AgentEvent, None]:
        """Run one ACP prompt and stream its events."""
        binary_path = self._find_binary()
        if binary_path is None:
            yield ErrorEvent(f'{self.id} not found (looked for "{self._binary}" on PATH)')
            return
        if session in self._turns:
            yield ErrorEvent("this session already has a prompt in progress")
            return
        try:
            check_options(session.options)
            if session.agent_session_id is not None:
                check_session_id(session.agent_session_id)
        except ValueError as error:
            yield ErrorEvent(str(error))
            return
        args = self._server_args(session)
        try:
            proc = await asyncio.create_subprocess_exec(
                binary_path,
                *args,
                cwd=session.options.cwd,
                env=self._session_env(session.options),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
        except OSError as error:
            spawn = ProcessExit(None, None, False, f"{error.strerror or error}: {binary_path}", "")
            yield ErrorEvent(exit_message(self.id, spawn))
            return

        turn = _Turn(proc=proc)
        self._turns[session] = turn
        level = self.profile.permissions[session.options.permissions]

        async def on_request(method: str, params: dict[str, Any]) -> dict[str, Any] | None:
            if method != "session/request_permission":
                return None
            raw_tool = params.get("toolCall")
            tool: dict[str, Any] = raw_tool if isinstance(raw_tool, dict) else {}
            options = [o for o in params.get("options") or [] if isinstance(o, dict)]
            turn.start_tool(str(tool.get("toolCallId")), tool)
            if turn.cancel_requested:
                return {"outcome": {"outcome": "cancelled"}}
            reported = tool.get("kind")
            kind = reported if isinstance(reported, str) else None
            kind = kind or turn.tool_kinds.get(str(tool.get("toolCallId")))
            allowed = level.allows(kind)
            confirm_kinds = session.options.confirm_kinds
            if kind in confirm_kinds or (kind is None and confirm_kinds):
                # Kinds the level asks about are yours to decide (MANUAL asks before
                # commands); without an answer they are refused.
                confirm = session.options.confirm
                detail = json.dumps(tool.get("rawInput"), ensure_ascii=True)
                title = json.dumps(tool.get("title"), ensure_ascii=True)
                question = f"Allow {kind or 'tool'} in {session.options.cwd}? {title} {detail}"
                allowed = confirm is not None and await confirm(question) is True
            wanted = ("allow_once",) if allowed else ("reject_once", "reject_always")
            choice = next((o for k in wanted for o in options if o.get("kind") == k), None)
            if not allowed or choice is None:
                turn.denied += 1
                turn.flush()
                title = str(tool.get("title") or tool.get("name") or tool.get("kind") or "tool")
                turn.events.put_nowait(PermissionDeniedEvent(title, tool.get("rawInput")))
            if choice is None:
                return {"outcome": {"outcome": "cancelled"}}
            return {"outcome": {"outcome": "selected", "optionId": choice.get("optionId")}}

        def on_notification(method: str, params: dict[str, Any]) -> None:
            update = params.get("update")
            if method != "session/update" or turn.loading or not isinstance(update, dict):
                return
            kind = update.get("sessionUpdate")
            if kind == "agent_message_chunk":
                content = update.get("content")
                if isinstance(content, dict) and isinstance(content.get("text"), str):
                    chunk = content["text"]
                    limit = session.options.tool_capture_chars
                    turn.message.append(chunk)
                    turn.message_length += len(chunk)
                    if limit and turn.message_length >= limit:
                        turn.flush()
                    # Retain one extra character so the harness detects overflow.
                    if limit:
                        chunk = chunk[: max(0, limit + 1 - turn.retained)]
                    if chunk:
                        turn.text.append(chunk)
                        turn.retained += len(chunk)
            elif kind == "usage_update" and isinstance(update.get("used"), int):
                size = update.get("size")
                turn.events.put_nowait(
                    ContextEvent(update["used"], size if isinstance(size, int) else None)
                )
            elif kind == "available_commands_update":
                commands = update.get("availableCommands")
                names = tuple(
                    str(c["name"])
                    for c in commands or []
                    if isinstance(c, dict) and isinstance(c.get("name"), str)
                )
                turn.events.put_nowait(AgentCommandsEvent(names))
            elif kind in ("tool_call", "tool_call_update") and isinstance(update.get("kind"), str):
                turn.tool_kinds[str(update.get("toolCallId"))] = update["kind"]
            if kind == "tool_call":
                tool_id = str(update.get("toolCallId"))
                if update.get("toolCallId") is not None and tool_id in turn.tool_ids:
                    return
                turn.tool_ids.add(tool_id)
                title = str(update.get("title") or update.get("kind") or "tool")
                turn.pending_tools[tool_id] = ToolCallEvent(title, update.get("rawInput"))
                if update.get("status") != "pending":
                    turn.start_tool(tool_id, {})
            elif kind == "tool_call_update" and update.get("status") not in (None, "pending"):
                turn.start_tool(str(update.get("toolCallId")), update)

        conn = JsonRpcConnection(proc, on_request, on_notification, on_raw)
        turn.conn = conn
        driver = asyncio.create_task(self._drive(session, text, turn, conn))
        try:
            while True:
                event = await turn.events.get()
                if event is None:
                    break
                if isinstance(event, SessionEvent):
                    session.agent_session_id = event.agent_session_id
                    session.established = True
                yield event
        finally:
            if not driver.done():
                driver.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await driver
            await self._shutdown(proc, conn)
            self._turns.pop(session, None)
            turn.done.set()

    async def _configure(
        self,
        conn: JsonRpcConnection,
        session: SessionHandle,
        session_id: str,
        options: tuple[AcpOption, ...],
    ) -> str | None:
        """Apply model, effort and mode; return an error message if one cannot be applied."""
        wanted: list[tuple[str | None, str | None, str]] = []
        opts = session.options
        if self._acp.model_via == "config_option":
            wanted.append(("model", opts.model, "model"))
        wanted.append((self._acp.effort_category, opts.effort, "effort level"))
        mode = self.profile.permissions[opts.permissions].mode
        wanted.append((self._acp.mode_category, mode, "mode"))
        for category, value, what in wanted:
            if value is None:
                continue
            option = next((o for o in options if category and o.category == category), None)
            if option is None:
                return f"{self.display_name} offers no {what} setting (wanted {value!r})"
            values = [c.value for c in option.choices]
            if values and value not in values:
                return (
                    f"{self.display_name} has no {what} {value!r}; available: {', '.join(values)}"
                )
            if option.legacy == "set_model":
                await conn.request("session/set_model", {"sessionId": session_id, "modelId": value})
            elif option.legacy == "set_mode":
                await conn.request("session/set_mode", {"sessionId": session_id, "modeId": value})
            else:
                await conn.request(
                    "session/set_config_option",
                    {"sessionId": session_id, "configId": option.id, "value": value},
                )
        return None

    async def _drive(
        self, session: SessionHandle, text: str, turn: _Turn, conn: JsonRpcConnection
    ) -> None:
        put = turn.events.put_nowait
        try:
            init = await conn.request(
                "initialize",
                {
                    "protocolVersion": self._acp.protocol_version,
                    "clientCapabilities": {
                        "fs": {"readTextFile": False, "writeTextFile": False},
                        "terminal": False,
                    },
                },
            )
            problem = protocol_problem(
                init.get("protocolVersion") if isinstance(init, dict) else None,
                self._acp.protocol_version,
                self._ref,
            )
            if problem:
                put(ErrorEvent(problem))
                return
            caps = init.get("agentCapabilities", {}) if isinstance(init, dict) else {}
            cwd = str(session.options.cwd)
            servers = []
            if session.options.tools:
                if not session.options.tool_capture_chars:
                    put(ErrorEvent("Configure a positive tool capture limit"))
                    return
                tools = list(dict.fromkeys(session.options.tools))
                if "replace_line" in tools and session.options.permissions is PermissionLevel.READ:
                    put(ErrorEvent("replace_line requires edit permission. Remove it or use edit"))
                    return
                servers.append(
                    {
                        "name": "openagent-files",
                        "command": sys.executable,
                        "args": [
                            "-I",
                            str(Path(__file__).with_name("file_tools.py")),
                            cwd,
                            str(session.options.tool_capture_chars),
                            *tools,
                        ],
                        "env": [],
                    }
                )
            if session.established and session.agent_session_id:
                if not (isinstance(caps, dict) and caps.get("loadSession")):
                    put(ErrorEvent(f"{self.display_name} cannot continue a session"))
                    return
                turn.loading = True  # history replays as updates; ignore them
                result = await conn.request(
                    "session/load",
                    {"sessionId": session.agent_session_id, "cwd": cwd, "mcpServers": servers},
                )
                turn.loading = False
                session_id = session.agent_session_id
            else:
                result = await conn.request("session/new", {"cwd": cwd, "mcpServers": servers})
                reported_id = result.get("sessionId") if isinstance(result, dict) else None
                if not isinstance(reported_id, str) or not _SESSION_ID.fullmatch(reported_id):
                    put(ErrorEvent("Invalid ACP sessionId. Check the server or bridge version"))
                    return
                session_id = reported_id
            turn.session_id = session_id
            put(SessionEvent(session_id))
            problem = await self._configure(conn, session, session_id, session_options(result))
            if problem:
                put(ErrorEvent(problem))
                return
            response = await conn.request(
                "session/prompt",
                {"sessionId": session_id, "prompt": [{"type": "text", "text": text}]},
            )
            turn.finish()
            put(self._terminal(response, turn))
        except AcpError as error:
            turn.finish()
            put(
                ErrorEvent(
                    self._advice.annotate(f"the agent reported an error: {error}", self._ref),
                    retryable=error.code in (408, 429, 502, 503, 504)
                    or bool(
                        re.search(
                            r"(?i)\b(429|rate limit(?:ed)?|network timeout|"
                            r"connection timed out|ETIMEDOUT)\b",
                            str(error),
                        )
                    ),
                )
            )
        except ConnectionLostError:
            turn.finish()
            code = turn.proc.returncode if turn.proc else None
            exit_ = ProcessExit(code, None, turn.cancel_requested, None, conn.stderr_tail.strip())
            put(
                ErrorEvent("cancelled", cancelled=True)
                if turn.cancel_requested
                else ErrorEvent(self._advice.annotate(exit_message(self.id, exit_), self._ref))
            )
        finally:
            put(None)

    @staticmethod
    def _terminal(raw_response: Any, turn: _Turn) -> AgentEvent:
        response: dict[str, Any] = raw_response if isinstance(raw_response, dict) else {}
        stop = str(response.get("stopReason") or "unknown")
        usage_raw = response.get("usage")
        raw: dict[str, Any] = usage_raw if isinstance(usage_raw, dict) else {}
        cost = raw.get("costUsd")
        usage = Usage(
            cost_usd=float(cost)
            if isinstance(cost, int | float) and not isinstance(cost, bool) and 0 <= cost < math.inf
            else None,
            input_tokens=_int(raw.get("inputTokens")),
            output_tokens=_int(raw.get("outputTokens")),
            cache_read_tokens=_int(raw.get("cachedReadTokens")),
        )
        result = "".join(turn.text) or None
        if stop == "end_turn":
            return DoneEvent(stop, result, None if usage == Usage() else usage)
        if stop == "cancelled":
            if turn.cancel_requested:
                return ErrorEvent("cancelled", cancelled=True)
            if turn.denied:
                # Some agents end the turn when a tool is refused.
                return DoneEvent("permission_refused", result, None if usage == Usage() else usage)
            return ErrorEvent("the agent cancelled the turn")
        return ErrorEvent(f"the agent stopped: {stop}")

    async def _shutdown(self, proc: asyncio.subprocess.Process, conn: JsonRpcConnection) -> None:
        if proc.stdin is not None and not proc.stdin.is_closing():
            proc.stdin.close()
        if proc.returncode is None:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(self._kill_grace):
                    await proc.wait()
        if proc.returncode is None:
            await asyncio.shield(terminate_tree(proc, self._kill_grace))
        await conn.close()

    async def cancel(self, session: SessionHandle) -> None:
        """Ask the agent to stop; terminate the server if it does not within the grace period."""
        turn = self._turns.get(session)
        if turn is None:
            return
        turn.cancel_requested = True
        if turn.conn is not None and turn.session_id is not None:
            with contextlib.suppress(ConnectionLostError):
                await turn.conn.notify("session/cancel", {"sessionId": turn.session_id})
        try:
            async with asyncio.timeout(self._kill_grace):
                await turn.done.wait()
        except TimeoutError:
            if turn.proc is not None:
                await terminate_tree(turn.proc, self._kill_grace)
