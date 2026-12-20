# openagent: Work process

How you work with openagent, step by step, and what happens at each step.

[Design](DESIGN.md) | [Workflows](WORKFLOWS.md) | [Harness](HARNESS.md) | [Commands](COMMANDS.md)

## Contents

- [The whole process](#the-whole-process)
- [Step 1: Install](#step-1-install)
- [Step 2: Add your agents](#step-2-add-your-agents)
- [Step 3: Choose or write a workflow](#step-3-choose-or-write-a-workflow)
- [Step 4: Run it](#step-4-run-it)
- [Step 5: Follow the run](#step-5-follow-the-run)
- [Step 6: Answer questions](#step-6-answer-questions)
- [Step 7: Stop, fix and resume](#step-7-stop-fix-and-resume)
- [Step 8: Review, then merge or discard](#step-8-review-then-merge-or-discard)
- [Example: plan, code, validate](#example-plan-code-validate)
- [Which command for which job](#which-command-for-which-job)

## The whole process

```mermaid
flowchart TB
    subgraph once["Once"]
        direction LR
        i["1. Install"] --> a["2. Add your agents"]
    end
    subgraph each["For each task"]
        direction TB
        w["3. Choose or write a workflow"] --> r["4. openagent run"]
        r --> f["5. Follow it"]
        f --> q{"What happened?"}
        q -->|"it asks you something"| h["6. Answer"]
        h --> f
        q -->|"failed or stopped"| s["7. Fix the cause,<br/>openagent resume"]
        s --> f
        q -->|succeeded| v["8. Review the branch"]
        v --> m{"Good?"}
        m -->|yes| merge(["openagent merge"])
        m -->|no| d(["openagent discard"])
    end
    once --> each
```

## Step 1: Install

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
openagent --help
```

openagent is a Python program. You need Linux, Python 3.12 or newer, git, and at least one
coding agent that is installed and logged in.

## Step 2: Add your agents

openagent ships no agents. Give each one a name and the command that starts its ACP server:

```bash
openagent agents add my-agent -- my-agent-cli acp
openagent agents                  # is it ready?
openagent models my-agent         # its models and effort levels
```

```mermaid
sequenceDiagram
    actor U as You
    participant O as openagent
    participant A as Agent
    U->>O: agents add my-agent -- my-agent-cli acp
    O->>A: start it, ask what it is
    A-->>O: name, version, models, effort levels, modes
    O->>U: which of its modes is read, edit, full?
    U-->>O: your choice
    O->>O: save ~/.config/openagent/agents/my-agent.toml
```

An agent without ACP needs an ACP bridge; add the bridge's command instead. After an agent
is updated, run the same command again with `--force`.

## Step 3: Choose or write a workflow

```bash
openagent workflows                          # what is there
openagent init my-flow --from fix-tests      # copy one to change it
openagent validate my-flow -i agent=my-agent -i test_command="pytest -q"
openagent graph my-flow                      # see it
```

To write one yourself, follow
[Create your own, step by step](WORKFLOWS.md#create-your-own-step-by-step).

## Step 4: Run it

Commit your work first: a run starts from your last commit. Then, in your repository:

```bash
openagent run fix-tests -i agent=my-agent -i test_command="pytest -q"
```

```mermaid
flowchart TB
    cmd(["openagent run"]) --> check{"Workflow, inputs, agents,<br/>models, efforts, repository valid?"}
    check -->|no| stop["Error message, nothing was created"]
    check -->|yes| wt["New branch openagent/RUN_ID<br/>in its own worktree"]
    wt --> node["Next node"]
    node --> kind{"Type"}
    kind -->|agent| ag["Fresh agent session does the task"]
    kind -->|shell| sh["Command runs"]
    kind -->|human| hu["You are asked"]
    ag --> commit["Changes committed on the run's branch"]
    sh --> commit
    hu --> edges
    commit --> edges["Conditions decide what is next"]
    edges --> save["Progress saved"]
    save --> more{"Anything left?"}
    more -->|"yes, also back in a loop"| node
    more -->|"no, end reached"| done(["Succeeded"])
```

Your folder and your branch do not change during the run.

## Step 5: Follow the run

The terminal shows each node live. From another terminal:

```bash
openagent runs            # find the run id
openagent watch RUN       # live table
openagent show RUN        # every node, with status and usage
openagent logs RUN        # everything that happened
```

## Step 6: Answer questions

A run asks you in three cases:

| Question | When |
|---|---|
| Approve or reject, with a comment | The workflow reached a `human` node |
| Allow this action? | An agent wants to do something listed in `[harness.confirm]`, such as running a command |
| Run again with more permissions? | A tool was refused in a node with `escalate: true` |

Without a terminal, for example in a script, the three differ: a `human` node makes the run
wait (exit code 3), and `openagent resume RUN` asks again. The other two count as "no".

## Step 7: Stop, fix and resume

Stop with Ctrl+C, or with `openagent cancel RUN` from elsewhere. After a stop, a failure or
a crash:

```bash
openagent show RUN        # what went wrong
openagent resume RUN      # continue from the last saved step
```

```mermaid
flowchart LR
    a["Finished nodes"] -->|kept| r["openagent resume"]
    b["The node that failed<br/>or was interrupted"] -->|runs again| r
    c["Loop counts, results,<br/>worktree"] -->|kept| r
    r --> go(["The run continues"])
```

You can correct the workflow file before you resume; the run then continues with the new
version.

## Step 8: Review, then merge or discard

```bash
git diff main...openagent/RUN       # main: the branch you started from
openagent merge RUN
openagent discard RUN               # or throw it away; the logs stay
```

`merge` needs a succeeded run, the branch you started from checked out, and no uncommitted
changes. If git finds a conflict, the merge is undone and nothing changes.

openagent never merges or pushes on its own.

## Example: plan, code, validate

What each step receives in the workflow from
[WORKFLOWS.md](WORKFLOWS.md#a-complete-example), when the first attempt is rejected:

```mermaid
sequenceDiagram
    participant O as openagent
    participant P as plan (agent A)
    participant C as code (agent B)
    participant V as validate (agent A)
    participant F as Files in the worktree

    O->>P: the task
    P-->>O: plan

    Note over O,F: Round 1
    O->>C: plan
    C->>F: writes the code
    C-->>O: answer 1
    O->>V: plan
    V->>F: reads the code
    V-->>O: fail, 2 issues

    Note over O,F: Round 2
    O->>C: plan + answer 1 + the 2 issues
    C->>F: fixes the code
    C-->>O: answer 2
    O->>V: plan
    V->>F: reads the code
    V-->>O: pass

    O->>O: end reached, run succeeded
```

Every arrow to an agent is a new session. Nothing is lost between rounds, because the plan,
the issues and the last answer are in the task, and the code is in the files. The validator
does not see its earlier verdict, so it judges each round fresh.

## Which command for which job

```mermaid
flowchart TB
    q{"What do you want?"} -->|"several steps, checks, loops"| run["openagent run WORKFLOW<br/>own branch and worktree"]
    q -->|"one question or one small task"| exec["openagent exec AGENT 'prompt'<br/>in your folder, read-only by default"]
    q -->|"go back and forth"| chat["openagent<br/>in your folder, MANUAL by default"]
```
