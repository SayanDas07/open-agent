"""A crash never leaves a run marked as running."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest

from src.adapters.base import (
    AgentEvent,
    SessionHandle,
)
from src.store.store import Store
from src.utils.errors import UserError
from tests.engine_helpers import LINEAR, Env, writes
from tests.exec_helpers import request, service_for
from tests.fakes import FakeAdapter


async def test_cancel_of_a_run_whose_process_is_gone_marks_it_cancelled(env: Env) -> None:
    service = env.service(FakeAdapter("alpha", script=writes("feature.txt")))
    outcome = await env.run(service, LINEAR, {"task": "x"})
    env.store.runs.set_running(outcome.run_id, 999_999)
    assert "no live process" in service.cancel(outcome.run_id)
    run = env.store.runs.get(outcome.run_id)
    assert run is not None and run.status == "cancelled"
    with pytest.raises(UserError, match="not running"):
        service.cancel(outcome.run_id)


async def test_crash_mid_stream_never_leaves_a_running_run(store: Store, tmp_path: Path) -> None:
    def script(_text: str, _s: SessionHandle) -> Sequence[AgentEvent]:
        raise RuntimeError("adapter bug")

    service = service_for(FakeAdapter("alpha", script=script), store, tmp_path)
    with pytest.raises(RuntimeError, match="adapter bug"):
        await service.execute(request(tmp_path))
    (run_dir,) = (tmp_path / "runs").iterdir()
    run = store.runs.get(run_dir.name)
    assert run is not None
    assert run.status == "failed"
