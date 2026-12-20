# openagent: Design

A Linux CLI that runs the coding agents you add as workers inside graph-based workflows
you design.

This document is the idea, the goal and the architecture. The details live next to it:

| Document | Covers |
|---|---|
| [WORK-PROCESS.md](WORK-PROCESS.md) | Using openagent step by step, from setup to merge |
| [WORKFLOWS.md](WORKFLOWS.md) | Writing workflows: nodes, edges, loops, templates |
| [HARNESS.md](HARNESS.md) | Memory, limits, permissions and checks around every agent turn |
| [COMMANDS.md](COMMANDS.md) | Every terminal command, chat command and key |

In the diagrams that use colours, green boxes were verified with a real agent and blue
boxes are covered by tests.

## Contents

- [Topic 1: The Idea](#topic-1-the-idea)
- [Topic 2: The Goal](#topic-2-the-goal)
- [Topic 3: Architecture](#topic-3-architecture)
- [Topic 4: Version 1 Deliverable](#topic-4-version-1-deliverable)

---

## Topic 1: The Idea

### 1.1 The problem and the answer

Every coding agent is an island today. openagent becomes the orchestrator in the middle:
you describe the work as a graph, and it hands each step to the right agent.

```mermaid
flowchart LR
    subgraph Before["Before: you are the glue"]
        direction TB
        U1([You]) -->|copy task| A1[Agent A: plan]
        A1 -->|copy plan.md| U1
        U1 -->|paste plan| B1[Agent B: build]
        B1 -->|copy diff| U1
        U1 -->|paste diff| C1[Agent A: review]
        C1 -->|copy issues| U1
    end

    subgraph After["After: openagent is the glue"]
        direction TB
        U2([You]) -->|one command| O{{openagent orchestrator}}
        O --> A2[Agent A: plan]
        O --> B2[Agent B: build]
        O --> T2[shell: tests]
        O --> C2[Agent A: review]
        A2 & B2 & T2 & C2 -->|events, artifacts| O
        O -->|summary + branch to merge| U2
    end
```

### 1.2 Who owns what

```mermaid
flowchart LR
    subgraph Orchestrator["openagent owns everything around the agents"]
        o1[Sessions]
        o2[Worktrees and branches]
        o3[Permissions]
        o4[Logs and artifacts]
        o5[Loops and conditions]
        o6[Resume]
        o7["Conversation memory:<br/>history, window, compaction"]
    end
    subgraph Agent["Each agent owns only its task"]
        g1[Read code]
        g2[Write code]
        g3[Answer]
    end
    Orchestrator -->|task, model, effort, permissions| Agent
    Agent -->|normalized event stream| Orchestrator
```

### 1.3 Core concepts

```mermaid
classDiagram
    direction LR
    class Profile {
        agent described as data
        added by you, never built in
        ACP server command
        modes per permission level
        model and effort snapshot
    }
    class Agent {
        installed coding CLI
        version, login
        own effort levels
    }
    class Adapter {
        generic, driven by a profile
        detect()
        start_session()
        resume()
        prompt() event stream
        cancel()
    }
    class Model {
        offered by the agent
        effort levels or inherit
    }
    class Workflow {
        YAML graph, version 1
        inputs, defaults
    }
    class Node {
        agent, shell or human
        task, model, effort
        permissions, session
    }
    class Edge {
        when condition
        loop max, on_max
    }
    class Run {
        id, status
        branch, worktree
        saved state
    }
    class Session {
        conversation with memory
        agent session id
    }
    class Lane {
        parallel branch
        own worktree
    }

    Profile "1" --> "1" Adapter : configures
    Adapter "1" --> "1" Agent : drives
    Agent "1" --> "*" Model : offers
    Workflow "1" *-- "*" Node
    Workflow "1" *-- "*" Edge
    Edge --> Node : connects
    Node --> Agent : runs on
    Run --> Workflow : executes
    Run "1" *-- "*" Session
    Run "1" *-- "*" Lane
    Node ..> Session : shares by name
```

Effort is never an openagent scale. It is always one of the agent's own level names
as the agent reported it, passed through unchanged.

### 1.4 Principles

```mermaid
mindmap
  root((openagent principles))
    Nothing hardcoded
      No built-in agents: you add the ones you use
      ACP agents describe themselves; the profile is written for you
      Live discovery first, then profile, then your config
      Tunables live in defaults.toml
    Orchestrator in the middle
      Agents are interchangeable workers
      One normalized event stream
      No agent-specific code in engine or UI
    Safe by default
      Worktree and branch per run
      Read-only unless a node needs more
      Every loop has a max
      Never reset hard, never push, never auto-merge
    Inspectable
      Every event logged
      Raw agent output kept
      Every node committed and checkpointed
    Resumable
      Agent session ids saved before work starts
      Resume after Ctrl+C, crash, failure or a waiting question
    Real checks beat opinions
      Branch on shell exit codes, not on an AI saying it works
```

### 1.5 Non-goals

```mermaid
mindmap
  root((Not openagent))
    Platforms
      No macOS
      No Windows
    Hosting
      No shared or multi-user service
      Your own subscriptions only
    Coding
      No own LLM coding loop
      Installed agents do the coding
    UI
      No drag-and-drop editor
    Topology
      Agents never talk to each other directly
      Everything goes through the orchestrator
```

---

## Topic 2: The Goal

### 2.1 The end result

One command runs a whole multi-agent workflow on an isolated branch of your
repository. You watch it live, it loops until the tests pass, and you decide whether
to merge.

```mermaid
journey
    title A day with openagent
    section Setup, once
      openagent agents add for each agent you use: 5: You
      openagent init picks a workflow to edit: 4: You
    section Each task
      openagent run feature-build "add OAuth login": 5: You
      Planner agent writes the plan: 5: Agent A
      Builder agent implements on a worktree branch: 5: Agent B
      Tests run, failures loop back to builder: 4: shell
      Strict review, issues loop back: 4: Agent A
      Approve the result: 5: You
    section Finish
      openagent merge, or openagent discard: 5: You
```

### 2.2 What one command does

```mermaid
flowchart TB
    cmd["openagent run feature-build 'add OAuth login' -i planner=a -i builder=b -i reviewer=a"] --> validate["Validate graph, inputs, agents, models, efforts, logins"]
    validate --> wt["Create worktree on branch openagent/RUN_ID from HEAD"]
    wt --> exec["Execute the graph: agents, shell checks, human gates"]
    exec --> live["Live events per node, or openagent watch from another terminal"]
    exec --> logs["events.jsonl, raw output, artifacts, one commit per node"]
    exec --> summary["Summary: status, branch, diff stat, next command"]
    summary --> decide{You decide}
    decide -->|openagent merge| merged["Merged into the branch you started from"]
    decide -->|openagent discard| gone["Branches and worktrees removed, logs kept"]
```

### 2.3 What you control per node

```mermaid
mindmap
  root((A node))
    What
      task text, templated with inputs and earlier outputs
      type: agent, shell or human
      produces: files it must create
      output_schema: JSON it must return
    Who
      agent: any agent you added, or chosen per run by an input
      model: any the agent offers
      effort: one of the agent's own levels
    How safely
      permissions: read, edit, full
      escalate: ask you when a tool is refused
      timeout and retries
    Memory
      session name: share a conversation across nodes
      no name: fresh session each time
    What next
      edges with conditions
      loops with a max and an on_max action
      wait all: a join for parallel branches
```

### 2.4 Qualities the result has

```mermaid
flowchart LR
    goal((Goal)) --> q1["Repeatable<br/>same YAML, same steps"]
    goal --> q2["Inspectable<br/>every event and artifact on disk"]
    goal --> q3["Safe<br/>your folder and branch never touched"]
    goal --> q4["Resumable<br/>Ctrl+C or crash loses nothing"]
    goal --> q5["Agent-neutral<br/>add any ACP agent with one command"]
    goal --> q6["Configurable<br/>every tunable has a shipped default you can override"]
```

---

## Topic 3: Architecture

### 3.1 Layers

A modular monolith in layers. Each layer only talks to the ones below it, and every
agent sits behind the same adapter contract.

```mermaid
flowchart TB
    subgraph CLI["CLI layer"]
        direction LR
        c0[chat]:::tested ~~~ c1[agents, models]:::done ~~~ c2[exec]:::done ~~~ c3[run, resume, cancel]:::done ~~~ c4[watch, runs, show, logs]:::tested ~~~ c5[workflows, validate, graph, init]:::tested ~~~ c6[merge, discard]:::done
    end

    subgraph ENGINE["Workflow engine"]
        direction LR
        e1[Parse YAML]:::done --> e2[Validate graph]:::done --> e3[Schedule nodes]:::done --> e4[Evaluate edges and loops]:::done --> e5[Checkpoint]:::done
    end

    subgraph HARNESS["Harness"]
        direction LR
        h1[Agent turns: limits and retries]:::done
        h6[Memory: history and compaction]:::done
        h2[Run folder and event log]:::done
        h3[Shell nodes]:::done
        h4[Human questions]:::tested
        h5[Structured outputs]:::done
    end

    subgraph WS["Workspace"]
        direction LR
        w1[Worktree per run]:::done ~~~ w2[Lanes for parallel branches]:::done ~~~ w3[Commit per node]:::done ~~~ w4[Merge and discard]:::done
    end

    subgraph DISC["Agents"]
        d0[agents add: ACP handshake writes the profile]:::done --> d1[PATH lookup]:::done --> d2[ACP initialize: version, loadSession]:::done --> d3[Cache + config overlay]:::done
    end

    subgraph ADAPTERS["One ACP adapter, configured by the profiles you add"]
        direction LR
        a1[Native ACP agents]:::done ~~~ a2[Agents through an ACP bridge]:::done ~~~ a3[Any future ACP agent]:::tested
    end

    subgraph OS["Your machine"]
        direction LR
        cli1[(agent CLIs)] ~~~ cli3[(git)] ~~~ db[(SQLite state.db)] ~~~ fs[(run folders)]
    end

    CLI --> ENGINE
    CLI --> HARNESS
    CLI --> DISC
    ENGINE --> HARNESS
    ENGINE --> WS
    HARNESS --> ADAPTERS
    DISC --> ADAPTERS
    ADAPTERS -->|"subprocess: JSON-RPC over stdin and stdout"| OS
    WS --> OS
    HARNESS --> OS

    classDef done fill:#d8f0dc,stroke:#2e7d32,color:#1b3d1f
    classDef tested fill:#dbe9f7,stroke:#1f5fa8,color:#123a66
```

### 3.2 End-to-end flow

One workflow run from your command to your merge: one agent plans, a second codes, a
third validates, and code and validate loop until the validator passes.

```mermaid
sequenceDiagram
    autonumber
    actor U as You
    participant C as CLI
    participant E as Engine
    participant W as Workspace (git)
    participant H as Harness
    participant A as Agents (ACP)
    participant S as state.db + run folder

    U->>C: openagent run my-flow "add login"
    C->>C: check workflow, inputs, agents, models, efforts
    C->>W: create branch openagent/RUN_ID and its worktree
    C->>E: start the graph

    rect rgb(238, 244, 251)
        Note over E,A: plan (read)
        E->>H: task text
        H->>A: fresh session, one prompt
        A-->>H: the plan
        H->>S: events, usage, the turn
        H-->>E: plan.output
    end

    loop until the verdict is pass, or the loop's max
        rect rgb(237, 247, 238)
            Note over E,A: code (edit)
            E->>H: plan.output + validate.issues + its own last answer
            H->>A: fresh session, one prompt
            A->>W: edits files in the worktree
            A-->>H: answer
            H-->>E: code.output
            E->>W: commit the node's changes
        end
        rect rgb(251, 245, 234)
            Note over E,A: validate (read)
            E->>H: plan.output (the code is in the worktree)
            H->>A: fresh session, one prompt
            A-->>H: verdict and issues as JSON
            H-->>E: validate.verdict, validate.issues
        end
        E->>E: evaluate the edges: back to code, or on to end
        E->>S: checkpoint (resume continues from here)
    end

    E-->>C: succeeded
    C-->>U: branch, diff summary, next command
    U->>C: openagent merge RUN_ID
    C->>W: merge into your branch
```

**The same path through the code**

```mermaid
flowchart LR
    user([User]) --> cli["cli or tui:<br/>parse input, show output"]
    cli --> svc["Services:<br/>check, run, checkpoint"]
    svc --> engine["Engine:<br/>graph execution"]
    engine --> turn["Agent turn, shell or human"]
    turn --> mem["Memory:<br/>build the prompt, record the turn"]
    mem --> adapter["ACP adapter:<br/>settings from the profile"]
    adapter --> proc["Process layer:<br/>start, stream, stop"]
    proc --> agent[(Agent CLI)]
    engine --> ws["Workspace:<br/>git worktrees"]
    svc --> repo["Repositories: SQL only"]
    repo --> db[(state.db)]
    turn --> folder[("runs/RUN_ID/")]
```

### 3.3 Code layout

```
root/
├── src/                  all code (the Python package is named `src`)
│   ├── adapters/         contract, profile schema, JSON-RPC, ACP handshake, ACP adapter
│   ├── cli/              typer commands and wiring
│   ├── config/           paths, settings, defaults.toml (every tunable)
│   ├── discovery/        PATH lookup, discovery service, adding and removing agents
│   ├── engine/           workflow spec, runner, expressions, outputs, state, run service
│   ├── workflows/        the workflow library (YAML; agents chosen by inputs)
│   ├── harness/          agent turns, memory, limits, exec runs, run folders
│   ├── workspace/        guarded git wrapper, worktrees, lanes, merge, discard
│   ├── store/            SQLite connection, migrations, repositories
│   ├── tui/              the interactive chat: screen, modes, commands, jobs
│   ├── ui/               tables, live output, watch, terminal questions
│   ├── utils/            errors, durations, clock
│   └── docs/             these documents; left out of the installed package
├── tests/                fake adapter, fake ACP server, shared helpers
│   ├── unit_tests/       one part tested alone
│   ├── flow_test/        whole user flows: workflow runs, exec, CLI, chat, adding agents
│   └── regression_test/  fixed bugs and rules that must never break
├── AGNETS.md             engineering rules for coding agents
├── README.md
├── pyproject.toml        metadata, version ranges, tool settings
└── requirements.txt      exact pins + -e . ; pip install -r requirements.txt
```

```mermaid
flowchart TB
    cli[cli] --> engine[engine]
    cli --> harness[harness]
    cli --> discovery[discovery]
    cli --> ui[ui]
    cli --> tui[tui]
    tui --> engine
    tui --> harness
    tui --> ui
    ui --> engine
    engine --> harness
    engine --> workspace[workspace]
    engine --> discovery
    harness --> discovery
    harness --> store[store]
    harness --> adapters[adapters]
    discovery --> store
    discovery --> adapters
    adapters --> config[config]
    config --> utils[utils]
    store --> base["adapters.base: types and contract only"]
    adapters --> base
```

No import cycles. Tool caches live in `.venv/.cache/`, so the root stays clean.

```mermaid
flowchart LR
    subgraph Runtime
        py[Python 3.12+] --- aio[asyncio]
        typer[typer] --- rich[rich]
        tx[textual] --- tw[tomli-w]
        pyd[pydantic v2] --- toml[tomllib]
        pd[platformdirs] --- ps[psutil]
        sq[sqlite3] --- yml[pyyaml]
        jinja[jinja2 sandboxed] --- se[simpleeval]
        fl[filelock] --- gitcli[git CLI]
    end
    subgraph Dev
        pipv[pip + venv + hatchling] --- pt[pytest + pytest-asyncio + pytest-cov]
        rf[ruff] --- mp[mypy strict]
    end
```

ACP is spoken directly (JSON-RPC over stdio, about 300 lines), so no SDK is needed.

### 3.4 Where agent knowledge comes from

openagent speaks one protocol, ACP, and ships no agents. You add the ones you use; the
agent describes itself and the profile is written for you.

```mermaid
flowchart TB
    you([You]) --> add["openagent agents add NAME -- COMMAND<br/>COMMAND starts the agent's ACP server"]
    add --> hs["Handshake: initialize + session/new<br/>in a throwaway folder"]
    hs --> facts["The agent reports: name, version, login hint,<br/>models, modes, effort levels, loadSession"]
    facts --> modes["You map its modes to read, edit, full<br/>(flags, or asked at the terminal)"]
    modes --> gen["Profile written and validated"]
    gen --> profile[("~/.config/openagent/agents/NAME.toml")]
    file["openagent agents add NAME --file x.toml<br/>e.g. copied from another machine"] --> profile
    profile --> adapter[The one ACP adapter]
    config["config.toml [agents.NAME]<br/>binary, efforts, extra models"] --> adapter
```

**What a profile holds**

```mermaid
flowchart LR
    subgraph Profile["agents/NAME.toml"]
        p1["binary + base args: how to start the ACP server"]
        p2["display name, login hint, version: as reported"]
        p3["models and effort levels: snapshot from the agent"]
        p4["acp: which session settings mean model, effort, mode"]
        p5["permissions: read, edit, full<br/>mode, allowed tool kinds, args, env"]
        p6["env.drop: variables never passed on"]
    end
    subgraph Code["Generic Python code"]
        g1[Profile schema + validation]
        g2[ACP handshake]
        g3[ACP adapter]
    end
    Profile --> g1 --> g3
    g2 --> Profile
```

**Agents without ACP**

```mermaid
flowchart LR
    cli["An agent CLI without ACP"] --> bridge["Run it through an ACP bridge<br/>(a small server that speaks ACP for it)"]
    bridge --> add["openagent agents add NAME -- BRIDGE COMMAND"]
    add --> same["Driven exactly like any ACP agent"]
```

**Effort levels, end to end**

```mermaid
flowchart LR
    reported["The agent's effort setting<br/>(session config, category thought_level)"] -->|"agents add"| lv["Levels in the profile"]
    lv --> cfgA{"config:<br/>agents.NAME.efforts?"}
    cfgA -->|set| over["Replaced<br/>source: config"]
    cfgA -->|unset| keep[Kept]
    over --> model
    keep --> model
    model{"Chosen model has<br/>its own list?"} -->|yes| narrow[Model's list]
    model -->|no| inherit[Agent's list]
    narrow --> check{"Requested effort<br/>in the list?"}
    inherit --> check
    check -->|yes| pass["Sent as the session's effort setting"]
    check -->|no| reject["Rejected before anything runs,<br/>valid choices listed"]
```

### 3.5 Discovery

Probing is slow, so results are cached. Config is applied at read time, so config
edits apply without a refresh.

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant CLI as openagent agents
    participant D as DiscoveryService
    participant S as Store (agents table)
    participant A as ACP adapter + profile
    participant X as Agent's ACP server

    U->>CLI: openagent agents [--refresh]
    CLI->>D: list(refresh)
    D->>S: read cached rows
    alt not cached, or --refresh
        par every agent, concurrently
            A->>X: ACP initialize: version, loadSession
        end
        X-->>A: outputs
        A-->>D: AgentInfo, or None if not installed
        D->>S: upsert cache row
    end
    D->>D: overlay config: models, efforts
    D-->>CLI: AgentStatus list
    CLI-->>U: table + notes (handshake failed, version drift)
```

```mermaid
stateDiagram-v2
    [*] --> Looking
    Looking --> NotInstalled: binary not on PATH
    Looking --> Handshake: binary found
    Handshake --> Ready: initialize answered (version, loadSession)
    Handshake --> HandshakeFailed: no ACP answer
    Ready --> [*]
    HandshakeFailed --> [*]: shown with the reason; login problems surface at session/new
    NotInstalled --> [*]
```

### 3.6 The adapter contract and event stream

Every agent is driven by the same ACP adapter and produces the same events, so the
engine and UI hold no agent-specific code.

```mermaid
classDiagram
    class AgentAdapter {
        <<abstract>>
        id, display_name, login_hint
        verified_version
        detect() AgentInfo or None
        start_session(options) SessionHandle
        resume(agent_session_id, options) SessionHandle
        prompt(session, text, on_raw) async stream of AgentEvent
        cancel(session)
    }
    class AcpAdapter {
        profile
        JSON-RPC 2.0 over stdio
        session/new or session/load
        model, effort, mode as session settings
        answers permission requests by tool kind
    }
    class JsonRpcConnection {
        requests, notifications
        answers the agent's requests
    }
    AgentAdapter <|-- AcpAdapter
    AcpAdapter ..> JsonRpcConnection
```

A stream always ends with exactly one terminal event and yields nothing after it.

```mermaid
stateDiagram-v2
    [*] --> Started
    Started --> SessionKnown: session event, agent id checkpointed at once
    Started --> Error: spawn failed
    SessionKnown --> Working
    Working --> Working: text, the agent wrote to you
    Working --> Working: tool_call, e.g. Read src/main.py
    Working --> Working: permission_denied, policy refused a tool
    Working --> Done: done, result and token usage
    Working --> Error: error, failure or cancellation
    Done --> [*]
    Error --> [*]
```

### 3.7 Driving an agent process

One ACP server process runs per prompt.

```mermaid
sequenceDiagram
    autonumber
    participant M as openagent (ACP adapter)
    participant A as the agent's ACP server
    M->>A: initialize (no fs, no terminal offered)
    A-->>M: capabilities (loadSession?)
    alt new session
        M->>A: session/new {cwd}
        A-->>M: sessionId + settings (models, modes, effort)
    else continue
        M->>A: session/load {sessionId}
        A-->>M: history replayed as updates (ignored), then result
    end
    M->>A: set model, effort and mode (config options, or set_model / set_mode)
    M->>A: session/prompt
    loop while working
        A-->>M: session/update: message chunks, tool calls
        A->>M: session/request_permission {tool kind}
        M-->>A: allow or reject, by the permission level's allowed kinds
    end
    A-->>M: stopReason + usage
```

**Why each choice**

```mermaid
flowchart LR
    c1["One standard protocol"] --> r1["No per-agent parsers or flags in the code"]
    c2["Prompt inside a JSON-RPC message"] --> r2["No argv length limit, hidden from ps,<br/>a prompt starting with - is just text"]
    c3["Own process group"] --> r3["Ctrl+C reaches only openagent,<br/>which then stops agents in order"]
    c4["Profile env.drop"] --> r4["Variables tying a process to a parent session<br/>are never passed on"]
    c5["Messages of any length"] --> r5["Large tool results and replays are read in chunks"]
    c6["Unknown messages ignored"] --> r6["Agents add update types;<br/>the raw log keeps everything"]
    c7["Values validated before use"] --> r7["Session ids, models and efforts must look like identifiers"]
```

**Process lifecycle**

```mermaid
stateDiagram-v2
    [*] --> Spawning
    Spawning --> SpawnFailed: binary missing or not executable
    Spawning --> Serving: started, handshake done
    Serving --> Exited: prompt answered, input closed
    Serving --> Cancelling: Ctrl+C, timeout, or consumer stopped
    Cancelling --> Exited: session/cancel honoured within the kill grace
    Cancelling --> Killed: grace elapsed, SIGTERM then SIGKILL to the whole tree
    Exited --> [*]
    Killed --> [*]
    SpawnFailed --> [*]: reported as an error event, never raised
```

Termination covers the whole process tree (bridges, shells, MCP servers, test
runners). The direct child is awaited through asyncio so its real exit status is kept.

### 3.8 Permissions

Three levels in openagent's vocabulary. When you add an agent you choose which of its
session modes each level uses; the tool kinds each level approves come from
`defaults.toml`.

```mermaid
flowchart LR
    subgraph Levels["openagent level"]
        R[read]
        E[edit]
        F[full]
    end
    subgraph Profile["What the profile sets per level"]
        m["mode: one of the agent's own modes<br/>(chosen when the agent was added)"]
        k["allow_kinds: tool kinds approved when the agent asks<br/>read: read, search, think<br/>edit: + edit, delete, move<br/>full: everything"]
        x["args and env: optional extras for the server"]
    end
    R --> m
    E --> m
    F --> m
    R --> k
    E --> k
    F --> k
```

```mermaid
flowchart TB
    req[Agent wants a tool] --> mode{"Allowed by the<br/>session mode?"}
    mode -->|"no"| none["The agent does not run it"]
    mode -->|"agent asks"| kind{"Tool kind in the level's<br/>allow_kinds?"}
    kind -->|yes| allow[allow_once]
    kind -->|no| reject["reject_once<br/>permission_denied event"]
    reject --> esc{"node.escalate?"}
    esc -->|yes| ask["You are asked: re-run with the next level?"]
    esc -->|no| keep[Node result stands]
```

An agent that neither has modes nor asks before using tools cannot be held to
`read` or `edit`; `agents add` warns about that. Which tool kinds you are asked about at each level
is set in `[harness.confirm]` (see [HARNESS.md](HARNESS.md#permissions)). `exec` and the
chat work directly in the folder you start them in; `exec` defaults to `read` for that
reason. Workflow nodes default to `edit`, inside the run's worktree.

### 3.9 Sessions

openagent is the source of truth for every conversation (`harness.memory =
"openagent"`, the default). The agent does the work of each prompt with its own
tools; openagent keeps the memory between prompts.

```mermaid
flowchart TB
    prompt([Next prompt in a session]) --> due{"History larger than<br/>history_share of the window?"}
    due -->|yes| sum["Fold older turns into the summary:<br/>the agent writes it in a separate<br/>read-only session, else excerpts"]
    due -->|no| build
    sum --> build["Build the prompt: summary,<br/>recent turns in full, the request"]
    build --> fresh["Fresh agent session (session/new)"]
    fresh --> work["The agent works with its own tools"]
    work --> rec["Record the turn: request, answer,<br/>tools used, size"]
    rec --> db[(openagent's history)]
    db --> prompt
```

The agent can keep its own session instead (`memory = "agent"`). Both modes,
compaction and named sessions are in [HARNESS.md](HARNESS.md#memory).

### 3.10 Single-node runs: `openagent exec`

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant CLI as CLI (exec)
    participant X as ExecService
    participant D as Discovery
    participant S as Store
    participant F as RunFolder
    participant A as ACP adapter
    participant P as agent's ACP server

    U->>CLI: openagent exec NAME "task" -m MODEL
    CLI->>X: ExecRequest (defaults from config)
    X->>D: ready agent? model and effort valid?
    X->>A: start_session or resume
    X->>F: create runs/RUN_ID/
    X->>S: insert run + session + node_run (one transaction)
    X->>A: prompt(handle, text)
    A->>P: start, handshake, session/prompt
    loop every update
        P-->>A: session/update
        A-->>X: AgentEvent
        X->>F: append events.jsonl
        X->>S: session id as soon as known
        X-->>CLI: print it live
    end
    X->>S: finish node_run, session, run
    X->>F: artifacts/main/result.md
    CLI-->>U: answer on stdout, summary on stderr, exit code
```

**How a turn ends**

```mermaid
flowchart LR
    t{Terminal event} -->|done| succ["succeeded<br/>output = result"]
    t -->|error + timeout fired| fail1["failed: timed out after N s"]
    t -->|error + Ctrl+C or stop| canc[cancelled]
    t -->|error| fail2["failed: the agent's message"]
    crash[Unexpected exception] --> rec["Recorded as failed or cancelled,<br/>never left running, then re-raised"]
```

### 3.11 Workflow engine

**Example: the shipped `feature-build` workflow**

```mermaid
flowchart TB
    START((start)) --> plan["plan<br/>agent: inputs.planner, read"]
    plan --> build["build<br/>agent: inputs.builder, edit<br/>gets its last answer each round"]
    build --> test[["test<br/>shell: inputs.test_command"]]
    test -->|"exit_code != 0<br/>loop max 3, fail"| build
    test -->|exit_code == 0| changes[["changes<br/>shell: git diff run.base HEAD"]]
    changes --> review["review<br/>agent: inputs.reviewer, read<br/>output_schema verdict, issues"]
    review -->|"verdict == fail<br/>loop max 2, then approve"| build
    review -->|verdict == pass| approve{{"approve<br/>human"}}
    approve -->|approved| END((end))
    approve -->|"not approved<br/>loop max 2, fail"| build
```

No node shares a session: each step gets what it needs in its task, and earlier
changes are already in the files. The YAML, conditions, loops, templates and
structured outputs are in [WORKFLOWS.md](WORKFLOWS.md).

**Scheduling**

```mermaid
flowchart TB
    s([Run starts or resumes]) --> ready[Queue: activated nodes]
    ready --> pick["Start queued nodes, up to max_parallel;<br/>one activation of a node at a time"]
    pick --> done[A node finishes]
    done --> commit["Commit its lane's changes;<br/>record the commit on the node run"]
    commit --> edges[Fire edges]
    edges --> cp[Checkpoint state to SQLite]
    cp --> more{"Anything queued<br/>or running?"}
    more -->|yes| ready
    more -->|no| fin{"end reached?"}
    fin -->|yes| ok([succeeded])
    fin -->|"no, human waiting"| wait([waiting])
    fin -->|no| bad([failed: no edge led anywhere])
```

**Run lifecycle**

```mermaid
stateDiagram-v2
    [*] --> Running: openagent run
    Running --> Waiting: human node, no terminal (exit 3)
    Running --> Succeeded: end reached (exit 0)
    Running --> Failed: node or loop failed (exit 1)
    Running --> Cancelled: Ctrl+C or openagent cancel (exit 130)
    Waiting --> Running: openagent resume
    Cancelled --> Running: openagent resume
    Failed --> Running: openagent resume, after a fix
    Succeeded --> Merged: openagent merge
    Succeeded --> Discarded: openagent discard
    Failed --> Discarded: openagent discard
    Merged --> [*]
    Discarded --> [*]
```

**Parallel branches and joins**

```mermaid
flowchart LR
    test --> rc["review_a<br/>lane: branch RUN--review_a"]
    test --> ro["review_b<br/>lane: branch RUN--review_b"]
    rc --> join{{"summary: wait all"}}
    ro --> join
    join -->|"lanes merged into the parent lane;<br/>conflict fails the run"| next[summary runs in the run worktree]
```

### 3.12 Workspaces and git

Every workflow run works on its own git worktree and branch. Your folder and branch are
not touched; only `openagent merge`, which you run, writes to them.

```mermaid
gitGraph
    commit id: "your main"
    branch openagent-r42
    checkout openagent-r42
    commit id: "plan"
    commit id: "build round 1"
    branch openagent-r42--review_a
    checkout openagent-r42
    branch openagent-r42--review_b
    checkout openagent-r42--review_a
    commit id: "review a"
    checkout openagent-r42--review_b
    commit id: "review b"
    checkout openagent-r42
    merge openagent-r42--review_a id: "join a"
    merge openagent-r42--review_b id: "join b"
    checkout main
    commit id: "your own work continues"
    merge openagent-r42 id: "openagent merge, your choice"
```

Real branch names are `openagent/<run-id>` and `openagent/<run-id>--<lane>`; the
renderer does not accept slashes.

**Merge and discard**

```mermaid
flowchart TB
    m([openagent merge RUN]) --> s{"Run succeeded,<br/>not merged or discarded?"}
    s -->|no| refuse1[Refused with the reason]
    s -->|yes| b{"You are on the branch<br/>the run started from?"}
    b -->|no| refuse2["Refused: switch back yourself"]
    b -->|yes| d{"Working tree clean?"}
    d -->|no| refuse3["Refused: commit or stash first"]
    d -->|yes| merge["git merge --no-ff RUN branch"]
    merge -->|conflict| abort["merge --abort, nothing changed"]
    merge -->|ok| merged[Recorded as merged]
    x([openagent discard RUN]) --> confirm{Confirmed?}
    confirm -->|yes| rm["Remove every worktree,<br/>delete run and lane branches"]
    rm --> kept[Logs and artifacts kept]
```

```mermaid
flowchart TB
    rules((Enforced in workspace/git.py))
    rules --> r1["Refuses git reset --hard, everywhere"]
    rules --> r2["Refuses checkout and switch"]
    rules --> r3["Refuses push"]
    rules --> r4["Merges only via openagent merge"]
    rules --> r5["Deletes branches only via openagent discard"]
    rules --> r6["cwd is a required argument of every git call"]
    rules --> r7["A per-repository file lock serializes git operations"]
```

### 3.13 Data model and storage

SQLite holds state. Big data (event logs, raw output, artifacts) lives in run
folders, and the database only points at it.

```mermaid
erDiagram
    RUNS ||--o{ SESSIONS : "owns"
    RUNS ||--o{ NODE_RUNS : "executes"
    SESSIONS |o--o{ NODE_RUNS : "used by"
    SESSIONS ||--o{ TURNS : "remembers"

    AGENTS {
        text id PK
        text binary_path "NULL when not installed"
        text version
        text auth_state "ok, logged_out, unknown, not_installed"
        text auth_detail "method or reason, never email"
        text caps_json
        text models_json "as detected; config merged on read"
        text efforts_json "agent's own level names"
        text efforts_source "live or profile"
        text checked_at
    }
    RUNS {
        text id PK "e.g. 20261220-060503-859a70"
        text kind "exec or workflow"
        text input_json
        text status "running waiting succeeded failed cancelled"
        text workflow "name"
        text workflow_path "and workflow_hash"
        text repo "base_branch, base_commit"
        text branch "openagent/RUN_ID"
        text worktree
        int pid "orchestrator while running"
        text state_json "engine snapshot for resume"
        text error
        text merged_at "and discarded_at"
    }
    SESSIONS {
        text id PK
        text run_id FK
        text name "unique per run"
        text agent
        text agent_session_id "the agent's own id"
        text history_summary "openagent's summary of compacted turns"
        int context_window "as the agent reported it"
    }
    TURNS {
        int id PK
        text session_id FK
        text request "what was asked"
        text answer "the agent's answer, bounded"
        text tools_json "titles of the tools it used"
        int tokens "size when sent again"
        int compacted "folded into the summary, still recorded"
    }
    NODE_RUNS {
        int id PK
        text run_id FK
        text node_id
        int loop_round
        int attempt
        text agent "model, effort, permissions"
        text session_id FK
        text status
        text output_json "output, structured fields, exit code"
        text usage_json
        text lane
        text commit_sha
        text error
    }
```

```mermaid
flowchart LR
    db((state.db)) --> s1["STRICT tables, foreign keys on"]
    db --> s2["WAL journal; busy timeout from config"]
    db --> s3["Migrations via PRAGMA user_version,<br/>one transaction each; newer schema refused"]
    db --> s4["state_json: queue, waiting, failed, arrivals,<br/>loop counts, rounds, results, lanes"]
```

**Files on disk**

```mermaid
flowchart LR
    data["~/.local/share/openagent/ (0700)"] --> db["state.db (0600)"]
    data --> locks["locks/ per-repository git locks"]
    data --> runs["runs/RUN_ID/"]
    runs --> ev["events.jsonl"]
    runs --> raw["raw/NODE-rROUND-aATTEMPT.log"]
    runs --> art["artifacts/NODE/rROUND-aATTEMPT/<br/>result.md, stdout.txt, produced files"]
    runs --> wt["worktree/ the run branch"]
    runs --> lanes["lanes/NODE/ parallel branches"]
    cfg["~/.config/openagent/"] --> toml["config.toml"]
    cfg --> prof["agents/*.toml your agents"]
    cfg --> wf["workflows/*.yaml your workflows"]
```

### 3.14 Configuration

```mermaid
flowchart TB
    subgraph Shipped["Shipped with openagent"]
        d1["config/defaults.toml<br/>every tunable"]
        d3["workflows/*.yaml<br/>the library"]
    end
    subgraph Yours["~/.config/openagent (OPENAGENT_CONFIG_DIR)"]
        u1["config.toml"]
        u2["agents/*.toml<br/>the only source of agents"]
        u3["workflows/*.yaml"]
    end
    d1 & u1 --> s1["Settings<br/>deep merge, extra keys forbidden"]
    u2 --> s2["Profiles<br/>written by agents add, or imported"]
    d3 & u3 --> s3["Workflows<br/>yours shadow the library by name"]
    s1 --> err["Invalid: error naming the file and the exact key"]
```

```toml
# ~/.config/openagent/config.toml (every key optional)
[exec]
timeout = "45m"

[run]
max_parallel = 2

[agents.my-agent]                   # an agent you added
efforts = ["low", "high"]           # replaces the levels in its profile

[[agents.my-agent.models]]          # adds to its models
id = "big-model-2"
efforts = ["high"]
```

### 3.15 Security model

```mermaid
flowchart LR
    subgraph Threats
        t1[Value parsed as a flag]
        t2[Planted binary in cwd]
        t3[Agent damages your repo]
        t4[Parent session token leaks]
        t5[Other users read prompts]
        t6[Template or condition injection]
        t7[Runaway loops burn quota]
        t8[Orphaned agent processes]
        t9[Personal data cached]
        t10[Dangerous git command]
    end
    subgraph Mitigations
        m1["--flag=value templates + identifier checks"]
        m2[Absolute PATH entries only]
        m3["Worktree per run + permission levels"]
        m4["Profile env.drop"]
        m5["0700 folders, 0600 files"]
        m6["Sandboxed Jinja2 + simpleeval"]
        m7["Mandatory loop max + timeouts"]
        m8["Whole-tree SIGTERM then SIGKILL"]
        m9["Only login state and method kept"]
        m10["Guarded git wrapper refuses it"]
    end
    t1 --> m1
    t2 --> m2
    t3 --> m3
    t4 --> m4
    t5 --> m5
    t6 --> m6
    t7 --> m7
    t8 --> m8
    t9 --> m9
    t10 --> m10
```

### 3.16 Errors, cancellation and exit codes

```mermaid
flowchart TB
    err{How did it end?}
    err -->|"succeeded"| ok["exit 0"]
    err -->|"agent or node failed, loop limit, merge conflict"| f["exit 1"]
    err -->|"bad flag, config, profile, workflow, agent, model, effort"| ue["one-line message, exit 2"]
    err -->|"waiting for your answer"| w["exit 3"]
    err -->|Ctrl+C| c["exit 130"]
```

```mermaid
sequenceDiagram
    actor U as You
    participant CLI as openagent
    participant E as Engine
    participant A as Adapters
    participant P as Agent process trees

    U->>CLI: Ctrl+C (or openagent cancel RUN from elsewhere)
    Note over P: own process groups, the signal does not reach them
    CLI->>E: set stop
    CLI-->>U: cancelling (Ctrl+C again to force)
    E->>A: cancel every running node
    A->>P: SIGTERM to the tree (ACP agents get session/cancel first)
    alt exits within the kill grace
        P-->>A: exited
    else grace elapsed
        A->>P: SIGKILL
    end
    E->>E: running nodes back to the queue, state saved
    CLI-->>U: cancelled, how to resume, exit 130
```

### 3.17 CLI surface

Every command, option and key is in [COMMANDS.md](COMMANDS.md). Output is split so it
can be piped:

```mermaid
flowchart LR
    cmd["openagent exec ... > answer.md"] --> out["stdout: only the agent's answer"]
    cmd --> errS["stderr: progress, tool calls, summary"]
    wf["openagent run ..."] --> errW["stderr: node events live; --json: summary on stdout"]
```

### 3.18 Testing

```mermaid
flowchart TB
    subgraph Unit["Unit"]
        u1[Profiles: schema, overrides, templates]
        u2[ACP option reading: config options and the older fields]
        u3[JSON-RPC error details]
        u4[Workflow schema, graph checks, templates, conditions, outputs]
    end
    subgraph Integration["Integration: real processes, no quota"]
        i2["Fake ACP server<br/>handshake, updates, permission requests,<br/>load, cancel, older fields"]
        i3[Real git in temporary repositories]
        i4[Process-tree kill]
    end
    subgraph EngineT["Engine: scripted agents that edit files"]
        e1["linear, loops, limits, retries, failure edges"]
        e2["structured outputs, parallel lanes, join conflicts"]
        e3["human wait and resume, escalation, cancel and resume"]
    end
    subgraph CLI_T["CLI: typer CliRunner"]
        c1["every command, exit codes 0 1 2 3"]
    end
    subgraph Manual["Real agents"]
        m1["Real agents, native and through bridges:<br/>agents add, exec, continue, workflows, merge, discard, Ctrl+C + resume"]
    end
    Unit --> Integration --> EngineT --> CLI_T --> Manual
```

```mermaid
flowchart LR
    change([Every change]) --> g1["ruff check src tests"] --> g2["ruff format --check src tests"] --> g3["mypy (strict)"] --> g4["pytest --cov<br/>every test, coverage report"] --> ok([Mergeable])
```


### 3.19 Harness controls

openagent controls everything at the ACP boundary: what is sent, how often, how much
comes back, what may run, and what is saved. Each agent still runs its own model
calls, native tools and private history.

```mermaid
mindmap
  root((Harness))
    Context
      openagent keeps the history and compacts it by default
      With memory agent: the agent compacts, optional rollover
      Window and use as the agent reports them
      Bounded previews, full events on disk
    Tools
      Optional file tools offered over MCP, per node
      Clear errors the agent can act on
      Strict argument validation
    Loop
      Turn, node, runtime and optional token or cost budgets
      Stuck-call and tool-call limits
      Retries only for read-only, transient failures
    Verification
      verify commands after an agent node
    Safety
      Permission levels with per-level questions
      Workflow steps work in run worktrees
    State
      Checkpoints before and after every attempt
      Delegation through separate nodes and lanes
```

Each control, its setting and its default are in [HARNESS.md](HARNESS.md).

### 3.20 Interactive chat

`openagent` with no command (or `openagent chat [agent]`) opens a full-screen chat with
one of your agents. Prompts go to the agent, `/commands` to openagent, `!commands` to
the shell.

```mermaid
flowchart TB
    input([A line you type]) --> kind{Starts with}
    kind -->|"!"| shell["Shell command in the chat's folder<br/>Esc stops it, Ctrl+B backgrounds it"]
    kind -->|"/ (openagent's)"| cmd[openagent command]
    kind -->|"/ (the agent's own)"| pass[Passed to the agent as a prompt]
    kind -->|anything else| prompt["Prompt to the current agent,<br/>in the current mode"]
    prompt --> turn["One agent turn through the harness:<br/>live text, tool calls, questions"]
    turn --> rec[("Recorded as one run:<br/>a node run per prompt")]
```

Modes, keys and slash commands are in [COMMANDS.md](COMMANDS.md#chat).

---

## Topic 4: Version 1 Deliverable

### 4.1 What v1.0 delivers

```mermaid
mindmap
  root((openagent v1.0))
    Agents
      No built-in agents, no agent-specific code
      agents add: any ACP agent describes itself
      Agents without ACP through an ACP bridge
      agents remove, agents add --force to refresh
    Workflows
      YAML spec version 1
      Agents, models, efforts chosen per run by inputs
      agent, shell and human nodes
      Conditions and bounded loops
      Parallel branches and joins
      Structured outputs, produced files
      Named sessions across nodes
      Retries, timeouts, escalation
    Safety
      Worktree and branch per run
      read, edit, full per node
      Guarded git: no reset hard, push, checkout
      Merge and discard only on your command
    Operations
      Interactive chat: modes, slash commands, background jobs
      Live events, watch, show, logs, runs
      Resume after Ctrl+C, crash, failure or question
      Cancel from another terminal
    Nothing hardcoded
      Agent facts in profiles you add
      Tunables in defaults.toml
      Everything overridable in your config folder
    Delivery
      pip install -r requirements.txt
      Library of four workflows
      Design, work process, workflow, harness and command docs
```

### 4.2 How it got there

```mermaid
timeline
    title openagent milestones, all built
    v0.1 : Discovery, agents and models
         : Single-node exec with continuable sessions
    v0.2 : Agent profiles, nothing hardcoded
         : Linear workflows in worktrees
    v0.3 : Conditions and loops
         : Shell nodes, structured outputs
         : Resume
    v0.4 : Parallel branches and joins
         : Human nodes, escalation
         : Named sessions across nodes
    v0.5 : ACP adapter
    v0.6 : watch, runs, show, logs, graph
         : merge, discard
    v1.0 : Workflow library, stable YAML spec
         : ACP only, agents added by you
```

### 4.3 Verified against real agents

```mermaid
flowchart LR
    subgraph Native["An agent with its own ACP server"]
        n1["agents add from its command alone:<br/>name, version, models, modes"]:::done
        n2["exec, continue via session/load,<br/>permission requests answered by kind"]:::done
    end
    subgraph Bridged["Agents through ACP bridges"]
        b1["agents add from the bridge command:<br/>models and modes reported"]:::done
        b2["exec through a bridge"]:::done
        b3["A bridge that lags its CLI:<br/>the agent's real error is shown"]:::tested
    end
    subgraph E2E["Workflow runs on a real repository"]
        w["plan, build, test loop, parallel reviews in lanes,<br/>join, summary, merge, discard, Ctrl+C + resume"]:::done
    end
    classDef done fill:#d8f0dc,stroke:#2e7d32,color:#1b3d1f
    classDef tested fill:#dbe9f7,stroke:#1f5fa8,color:#123a66
```

### 4.4 Nothing hardcoded: where everything lives

```mermaid
flowchart LR
    subgraph Data["Data, not code"]
        p["~/.config/openagent/agents/*.toml, written by agents add<br/>server command, modes per level, tool kinds,<br/>model and effort snapshot, env"]
        d["config/defaults.toml<br/>timeouts, grace, permission defaults,<br/>parallelism, shell, retries, branch prefix,<br/>commit identity, locks, SQLite, watch,<br/>ACP tool kinds per level"]
        w["workflows/*.yaml<br/>roles; agents chosen per run"]
    end
    subgraph Code["What Python code still contains"]
        k4["ACP's standard method and field names"]
        k2["openagent's own git commands"]
        k3["Internal buffer sizes and display widths"]
    end
    subgraph Tests["Test-only fakes (tests/, never in src/)"]
        f1[FakeAdapter]
        f3[Fake ACP server]
    end
```

### 4.5 Known limitations

```mermaid
flowchart TB
    lim((Known limitations))
    lim --> l1["Agents without ACP need an ACP bridge,<br/>and a bridge can lag behind its CLI (models, versions)"]
    lim --> l6["An agent that neither has modes nor asks before using tools<br/>cannot be held to read or edit; agents add warns"]
    lim --> l2["Only with memory = agent: some agents keep sessions per directory,<br/>so continuing from a different directory may not find them"]
    lim --> l3["Human nodes need a terminal; without one the run waits<br/>and openagent resume asks again"]
    lim --> l4["watch is a live table (rich), not a full-screen TUI"]
    lim --> l5["Models and effort levels are a snapshot from agents add;<br/>re-run it with --force after the agent updates.<br/>Models seen only in past runs are not offered; add them in config"]
    lim --> l7["A rejection comment reaches a node only if its task<br/>includes it, as feature-build does"]
```

### 4.6 Risks

```mermaid
quadrantChart
    title Risks by likelihood and impact
    x-axis Low likelihood --> High likelihood
    y-axis Low impact --> High impact
    quadrant-1 Watch closely
    quadrant-2 Plan for it
    quadrant-3 Accept
    quadrant-4 Mitigate cheaply
    Agent or bridge changes: [0.8, 0.5]
    Loops burn quota: [0.6, 0.6]
    Agent ignores output format: [0.5, 0.4]
    Model list unavailable: [0.6, 0.2]
    Lane merge conflicts: [0.4, 0.4]
    Terms of use misuse: [0.1, 0.9]
```

```mermaid
flowchart LR
    k1[Agents or bridges change] --> m1["agents add --force rewrites the profile;<br/>agents warns on version drift; errors are shown in full"]
    k2[An agent reports no models] --> m2["Any name passed through;<br/>add models in config"]
    k3[Loops burn subscription quota] --> m3["Mandatory max, per-node usage,<br/>timeouts from config"]
    k4[Agents ignore structured output] --> m4["Ask again with the problems listed,<br/>prefer shell nodes for hard checks"]
    k5[Parallel lanes conflict] --> m5["Merge aborted, run fails with the detail,<br/>both branches kept"]
    k6[Terms of use] --> m6["Personal tool on your machine,<br/>never a shared service"]
```
