"""Workflow files (YAML, spec version 1): schema, loading and graph validation.

A workflow is a graph. ``start`` and ``end`` are reserved node names. Every
cycle must go through a loop edge, and every loop edge has a ``max``.
"""

from __future__ import annotations

import hashlib
import itertools
import re
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal, get_args

import yaml
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError

from src.adapters.base import EFFORT_PATTERN, MODEL_ID_PATTERN, PermissionLevel, ToolName
from src.adapters.profile import AGENT_ID_PATTERN
from src.config.settings import Seconds, format_validation_error, validation_issues
from src.utils.errors import UserError

SPEC_VERSION = 1
START, END = "start", "end"
RESERVED = frozenset({START, END, "inputs", "run"})
NODE_ID_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"
SESSION_NAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$"
NAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"

NodeId = Annotated[str, Field(pattern=NODE_ID_PATTERN)]

INPUT_REF_PATTERN = r"^\{\{\s*inputs\.([a-z][a-z0-9_]{0,63})\s*\}\}$"
"""``{{ inputs.NAME }}``: the value comes from a workflow input when the run starts."""
_INPUT_REF = re.compile(INPUT_REF_PATTERN)


def _or_input(pattern: str) -> str:
    return f"(?:{pattern})|(?:{INPUT_REF_PATTERN})"


AgentRef = Annotated[str, Field(pattern=_or_input(AGENT_ID_PATTERN))]
ModelRef = Annotated[str, Field(pattern=_or_input(MODEL_ID_PATTERN))]
EffortRef = Annotated[str, Field(pattern=_or_input(EFFORT_PATTERN))]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _input_shorthand(value: Any) -> Any:
    return {"type": value} if isinstance(value, str) else value


class InputSpec(_Strict):
    """One workflow input. ``task: string`` is shorthand for ``{type: string}``."""

    type: Literal["string", "number", "boolean"] = "string"
    description: str | None = None
    default: str | int | float | bool | None = None
    required: bool = True


class Defaults(_Strict):
    """Values every node inherits unless it sets its own."""

    agent: AgentRef | None = None
    model: ModelRef | None = None
    effort: EffortRef | None = None
    permissions: PermissionLevel | None = None
    timeout: Seconds | None = None
    retries: Annotated[int, Field(ge=0)] | None = None


class _Node(_Strict):
    wait: Literal["any", "all"] = "any"
    """``all``: run only after every incoming (non-loop) edge has fired: a join."""
    timeout: Seconds | None = None
    retries: Annotated[int, Field(ge=0)] | None = None
    description: str | None = None


class AgentNode(_Node):
    """A task for a coding agent."""

    type: Literal["agent"]
    task: Annotated[str, Field(min_length=1)]
    agent: AgentRef | None = None
    """An agent you added, or ``{{ inputs.NAME }}`` to choose it per run."""
    model: ModelRef | None = None
    effort: EffortRef | None = None
    permissions: PermissionLevel | None = None
    session: Annotated[str, Field(pattern=SESSION_NAME_PATTERN)] | None = None
    """Nodes with the same session name share one conversation."""
    produces: tuple[Annotated[str, Field(min_length=1)], ...] = ()
    """Files (relative to the worktree) the node must create; copied to artifacts."""
    output_schema: dict[str, dict[str, Any]] | None = None
    """Fields the agent must return as JSON, e.g. ``verdict: {enum: [pass, fail]}``."""
    tools: tuple[ToolName, ...] = ()
    verify: tuple[Annotated[str, Field(min_length=1)], ...] = ()
    """Explicit shell checks required before this agent node can succeed."""
    escalate: bool = False
    """When a tool is refused, ask you whether to re-run with more permissions."""


class ShellNode(_Node):
    """A shell command, run in the run's worktree."""

    type: Literal["shell"]
    run: Annotated[str, Field(min_length=1)]


class HumanNode(_Node):
    """A question for you; the run waits for the answer."""

    type: Literal["human"]
    prompt: Annotated[str, Field(min_length=1)]


Node = Annotated[AgentNode | ShellNode | HumanNode, Field(discriminator="type")]

NODE_MODELS: dict[str, type[AgentNode | ShellNode | HumanNode]] = {
    get_args(model.model_fields["type"].annotation)[0]: model
    for model in get_args(get_args(Node)[0])
}
"""Each node type (``agent``, ``shell``, ``human``) and its schema."""


class LoopSpec(_Strict):
    """Bounds a loop edge. ``on_max``: ``fail``, ``continue`` (skip the edge) or a node id."""

    max: Annotated[int, Field(ge=1)]
    on_max: str = "fail"


class EdgeSpec(_Strict):
    """A transition. Without ``when`` it always fires after a successful node."""

    from_: Annotated[str, Field(alias="from")]
    to: str
    when: str | None = None
    loop: LoopSpec | None = None

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


def _check_version(value: Any) -> Any:
    if value != SPEC_VERSION:
        raise ValueError(
            f"unsupported workflow version {value!r}; this openagent reads version {SPEC_VERSION}"
        )
    return value


class Workflow(_Strict):
    """A whole workflow file."""

    version: Annotated[int, BeforeValidator(_check_version)]
    name: Annotated[str, Field(pattern=NAME_PATTERN)]
    description: str | None = None
    inputs: dict[
        Annotated[str, Field(pattern=NODE_ID_PATTERN)],
        Annotated[InputSpec, BeforeValidator(_input_shorthand)],
    ] = Field(default_factory=dict)
    defaults: Defaults = Defaults()
    nodes: dict[NodeId, Node]
    edges: tuple[EdgeSpec, ...]

    def outgoing(self, node: str) -> list[tuple[int, EdgeSpec]]:
        """Edges leaving ``node``, with their index, in file order."""
        return [(i, e) for i, e in enumerate(self.edges) if e.from_ == node]

    def incoming_forward(self, node: str) -> list[int]:
        """Indexes of the non-loop edges entering ``node``."""
        return [i for i, e in enumerate(self.edges) if e.to == node and e.loop is None]


@dataclass(frozen=True, slots=True)
class LoadedWorkflow:
    """A parsed workflow and the file it came from."""

    workflow: Workflow
    path: Path
    digest: str


def parse_workflow(text: str, source: str) -> Workflow:
    """Parse and validate workflow YAML (schema and graph).

    Raises
    ------
    UserError
        With every problem found.
    """
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise UserError(f"{source}: invalid YAML: {error}") from error
    if not isinstance(raw, dict):
        raise UserError(f"{source}: a workflow must be a YAML mapping")
    try:
        workflow = Workflow.model_validate(raw)
    except ValidationError as error:
        raise UserError(format_validation_error(source, "workflow", error)) from error
    problems = graph_problems(workflow)
    if problems:
        raise UserError(
            f"{source}: invalid workflow graph:\n" + "\n".join(f"  {p}" for p in problems)
        )
    return workflow


def load_workflow(path: Path) -> LoadedWorkflow:
    """Read and validate a workflow file.

    Raises
    ------
    UserError
        If the file cannot be read or is invalid.
    """
    try:
        data = path.read_bytes()
    except OSError as error:
        raise UserError(f"cannot read {path}: {error}") from error
    workflow = parse_workflow(data.decode("utf-8", errors="replace"), str(path))
    return LoadedWorkflow(workflow, path.resolve(), hashlib.sha256(data).hexdigest())


def find_workflow(name_or_path: str, user_dir: Path, shipped_dir: Path) -> Path:
    """Resolve a workflow by path, or by name in the user's folder, then the library.

    Raises
    ------
    UserError
        If nothing matches.
    """
    candidate = Path(name_or_path).expanduser()
    if candidate.suffix in (".yaml", ".yml") or "/" in name_or_path:
        if candidate.is_file():
            return candidate.resolve()
        raise UserError(f"workflow file not found: {candidate}")
    for folder in (user_dir, shipped_dir):
        for suffix in (".yaml", ".yml"):
            path = folder / f"{name_or_path}{suffix}"
            if path.is_file():
                return path.resolve()
    available = ", ".join(sorted(n for n, _ in list_workflows(user_dir, shipped_dir))) or "none"
    raise UserError(f'no workflow named "{name_or_path}" (available: {available})')


def list_workflows(user_dir: Path, shipped_dir: Path) -> list[tuple[str, Path]]:
    """Every workflow by name; the user's files shadow the library's."""
    found: dict[str, Path] = {}
    for folder in (shipped_dir, user_dir):
        if folder.is_dir():
            for path in sorted([*folder.glob("*.yaml"), *folder.glob("*.yml")]):
                found[path.stem] = path
    return sorted(found.items())


@dataclass(frozen=True, slots=True)
class Problem:
    """One thing wrong with a workflow, and the nodes and edges (by index) it is about."""

    message: str
    nodes: tuple[str, ...] = ()
    edges: tuple[int, ...] = ()


def graph_problems(workflow: Workflow) -> list[str]:
    """Return every structural problem; an empty list means the graph is valid."""
    return [problem.message for problem in find_problems(workflow)]


def workflow_problems(raw: object) -> list[Problem]:
    """Every problem in workflow data, as read from YAML: schema first, then the graph.

    A workflow that does not match the schema is not checked as a graph, as in
    :func:`parse_workflow`.
    """
    if not isinstance(raw, dict):
        return [Problem("a workflow must be a YAML mapping")]
    try:
        workflow = Workflow.model_validate(raw)
    except ValidationError as error:
        return [_schema_problem(where, line) for where, line in validation_issues(error)]
    return find_problems(workflow)


def _schema_problem(where: tuple[str | int, ...], line: str) -> Problem:
    if len(where) >= 2 and where[0] == "nodes":
        return Problem(line, nodes=(str(where[1]),))
    if len(where) >= 2 and where[0] == "edges" and isinstance(where[1], int):
        return Problem(line, edges=(where[1],))
    return Problem(line)


def find_problems(workflow: Workflow) -> list[Problem]:
    """Every structural problem, each with the nodes and edges it is about."""
    problems: list[Problem] = []
    nodes = set(workflow.nodes)
    for node_id in nodes & RESERVED:
        problems.append(
            Problem(f'"{node_id}" is a reserved name and cannot be a node', nodes=(node_id,))
        )
    for index, edge in enumerate(workflow.edges):
        where = f"edge {index + 1} ({edge.from_} -> {edge.to})"
        at = (index,)
        if edge.from_ != START and edge.from_ not in nodes:
            problems.append(Problem(f"{where}: unknown node {edge.from_!r}", edges=at))
        if edge.to != END and edge.to not in nodes:
            problems.append(Problem(f"{where}: unknown node {edge.to!r}", edges=at))
        if edge.from_ == END or edge.to == START:
            problems.append(
                Problem(f"{where}: nothing leaves end and nothing enters start", edges=at)
            )
        if (
            edge.loop
            and edge.loop.on_max not in ("fail", "continue")
            and edge.loop.on_max not in nodes | {END}
        ):
            problems.append(
                Problem(
                    f"{where}: on_max must be fail, continue or a node, not {edge.loop.on_max!r}",
                    edges=at,
                )
            )
    if problems:
        return problems

    forward: dict[str, list[str]] = {n: [] for n in nodes | {START, END}}
    everything: dict[str, list[str]] = {n: [] for n in nodes | {START, END}}
    for edge in workflow.edges:
        everything[edge.from_].append(edge.to)
        if edge.loop is None:
            forward[edge.from_].append(edge.to)
    if not workflow.outgoing(START):
        problems.append(Problem("nothing leaves start", nodes=(START,)))
    reachable = _reachable(everything, START)
    for node_id in sorted(nodes - reachable):
        problems.append(Problem(f"node {node_id!r} cannot be reached from start", nodes=(node_id,)))
    if END not in reachable:
        problems.append(Problem("end cannot be reached from start", nodes=(END,)))
    cycle = _find_cycle(forward)
    if cycle:
        problems.append(
            Problem(
                "cycle without a loop edge: "
                + " -> ".join(cycle)
                + " (mark the edge going back with loop: {max: N})",
                nodes=tuple(dict.fromkeys(cycle)),
                edges=_cycle_edges(workflow, cycle),
            )
        )

    refs: list[tuple[str | None, str | None]] = [
        (None, workflow.defaults.agent),
        (None, workflow.defaults.model),
        (None, workflow.defaults.effort),
    ]
    for node_id, node in workflow.nodes.items():
        if isinstance(node, AgentNode):
            refs += [(node_id, node.agent), (node_id, node.model), (node_id, node.effort)]
    for owner, ref in refs:
        match = _INPUT_REF.fullmatch(ref or "")
        if match and match.group(1) not in workflow.inputs:
            problems.append(
                Problem(
                    f"{ref} refers to an input the workflow does not declare",
                    nodes=(owner,) if owner else (),
                )
            )

    session_nodes: dict[str, list[str]] = {}
    for node_id, node in workflow.nodes.items():
        if isinstance(node, AgentNode):
            if (node.agent or workflow.defaults.agent) is None:
                problems.append(
                    Problem(
                        f"node {node_id!r} has no agent (set agent, or defaults.agent)",
                        nodes=(node_id,),
                    )
                )
            if node.session:
                session_nodes.setdefault(node.session, []).append(node_id)
            for key, spec in (node.output_schema or {}).items():
                problems.extend(
                    Problem(message, nodes=(node_id,))
                    for message in _schema_problems(node_id, key, spec)
                )
        if node.wait == "all" and len(workflow.incoming_forward(node_id)) < 2:
            problems.append(
                Problem(
                    f"node {node_id!r} waits for all inputs but has fewer than two",
                    nodes=(node_id,),
                )
            )
    for name, members in sorted(session_nodes.items()):
        agents = {_agent_of(workflow, node_id) for node_id in members}
        if len(agents) > 1:
            problems.append(
                Problem(
                    f"session {name!r} is shared by different agents: "
                    f"{', '.join(sorted(map(str, agents)))}",
                    nodes=tuple(members),
                )
            )
    return problems


def _agent_of(workflow: Workflow, node_id: str) -> str | None:
    node = workflow.nodes[node_id]
    return node.agent if isinstance(node, AgentNode) and node.agent else workflow.defaults.agent


def _cycle_edges(workflow: Workflow, cycle: list[str]) -> tuple[int, ...]:
    found: list[int] = []
    for source, target in itertools.pairwise(cycle):
        for index, edge in enumerate(workflow.edges):
            if edge.from_ == source and edge.to == target and edge.loop is None:
                found.append(index)
                break
    return tuple(found)


_SCHEMA_TYPES = frozenset({"string", "number", "integer", "boolean", "array", "object"})


def _schema_problems(node_id: str, key: str, spec: dict[str, Any]) -> list[str]:
    allowed = {"type", "enum", "items", "description"}
    problems = [
        f"node {node_id!r} output {key!r}: unknown keyword {k!r}"
        for k in sorted(set(spec) - allowed)
    ]
    if "type" in spec and spec["type"] not in _SCHEMA_TYPES:
        problems.append(f"node {node_id!r} output {key!r}: unknown type {spec['type']!r}")
    if "enum" in spec and not (isinstance(spec["enum"], list) and spec["enum"]):
        problems.append(f"node {node_id!r} output {key!r}: enum must be a non-empty list")
    if "type" not in spec and "enum" not in spec:
        problems.append(f"node {node_id!r} output {key!r}: needs a type or an enum")
    return problems


def _reachable(graph: dict[str, list[str]], start: str) -> set[str]:
    seen = {start}
    queue = deque([start])
    while queue:
        for nxt in graph.get(queue.popleft(), []):
            if nxt not in seen:
                seen.add(nxt)
                queue.append(nxt)
    return seen


def _find_cycle(graph: dict[str, list[str]]) -> list[str] | None:
    color: dict[str, int] = {}
    stack: list[str] = []

    def visit(node: str) -> list[str] | None:
        color[node] = 1
        stack.append(node)
        for nxt in graph.get(node, []):
            if color.get(nxt) == 1:
                return [*stack[stack.index(nxt) :], nxt]
            if color.get(nxt) is None and (found := visit(nxt)):
                return found
        stack.pop()
        color[node] = 2
        return None

    for node in sorted(graph):
        if color.get(node) is None and (found := visit(node)):
            return found
    return None


def resolve_workflow(workflow: Workflow, inputs: dict[str, Any]) -> Workflow:
    """Replace ``{{ inputs.NAME }}`` in agent, model and effort fields with input values.

    Raises
    ------
    UserError
        If an input is missing, or its value is not a valid agent, model or effort.
    """
    checks = {"agent": AGENT_ID_PATTERN, "model": MODEL_ID_PATTERN, "effort": EFFORT_PATTERN}

    def resolve(value: str | None, what: str, where: str) -> str | None:
        match = _INPUT_REF.fullmatch(value or "")
        if value is None or match is None:
            return value
        name = match.group(1)
        if inputs.get(name) in (None, ""):
            raise UserError(f'{where}: the {what} comes from input "{name}"; pass -i {name}=...')
        resolved = str(inputs[name])
        if not re.fullmatch(checks[what], resolved):
            raise UserError(f'{where}: input {name}="{resolved}" is not a valid {what} name')
        return resolved

    def fields(item: Defaults | AgentNode, where: str) -> dict[str, str | None]:
        return {key: resolve(getattr(item, key), key, where) for key in checks}

    defaults = workflow.defaults.model_copy(update=fields(workflow.defaults, "defaults"))
    nodes: dict[str, AgentNode | ShellNode | HumanNode] = {
        node_id: node.model_copy(update=fields(node, f'node "{node_id}"'))
        if isinstance(node, AgentNode)
        else node
        for node_id, node in workflow.nodes.items()
    }
    return workflow.model_copy(update={"defaults": defaults, "nodes": nodes})
