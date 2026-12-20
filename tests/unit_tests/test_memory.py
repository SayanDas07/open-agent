"""How the history is split and composed."""

from __future__ import annotations

from pathlib import Path

from src.config.settings import parse_settings
from src.harness.memory import Memory, tool_list
from src.store.store import Store


def test_recent_turns_stay_in_full_and_tools_are_bounded(store: Store, tmp_path: Path) -> None:
    now = "2026-01-01T00:00:00Z"
    store.runs.create("r1", {}, str(tmp_path), now)
    store.sessions.create("s1", "r1", "main", "alpha", None, now)
    memory = Memory(store, "s1", parse_settings("", "t").harness)
    for word in ("old", "mid", "new"):
        memory.record(word, word * 200, ["Read a", "Read a", "Edit b"])
    fold, keep = memory.split()
    assert [t.request for t in fold + keep] == ["old", "mid", "new"]
    assert keep and keep[-1].request == "new"
    assert memory.split(force=True) == (memory.turns(), [])
    assert memory.turns()[0].tools == ("Read a", "Edit b")
    assert len(tool_list([f"t{i}" for i in range(50)])) == 21
    assert memory.compose("next").endswith("Current request:\nnext")
