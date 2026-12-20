"""The optional file tools offered to agents."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from src.adapters.file_tools import reply


def test_file_tools_are_scoped_strict_and_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "test.txt"
    path.write_bytes(b"one\r\ntwo\r\n")
    enabled = ["search_lines"]
    listing = reply({"method": "tools/list"}, tmp_path, enabled, 1024)
    assert [t["name"] for t in listing["tools"]] == enabled

    def invoke(name: str, **args: Any) -> dict[str, Any]:
        params = {"name": name, "arguments": {"path": "test.txt", **args}}
        return reply({"method": "tools/call", "params": params}, tmp_path, enabled, 1024)

    assert "2: two" in str(invoke("search_lines", query="two"))
    edit = {"expected": "two", "replacement": "three"}
    assert invoke("replace_line", line=2, **edit)["isError"]
    enabled.append("replace_line")
    assert invoke("replace_line", line="2", **edit)["isError"]
    assert invoke("replace_line", line=2, extra=True, **edit)["isError"]
    assert invoke("replace_line", line=1, **edit)["isError"]
    assert not invoke("replace_line", line=2, **edit)["isError"]
    inode = path.stat().st_ino
    assert "Already applied" in str(invoke("replace_line", line=2, **edit))
    assert path.stat().st_ino == inode
    assert path.read_bytes() == b"one\r\nthree\r\n"
    (tmp_path / "link").symlink_to(path)
    for name in ("link", "../test.txt", str(path), ".git/config"):
        assert invoke("search_lines", query="three", path=name)["isError"]
