"""Optional stdio MCP tools. The ACP worker launches only the requested tools."""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import stat
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

Line = Annotated[str, Field(pattern=r"^[^\r\n]*$")]


class FileInput(BaseModel):
    """A single relative file inside the worker's directory."""

    model_config = ConfigDict(strict=True, extra="forbid")
    path: Annotated[str, Field(min_length=1)]


class Search(FileInput):
    """Find a literal string in one file and return matching numbered lines."""

    query: Annotated[str, Field(min_length=1)]


class Replace(FileInput):
    """Replace one numbered line only if its current text matches expected."""

    line: Annotated[int, Field(ge=1)]
    expected: Line
    replacement: Line


_SCHEMA: dict[str, type[FileInput]] = {"search_lines": Search, "replace_line": Replace}


@contextlib.contextmanager
def _parent(root: Path, path: Path) -> Iterator[int]:
    if path.is_absolute() or not path.parts or {"..", ".git"} & set(path.parts):
        raise ValueError("Use a relative workspace file outside .git without '..'")
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    with contextlib.ExitStack() as cleanup:
        fd = os.open(root, flags)
        cleanup.callback(os.close, fd)
        for part in path.parts[:-1]:
            fd = os.open(part, flags, dir_fd=fd)
            cleanup.callback(os.close, fd)
        yield fd


def _edit(parent: int, name: str, before: os.stat_result, data: str, args: Replace) -> str:
    lines = data.splitlines(keepends=True)
    if args.line > len(lines):
        raise ValueError("Line missing. Search again for the current line number")
    old = lines[args.line - 1]
    text = old.rstrip("\r\n")
    if text == args.replacement:
        return "Already applied"
    if text != args.expected:
        raise ValueError("Line changed. Search again and supply its exact text in expected")
    lines[args.line - 1] = args.replacement + old[len(text) :]
    temp = ".openagent-" + secrets.token_hex(16)
    fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as dest:
            dest.writelines(lines)
            dest.flush()
            os.fchmod(fd, before.st_mode & 0o777)
            os.fsync(fd)
        current = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if (current.st_ino, current.st_ctime_ns) != (before.st_ino, before.st_ctime_ns):
            raise ValueError("File changed during edit. Search again before retrying")
        os.replace(temp, name, src_dir_fd=parent, dst_dir_fd=parent)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temp, dir_fd=parent)
    return "Applied"


def call(root: Path, args: FileInput, cap: int) -> str:
    """Operate on bounded UTF-8 text without following links or opening a shell."""
    path = Path(args.path)
    with _parent(root, path) as parent:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(path.name, flags, dir_fd=parent)
        with os.fdopen(fd, "rb") as source:
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                raise ValueError("Choose a regular file without hard links")
            if isinstance(args, Replace):
                payload = source.read(cap + 1)
                if len(payload) > cap:
                    raise ValueError("File exceeds the edit limit. Use a smaller file")
                return _edit(parent, path.name, before, payload.decode(), args)
            if not isinstance(args, Search):
                raise ValueError("Choose search_lines or replace_line")
            output = ""
            index = 0
            while raw := source.readline(cap + 1):
                index += 1
                if len(raw) > cap:
                    raise ValueError("Line exceeds the capture limit. Choose a smaller file")
                line = raw.decode()
                if args.query in line:
                    output += f"{index}: {line}"
                    if len(output) > cap:
                        return output[: cap - 32] + "\n[truncated; narrow the query]"
            return output or "No matches"


def reply(message: dict[str, Any], root: Path, enabled: list[str], cap: int) -> dict[str, Any]:
    """Implement only MCP initialization, ping, discovery and tool calls."""
    method = message.get("method")
    params = message.get("params") or {}
    if not isinstance(params, dict):
        raise ValueError("params must be an object")
    if method == "initialize":
        return {
            "protocolVersion": "2025-06-18",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "openagent-files", "version": "1"},
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {
            "tools": [
                {
                    "name": name,
                    "description": _SCHEMA[name].__doc__,
                    "inputSchema": _SCHEMA[name].model_json_schema(),
                }
                for name in enabled
            ]
        }
    if method != "tools/call":
        raise KeyError(method)
    failed = True
    try:
        name = params.get("name")
        if name not in enabled:
            raise ValueError("Choose a tool returned by tools/list for this node")
        args = _SCHEMA[name].model_validate(params.get("arguments"))
        text = call(root, args, cap)
        failed = False
    except ValidationError as error:
        text = "Correct the arguments: " + "; ".join(
            f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors()
        )
    except (ValueError, OSError) as error:
        text = f"{error}. Check the relative path and UTF-8 file contents"
    return {"content": [{"type": "text", "text": text[:cap]}], "isError": failed}


def main() -> None:
    """Process newline-delimited requests from the worker over stdio."""
    root, cap, *enabled = sys.argv[1:]
    for line in sys.stdin:
        response: dict[str, Any] = {"jsonrpc": "2.0", "id": None}
        try:
            message = json.loads(line)
            if not isinstance(message, dict) or "id" not in message:
                continue
            response["id"] = message["id"]
            response["result"] = reply(message, Path(root), enabled, int(cap))
        except KeyError:
            response["error"] = {"code": -32601, "message": "Unknown method"}
        except ValueError as error:
            response["error"] = {"code": -32602, "message": str(error)}
        print(json.dumps(response), flush=True)


if __name__ == "__main__":
    main()
