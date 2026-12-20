"""Templates (sandboxed Jinja2) and edge conditions (simpleeval, never ``eval``).

Both see the same names: ``inputs``, ``run``, and one entry per node holding
that node's latest result. A node that has not run yet reads as empty, so
``{% if review.issues %}`` and ``review.verdict == 'fail'`` work before review
has run.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from jinja2 import TemplateError
from jinja2.sandbox import SandboxedEnvironment
from simpleeval import SimpleEval

_ENV = SandboxedEnvironment(autoescape=False, keep_trailing_newline=True)


class ExpressionError(Exception):
    """A template or condition could not be evaluated."""


class View:
    """Read-only attribute access to a result; missing fields read as ``None``."""

    __slots__ = ("_data",)

    def __init__(self, data: Mapping[str, Any]) -> None:
        self._data = data

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        value = self._data.get(name)
        return View(value) if isinstance(value, Mapping) else value

    def __getitem__(self, name: str) -> Any:
        return self.__getattr__(name)

    def __bool__(self) -> bool:
        return bool(self._data)

    def __str__(self) -> str:
        return json.dumps(dict(self._data), ensure_ascii=False, default=str)


def build_names(
    inputs: Mapping[str, Any],
    run: Mapping[str, Any],
    node_ids: list[str],
    results: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Return the names templates and conditions can use."""
    names: dict[str, Any] = {node_id: View(results.get(node_id, {})) for node_id in node_ids}
    names["inputs"] = View(inputs)
    names["run"] = View(run)
    return names


def render(template: str, names: Mapping[str, Any]) -> str:
    """Render a task or prompt template.

    Raises
    ------
    ExpressionError
        If the template is invalid or fails to render.
    """
    try:
        return _ENV.from_string(template).render(**names)
    except TemplateError as error:
        raise ExpressionError(f"template error: {error}") from error


def evaluate(condition: str, names: Mapping[str, Any]) -> bool:
    """Evaluate an edge condition to a boolean.

    Raises
    ------
    ExpressionError
        If the condition is invalid.
    """
    try:
        return bool(SimpleEval(names=dict(names)).eval(condition))
    except Exception as error:
        raise ExpressionError(f"condition {condition!r}: {error}") from error
