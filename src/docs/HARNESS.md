# openagent: Harness

The harness is the layer around every agent prompt, whether it comes from a workflow,
`openagent exec` or the chat. It decides what is sent to the agent, watches what the
agent does, stops it when a limit is reached, and saves what happened.

[Design](DESIGN.md) | [Work process](WORK-PROCESS.md) | [Workflows](WORKFLOWS.md) | [Commands](COMMANDS.md)

## Contents

- [What it controls](#what-it-controls)
- [One prompt through the harness](#one-prompt-through-the-harness)
- [Memory](#memory)
- [Limits](#limits)
- [Retries](#retries)
- [Permissions](#permissions)
- [Checks and file tools](#checks-and-file-tools)
- [Out-of-date agents](#out-of-date-agents)
- [Records](#records)
- [Settings](#settings)

## What it controls

```mermaid
flowchart LR
    oa["openagent harness"] -->|"history, task, model, effort, mode"| agent["Agent"]
    agent -->|"text, tool calls, permission requests, usage"| oa
    oa --- own["openagent controls<br/>memory between prompts, limits,<br/>permissions, retries, records"]
    agent --- his["The agent controls<br/>its own tools, its system prompt,<br/>its working memory inside one prompt"]
```

## One prompt through the harness

```mermaid
flowchart TB
    start([Prompt]) --> due{"History too large,<br/>or /compact asked for?"}
    due -->|yes| fold["Summarise the older turns"]
    due -->|no| build
    fold --> build["Build the prompt:<br/>summary, recent turns, request"]
    build --> reserve{"Turn, token and cost<br/>budgets left?"}
    reserve -->|no| stop1["Stopped: harness_limit"]
    reserve -->|yes| send["Fresh agent session, send the prompt"]
    send --> watch["Watch the stream:<br/>tool calls, repeats, permission requests"]
    watch -->|limit reached| stop2["Agent stopped: harness_limit"]
    watch -->|"temporary error, read-only,<br/>no work done yet"| retry["Wait, then retry"]
    retry --> reserve
    watch -->|other error| fail["Failed, with the agent's message"]
    watch -->|done| save["Save usage, context use and the turn"]
    save --> ok([Answer])
```

This is the default, where openagent keeps the memory. One deadline covers everything
above, including summaries, retries and waiting.

## Memory

openagent is the source of truth for a conversation. The agent gets a fresh session for
every prompt, together with the history openagent keeps.

### What is sent

| Situation | History sent? |
|---|---|
| Workflow node without `session:` | No. It gets only its task |
| Workflow node with `session: NAME` | Yes, the earlier turns of that session in the same run |
| `openagent exec` | No |
| `openagent exec --continue-session RUN:NAME` | Yes |
| The chat, from the second prompt | Yes, until `/new` |

```mermaid
flowchart TB
    subgraph sent["One prompt, as the agent receives it"]
        direction TB
        s1["Summary of older turns"] --> s2["Recent turns in full:<br/>request, tools used, answer"] --> s3["Current request"]
    end
    db[("openagent's history")] --> sent
    sent --> agent["Fresh agent session"]
    agent --> rec["New turn"]
    rec --> db
```

### The context window

The window is the model's own limit, as the agent reports it. openagent cannot make it
bigger. If the agent never reports one, `context_tokens` is assumed.

### Compaction

```mermaid
flowchart TB
    h["History + new request"] --> q{"More than history_share<br/>of the window?"}
    q -->|no| keep["Send it as it is"]
    q -->|yes| split["Keep the newest turns that fit<br/>in half of that share"]
    split --> ask["Ask the agent to summarise the rest,<br/>in a separate read-only session"]
    ask -->|answered| sum["New summary"]
    ask -->|failed| ex["Excerpts instead"]
    ex --> sum
    sum --> keep
```

- Summarised turns stay in the database; they are just no longer sent.
- `/compact` in the chat summarises the whole history before the next prompt.
- An agent's own slash commands are not used: with a fresh session every time, they would
  arrive as plain text after the history.
- A summary is one extra agent call, and it counts towards the limits.

### Who keeps the memory

| | `memory = "openagent"` (default) | `memory = "agent"` |
|---|---|---|
| Who remembers between prompts | openagent | The agent's own session |
| Agent session | Fresh for every prompt | Continued with `session/load` |
| Compaction | openagent, at `history_share` of the window | The agent, or a rollover with `autocompact` |
| `/compact` in the chat | openagent summarises the history | The agent's own compaction if it has one, else a rollover |
| Continue with another agent | Yes, with `exec` | No |
| Agent must support reloading sessions | No | Yes |
| openagent records every turn | Yes | Yes |

Set it in `config.toml`, or for one chat with `/memory openagent` or `/memory agent`.

With `memory = "agent"`:

```mermaid
flowchart TB
    start([First prompt]) --> new["session/new: the agent reports its session id"]
    new --> cp["The id is saved at once"]
    cp --> next([Next prompt in the same session])
    next --> auto{"autocompact on and the<br/>window at compact_at?"}
    auto -->|yes| roll["Fresh session with excerpts"]
    auto -->|no| can{"Can the agent reload<br/>a session?"}
    can -->|yes| load["session/load, then the prompt"]
    can -->|no| refuse["Refused"]
```

Agents still write their own session files to disk. openagent does not read or delete
them.

## Limits

| Setting | Default | Stops |
|---|---|---|
| `max_tool_calls` | 200 | A prompt in which the agent makes more tool calls than this |
| `repeat_limit` | 5 | A prompt in which the agent repeats the identical call this many times in a row |
| `max_turns` | 100 | A run after this many prompts, including retries and JSON corrections |
| `max_node_starts` | 1000 | A workflow after this many node starts, counted across resumes |
| `max_runtime` | 2h | A workflow after this much active time |
| `max_reported_tokens` | 0 (no limit) | A run, once the agents reported this many tokens |
| `max_reported_cost_usd` | 0 (no limit) | A run, once the agents reported this much cost |

A run is one workflow run, one `exec`, or one chat conversation.

A tool call is something the agent does while working on one prompt: reading a file,
editing, running a command. openagent only sees and counts them.

`repeat_limit` is not about workflow loops. It catches an agent stuck on one call.
Workflow loops have their own `max`; see [WORKFLOWS.md](WORKFLOWS.md#loops).

Token and cost limits only see what agents report, so they are not a guarantee about
your bill. A limit is noticed after the call that crossed it, so a little more work may
already have happened.

## Retries

```mermaid
flowchart TB
    err["The agent returned an error"] --> a{"Temporary?<br/>rate limit, timeout, 502/503/504"}
    a -->|no| fail([Failed])
    a -->|yes| b{"Read-only prompt?"}
    b -->|no| fail
    b -->|yes| c{"No text and no tool calls yet?"}
    c -->|no| fail
    c -->|yes| d{"Retries left?<br/>transient_retries"}
    d -->|no| fail
    d -->|yes| wait["Wait: 1s, 2s, ... up to 30s"] --> again([Try again])
```

A prompt that may have changed files is never repeated by the harness. A workflow node
can still ask for that itself with `retries:`.

## Permissions

| Level | Chat mode | Approved when the agent asks | You are asked about | Refused |
|---|---|---|---|---|
| `read` | PLAN | read, search, think | Nothing | Everything else |
| `edit` | MANUAL | read, search, think, edit | delete, move, execute (commands), and requests without a kind | Everything else |
| `full` | AUTO | Everything | Nothing | Nothing |

```mermaid
flowchart TB
    req["The agent asks to use a tool"] --> ask{"Kind listed in<br/>harness.confirm for this level?"}
    ask -->|yes| you{"Your answer"}
    you -->|yes| ok["Allowed, once"]
    you -->|"no, or nobody to ask"| no["Refused, recorded as permission_denied"]
    ask -->|no| level{"Kind allowed<br/>at this level?"}
    level -->|yes| ok
    level -->|no| no
```

The kind (read, edit, execute and so on) is a label the agent puts on each request.

openagent can only decide about what the agent asks. An agent that uses tools without
asking is limited only by its own session mode, so map each level to the right mode when
you add it (`--read-mode`, `--edit-mode`, `--full-mode`). Even then, some agents still run
commands in their read mode without asking. For MANUAL, choose the agent's
mode that asks before commands. `openagent agents add` warns when an agent has no modes.

Commands run as normal programs with your user's access. A worktree keeps changes on
another branch; it is not a security boundary. Read a workflow before you run it.

## Checks and file tools

Both are options of an agent node in a workflow:

```yaml
build:
  type: agent
  agent: "{{ inputs.builder }}"
  permissions: edit
  tools: [search_lines, replace_line]
  task: "Fix {{ inputs.task }}"
  verify: ["python -m pytest -q"]
```

- **`verify`** runs shell commands after the agent finishes, in order. The first one that
  fails makes the node fail. Use it instead of trusting the agent's "all tests pass".
- **`tools`** offers the agent extra file tools over MCP:

| Tool | Does |
|---|---|
| `search_lines` | Finds literal text in one UTF-8 file and returns the numbered lines |
| `replace_line` | Replaces one line, only if its current text is what the agent expects. Needs `edit` |

Both refuse absolute paths, `..`, `.git`, and symbolic or hard links.

## Out-of-date agents

```mermaid
flowchart LR
    a["Agent speaks an older<br/>ACP version"] --> msg
    b["Error matches a wording in<br/>updates.outdated_patterns"] --> msg
    msg["Message names the agent,<br/>the part to update if the error says it,<br/>and the steps"]
    c["Agent speaks a newer<br/>ACP version"] --> up["Message: update openagent"]
```

After updating, refresh the profile:
`openagent agents add NAME --force -- COMMAND`.

## Records

Everything is under `~/.local/share/openagent/`.

| Where | What |
|---|---|
| `state.db` | Runs, nodes, usage, and the conversation history |
| `runs/RUN_ID/events.jsonl` | Every event; `openagent logs RUN_ID` prints it |
| `runs/RUN_ID/raw/` | The raw messages of each agent prompt |
| `runs/RUN_ID/artifacts/` | Answers, command output, produced files |

Harness events in `events.jsonl`:

| Event | Meaning |
|---|---|
| `context_compacted` | Older turns were summarised, or the session rolled over |
| `harness_limit` | A limit, a timeout or a cancel stopped the prompt |
| `transient_retry` | A temporary error is being retried |
| `verification` | A `verify` command ran, with its exit code |

## Settings

Defaults are in `src/config/defaults.toml`. Override any of them in
`~/.config/openagent/config.toml`:

```toml
[harness]
memory = "openagent"          # or "agent"
history_share = 0.3           # 0.1 to 0.6; part of the window the history may fill
summary_chars = 4096          # longest summary
context_tokens = 128000       # window assumed when the agent reports none

autocompact = false           # only with memory = "agent"
compact_at = 0.70             # only with autocompact; 0.60 to 0.75

max_tool_calls = 200
repeat_limit = 5
max_turns = 100
max_node_starts = 1000
max_runtime = "2h"
max_reported_tokens = 0       # 0 = no limit
max_reported_cost_usd = 0.0   # 0 = no limit

transient_retries = 2
retry_backoff = "1s"
retry_backoff_max = "30s"
capture_chars = 65536         # text kept per answer; the full log stays on disk

[harness.confirm]             # tool kinds you are asked about, per level
read = []
edit = ["delete", "move", "execute"]
full = []
```
