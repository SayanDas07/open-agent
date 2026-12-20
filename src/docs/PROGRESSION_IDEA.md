# openagent: Progression of the idea

How openagent grew from a first idea to version 1.0.0, in pictures: what we believed, what
changed our mind, and what stayed.

[Design](DESIGN.md) | [V1.0 deliverables](V1.0-DELIVERABLES.md)

## The whole path

```mermaid
flowchart TB
    i["<b>1. The idea</b><br/>agents should work together,<br/>without me copying between them"]:::idea
    i --> f["<b>2. First version</b><br/>find the installed agents,<br/>send one prompt, save the result"]:::build
    f --> w["<b>3. Workflows</b><br/>steps, conditions, loops, parallel branches,<br/>each run on its own git branch"]:::build
    w --> n["<b>4. Nothing hardcoded</b><br/>the user adds the agents,<br/>one protocol (ACP) for all of them"]:::turn
    n --> h["<b>5. Control</b><br/>harness with limits, permissions and checks,<br/>and a chat with PLAN, MANUAL and AUTO"]:::build
    h --> m["<b>6. One source of truth</b><br/>openagent keeps the history,<br/>not the agents"]:::turn
    m --> s["<b>7. Make it simple</b><br/>remove what workflows do not need"]:::turn
    s --> r["<b>8. Try it for real</b><br/>a run with a real agent found a bug.<br/>We fixed it and checked<br/>the tests and docs again"]:::build
    r --> v(["<b>openagent 1.0.0</b>"]):::done
    classDef idea fill:#1e40af,stroke:#93c5fd,color:#ffffff
    classDef build fill:#334155,stroke:#cbd5e1,color:#ffffff
    classDef turn fill:#92400e,stroke:#fcd34d,color:#ffffff
    classDef done fill:#166534,stroke:#4ade80,color:#ffffff
```

Orange steps are turning points: there the idea itself changed, not only the code.

## Turning point 1: no built-in agents

```mermaid
flowchart LR
    a["<b>We started with</b><br/>detect known agents,<br/>with code for each one"]:::old
    a --> q{"What about an agent<br/>we do not know?"}:::ask
    q --> b["<b>We ended with</b><br/>the user adds any agent,<br/>the agent describes itself"]:::new
    classDef old fill:#9f1239,stroke:#fda4af,color:#ffffff
    classDef ask fill:#92400e,stroke:#fcd34d,color:#ffffff
    classDef new fill:#166534,stroke:#4ade80,color:#ffffff
```

## Turning point 2: who remembers?

```mermaid
flowchart TB
    q{"Who should own the history,<br/>the window and the compaction?"}:::ask
    q --> a["Each agent, in its own session"]:::old
    q --> b["openagent, calling only<br/>the models directly"]:::old
    q --> c["openagent remembers,<br/>the agents do the work"]:::new
    a --> a1["History is scattered,<br/>another agent cannot continue"]
    b --> b1["Loses the agents' own<br/>tools and skills"]
    c --> c1["One source of truth, and<br/>the full power of every agent"]
    classDef old fill:#9f1239,stroke:#fda4af,color:#ffffff
    classDef ask fill:#92400e,stroke:#fcd34d,color:#ffffff
    classDef new fill:#166534,stroke:#4ade80,color:#ffffff
```

## Turning point 3: the workflow is the product

One question decided what stays: **does it help one agent plan, another code and a third
validate, in a loop?**

```mermaid
flowchart LR
    q{"Does a workflow<br/>need it?"}:::ask
    q -->|yes| k["<b>Kept</b><br/>loops, checks, limits, resume,<br/>each step gets only what it needs"]:::new
    q -->|no| d["<b>Removed</b><br/>an effort setting in the chat,<br/>the agents' own slash commands,<br/>shared sessions in the shipped workflows<br/><b>Never added</b><br/>a fixed list of roles for steps"]:::old
    classDef old fill:#9f1239,stroke:#fda4af,color:#ffffff
    classDef ask fill:#92400e,stroke:#fcd34d,color:#ffffff
    classDef new fill:#166534,stroke:#4ade80,color:#ffffff
```

## The idea today

```mermaid
%%{init: {"theme": "base", "themeVariables": {"git0": "#334155", "gitBranchLabel0": "#ffffff", "cScale0": "#1d4ed8", "cScaleLabel0": "#ffffff", "cScale1": "#15803d", "cScaleLabel1": "#ffffff", "cScale2": "#7e22ce", "cScaleLabel2": "#ffffff", "cScale3": "#b45309", "cScaleLabel3": "#ffffff", "cScale4": "#be123c", "cScaleLabel4": "#ffffff", "cScale5": "#0f766e", "cScaleLabel5": "#ffffff", "cScale6": "#4338ca", "cScaleLabel6": "#ffffff", "cScale7": "#475569", "cScaleLabel7": "#ffffff"}}}%%
mindmap
  root((openagent 1.0.0))
    openagent is the manager
      Knows the plan
      Remembers everything
      Sets the limits
    Agents are the workers
      Added by the user
      Use their own tools
      Can be swapped
    The workflow is the recipe
      Plan, code, validate
      Loop until it passes
      Never loop forever
    Trust is earned
      Work on a separate branch
      Run the real tests
      The user decides to merge
```

## What comes next

```mermaid
flowchart LR
    v(["openagent 1.0.0"]):::done --> t["Prove the main goal:<br/>three different agents plan, code and validate,<br/>and the validator sends the code back once"]:::next
    classDef done fill:#166534,stroke:#4ade80,color:#ffffff
    classDef next fill:#1e40af,stroke:#93c5fd,color:#ffffff
```

What V1 contains, and what was checked with real agents, is in
[V1.0-DELIVERABLES.md](V1.0-DELIVERABLES.md).
