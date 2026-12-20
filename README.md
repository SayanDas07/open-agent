# openagent

openagent is a Linux command-line tool that makes your coding agents work together. You
describe a job as a workflow, for example "one agent plans, a second writes the code, a
third validates it", and openagent runs the steps, passes the results along, repeats what
failed, and leaves the finished work on its own git branch for you to merge.

**Version 1.0.0** | [All documentation](src/docs/README.md)

- [The problem](#the-problem)
- [The goal](#the-goal)
- [Design at a glance](#design-at-a-glance)
- [Technologies and packages](#technologies-and-packages)
- [How to use it](#how-to-use-it)
- [Configuration](#configuration)
- [Development](#development)

## The problem

Coding agents are good at single tasks, but each one works alone:

- **You are the messenger.** To let one agent plan and another build, you copy the plan,
  the code changes and the review comments between them by hand.
- **Nobody runs the loop.** When tests fail or a review finds issues, you have to notice it,
  go back to the right agent and explain what went wrong, every round.
- **"Done" is only a claim.** An agent can say that all tests pass when they do not.
- **Your code is at risk.** Agents usually change files directly in your working folder.
- **The history is scattered.** Each agent keeps its own session. If it stops halfway, or you
  want another agent to continue, you start explaining again.

## The goal

One command runs the whole job, with the right agent for each step. You stay in control of
what is merged.

```mermaid
flowchart LR
    you([You]) -->|"one command"| plan["Agent A<br/>plans"]:::agent
    plan --> code["Agent B<br/>writes the code"]:::agent
    code --> check["Agent C<br/>validates it"]:::agent
    check -->|"issues found"| code
    check -->|"passed"| branch["Finished work<br/>on its own branch"]:::done
    branch --> merge([You merge or discard])
    classDef agent fill:#6b21a8,stroke:#d8b4fe,color:#ffffff
    classDef done fill:#166534,stroke:#4ade80,color:#ffffff
```

| Problem | What openagent does |
|---|---|
| You carry results between agents | Each step receives the output of the earlier steps |
| Nobody runs the loop | Workflows loop on failed tests or rejected reviews, always with a maximum |
| "Done" is only a claim | Steps can run your real tests and continue on the exit code |
| Your code is at risk | Every workflow run works on its own branch, in its own folder. openagent never merges or pushes by itself |
| The history is scattered | openagent keeps the history and saves progress, so a stopped run can be resumed |
| Every agent is different | All agents are driven through one open standard, the Agent Client Protocol (ACP) |

openagent has no AI model of its own and ships no agents. You add the agents you already use
and choose the agent, model and effort for each step.

## Design at a glance

```mermaid
flowchart TB
    you([You]) --> cli["<b>Terminal commands and chat</b>"]:::ui
    cli --> harness["<b>Harness</b><br/>history, limits, permissions, retries"]:::core
    cli --> engine["<b>Workflow engine</b><br/>runs the steps, conditions and loops,<br/>saves progress"]:::core
    engine --> harness
    engine --> ws["<b>Workspace</b><br/>a git branch and folder for each run"]:::core
    harness --> adapter["<b>ACP adapter</b><br/>one way to talk to every agent"]:::edge
    harness --> db[("Local database<br/>and logs")]:::os
    adapter --> agents(["Your coding agents"]):::os
    ws --> repo[("Your git repository")]:::os
    classDef ui fill:#1e40af,stroke:#93c5fd,color:#ffffff
    classDef core fill:#166534,stroke:#4ade80,color:#ffffff
    classDef edge fill:#6b21a8,stroke:#d8b4fe,color:#ffffff
    classDef os fill:#334155,stroke:#cbd5e1,color:#ffffff
```

1. You start a workflow, a YAML file that lists the steps and what follows what.
2. The engine creates a branch for the run and starts the first step.
3. For an agent step, the harness builds the prompt, starts the agent, and watches its
   limits and permissions. Other steps run a shell command or ask you a question.
4. File changes are committed on the run's branch, the progress is saved, and the conditions
   decide the next step.
5. When the run has finished, you look at the branch and merge or discard it.

Everything runs on your machine as one program. There is no server and no account for
openagent; your agents use their own logins.

**For the full architecture, see [DESIGN.md](src/docs/DESIGN.md).**

## Technologies and packages

This is **openagent 1.0.0**. `openagent --version` prints the version you have installed.

**Needed on your machine**

| Technology | Version | Used for |
|---|---|---|
| Linux | any current distribution | The only supported platform |
| Python | 3.12 or newer | openagent itself |
| git | 2.40 or newer | Branches, worktrees, commits and merges |
| A coding agent | one with an ACP server, or an ACP bridge for it | The actual coding |

**Python packages**

| Package | Version | Used for |
|---|---|---|
| typer | 0.29.5 | Terminal commands |
| rich | 15.0.0 | Tables and colours in the terminal |
| textual | 8.2.8 | The full-screen chat |
| pydantic | 2.14.4 | Checking workflows, profiles and settings |
| PyYAML | 6.0.5 | Reading workflow files |
| Jinja2 | 3.1.6 | Templates in tasks and commands, sandboxed |
| simpleeval | 1.0.8 | Evaluating conditions safely |
| tomli-w | 1.2.0 | Writing agent profiles |
| platformdirs | 4.16.0 | Finding the config and data folders |
| psutil | 7.2.2 | Stopping an agent with all its child processes |
| filelock | 4.7.0 | One git operation at a time per repository |

SQLite (the local database), asyncio and the TOML reader come with Python. ACP is spoken
directly, as JSON-RPC over stdin and stdout, without an extra package.

**For development**

| Package | Version | Used for |
|---|---|---|
| pytest | 9.2.0 | Tests |
| pytest-asyncio | 1.5.0 | Tests of async code |
| pytest-cov | 7.1.0 | Test coverage |
| ruff | 0.17.8 | Linting and formatting |
| mypy | 2.5.0 | Type checking |
| types-psutil | 7.2.2.20261217 | Type information for mypy |
| types-PyYAML | 6.0.12.20261217 | Type information for mypy |

These are the versions installed by [requirements.txt](requirements.txt), which also pins
the packages they depend on.

## How to use it

### 1. Install

In the openagent folder:

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
openagent --version
```

Run `. .venv/bin/activate` again in every new terminal.

### 2. Add your agents

Give each agent a name of your choice and the command that starts its ACP server. The agent
must be installed and logged in.

```bash
openagent agents add my-agent -- my-agent-cli acp
openagent agents add other -- npx -y some-agent-acp-bridge   # an agent without ACP, through a bridge

openagent agents                 # your agents, and whether they are ready
openagent models my-agent        # its models and effort levels
```

### 3. Launch openagent

Go to the project you want to work on, then choose one of three ways:

| You want | Command |
|---|---|
| Several steps, with checks and loops | `openagent run WORKFLOW` |
| To talk with an agent | `openagent` |
| One question or one small task | `openagent exec AGENT "PROMPT"` |

Only `run` works on a separate branch. The chat and `exec` work directly in your folder:
`exec` is read-only by default, and the chat starts in MANUAL mode.

### 4. Run your first workflow

Commit your work first, because a run starts from your last commit. This workflow runs your
tests and lets an agent fix the code until they pass:

```bash
openagent run fix-tests -i agent=my-agent -i test_command="pytest -q"
```

This one plans, builds, tests and reviews a feature, then asks for your approval:

```bash
openagent run feature-build "add OAuth login" \
    -i planner=my-agent -i builder=other -i reviewer=my-agent -i test_command="pytest -q"
```

At the end openagent prints the run id and the branch. Use the run id in place of `RUN`:

```bash
openagent show RUN               # what happened in each step
openagent merge RUN              # take the result into your branch
openagent discard RUN            # or delete the run's branch; the logs stay
```

### 5. Create your own workflow

A workflow is a YAML file in `~/.config/openagent/workflows/`. It has **inputs** (values you
give at the start), **nodes** (the steps) and **edges** (what follows what). In this one an
agent writes code and your tests run; while they fail, the agent gets the output and tries
again, up to three times. Save it as `my-flow.yaml` in that folder:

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

Check it, look at it, then run it in your project:

```bash
openagent validate my-flow -i coder=my-agent -i test_command="pytest -q"
openagent graph my-flow
openagent run my-flow "add a logout button" -i coder=my-agent -i test_command="pytest -q"
```

To start from a copy of a shipped workflow instead, run
`openagent init my-flow --from fix-tests`.

**[Create your own, step by step](src/docs/WORKFLOWS.md#create-your-own-step-by-step)**
explains each part, and how to add more agents, a validator, your approval and parallel steps.

### Basic commands

| Command | Does |
|---|---|
| `openagent` | Open the chat |
| `openagent agents` | List your agents |
| `openagent workflows` | List the workflows you can run |
| `openagent init my-flow --from fix-tests` | Copy a workflow, to make your own |
| `openagent run WORKFLOW` | Run a workflow |
| `openagent watch RUN` | Follow a run live from another terminal |
| `openagent resume RUN` | Continue a run that stopped, failed or waits for you |
| `openagent runs` | List earlier runs |
| `openagent merge RUN` / `discard RUN` | Keep or throw away the result |

In the chat, type `/help` for its commands, press Shift+Tab to switch between PLAN, MANUAL
and AUTO, and press Esc to stop the agent.

**For every command, option and key, see [COMMANDS.md](src/docs/COMMANDS.md).** For the
whole process from setup to merge, see [WORK-PROCESS.md](src/docs/WORK-PROCESS.md).

## Configuration

| What | Where |
|---|---|
| Your settings | `~/.config/openagent/config.toml`; the defaults are in `src/config/defaults.toml` |
| Your agents | `~/.config/openagent/agents/` |
| Your workflows | `~/.config/openagent/workflows/` |
| Database, logs and run folders | `~/.local/share/openagent/` |

The limits, permissions and history settings are explained in
[HARNESS.md](src/docs/HARNESS.md).

## Development

```bash
ruff check src tests
ruff format --check src tests
mypy
pytest --cov                    # everything
pytest tests/unit_tests         # one part tested alone
pytest tests/flow_test          # whole user flows
pytest tests/regression_test    # fixed bugs and rules that must never break
```

- The code is in `src/`, the documentation in `src/docs/`, the tests in `tests/`.
- The version number is set in `src/version.py`. For a release, update it in this file
  too: at the top, and under Technologies and packages.
- Version ranges of packages are in `pyproject.toml`, exact versions in `requirements.txt`.
  To update one, run `pip install -U NAME`, then copy the new versions from
  `pip freeze --exclude-editable` into `requirements.txt`.
- Engineering rules for coding agents are in [AGNETS.md](AGNETS.md).
