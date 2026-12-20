# openagent: Commands

Every terminal command, chat command and key. `openagent COMMAND --help` prints the same
options.

[Design](DESIGN.md) | [Work process](WORK-PROCESS.md) | [Workflows](WORKFLOWS.md) | [Harness](HARNESS.md)

## Contents

- [Overview](#overview)
- [Agents](#agents)
- [Workflows](#workflows)
- [Runs](#runs)
- [One prompt: exec](#one-prompt-exec)
- [Chat](#chat)
- [Output and exit codes](#output-and-exit-codes)
- [Files and environment](#files-and-environment)

## Overview

```mermaid
flowchart LR
    oa((openagent)) --> a["Agents<br/>agents, agents add,<br/>agents remove, models"]
    oa --> w["Workflows<br/>workflows, init,<br/>validate, graph"]
    oa --> r["Runs<br/>run, resume, cancel"]
    oa --> o["Look<br/>watch, runs, show, logs"]
    oa --> f["Finish<br/>merge, discard"]
    oa --> t["Talk<br/>exec, chat"]
```

`openagent --version` prints the version. Names in capitals are yours to fill in. `RUN` is a run id such as `20261220-155007-47990d`.

## Agents

| Command | Does |
|---|---|
| `openagent agents` | List your agents: status, version, models, effort levels |
| `openagent agents add NAME -- COMMAND` | Add an agent; `COMMAND` starts its ACP server |
| `openagent agents add NAME --file FILE` | Add an agent from a profile file |
| `openagent agents remove NAME` | Remove an agent |
| `openagent models AGENT` | Its models, and the effort levels each accepts |

| Option | For | Meaning |
|---|---|---|
| `--refresh` | `agents`, `models` | Ask the agents again instead of using saved results |
| `--json` | `agents`, `models` | Print JSON |
| `--read-mode`, `--edit-mode`, `--full-mode` | `agents add` | The agent's own mode to use at each permission level |
| `--force` | `agents add` | Replace an agent you already added, for example after updating it |
| `--yes`, `-y` | `agents remove` | Do not ask for confirmation |

```bash
openagent agents add my-agent -- my-agent-cli acp
openagent agents add other -- npx -y some-agent-acp-bridge
```

## Workflows

| Command | Does |
|---|---|
| `openagent workflows` | List workflows: yours and the shipped ones |
| `openagent init NAME --from TEMPLATE` | Copy a workflow to your folder (default template: `feature-build`); `--force` overwrites |
| `openagent validate WORKFLOW` | Check a workflow without running it |
| `openagent graph WORKFLOW` | Draw it in the terminal; `--mermaid` prints a Mermaid diagram |

`WORKFLOW` is a name or a path to a YAML file.

| Option of `validate` | Meaning |
|---|---|
| `--input`, `-i KEY=VALUE` | Inputs that choose agents and models |
| `--no-agents` | Check only the file, not agents, models and efforts |

## Runs

```mermaid
flowchart LR
    run(["run"]) --> running["Running"]
    running --> ok["Succeeded"]
    running --> stopped["Failed, Cancelled<br/>or Waiting for you"]
    stopped -->|resume| running
    ok -->|merge| merged(["Merged"])
    ok -->|discard| gone(["Discarded"])
    stopped -->|discard| gone
```

| Command | Does |
|---|---|
| `openagent run WORKFLOW [TASK]` | Run a workflow on its own branch and worktree |
| `openagent resume RUN` | Continue a failed, cancelled or waiting run |
| `openagent cancel RUN` | Stop a running workflow; it can be resumed |
| `openagent watch RUN` | Live view, from any terminal |
| `openagent runs` | Run history; `-n 50` shows more than 20, `--json` prints JSON |
| `openagent show RUN` | One run and every node it ran |
| `openagent logs RUN` | Event log; `--node NAME` for one node, `--raw` for JSON lines |
| `openagent merge RUN` | Merge a succeeded run into the branch it started from |
| `openagent discard RUN` | Delete the run's branches and worktrees, keep its logs; `-y` skips the question |

| Option of `run` | Meaning |
|---|---|
| `TASK` | Fills the input named `task`, or the only required input left |
| `--input`, `-i KEY=VALUE` | Any input; repeat it for more |
| `--cwd`, `-C PATH` | The repository to work on (default: the current folder) |
| `--json` | Print only a JSON summary (also for `resume`) |

```bash
openagent run feature-build "add OAuth login" \
    -i planner=my-agent -i builder=other -i reviewer=my-agent -i test_command="pytest -q"
```

## One prompt: exec

`openagent exec AGENT "PROMPT"` sends one prompt to one agent, in the current folder. Without
a prompt, or with `-`, the prompt is read from stdin.

| Option | Meaning |
|---|---|
| `--model`, `-m` | Model id |
| `--effort`, `-e` | One of the agent's effort levels |
| `--permissions`, `-p` | `read` (default), `edit` or `full` |
| `--session`, `-s NAME` | Name for this run's session (default `main`) |
| `--continue-session RUN[:NAME]` | Continue an earlier run; any agent can continue it |
| `--cwd`, `-C PATH` | Folder the agent works in |
| `--timeout` | Stop after this long, for example `20m` |
| `--json` | Print only a JSON summary |

`exec` has no worktree: with `-p edit` the agent changes the files in that folder.

## Chat

`openagent` without a command, or `openagent chat [AGENT]`, opens the chat. Options:
`--mode plan|manual|auto` and `--cwd`, `-C PATH`.

openagent has no model of its own. A prompt goes to the current agent. An agent's own slash
commands are not available here.

```mermaid
flowchart TB
    line([What you type]) --> k{"Starts with"}
    k -->|"!"| sh["Shell command, in the chat's folder"]
    k -->|"/"| c{"In the list below?"}
    c -->|yes| own["openagent runs it"]
    c -->|no| un["unknown command,<br/>nothing is sent"]
    k -->|anything else| p["Prompt to the agent"]
```

### Modes

```mermaid
stateDiagram-v2
    direction LR
    PLAN --> MANUAL: Shift+Tab
    MANUAL --> AUTO: Shift+Tab
    AUTO --> PLAN: Shift+Tab
```

| Mode | The agent may |
|---|---|
| PLAN | Only look: no edits, no commands |
| MANUAL (default) | Edit files; you are asked before it runs a command, deletes or moves |
| AUTO | Do everything without asking |

When MANUAL asks, press `y` to allow once, `a` to allow that kind for this chat, `n` or Esc
to refuse. PLAN and MANUAL can only decide about what the agent asks openagent. An agent that
runs tools without asking is limited by its own session mode alone; see
[HARNESS.md](HARNESS.md#permissions). The chat has no worktree: the agent works in the folder
you started it in.

### Chat commands

| Command | Does |
|---|---|
| `/help` | Commands and keys |
| `/agents` | List your agents |
| `/agent NAME` | Switch agent; starts a new conversation |
| `/model` | List the models of every agent, grouped by agent |
| `/model ID` | Use another model of the current agent |
| `/model AGENT ID` | Use a model of another agent; starts a new conversation |
| `/mode [plan\|manual\|auto]` | Show or set the mode |
| `/new` | Start a new conversation |
| `/clear` | Clear the screen |
| `/usage` | Tokens and cost as the agents reported them, and the size of the history |
| `/compact` | Summarise the history before the next prompt |
| `/memory [openagent\|agent]` | Who keeps the conversation's memory |
| `/autocompact [on\|off]` | Automatic rollover; only with `/memory agent` |
| `/workflows` | List workflows and their required inputs, and show how to create your own |
| `/run NAME [TASK] [KEY=VALUE ...]` | Run a workflow in the background |
| `/runs` | The last 10 runs |
| `/resume RUN` | Resume a run in the background |
| `/jobs [N]` | Background jobs, or the output of one |
| `/kill N` | Stop a job |
| `/exit` | Quit |

`/model` and `/mode` change only the chat. Workflows use the values in their file.

### Keys

| Key | Does |
|---|---|
| Enter | Send |
| Esc | Stop the agent or the shell command; refuse an open question |
| Shift+Tab | Next mode |
| Ctrl+B | Run the typed `!command` in the background, or send the running one there |
| Ctrl+C | Clear the input; twice on an empty input quits |
| Ctrl+D | Quit |

### Background jobs

```mermaid
stateDiagram-v2
    [*] --> Foreground: !command
    [*] --> Background: !command with Ctrl+B, or /run, /resume
    Foreground --> Background: Ctrl+B
    Foreground --> Stopped: Esc
    Background --> Stopped: /kill N
    Foreground --> Done: exit 0
    Foreground --> Failed: other exit code
    Background --> Done: succeeded
    Background --> Failed: failed
```

Quitting the chat stops its background jobs. A workflow stopped this way can be continued
with `openagent resume RUN`.

## Output and exit codes

`exec` prints the agent's answer on stdout and everything else on stderr, so
`openagent exec my-agent "..." > answer.md` saves only the answer.

| Exit code | Meaning |
|---|---|
| 0 | Succeeded |
| 1 | Failed |
| 2 | Wrong usage, configuration, agent, model or workflow |
| 3 | Waiting for your answer; `openagent resume RUN` asks again |
| 130 | Cancelled |

## Files and environment

| What | Where |
|---|---|
| Settings | `~/.config/openagent/config.toml`, over `src/config/defaults.toml` |
| Agents | `~/.config/openagent/agents/NAME.toml` |
| Your workflows | `~/.config/openagent/workflows/*.yaml` |
| Database, logs, worktrees | `~/.local/share/openagent/` |

| Variable | Meaning |
|---|---|
| `OPENAGENT_CONFIG_DIR` | Use another config folder |
| `OPENAGENT_DATA_DIR` | Use another data folder |
