"""A JSON-RPC 2.0 peer over a subprocess's stdin/stdout, one message per line.

Used by the ACP adapter and by ACP detection.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Awaitable, Callable
from typing import Any

from src.adapters.base import RawLineCallback

_READ_CHUNK = 64 * 1024
_STDERR_TAIL_CHARS = 4096
_METHOD_NOT_FOUND = -32601


class AcpError(Exception):
    """The agent answered a request with a JSON-RPC error."""

    def __init__(self, message: str, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


class ConnectionLostError(Exception):
    """The agent process closed its output before answering."""


def error_text(error: dict[str, Any]) -> str:
    """Describe a JSON-RPC error, including the detail agents put in ``data``."""
    text = str(error.get("message") or "error")
    data = error.get("data")
    detail = data.get("message") if isinstance(data, dict) else data
    if isinstance(detail, str) and detail and detail not in text:
        nested = None
        with contextlib.suppress(json.JSONDecodeError):
            parsed = json.loads(detail)
            inner = parsed.get("error") if isinstance(parsed, dict) else None
            nested = inner.get("message") if isinstance(inner, dict) else None
        text = f"{text}: {nested or detail}"
    return text


RequestHandler = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any] | None]]
NotificationHandler = Callable[[str, dict[str, Any]], None]


class JsonRpcConnection:
    """A JSON-RPC 2.0 peer over a subprocess's stdin/stdout (one message per line)."""

    def __init__(
        self,
        proc: asyncio.subprocess.Process,
        on_request: RequestHandler,
        on_notification: NotificationHandler,
        on_raw: RawLineCallback | None,
    ) -> None:
        self._proc = proc
        self._on_request = on_request
        self._on_notification = on_notification
        self._on_raw = on_raw
        self._next_id = 0
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self.stderr_tail = ""
        self._reader = asyncio.create_task(self._read_stdout())
        self._stderr = asyncio.create_task(self._read_stderr())

    async def _send(self, message: dict[str, Any]) -> None:
        stdin = self._proc.stdin
        if stdin is None or stdin.is_closing():
            raise ConnectionLostError("agent input is closed")
        line = json.dumps({"jsonrpc": "2.0", **message}, ensure_ascii=False)
        if self._on_raw:
            self._on_raw(f">> {line}", "stdout")
        try:
            stdin.write(line.encode() + b"\n")
            await stdin.drain()
        except (BrokenPipeError, ConnectionResetError) as error:
            raise ConnectionLostError("agent input is closed") from error

    async def request(self, method: str, params: dict[str, Any]) -> Any:
        """Send a request and wait for its result.

        Raises
        ------
        AcpError
            If the agent answers with an error.
        ConnectionLostError
            If the agent exits first.
        """
        self._next_id += 1
        request_id = self._next_id
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        try:
            await self._send({"id": request_id, "method": method, "params": params})
            return await future
        finally:
            self._pending.pop(request_id, None)

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        """Send a notification (no answer expected)."""
        await self._send({"method": method, "params": params})

    async def _answer(self, request_id: Any, method: str, params: dict[str, Any]) -> None:
        try:
            result = await self._on_request(method, params)
        except Exception as error:  # an answer is owed whatever happens
            reply: dict[str, Any] = {
                "id": request_id,
                "error": {"code": -32603, "message": str(error)},
            }
        else:
            reply = (
                {"id": request_id, "result": result}
                if result is not None
                else {"id": request_id, "error": {"code": _METHOD_NOT_FOUND, "message": method}}
            )
        with contextlib.suppress(ConnectionLostError):
            await self._send(reply)

    def _dispatch(self, message: dict[str, Any]) -> None:
        method = message.get("method")
        raw_params = message.get("params")
        params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}
        if isinstance(method, str) and "id" in message:
            task = asyncio.create_task(self._answer(message["id"], method, params))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        elif isinstance(method, str):
            self._on_notification(method, params)
        elif isinstance(message.get("id"), int):
            future = self._pending.get(message["id"])
            if future is None or future.done():
                return
            if isinstance(message.get("error"), dict):
                future.set_exception(
                    AcpError(error_text(message["error"]), message["error"].get("code"))
                )
            else:
                future.set_result(message.get("result"))

    async def _read_stdout(self) -> None:
        stdout = self._proc.stdout
        buffer = b""
        try:
            while stdout is not None and (chunk := await stdout.read(_READ_CHUNK)):
                buffer += chunk
                *complete, buffer = buffer.split(b"\n")
                for raw in complete:
                    line = raw.decode(errors="replace").strip()
                    if not line:
                        continue
                    if self._on_raw:
                        self._on_raw(f"<< {line}", "stdout")
                    with contextlib.suppress(json.JSONDecodeError):
                        message = json.loads(line)
                        if isinstance(message, dict):
                            self._dispatch(message)
        finally:
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(ConnectionLostError("agent closed its output"))

    async def _read_stderr(self) -> None:
        stderr = self._proc.stderr
        while stderr is not None and (chunk := await stderr.read(_READ_CHUNK)):
            text = chunk.decode(errors="replace")
            self.stderr_tail = (self.stderr_tail + text)[-_STDERR_TAIL_CHARS:]
            if self._on_raw:
                for line in text.splitlines():
                    self._on_raw(line, "stderr")

    async def close(self) -> None:
        """Stop reading and drop pending answers."""
        for task in (self._reader, self._stderr, *self._tasks):
            task.cancel()
        await asyncio.gather(self._reader, self._stderr, *self._tasks, return_exceptions=True)
