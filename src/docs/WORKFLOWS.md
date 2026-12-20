# openagent: Workflows

A workflow is a YAML file that describes work as a graph. Nodes do the work; edges say
what happens next.

[Design](DESIGN.md) | [Work process](WORK-PROCESS.md) | [Harness](HARNESS.md) | [Commands](COMMANDS.md)

## Contents

- [Create your own, step by step](#create-your-own-step-by-step)
- [A complete example](#a-complete-example)
- [The shipped workflows](#the-shipped-workflows)
- [File structure](#file-structure)
- [Nodes](#nodes)
- [Passing data between nodes](#passing-data-between-nodes)
- [Edges](#edges)
- [Loops](#loops)
- [Parallel branches](#parallel-branches)
- [Structured output](#structured-output)
- [Sessions](#sessions)
- [Choosing agent, model and effort](#choosing-agent-model-and-effort)
- [Validation](#validation)
- [Common mistakes](#common-mistakes)

## Create your own, step by step

You need three things: the **steps** (nodes), **what follows what** (edges), and the
**values you want to give at the start** (inputs).

```mermaid
flowchart LR
    a["1. List the steps<br/>on paper"] --> b["2. Write the file"]
    b --> c["3. Check it"]
    c --> d["4. Add checks<br/>and loops"]
    d --> e["5. Run it"]
    e -->|improve the tasks| b
```

**1. List the steps.** Ask for each step: who does it (an agent, a command or you), what does
it need to know, and what happens if it fails? This guide builds the smallest useful loop: an
agent writes code, then your tests run, and the agent fixes the code until they pass.

**2. Write the file.** Workflows are in `~/.config/openagent/workflows/`. Create
`my-flow.yaml` there, with one step first:

```yaml
version: 1
name: my-flow
description: An agent writes code.

inputs:
  task: string
  coder: string

nodes:
  code:
    type: agent
    agent: "{{ inputs.coder }}"
    task: "Do this in the repository: {{ inputs.task }}"

edges:
  - { from: start, to: code }
  - { from: code, to: end }
```

Every workflow begins at `start` and finishes at `end`. `{{ inputs.task }}` is replaced by
the value you give when you run it.

Instead of an empty file, you can start from a copy of a shipped workflow:
`openagent init my-flow --from fix-tests`. In the chat, `/workflows`
shows how to do that.

**3. Check it.** Nothing is run yet:

```bash
openagent validate my-flow -i coder=my-agent
openagent graph my-flow
```

`validate` names the mistake if there is one. `my-agent` is the name you chose in
`openagent agents add`.

**4. Add a check and a loop.** Add a `test` step, send failures back to `code`, and tell the
agent what went wrong:

```yaml
version: 1
name: my-flow
description: An agent writes code until the tests pass.

inputs:
  task: string
  coder: string
  test_command: string

nodes:
  code:
    type: agent
    agent: "{{ inputs.coder }}"
    task: |
      Do this in the repository: {{ inputs.task }}
      {% if test.exit_code %}
      Your earlier changes are in the files, but the tests fail. Fix the code:
      {{ test.stdout }}
      {{ test.stderr }}
      {% endif %}

  test:
    type: shell
    run: "{{ inputs.test_command }}"

edges:
  - { from: start, to: code }
  - { from: code, to: test }
  - { from: test, to: code, when: "test.exit_code != 0", loop: { max: 3, on_max: fail } }
  - { from: test, to: end, when: "test.exit_code == 0" }
```

```mermaid
flowchart LR
    s((start)) --> code["code<br/>agent"]
    code --> test[["test<br/>shell"]]
    test -->|"failed<br/>loop, max 3"| code
    test -->|passed| e((end))
```

The two edges that leave `test` cover both results. An edge that goes back always needs a
`loop` with a `max`.

**5. Run it** in your project, after committing your work:

```bash
openagent validate my-flow -i coder=my-agent -i test_command="pytest -q"
openagent run my-flow "add a logout button" -i coder=my-agent -i test_command="pytest -q"
```

You can also keep the file in your project and give its path:
`openagent run ./my-flow.yaml ...`.

**Where to go next**

| To add | Use | See |
|---|---|---|
| Another agent | A new agent node with its own input | [Choosing agent, model and effort](#choosing-agent-model-and-effort) |
| A validator whose answer decides | `output_schema` | [Structured output](#structured-output) |
| Your approval | A `human` node | [Nodes](#nodes) |
| Steps at the same time | Two edges from one node, and `wait: all` | [Parallel branches](#parallel-branches) |

The next section shows a larger workflow with three agents.

## A complete example

One agent plans, another codes, a third validates. Code and validate loop until the
validator passes the change.

```mermaid
flowchart LR
    s((start)) --> plan["plan<br/>read"]
    plan -->|"plan.output"| code["code<br/>edit"]
    code --> validate["validate<br/>read"]
    validate -->|"verdict == fail<br/>loop, max 3"| code
    validate -->|"verdict == pass"| e((end))
```

```yaml
version: 1
name: plan-code-validate
description: One agent plans, one codes, one validates until it passes.

inputs:
  task: { type: string, description: What to build }
  planner: { type: string, description: Agent that plans }
  coder: { type: string, description: Agent that writes the code }
  validator: { type: string, description: Agent that checks the result }

nodes:
  plan:
    type: agent
    agent: "{{ inputs.planner }}"
    permissions: read
    task: |
      Plan this change: {{ inputs.task }}
      Do not change any files.

  code:
    type: agent
    agent: "{{ inputs.coder }}"
    permissions: edit
    task: |
      Implement this plan:
      {{ plan.output }}
      {% if validate.verdict == 'fail' %}
      Your earlier changes are already in the files. You said:
      {{ code.output }}
      The validator found these issues. Fix them:
      {% for issue in validate.issues %}- {{ issue }}
      {% endfor %}
      {% endif %}

  validate:
    type: agent
    agent: "{{ inputs.validator }}"
    permissions: read
    task: |
      Check the code in this repository against the plan. Be strict.
      {{ plan.output }}
    output_schema:
      verdict: { enum: [pass, fail] }
      issues: { type: array, items: string }

edges:
  - { from: start, to: plan }
  - { from: plan, to: code }
  - { from: code, to: validate }
  - { from: validate, to: code, when: "validate.verdict == 'fail'", loop: { max: 3, on_max: fail } }
  - { from: validate, to: end, when: "validate.verdict == 'pass'" }
```

Save it as `~/.config/openagent/workflows/plan-code-validate.yaml`, then:

```bash
openagent run plan-code-validate "add a logout button" \
    -i planner=agent-a -i coder=agent-b -i validator=agent-a
```

`agent-a` and `agent-b` are the names you chose in `openagent agents add`.

## The shipped workflows

| Name | Does | Inputs (required in bold) |
|---|---|---|
| `feature-build` | Plan, build, test loop, review loop, then you approve | **task**, **planner**, **builder**, **reviewer**, test_command (`make test`) |
| `fix-tests` | Runs the tests; while they fail, an agent fixes the code (up to 4 rounds) | **test_command**, **agent** |
| `plan-build` | One agent plans read-only, then implements that plan | **task**, **agent** |
| `second-opinion` | Two agents review in parallel, a third merges the findings | **first**, **second**, **summarizer**, focus |

Copy one and change it: `openagent init my-flow --from fix-tests`. Your copy is in
`~/.config/openagent/workflows/`. A file there replaces a shipped workflow of the same name.

## File structure

| Key | Required | Meaning |
|---|---|---|
| `version` | Yes | Always `1` |
| `name` | Yes | Name of the workflow |
| `description` | No | Shown by `openagent workflows` |
| `inputs` | No | Values given when the run starts |
| `defaults` | No | `agent`, `model`, `effort`, `permissions`, `timeout`, `retries` for nodes that set none |
| `nodes` | Yes | The steps, by name |
| `edges` | Yes | What follows what |

An input has a `type` (`string`, `number` or `boolean`), and optionally `description`,
`default` and `required`. `task: string` is short for `task: { type: string }`.

## Nodes

There is no fixed list of roles such as planner or coder. A node's role is its name, its
task and its permissions. Names use lowercase letters, digits and `_`, and start with a
letter.

| Type | Does | Must have |
|---|---|---|
| `agent` | Gives a task to a coding agent | `task`, and an agent (its own or from `defaults`) |
| `shell` | Runs a command | `run` |
| `human` | Asks you to approve or reject, with an optional comment | `prompt` |

Every node may have `description` and `wait`. Agent and shell nodes also use `timeout`
(for example `20m` or `1h30m`) and `retries` (extra attempts after a failure).

**More options of an agent node**

| Option | Meaning |
|---|---|
| `agent`, `model`, `effort` | Who does it and how; a fixed value or `"{{ inputs.NAME }}"` |
| `permissions` | `read`, `edit` (default) or `full`; see [HARNESS.md](HARNESS.md#permissions) |
| `output_schema` | Fields the agent must return as JSON |
| `produces` | Files the agent must create; a missing file fails the node |
| `verify` | Commands that must succeed afterwards |
| `tools` | Extra file tools: `search_lines`, `replace_line` |
| `escalate` | `true`: when a tool is refused, ask you whether to run the node again with the next level |
| `session` | Share a conversation between nodes; see [Sessions](#sessions) |

**How a node run ends**

```mermaid
flowchart TB
    run["Node runs"] --> end1{"How did it end?"}
    end1 -->|succeeded| next["Follow its edges"]
    end1 -->|failed| retry{"Retries left?"}
    retry -->|yes| run
    retry -->|no| handled{"Does an edge with a<br/>true when handle it?"}
    handled -->|yes| next
    handled -->|no| fail(["The run fails"])
    end1 -->|"Ctrl+C"| cancel(["The run is cancelled"])
    end1 -->|"human node,<br/>nobody to answer"| wait(["The run waits"])
```

`openagent resume` runs the node again after any of the three round endings.

## Passing data between nodes

Tasks, commands and prompts are Jinja2 templates. Every node's latest result is available
under its name:

| Name | Available |
|---|---|
| `inputs.NAME` | The workflow's inputs |
| `NODE.status` | `succeeded` or `failed` |
| `NODE.round` | How often the node ran before this result (0 the first time) |
| `NODE.output` | Agent: its final answer |
| `NODE.denied` | Agent: tools that were refused |
| `NODE.FIELD` | Agent with `output_schema`: each field |
| `NODE.exit_code`, `NODE.stdout`, `NODE.stderr` | Shell |
| `NODE.approved`, `NODE.comment` | Human |
| `run.id`, `run.branch`, `run.base`, `run.workflow` | The current run |

A node that has not run yet reads as empty. That is why `{% if code.output %}` is false in
the first round and true afterwards.

Files need no passing: nodes work in the run's worktree, so each node sees the changes of
the nodes before it.

Shell nodes also get the environment variables `OPENAGENT_RUN_ID` and `OPENAGENT_NODE`.

## Edges

| Key | Meaning |
|---|---|
| `from`, `to` | Node names, or the reserved `start` and `end` |
| `when` | Condition; the edge is followed only when it is true |
| `loop` | Marks an edge that goes back |

```mermaid
flowchart TB
    done["Node finished"] --> st{"Succeeded?"}
    st -->|yes| a["Edges without when: followed<br/>Edges with when: followed if true"]
    st -->|no| b["Only edges with a true when are followed"]
    b --> n{"None?"}
    n -->|yes| f([The run fails; resume runs the node again])
    a --> z{"None, and nothing else<br/>is running?"}
    z -->|"end was reached"| ok([The run succeeds])
    z -->|"end was not reached"| f2([The run fails])
```

Conditions are simple comparisons, for example:

- `test.exit_code != 0`
- `review.verdict == 'pass'`
- `not approve.approved`
- `risky.status == 'failed'`

A shell command with a non-zero exit code counts as a failed node. Give it an edge with a
`when`, such as `test.exit_code != 0`, and the workflow continues there.

## Loops

Every edge that goes back must be a loop edge with a `max`:

```yaml
- { from: test, to: build, when: "test.exit_code != 0", loop: { max: 3, on_max: fail } }
```

| `on_max` | When the edge would be followed more than `max` times |
|---|---|
| `fail` (default) | The run fails |
| `continue` | This edge is ignored |
| A node name, or `end` | Go there instead |

**What a repeated node should get.** Each round is a fresh agent session, so put what it
needs in its task:

| What it needs | Where it comes from |
|---|---|
| The goal | `{{ plan.output }}` |
| What was wrong | `{{ validate.issues }}`, `{{ test.stdout }}` or `{{ approve.comment }}` |
| Its earlier changes | Already in the files |
| What it said last time | Its own `{{ code.output }}` |

A plan can loop too. Here a person sends it back:

```yaml
nodes:
  plan:
    type: agent
    agent: "{{ inputs.planner }}"
    permissions: read
    task: |
      Plan: {{ inputs.task }}
      {% if plan.output %}Your previous plan: {{ plan.output }}
      It was sent back: {{ check_plan.comment }}{% endif %}
  check_plan: { type: human, prompt: "Approve this plan?\n{{ plan.output }}" }
edges:
  - { from: start, to: plan }
  - { from: plan, to: check_plan }
  - { from: check_plan, to: plan, when: "not check_plan.approved", loop: { max: 3, on_max: fail } }
  - { from: check_plan, to: end, when: "check_plan.approved" }
```

## Parallel branches

When a node has more than one forward edge to follow, the targets run at the same time, each in its
own lane: a separate branch and worktree. `wait: all` joins them.

```mermaid
flowchart LR
    s((start)) --> a["review_a<br/>own worktree"]
    s --> b["review_b<br/>own worktree"]
    a --> j["summary<br/>wait: all"]
    b --> j
    j --> e((end))
```

```yaml
summary:
  type: agent
  agent: "{{ inputs.summarizer }}"
  wait: all            # runs once, after every incoming edge was followed
  task: "Merge: {{ review_a.output }} and {{ review_b.output }}"
```

At the join the lanes are merged into the run's branch. If two lanes changed the same
lines, the run fails and names the conflict, so let parallel nodes edit different files. At
most `max_parallel` nodes (default 4) run at the same time.

## Structured output

Use `output_schema` when a condition depends on an agent's answer:

```yaml
output_schema:
  verdict: { enum: [pass, fail] }
  issues: { type: array, items: string }
```

```mermaid
flowchart LR
    t["Task"] -->|"+ instructions to end with JSON"| a["Agent"]
    a --> x["openagent takes the last JSON object"]
    x --> q{"Matches the schema?"}
    q -->|yes| f["verdict and issues can be used<br/>in templates and conditions"]
    q -->|no| r{"Retry left?"}
    r -->|yes| a
    r -->|no| fail([Node fails])
```

A field has a `type` (`string`, `number`, `integer`, `boolean`, `array`, `object`) or an
`enum`, and optionally `items` and `description`.

Prefer a `shell` node where a command can decide. An exit code is more reliable than an
agent's opinion.

## Sessions

By default every node run is a fresh conversation. With `session: NAME`, nodes of the same
run that use this name share one conversation, and later prompts carry its history:

| | No session (default) | `session: coder` |
|---|---|---|
| The agent knows | What the task contains, and the files | Also every earlier turn of that session |
| Tokens | Fewer | More, because the history is sent again |
| Good for | Most nodes, and always for reviewers | An agent that keeps repeating a failed idea |

All nodes sharing a session must use the same agent.

## Choosing agent, model and effort

```yaml
inputs:
  builder: { type: string }
  build_effort: { type: string, default: medium }
nodes:
  build:
    type: agent
    agent: "{{ inputs.builder }}"
    effort: "{{ inputs.build_effort }}"
    task: "..."
```

The order is: the node's own value, then `defaults`, then the agent's own default. A fixed
value cannot be changed when the run starts; only an input can. Effort levels and models
come from the agent: `openagent models AGENT` lists them.

## Validation

```bash
openagent validate my-flow -i builder=agent-b
openagent graph my-flow
```

`run` checks the same things before it creates anything:

1. Keys and types are correct.
2. Edges point to nodes that exist.
3. Every node can be reached, and so can `end`.
4. Every cycle has a loop edge with a `max`.
5. The required inputs are given.
6. The agents are added and ready, and their models and efforts are valid.

Without the inputs that choose agents, `validate` checks the file and says that the agents
were not checked.

## Common mistakes

| Problem | Fix |
|---|---|
| `cycle without a loop edge` | Add `loop: { max: N }` to the edge that goes back |
| `no edge led anywhere, end was not reached` | No `when` was true. Cover every case, for example both `pass` and `fail` |
| The agent does not know what went wrong | Put the issues or the test output in its task |
| `waits for all inputs but has fewer than two` | `wait: all` needs at least two incoming edges |
| A review changes files | Give it `permissions: read` |
| Uncommitted changes are missing in the run | A run starts from your last commit; commit first |
