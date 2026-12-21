# openagent documentation

openagent is a Linux command-line tool that runs the coding agents you add as workers in
workflows you design. For example, one agent plans, a second writes the code, and a third
validates it, looping until it passes. openagent keeps the history, sets the limits and
isolates the changes; the agents do the work.

## The documents

```mermaid
flowchart LR
    wp["WORK-PROCESS<br/>how to use it"] --> wf["WORKFLOWS<br/>write your own"]
    wp --> cmd["COMMANDS<br/>look things up"]
    wf --> hs["HARNESS<br/>what controls the agents"]
    hs --> ds["DESIGN<br/>how it is built"]
    ds --> v1["V1.0-DELIVERABLES<br/>what V1 contains"]
    ds --> pi["PROGRESSION_IDEA<br/>how the idea grew"]
    wf --> wc["WORKFLOW_CREATOR_PLAN<br/>draw workflows (planned)"]
    wc --> ms["milestones/<br/>the plan in steps"]
```

| Document | Purpose | Read it when |
|---|---|---|
| [WORK-PROCESS.md](WORK-PROCESS.md) | How to use openagent, step by step | You are new. **Start here** |
| [WORKFLOWS.md](WORKFLOWS.md) | How to write a workflow | You want to build or change one |
| [COMMANDS.md](COMMANDS.md) | Every command, option and key | You need to look something up |
| [HARNESS.md](HARNESS.md) | What controls each agent prompt | You want to know or change what an agent gets and may do |
| [DESIGN.md](DESIGN.md) | The idea, the goal and the architecture | You want to understand or change openagent itself |
| [V1.0-DELIVERABLES.md](V1.0-DELIVERABLES.md) | What version 1 promised and what was done | You want to know what is in this release and how it was checked |
| [PROGRESSION_IDEA.md](PROGRESSION_IDEA.md) | How the idea grew into version 1.0.0, in diagrams | You want to know why openagent is the way it is |
| [WORKFLOW_CREATOR_PLAN.md](WORKFLOW_CREATOR_PLAN.md) | The plan for a desktop app to draw workflows (not built yet) | You want to know what comes next |
| [milestones/workflow_maker_initial_milestones.md](milestones/workflow_maker_initial_milestones.md) | That plan in five milestones, each with its tests | You build or review the workflow maker |

## Overview of each document

### [WORK-PROCESS.md](WORK-PROCESS.md)

The whole process from install to merge, in eight steps: install, add agents, choose a
workflow, run it, follow it, answer questions, resume after a stop, and merge or discard.
It ends with an example that shows what each agent receives in each round.

### [WORKFLOWS.md](WORKFLOWS.md)

How to create your own workflow step by step, then the whole file format: a complete plan,
code, validate example, the shipped workflows, the three
node types (agent, shell, human), passing data between nodes, conditions, loops, parallel
branches, structured output, and common mistakes.

### [COMMANDS.md](COMMANDS.md)

The reference: terminal commands for agents, workflows and runs, `exec`, the chat with its
modes, slash commands and keys, background jobs, exit codes, and where files are stored.

### [HARNESS.md](HARNESS.md)

The layer around every prompt: memory and compaction, limits, retries, permissions, checks
after an agent finishes, what is recorded, and every setting with its default.

### [DESIGN.md](DESIGN.md)

The idea, the goal, the architecture and what version 1 delivers, mostly in diagrams. It has
the end-to-end flow of a run, the layers, the code layout, agent discovery, the engine, git
workspaces, the database and the security model.

### [V1.0-DELIVERABLES.md](V1.0-DELIVERABLES.md)

The V1 release: every promised item with what was done and how it was checked, what was
added, the release check with a real agent, and what is not part of V1.

### [PROGRESSION_IDEA.md](PROGRESSION_IDEA.md)

The story of the idea, mostly in diagrams: the path from the first idea to V1.0.0, the three
decisions that changed it, the idea today, and what comes next.

### [WORKFLOW_CREATOR_PLAN.md](WORKFLOW_CREATOR_PLAN.md)

The plan for the next feature: a desktop app (Qt) where you draw a workflow with nodes and
edges instead of writing YAML. It shows a sketch of the window, how you use it, why Qt, how
it is built, how saving works, and the build steps.

### [milestones/workflow_maker_initial_milestones.md](milestones/workflow_maker_initial_milestones.md)

The workflow creator plan in five milestones: the workflow model, the canvas, the right
panel and problems, saving and undo, and the `openagent gui` command. Each has a problem
statement, a goal, an implementation idea, and its unit, flow and regression tests.

## Find it quickly

| Question | Answer |
|---|---|
| How do I add an agent? | [Work process, step 2](WORK-PROCESS.md#step-2-add-your-agents) |
| How do I create my own workflow? | [Workflows, step by step](WORKFLOWS.md#create-your-own-step-by-step) |
| What does a whole workflow look like? | [Workflows, complete example](WORKFLOWS.md#a-complete-example) |
| What does an agent get in round 2 of a loop? | [Workflows, loops](WORKFLOWS.md#loops) |
| How do I set model and effort? | [Workflows, choosing](WORKFLOWS.md#choosing-agent-model-and-effort) |
| Does an agent get the history? | [Harness, memory](HARNESS.md#memory) |
| What may an agent do? | [Harness, permissions](HARNESS.md#permissions) |
| My run stopped. What now? | [Work process, step 7](WORK-PROCESS.md#step-7-stop-fix-and-resume) |
| What happens inside one run? | [Design, end-to-end flow](DESIGN.md#32-end-to-end-flow) |
| What can I configure? | [Harness, settings](HARNESS.md#settings) and [Commands, files](COMMANDS.md#files-and-environment) |
