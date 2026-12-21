# openagent: Workflow creator plan

The plan for a desktop app where you build a workflow by drawing it. Nothing here is built
yet.

[Milestones](milestones/workflow_maker_initial_milestones.md) | [Workflows](WORKFLOWS.md) | [Design](DESIGN.md)

## 1. The idea

Today you write a workflow as YAML by hand. The creator lets you draw it instead, and it
saves the same YAML file.

```mermaid
flowchart LR
    old["<b>Today</b><br/>type YAML, run validate,<br/>fix, validate again"]:::bad
    new["<b>With the creator</b><br/>draw nodes and edges,<br/>see mistakes at once"]:::done
    file(["The same<br/>workflow YAML"]):::os
    run(["openagent run"]):::os
    old --> file
    new --> file
    file --> run
    classDef bad fill:#9f1239,stroke:#fda4af,color:#ffffff
    classDef done fill:#166534,stroke:#4ade80,color:#ffffff
    classDef os fill:#334155,stroke:#cbd5e1,color:#ffffff
```

## 2. What it looks like

A real window with real boxes and arrows. This picture is a design sketch:

![The workflow creator window](images/workflow-creator.svg)

| Part | What you do there |
|---|---|
| Toolbar | Open and save; add an agent, shell or human node |
| Canvas | Drag nodes, drag from a node's dot to another node to connect them, zoom and pan |
| Right panel | Fill in the selected node or edge: agent, model, task, loop max, and so on |
| Problems | Mistakes appear here and on the node in red; click one to jump to it |

## 3. How you use it

```mermaid
flowchart LR
    a(["openagent gui my-flow"]):::you --> b["Add nodes"]:::agent
    b --> c["Connect them"]:::agent
    c --> d["Fill in<br/>each node"]:::agent
    d --> e["Fix what<br/>turns red"]:::agent
    e --> f["Save"]:::done
    f --> g(["openagent run my-flow"]):::done
    classDef you fill:#1e40af,stroke:#93c5fd,color:#ffffff
    classDef agent fill:#6b21a8,stroke:#d8b4fe,color:#ffffff
    classDef done fill:#166534,stroke:#4ade80,color:#ffffff
```

## 4. Why a desktop app with Qt

| Option | Why not, or why |
|---|---|
| Terminal | Cannot draw real boxes and arrows |
| Browser page | Not a desktop app |
| Web page in a desktop window | On Linux it needs system packages that pip cannot install |
| **Qt (PySide6)** | **Chosen.** A real window, a canvas made for node editors, and pip installs it (about 85 MB) |

## 5. How it is built

```mermaid
flowchart TB
    ui["<b>The window</b> (Qt)<br/>canvas, right panel, problems"]:::agent
    core["<b>The workflow being edited</b> (no Qt)<br/>add, connect, rename, undo, save"]:::tested
    old["<b>openagent today</b><br/>the same checks as openagent validate,<br/>the agents you added"]:::os
    ui --> core --> old
    classDef agent fill:#6b21a8,stroke:#d8b4fe,color:#ffffff
    classDef tested fill:#1e40af,stroke:#93c5fd,color:#ffffff
    classDef os fill:#334155,stroke:#cbd5e1,color:#ffffff
```

All the logic sits in the middle layer, which has no Qt, so plain tests can check it. The
creator uses the same checks as `openagent validate`, never its own copy.

| New file | Job |
|---|---|
| `src/gui/document.py` | The workflow being edited, undo and redo, to and from YAML |
| `src/gui/layout.py` | Places nodes neatly when a workflow has no saved positions |
| `src/gui/canvas.py` | Draws nodes and edges and handles the mouse |
| `src/gui/inspector.py` | The right panel, built from the workflow schema |
| `src/gui/window.py` | The window, toolbar and problems list |

## 6. Saving

- The YAML file is the only thing `openagent run` needs.
- Where you placed each node is kept in a separate small file in openagent's data folder.
  If it is lost, the nodes are placed again automatically.
- Workflows that come with openagent cannot be overwritten; you save a copy in your own
  folder.
- Comments in a YAML file are lost when the creator saves it. It warns you first.

## 7. Build steps

```mermaid
flowchart LR
    s1["<b>1</b><br/>The workflow<br/>model and tests"]:::tested
    s2["<b>2</b><br/>Canvas: show,<br/>drag, connect"]:::agent
    s3["<b>3</b><br/>Right panel<br/>and problems"]:::agent
    s4["<b>4</b><br/>Save, undo"]:::agent
    s5["<b>5</b><br/>openagent gui<br/>and docs"]:::done
    s1 --> s2 --> s3 --> s4 --> s5
    classDef tested fill:#1e40af,stroke:#93c5fd,color:#ffffff
    classDef agent fill:#6b21a8,stroke:#d8b4fe,color:#ffffff
    classDef done fill:#166534,stroke:#4ade80,color:#ffffff
```

Each step is a milestone with its own tests, listed in
[the milestones](milestones/workflow_maker_initial_milestones.md), and ends with a commit when
you approve it. It is done when you can draw plan, code and validate with a loop using only
the mouse, save it, and run it.

## 8. Later

Other screens could join the same window: a live view of a running workflow, your agents,
and the chat. They are not part of this plan.
