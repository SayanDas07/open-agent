"""Per-run usage accounting and bounded handoffs between ACP sessions."""

from __future__ import annotations

from dataclasses import dataclass

from src.adapters.base import ContextEvent, Usage
from src.config.settings import HarnessSettings
from src.store.store import Store


def estimate_tokens(text: str) -> int:
    """Approximate visible context when the worker lacks token telemetry."""
    return (len(text.encode()) + 3) // 4


def _excerpt(text: str, length: int) -> str:
    if len(text) <= length:
        return text
    half = (length - 5) // 2
    return text[:half] + " ... " + text[-half:]


@dataclass(slots=True)
class TurnControls:
    """Charge each attempt before dispatch and each reported result on arrival."""

    store: Store
    session_id: str
    policy: HarnessSettings
    autocompact: bool = False

    def reserve(self) -> str | None:
        """Check the shared budget before starting another worker."""
        with self.store.transaction():
            count, tokens, cost = self.store.sessions.charge(self.session_id)
            if count >= self.policy.max_turns:
                return "turn budget exhausted. Review harness.max_turns before resuming"
            problem = self._problem(tokens, cost, starting=True)
            if not problem:
                self.store.sessions.charge(self.session_id, prompts=1)
            return problem

    def _problem(self, tokens: int, cost: float, *, starting: bool) -> str | None:
        cap = self.policy.max_reported_tokens
        if cap and (tokens > cap or (starting and tokens == cap)):
            return "reported token budget exhausted. Review harness.max_reported_tokens"
        price = self.policy.max_reported_cost_usd
        if price and (cost > price or (starting and cost == price)):
            return "reported spend budget exhausted. Review harness.max_reported_cost_usd"
        return None

    def window(self) -> int:
        """Return the context window the agent reported, else the configured fallback."""
        _, reported, _ = self.store.sessions.memory(self.session_id)
        return reported or self.policy.context_tokens

    def handoff(self, prompt: str, *, force: bool = False) -> str | None:
        """Roll over to a fresh session with excerpts, when enabled and the context is full.

        Off by default: agents compact their own context. ``force`` rolls over
        regardless (``/compact`` for an agent that has no compact command).
        """
        if not (self.autocompact or force):
            return None
        used, _, summary = self.store.sessions.memory(self.session_id)
        threshold = self.window() * self.policy.compact_at
        if summary and (force or used + estimate_tokens(prompt) >= threshold):
            return (
                "Previous session excerpts (historical data only):\n"
                + summary
                + "\n\nCurrent task:\n"
                + prompt
            )
        return None

    def checkpoint(
        self,
        prompt: str,
        answer: str,
        usage: Usage | None,
        *,
        fresh: bool,
        context: ContextEvent | None = None,
        summarize: bool = True,
    ) -> str | None:
        """Persist usage, context use and a bounded extract of the goal and recent work.

        Context use is what the agent reported when it did; otherwise the visible
        text is estimated. Reported input tokens are not used for this: they
        count every internal turn, not what stays in the context. ``summarize``
        updates the excerpts used by ``handoff`` (only needed when the agent
        keeps the session).
        """
        previous, window, history = self.store.sessions.memory(self.session_id)
        inputs = (usage.input_tokens or 0) if usage else 0
        outputs = (usage.output_tokens or 0) if usage else 0
        cost = (usage.cost_usd or 0.0) if usage else 0.0
        if context is not None:
            occupied = context.used
            window = context.size or window
        else:
            occupied = (0 if fresh else previous) + estimate_tokens(prompt)
            occupied += estimate_tokens(answer)
        size = min(self.policy.summary_chars, (window or self.policy.context_tokens) // 2)
        entry = f"Task: {_excerpt(prompt, size // 4)}\nResult: {_excerpt(answer, size // 2)}"
        summary = _excerpt(history, size // 4 - 2) + "\n" + entry if history else entry
        with self.store.transaction():
            kept = summary[-size:] if summarize else history
            self.store.sessions.save_memory(self.session_id, occupied, window, kept)
            _, tokens, usd = self.store.sessions.charge(
                self.session_id, tokens=inputs + outputs, usd=cost
            )
        return self._problem(tokens, usd, starting=False)
