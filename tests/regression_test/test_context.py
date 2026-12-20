"""Each prompt carries the right context: nothing lost in a loop, nothing leaked."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from src.adapters.base import (
    AgentEvent,
    ContextEvent,
    DoneEvent,
    SessionHandle,
    Usage,
)
from src.engine.runner import HumanAnswer
from src.harness.exec_service import SessionRef
from src.store.store import Store
from tests.engine_helpers import LOOP, PARALLEL, Env, Human, builds_on, done, writes
from tests.exec_helpers import request, service
from tests.fakes import FakeAdapter


async def test_a_loop_without_a_session_passes_the_last_answer_forward(env: Env) -> None:
    flow = (
        LOOP.replace("    session: builder\n", "")
        .replace("fix: {{ test.stdout }}", "fix: {{ test.stdout }}last: {{ build.output }}")
        .replace("LIMIT", "5")
        .replace("ON_MAX", "fail")
    )
    agent = FakeAdapter("alpha", script=builds_on(2))
    outcome = await env.run(env.service(agent), flow)
    assert outcome.status == "succeeded", outcome.error
    second = agent.prompts[1].text
    assert second == "fix: not-yet\nlast: call 1"  # no history, only the last answer
    assert agent.prompts[0].session is not agent.prompts[1].session


async def test_isolated_lanes_do_not_share_named_sessions(env: Env) -> None:
    def write(text: str, handle: SessionHandle) -> Sequence[AgentEvent]:
        return writes(f"{text}.txt")(text, handle)

    agent = FakeAdapter("alpha", script=write)
    flow = PARALLEL.replace("agent: beta", "agent: alpha").replace(
        "task:", "session: explorer, task:"
    )
    result = await env.run(env.service(agent), flow)
    assert result.status == "succeeded"
    assert len({p.session.agent_session_id for p in agent.prompts}) == 2


async def test_a_rejected_plan_is_replanned_with_the_previous_plan_and_feedback(env: Env) -> None:
    plans = iter(["plan A", "plan B"])
    agent = FakeAdapter(
        "alpha",
        script=lambda text, _s: done(next(plans) if text.startswith("Plan") else "built"),
    )
    text = """
version: 1
name: replan
defaults: {agent: alpha}
nodes:
  plan:
    type: agent
    permissions: read
    task: |
      Plan it.
      {% if plan.output %}Your previous plan: {{ plan.output }}
      It was sent back: {{ check.comment }}{% endif %}
  check: {type: human, prompt: "Approve {{ plan.output }}?"}
  build: {type: agent, task: "Build {{ plan.output }}"}
edges:
  - {from: start, to: plan}
  - {from: plan, to: check}
  - {from: check, to: plan, when: "not check.approved", loop: {max: 3, on_max: fail}}
  - {from: check, to: build, when: "check.approved"}
  - {from: build, to: end}
"""
    human = Human([HumanAnswer(False, "too big"), HumanAnswer(True)])
    outcome = await env.run(env.service(agent), text, human=human)
    assert outcome.status == "succeeded", outcome.error
    first, second, build = (p.text for p in agent.prompts)
    assert "previous plan" not in first
    assert "Your previous plan: plan A" in second and "It was sent back: too big" in second
    assert build == "Build plan B"


async def test_with_agent_memory_the_agent_compacts_its_own_context(
    store: Store, tmp_path: Path
) -> None:
    events: list[AgentEvent] = [ContextEvent(1000, 1024), DoneEvent("end_turn", "ok")]
    adapter = FakeAdapter("alpha", script=lambda *_: events)
    runner = service(adapter, store, tmp_path, 'memory = "agent"')
    first = await runner.execute(request(tmp_path))
    second = await runner.execute(
        request(tmp_path, continue_session=SessionRef(first.run_id, "main"), prompt="next")
    )
    assert first.agent_session_id == second.agent_session_id
    assert adapter.prompts[-1].text == "next"


async def test_reported_input_tokens_alone_do_not_trigger_compaction(
    store: Store, tmp_path: Path
) -> None:
    # Input tokens count every internal turn of the agent, not what stays in context.
    event = DoneEvent("end_turn", "ok", Usage(input_tokens=10_000_000))
    adapter = FakeAdapter("alpha", script=lambda *_: [event])
    runner = service(adapter, store, tmp_path, 'memory = "agent"\nautocompact = true')
    first = await runner.execute(request(tmp_path))
    second = await runner.execute(
        request(tmp_path, continue_session=SessionRef(first.run_id, "main"), prompt="next")
    )
    assert first.agent_session_id == second.agent_session_id
