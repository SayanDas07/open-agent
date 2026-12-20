"""Workflow runs end to end: real git worktrees, scripted agents and humans."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from src.adapters.base import (
    AgentEvent,
    ErrorEvent,
    PermissionDeniedEvent,
    PermissionLevel,
    SessionHandle,
)
from src.engine.runner import HumanAnswer
from src.utils.errors import UserError
from tests.conftest import git
from tests.engine_helpers import LINEAR, LOOP, PARALLEL, REVIEW, Env, Human, builds_on, done, writes
from tests.fakes import FakeAdapter, request_of


def head(path: Path) -> str:
    return git(path, "rev-parse", "HEAD")


# --- the happy path --------------------------------------------------------------


async def test_linear_run_works_on_its_own_branch(env: Env) -> None:
    agent = FakeAdapter("alpha", script=writes("feature.txt"))
    before = head(env.repo)
    outcome = await env.run(env.service(agent), LINEAR, {"task": "add a feature"})

    assert outcome.status == "succeeded", outcome.error
    assert agent.prompts[0].text == "Do: add a feature"
    assert agent.prompts[0].session.options.cwd == outcome.worktree
    assert agent.prompts[0].session.options.permissions is PermissionLevel.EDIT  # config default
    # The user's folder and branch are untouched; the work is on the run branch.
    assert head(env.repo) == before and not (env.repo / "feature.txt").exists()
    assert git(env.repo, "show", f"{outcome.branch}:feature.txt") == "x"
    assert "feature.txt" in outcome.diff_stat
    rows = env.store.node_runs.list_by_run(outcome.run_id)
    assert [(r.node_id, r.status) for r in rows] == [("build", "succeeded"), ("check", "succeeded")]
    assert rows[0].commit_sha and rows[1].output["stdout"].strip() == "found-it"
    run = env.store.runs.get(outcome.run_id)
    assert run is not None and run.status == "succeeded" and run.pid is None
    log = (outcome.run_dir / "events.jsonl").read_text()
    assert '"run_started"' in log and '"run_finished"' in log


async def test_merge_and_discard(env: Env) -> None:
    service = env.service(FakeAdapter("alpha", script=writes("feature.txt")))
    outcome = await env.run(service, LINEAR, {"task": "x"})
    assert "merged" in await service.merge(outcome.run_id)
    assert (env.repo / "feature.txt").exists()
    with pytest.raises(UserError, match="already merged"):
        await service.merge(outcome.run_id)
    assert "removed 1 worktree" in await service.discard(outcome.run_id)
    assert git(env.repo, "branch", "--list", "openagent/*") == ""
    assert outcome.run_dir.exists()  # logs are kept


# --- loops ---------------------------------------------------------------------------


async def test_loop_runs_until_the_check_passes(env: Env) -> None:
    agent = FakeAdapter("alpha", script=builds_on(3))
    outcome = await env.run(
        env.service(agent), LOOP.replace("LIMIT", "5").replace("ON_MAX", "fail")
    )
    assert outcome.status == "succeeded", outcome.error
    assert [request_of(p.text) for p in agent.prompts] == [
        "build",
        "fix: not-yet\n",
        "fix: not-yet\n",
    ]
    assert "<request>\nbuild\n</request>" in agent.prompts[1].text  # openagent's history
    # A named session continues across rounds.
    assert not agent.prompts[0].session.established or agent.prompts[0].session.agent_session_id
    assert agent.prompts[1].session.established
    statuses = env.node_statuses(outcome.run_id)
    assert ("build", 2, 1, "succeeded") in statuses and ("test", 2, 1, "succeeded") in statuses


async def test_loop_limit_can_go_to_another_node(env: Env) -> None:
    text = LOOP.replace("LIMIT", "1").replace("ON_MAX", "end")
    outcome = await env.run(env.service(FakeAdapter("alpha", script=builds_on(99))), text)
    assert outcome.status == "succeeded"


async def test_retries_rerun_a_failed_node(env: Env) -> None:
    text = """
version: 1
name: retry
nodes:
  flaky: {type: shell, retries: 1, run: "if [ -f seen ]; then echo ok; else touch seen; exit 3; fi"}
edges:
  - {from: start, to: flaky}
  - {from: flaky, to: end}
"""
    outcome = await env.run(env.service(), text)
    assert outcome.status == "succeeded"
    assert env.node_statuses(outcome.run_id) == [
        ("flaky", 0, 1, "failed"),
        ("flaky", 0, 2, "succeeded"),
    ]


async def test_failure_follows_an_explicit_failure_edge(env: Env) -> None:
    text = """
version: 1
name: recover
defaults: {agent: alpha}
nodes:
  risky: {type: shell, run: "exit 4"}
  recover: {type: agent, task: "risky failed with {{ risky.exit_code }}"}
edges:
  - {from: start, to: risky}
  - {from: risky, to: end}
  - {from: risky, to: recover, when: "risky.status == 'failed'"}
  - {from: recover, to: end}
"""
    agent = FakeAdapter("alpha")
    outcome = await env.run(env.service(agent), text)
    assert outcome.status == "succeeded"
    assert agent.prompts[0].text == "risky failed with 4"


async def test_unhandled_failure_stops_the_run_and_resume_retries_it(env: Env) -> None:
    calls = {"n": 0}

    def flaky(_text: str, _s: SessionHandle) -> list[AgentEvent]:
        calls["n"] += 1
        return [ErrorEvent("rate limited")] if calls["n"] == 1 else done("fine")

    service = env.service(FakeAdapter("alpha", script=flaky))
    text = LINEAR.replace('run: "test -f feature.txt && echo found-it"', 'run: "true"')
    outcome = await env.run(service, text, {"task": "x"})
    assert outcome.status == "failed" and outcome.error == "node 'build' failed: rate limited"
    resumed = await service.resume(
        outcome.run_id, human=Human(), emit=lambda *_: None, stop=asyncio.Event(), warn=None
    )
    assert resumed.status == "succeeded"
    assert env.node_statuses(outcome.run_id)[-1] == ("check", 0, 1, "succeeded")


# --- structured output -------------------------------------------------------------


async def test_structured_output_is_retried_then_drives_edges(env: Env) -> None:
    replies = iter(["I think it is fine", '```json\n{"verdict": "fail"}\n```'])
    agent = FakeAdapter("alpha", script=lambda _t, _s: done(next(replies)))
    outcome = await env.run(env.service(agent), REVIEW)
    assert outcome.status == "succeeded", outcome.error
    assert "verdict: one of" in agent.prompts[0].text
    assert request_of(agent.prompts[1].text).startswith(
        "Your last reply did not include valid JSON"
    )
    assert "I think it is fine" in agent.prompts[1].text  # the history came along
    assert [n for n, *_ in env.node_statuses(outcome.run_id)] == ["review", "fixed"]
    review = env.store.node_runs.list_by_run(outcome.run_id)[0]
    assert review.output["verdict"] == "fail"


async def test_structured_output_that_never_matches_fails(env: Env) -> None:
    agent = FakeAdapter("alpha", script=lambda _t, _s: done("no json"))
    outcome = await env.run(env.service(agent), REVIEW)
    assert outcome.status == "failed"
    assert "output did not match output_schema" in (outcome.error or "")


@pytest.mark.parametrize(("written", "status"), [("plan.md", "succeeded"), ("x.md", "failed")])
async def test_a_node_must_create_the_files_it_produces(
    env: Env, written: str, status: str
) -> None:
    text = """
version: 1
name: files
nodes:
  work: {type: agent, agent: alpha, task: write it, produces: [plan.md]}
edges:
  - {from: start, to: work}
  - {from: work, to: end}
"""
    outcome = await env.run(env.service(FakeAdapter("alpha", script=writes(written))), text)
    assert outcome.status == status
    assert status == "succeeded" or "plan.md" in (outcome.error or "")


# --- parallel branches -------------------------------------------------------------


async def test_parallel_branches_get_their_own_worktrees_and_merge_at_the_join(env: Env) -> None:
    left = FakeAdapter("alpha", script=writes("left.txt", "L\n"), delay=0.05)
    right = FakeAdapter("beta", script=writes("right.txt", "R\n"), delay=0.05)
    outcome = await env.run(env.service(left, right), PARALLEL)
    assert outcome.status == "succeeded", outcome.error
    assert left.prompts[0].session.options.cwd != right.prompts[0].session.options.cwd
    join = env.store.node_runs.list_by_run(outcome.run_id)[-1]
    assert join.node_id == "join" and join.output["stdout"] == "L\nR\n"
    files = git(env.repo, "ls-tree", "--name-only", outcome.branch).split()
    assert {"left.txt", "right.txt"} <= set(files)
    branches = git(env.repo, "for-each-ref", "--format=%(refname:short)", "refs/heads/openagent/")
    assert sorted(branches.split()) == sorted(
        [outcome.branch, f"{outcome.branch}--left", f"{outcome.branch}--right"]
    )


async def test_conflicting_branches_fail_at_the_join(env: Env) -> None:
    left = FakeAdapter("alpha", script=writes("same.txt", "L\n"))
    right = FakeAdapter("beta", script=writes("same.txt", "R\n"))
    outcome = await env.run(env.service(left, right), PARALLEL)
    assert outcome.status == "failed"
    assert "merge conflict" in (outcome.error or "")


# --- people ------------------------------------------------------------------------


APPROVE = """
version: 1
name: approve
nodes:
  ask: {type: human, prompt: "Ship {{ inputs.what }}?"}
  ship: {type: shell, run: "echo shipped"}
inputs: {what: string}
edges:
  - {from: start, to: ask}
  - {from: ask, to: ship, when: "ask.approved"}
  - {from: ship, to: end}
"""


async def test_human_node_waits_then_resume_asks_again(env: Env) -> None:
    service = env.service()
    outcome = await env.run(service, APPROVE, {"what": "v2"}, human=Human([None]))
    assert outcome.status == "waiting"
    run = env.store.runs.get(outcome.run_id)
    assert run is not None and run.status == "waiting"
    human = Human([HumanAnswer(True, "go")])
    resumed = await service.resume(
        outcome.run_id, human=human, emit=lambda *_: None, stop=asyncio.Event(), warn=None
    )
    assert resumed.status == "succeeded"
    assert human.asked == ["Ship v2?"]


async def test_rejection_without_a_matching_edge_ends_the_run(env: Env) -> None:
    outcome = await env.run(
        env.service(), APPROVE, {"what": "v2"}, human=Human([HumanAnswer(False)])
    )
    assert outcome.status == "failed"
    assert "no edge led anywhere" in (outcome.error or "")


async def test_permission_escalation_reruns_with_more_permissions(env: Env) -> None:
    def script(_text: str, session: SessionHandle) -> list[AgentEvent]:
        if session.options.permissions is PermissionLevel.READ:
            return [PermissionDeniedEvent("Write"), *done("could not write")]
        return done("wrote")

    agent = FakeAdapter("alpha", script=script)
    text = """
version: 1
name: esc
nodes:
  work: {type: agent, agent: alpha, permissions: read, escalate: true, task: write it}
edges:
  - {from: start, to: work}
  - {from: work, to: end}
"""
    human = Human(confirms=[True])
    outcome = await env.run(env.service(agent), text, human=human)
    assert outcome.status == "succeeded"
    assert [p.session.options.permissions for p in agent.prompts] == [
        PermissionLevel.READ,
        PermissionLevel.EDIT,
    ]
    assert "Re-run it with permissions=edit" in human.asked[0]


# --- cancel and resume -------------------------------------------------------------


async def test_cancel_keeps_state_and_resume_finishes(env: Env) -> None:
    agent = FakeAdapter("alpha", script=writes("feature.txt"), delay=0.3)
    service = env.service(agent)
    stop = asyncio.Event()
    asyncio.get_running_loop().call_later(0.1, stop.set)
    outcome = await env.run(service, LINEAR, {"task": "x"}, stop=stop)
    assert outcome.status == "cancelled"
    run = env.store.runs.get(outcome.run_id)
    assert (
        run is not None and run.status == "cancelled" and run.state["queue"][0]["node"] == "build"
    )

    fast = FakeAdapter("alpha", script=writes("feature.txt"))
    resumed = await env.service(fast).resume(
        outcome.run_id, human=Human(), emit=lambda *_: None, stop=asyncio.Event(), warn=None
    )
    assert resumed.status == "succeeded"
    assert len(fast.prompts) == 1


async def test_resume_refuses_finished_or_unknown_runs(env: Env) -> None:
    service = env.service(FakeAdapter("alpha", script=writes("feature.txt")))
    outcome = await env.run(service, LINEAR, {"task": "x"})
    with pytest.raises(UserError, match="already succeeded"):
        await service.resume(
            outcome.run_id, human=Human(), emit=lambda *_: None, stop=asyncio.Event(), warn=None
        )
    with pytest.raises(UserError, match="no run"):
        await service.resume(
            "nope", human=Human(), emit=lambda *_: None, stop=asyncio.Event(), warn=None
        )


# --- preflight ----------------------------------------------------------------------


async def test_preflight_rejects_problems_before_creating_anything(
    env: Env, tmp_path: Path
) -> None:
    service = env.service(FakeAdapter("alpha"))
    with pytest.raises(UserError, match='missing input "task"'):
        await service.prepare(env.write(LINEAR), {}, env.repo, None)
    with pytest.raises(UserError, match='unknown agent "beta"'):
        await service.prepare(env.write(PARALLEL), {}, env.repo, None)
    with pytest.raises(UserError, match="not inside a git repository"):
        await service.prepare(env.write(LINEAR), {"task": "x"}, tmp_path / "data", None)
    bad_model = LINEAR.replace('task: "Do', 'model: nope, task: "Do')
    with pytest.raises(UserError, match=r'node "build": .*no model "nope"'):
        await service.prepare(env.write(bad_model), {"task": "x"}, env.repo, None)
    assert env.store.runs.list(10) == []


async def test_dirty_repo_warns(env: Env) -> None:
    (env.repo / "README.md").write_text("changed\n")
    await env.service(FakeAdapter("alpha")).prepare(
        env.write(LINEAR), {"task": "x"}, env.repo, env.warnings.append
    )
    assert any("uncommitted changes" in w for w in env.warnings)


async def test_events_are_logged_and_emitted(env: Env) -> None:
    outcome = await env.run(
        env.service(FakeAdapter("alpha", script=writes("feature.txt"))), LINEAR, {"task": "x"}
    )
    kinds = [e.get("type") if isinstance(e, dict) else type(e).__name__ for _, e in env.events]
    assert "node_started" in kinds and "TextEvent" in kinds and "committed" in kinds
    lines = [json.loads(x) for x in (outcome.run_dir / "events.jsonl").read_text().splitlines()]
    assert {"build", "check"} <= {line["node"] for line in lines if line.get("node")}


async def test_agents_can_be_chosen_per_run_by_inputs(env: Env) -> None:
    text = """
version: 1
name: chosen
inputs: {who: string}
nodes:
  work: {type: agent, agent: "{{ inputs.who }}", task: hello}
edges:
  - {from: start, to: work}
  - {from: work, to: end}
"""
    alpha, beta = FakeAdapter("alpha"), FakeAdapter("beta")
    outcome = await env.run(env.service(alpha, beta), text, {"who": "beta"})
    assert outcome.status == "succeeded"
    assert (len(alpha.prompts), len(beta.prompts)) == (0, 1)
    with pytest.raises(UserError, match='unknown agent "gamma"'):
        await env.service(alpha).prepare(env.write(text), {"who": "gamma"}, env.repo, None)


async def test_verification_blocks_success_and_keeps_full_artifacts(env: Env) -> None:
    agent = FakeAdapter("alpha", script=writes("feature.txt"))
    flow = LINEAR.replace(
        'task: "Do:', 'verify: ["test -f feature.txt", "echo bad >&2 && exit 3"], task: "Do:'
    )
    outcome = await env.run(env.service(agent), flow, {"task": "x"})
    assert outcome.status == "failed" and "verification failed" in (outcome.error or "")
    assert env.node_statuses(outcome.run_id) == [("build", 0, 1, "failed")]
    path = outcome.run_dir / "artifacts/build/r0-a1/verify-1/stderr.txt"
    assert path.read_text() == "bad\n"


async def test_shell_keeps_only_byte_tail_in_state_and_full_artifacts(env: Env) -> None:
    env.settings = env.settings.model_copy(
        update={"run": env.settings.run.model_copy(update={"capture_bytes": 1024})}
    )
    flow = LINEAR.replace("test -f feature.txt && echo found-it", "printf '%04096dend' 1")
    outcome = await env.run(env.service(FakeAdapter("alpha")), flow, {"task": "x"})
    assert outcome.status == "succeeded"
    check = env.store.node_runs.list_by_run(outcome.run_id)[-1]
    path = outcome.run_dir / "artifacts/check/r0-a1/stdout.txt"
    assert path.stat().st_size == 4099
    assert len(check.output["stdout"]) == 1024
    assert check.output["stdout"] == path.read_text()[-1024:]
