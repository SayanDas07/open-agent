"""Error types shared across modules."""


class UserError(Exception):
    """A problem caused by input or environment, not by a bug.

    Examples are bad flags, a missing agent, or invalid config. The CLI prints
    the message without a traceback.
    """


def unknown_agent(agent_id: str, known: list[str]) -> UserError:
    """Build the error for an agent that has not been added, saying how to add it."""
    have = ", ".join(sorted(known)) or "none yet"
    return UserError(
        f'unknown agent "{agent_id}" (added: {have}); add it with '
        f"`openagent agents add {agent_id} -- <ACP command>` or `--file <profile.toml>`"
    )
