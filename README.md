# openagent

A Linux CLI that runs the coding agents you add as workers inside graph-based
workflows you design: plan with one agent, build with another, loop on your tests,
review, and merge only when you say so.

**Status: v1.0.** openagent speaks one standard protocol, the Agent Client Protocol
(ACP). It contains no agent-specific code and ships no agents: you add the ones you
use, and each describes itself.

**Documentation: [src/docs/README.md](src/docs/README.md)**, with the
[work process](src/docs/WORK-PROCESS.md), [workflows](src/docs/WORKFLOWS.md),
[commands](src/docs/COMMANDS.md), [harness](src/docs/HARNESS.md),
[design](src/docs/DESIGN.md) and [V1.0 deliverables](src/docs/V1.0-DELIVERABLES.md).

## Requirements

- Linux
- Python 3.12+
- git 2.40+
- At least one coding agent with an ACP server (or an ACP bridge for it), logged in

## Install

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt   # pinned dependencies + openagent itself (editable)
openagent --help
```

`requirements.txt` pins every package to an exact version. Version ranges live in
`pyproject.toml`. To update a package, run `pip install -U <name>`, then copy the
new pins from `pip freeze --exclude-editable` into `requirements.txt`.

## Add your agents

openagent starts with no agents. Add each one with the command that starts its ACP
server:

```bash
openagent agents add my-agent -- my-agent-cli acp
openagent agents add other    -- npx -y some-agent-acp-bridge   # an agent without ACP, via a bridge

openagent agents                      # status, version, models, effort levels
openagent agents remove other
```

openagent connects once and writes `~/.config/openagent/agents/<name>.toml` from what
the agent reports: name, version, login hint, models, modes and effort levels. If
the agent offers session modes, you choose which one each permission level uses
(`--read-mode`, `--edit-mode`, `--full-mode`, or a prompt in the terminal). Re-run
with `--force` after the agent updates. `--file x.toml` imports a profile instead,
e.g. one written on another machine.

When an agent or its bridge is too old, for example the bridge needs a newer
agent CLI or speaks an older ACP version, openagent says so. The message names the
agent (as it reported itself, plus the name you gave it), names the part the error
says must be newer, and lists the steps: update that part, update the ACP server
command you added, then run `openagent agents add NAME --force -- COMMAND`. Which
error wordings count is set in `[updates]` in the config.

## Chat

```bash
openagent                 # opens the chat with your default agent (or: openagent chat NAME)
```

Type a prompt for the agent, `/help` for commands, `!command` for the shell.

| Key | Does |
|---|---|
| Esc | Stop the agent (or the shell command); refuse an open question |
| Shift+Tab | Cycle the mode: PLAN (look only) -> MANUAL (asks before commands) -> AUTO (never asks) |
| Ctrl+B | Run the typed `!command` in the background, or background the running one |
| Ctrl+C / Ctrl+D | Clear the input (twice quits) / quit |

Commands: `/agents /agent /model /mode /new /clear /usage /compact /memory
/autocompact /workflows /run /runs /resume /jobs /kill /help /exit`. For MANUAL to ask
before commands, give the agent's own asking mode as `--edit-mode` when you add it.

### Memory: openagent is the source of truth

By default (`[harness] memory = "openagent"`) openagent keeps each conversation's
memory itself. Every prompt goes to a fresh agent session, carrying a summary of
older turns and the recent turns in full. The agent still does the work with all
its own tools; it just does not need to remember anything between prompts. When
the history would fill more than `history_share` (30%) of the window the agent
reports, openagent has the agent summarise the older turns in a separate read-only
session (or keeps excerpts if that fails). `/compact` does that now, `/usage`
shows the history's size. Because the history is openagent's, a conversation can
continue with a different agent, and agents that cannot reload sessions work too.

`memory = "agent"` (or `/memory agent` in the chat) lets the agent keep its own
session instead, as its native app does; openagent still records every turn. Only then
does `/compact` use the agent's own compaction, if it has one.

## Usage

```bash
openagent models my-agent             # its models and effort levels

# one prompt on one agent, with a saved session (read-only by default)
openagent exec my-agent "Summarize what this repo does"
openagent exec my-agent --continue-session <run-id>:main "Now list the risks"

# workflows: each run gets its own branch and worktree of your repository
openagent workflows                   # the library, plus your own
openagent run feature-build "add OAuth login" \
    -i planner=my-agent -i builder=other -i reviewer=my-agent -i test_command="pytest -q"
openagent watch <run-id>              # live view from another terminal
openagent resume <run-id>             # after Ctrl+C, a failure, or a waiting question
openagent merge <run-id>              # only when you decide; or: openagent discard <run-id>

openagent init my-flow --from fix-tests   # copy a template to ~/.config/openagent/workflows
openagent graph my-flow --mermaid         # draw it
openagent runs / show <run-id> / logs <run-id>
```

Exit codes: `0` succeeded, `1` failed, `2` usage error, `3` waiting for your answer,
`130` cancelled.

### Safety

Workflow agents work in a git worktree on the branch `openagent/<run-id>`; your folder
and branch are not touched. `exec` and the chat work directly in the folder you start
them in: `exec` is read-only by default, the chat asks before commands. openagent never runs `git reset --hard`, `push`, `checkout`
or `switch`, never merges on its own, and deletes branches only on `openagent discard`.

## Configuration

| What | Where |
|---|---|
| Settings (every tunable) | `~/.config/openagent/config.toml`, over the shipped `src/config/defaults.toml` |
| Your agents | `~/.config/openagent/agents/<id>.toml`, written by `openagent agents add` |
| Your workflows | `~/.config/openagent/workflows/*.yaml`, before `src/workflows/` |
| State, runs, worktrees | `~/.local/share/openagent/` |

`OPENAGENT_CONFIG_DIR` and `OPENAGENT_DATA_DIR` override the two folders.

Library workflows name roles (planner, builder, reviewer, ...), and you choose which
agent plays each role with `-i`, so no workflow names an agent either. Extra models
for an agent can go in config:

```toml
# ~/.config/openagent/config.toml
[[agents.my-agent.models]]
id = "big-model-2"
efforts = ["high"]
```

## Development

```bash
# with .venv activated
ruff check src tests
ruff format --check src tests
mypy
pytest --cov                    # everything
pytest tests/unit_tests         # one part tested alone
pytest tests/flow_test          # whole user flows: runs, exec, CLI, chat, adding agents
pytest tests/regression_test    # fixed bugs and rules that must never break
```

The version number is set in `src/version.py`; the package and `openagent --version` read
it from there.

Code lives directly in `src/` (import package `src`), docs in `src/docs/`, tests in
`tests/`. Test doubles (fake adapter, fake ACP server) live only in `tests/`. Engineering rules for coding agents are in `AGNETS.md`.
