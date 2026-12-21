# Workflow maker: initial milestones

The [workflow creator plan](../WORKFLOW_CREATOR_PLAN.md) broken into five milestones. Each
one ends with passing tests, clean ruff and mypy, and a commit when you approve it.

[Workflow creator plan](../WORKFLOW_CREATOR_PLAN.md) | [Workflows](../WORKFLOWS.md)

```mermaid
flowchart LR
    m1["<b>M1</b><br/>Workflow model<br/>(no Qt)"]:::tested
    m2["<b>M2</b><br/>Canvas"]:::agent
    m3["<b>M3</b><br/>Right panel<br/>and problems"]:::agent
    m4["<b>M4</b><br/>Saving<br/>and undo"]:::agent
    m5["<b>M5</b><br/>openagent gui<br/>and docs"]:::done
    m1 --> m2 --> m3 --> m4 --> m5
    classDef tested fill:#1e40af,stroke:#93c5fd,color:#ffffff
    classDef agent fill:#6b21a8,stroke:#d8b4fe,color:#ffffff
    classDef done fill:#166534,stroke:#4ade80,color:#ffffff
```

| Test folder | What goes there |
|---|---|
| `tests/unit_tests` | One piece on its own, no window |
| `tests/flow_test` | A whole path a user takes; Qt runs with `QT_QPA_PLATFORM=offscreen`, so no screen is needed |
| `tests/regression_test` | What must keep working as before, and every bug found on the way |

---

## M1: Workflow model (no Qt)

**Status: done.**

**Problem.** A workflow can only be loaded and checked as a whole file. Nothing can hold a
half-built workflow, change it step by step and undo it. `openagent validate` gives
problems as plain text, so nothing can tell which node or edge a problem belongs to.

**Goal.** A workflow you can edit in memory: add, remove, rename and connect nodes,
undo and redo, turn it into YAML and back, and get problems that name their node or edge.
All of it without Qt, so plain tests check every rule.

**Implementation idea.**
- `src/engine/spec.py`: every problem also names the nodes or edges it is about
  (`workflow_problems`). The text stays exactly the same.
- `src/gui/document.py`: the workflow being edited, held as the plain data YAML gives, so a
  half-built workflow can be held and saved.
  - Every change is a method; each one can be undone and redone.
  - Renaming a node also renames it in edges, in `on_max`, and in references such as
    `{{ plan.output }}` and `when: test.exit_code == 0`.
  - Deleting a node deletes its edges; an `on_max` that pointed to it becomes `fail`.
  - An edge into `start` or out of `end` is refused. An edge that goes back to an earlier
    node is refused unless it is a loop with a max.
  - To YAML: keys in schema order, empty fields left out, long text as `|` blocks.
- `src/gui/layout.py`: places nodes in columns by their distance from `start`.
- `src/gui/positions.py`: reads and writes `{node id: [x, y]}` in openagent's data folder.

**Tests.**

| Kind | Test |
|---|---|
| Unit | Add, remove, rename and connect nodes; check the edges afterwards |
| Unit | Rename updates edges, `on_max` and references; delete removes edges and resets `on_max` |
| Unit | An edge into `start` or out of `end` is refused; an edge going back needs a loop max |
| Unit | Undo and redo bring back the exact workflow, for every kind of change |
| Unit | Each problem names the right node or edge (unreachable node, missing agent, bad `on_max`, cycle without a loop) |
| Unit | Layout: every node gets a place, none overlap, `start` is left of `end` |
| Unit | Positions: save and load; a missing or broken file gives no positions, not an error |
| Flow | Build plan, code, test with a loop in code, write the YAML, and `openagent validate` accepts it |
| Regression | Every shipped workflow: YAML to document and back parses to the same workflow |
| Regression | `openagent validate` prints exactly the same text as before for a broken workflow |

**Done when** a whole workflow can be built, broken, fixed, undone and written as YAML
from tests alone.

---

## M2: Canvas

**Problem.** There is nothing to see yet. The workflow model has no window, no boxes and
no arrows.

**Goal.** A Qt window that shows a workflow as real nodes and edges, where you can drag
nodes, connect them by dragging, delete them, zoom and pan.

**Implementation idea.**
- Add `PySide6-Essentials` to `requirements.txt` and `pyproject.toml`.
- `src/gui/canvas.py` on `QGraphicsView`:
  - Node items: a card per node, coloured by type; `start` and `end` as circles.
  - Edge items: curved arrows, `when` as a label, loop edges dashed.
  - Drag from a node's dot to another node to connect.
  - Delete key, mouse-wheel zoom, middle-button or Space pan.
- The canvas never changes the workflow itself: every action becomes a document command
  from M1, and the canvas redraws from the document.
- Nodes without a saved position are placed by `layout.py`.

**Tests.**

| Kind | Test |
|---|---|
| Unit | Opening a workflow gives one item per node and edge, with the right labels |
| Unit | A loop edge is drawn dashed; an edge with `when` shows its label |
| Flow | Offscreen: drag a node, and its position changes and its edges follow |
| Flow | Offscreen: drag from one node to another, and the document has the new edge |
| Flow | Offscreen: select a node, press Delete, and the node and its edges are gone; `start` cannot be deleted |
| Regression | `openagent --help` and every CLI command still start without importing Qt |
| Regression | Every shipped workflow opens on the canvas with no overlapping nodes |

**Done when** every shipped workflow opens as a clear graph you can rearrange and connect.

---

## M3: Right panel and problems

**Problem.** Nodes can be drawn but not filled in: there is no way to set an agent, a
task, a loop max or a condition. Mistakes stay invisible until you run `openagent
validate`.

**Goal.** A right panel that edits whatever is selected, and a problems list that updates
on every change and marks the broken node or edge in red.

**Implementation idea.**
- `src/gui/inspector.py`: the form is built from the pydantic schema in `spec.py`, so a new
  field appears without changing the panel.
  - Agent node: task, agent, model, effort, permissions, session, verify, and the rest.
  - Shell node: `run`. Human node: `prompt`. Edge: `when`, loop `max` and `on_max`.
  - Nothing selected: the workflow's name, description, inputs and defaults.
- The agent list comes from your agent profiles; the model list from the chosen agent.
  Every list also accepts typed text. `{{ inputs.NAME }}` is offered for agent, model and
  effort.
- After every change the document validates; the problems list and the red marks redraw.
  Clicking a problem selects and centres its node or edge.

**Tests.**

| Kind | Test |
|---|---|
| Unit | The form for each node type has exactly the fields of its schema |
| Unit | The agent list matches the profiles in a temp config folder; no agent names in code |
| Unit | Typing an agent that is not added is allowed |
| Flow | Offscreen: clear an agent node's agent, and the problem appears and the node turns red |
| Flow | Offscreen: fill it in again, and the problem and the red mark go away |
| Flow | Offscreen: click a problem, and its node is selected |
| Flow | Offscreen: turn an edge into a loop with max 3 in the panel, and the YAML has `loop: {max: 3}` |
| Regression | The problems shown are the same text as `openagent validate` gives for the same file |

**Done when** you can fill in every field from the panel and every mistake shows on its
node or edge.

---

## M4: Saving and undo

**Problem.** Work done in the window is lost when it closes. Mistakes cannot be taken
back. A shipped workflow could be overwritten by accident.

**Goal.** Save and Save as that write a normal workflow file, undo and redo for every
change, and no way to lose work or damage the library without being asked.

**Implementation idea.**
- Save writes to a temp file, then renames it, then writes the positions file.
- A shipped workflow opens read-only; Save becomes Save as in your workflows folder.
- A file with comments: warn once that saving drops them.
- Before saving, check whether the file changed on disk; if so, ask: reload or overwrite.
- An invalid workflow can be saved (work in progress); the title says it is invalid.
- Ctrl+Z, Ctrl+Shift+Z for undo and redo; a `*` in the title while unsaved; closing with
  unsaved changes asks first.

**Tests.**

| Kind | Test |
|---|---|
| Unit | Save writes valid YAML and a positions file; a failed write leaves the old file whole |
| Unit | Saving a shipped workflow is refused; Save as writes to the user folder |
| Unit | A file with comments is detected; a file without them is not |
| Unit | A file changed on disk since opening is detected |
| Flow | Offscreen: build a workflow, save, close, open again: same graph, same positions |
| Flow | Offscreen: make five changes, undo five times: the workflow is as it was opened |
| Flow | Offscreen: close with unsaved changes, and you are asked |
| Regression | The shipped library folder is unchanged after any test |
| Regression | Save as from every shipped workflow gives a file that parses to the same workflow |

**Done when** nothing you do in the window can be lost or break a file you did not choose.

---

## M5: `openagent gui` and docs

**Problem.** The window exists but nothing starts it, and the docs do not mention it. On a
machine with no display it would crash with a Qt error.

**Goal.** `openagent gui [NAME or PATH]` opens the creator, the docs explain it, and the
whole path from an empty window to a finished run works.

**Implementation idea.**
- `src/cli/app.py`: `openagent gui`. A NAME is found like `openagent run` does: your
  folder, then the library. Without a NAME, a start screen lists your workflows, the
  library, and New.
- No display: a clear error, exit code 2, and Qt is never loaded.
- Docs: COMMANDS.md (the command), WORKFLOWS.md (draw instead of write), the root README
  (PySide6 with its version), and the `/workflows` hint in the chat.

**Tests.**

| Kind | Test |
|---|---|
| Unit | NAME and PATH are found the same way as for `openagent run` |
| Flow | `openagent gui` with no display gives the clear error and exit code 2 |
| Flow | Offscreen: from New, build plan, code, test with a loop, save, `openagent validate` passes |
| Flow | The same saved workflow runs with the fake ACP agent and reaches `end` |
| Flow | `/workflows` in the chat shows the `openagent gui` hint |
| Regression | Every existing test still passes |
| Regression | Every doc link resolves and every diagram renders |

**Done when** you can open `openagent gui`, draw plan, code and validate with a loop using
only the mouse, save it, and run it.
