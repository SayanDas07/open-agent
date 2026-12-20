"""Structured outputs: ask an agent for JSON, find it in the answer, and check it."""

from __future__ import annotations

import json
import re
from typing import Any

_FENCE = re.compile(r"```(?:json)?\s*\n(.*?)```", re.DOTALL)
_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "number": (int, float),
    "integer": (int,),
    "boolean": (bool,),
    "array": (list,),
    "object": (dict,),
}


def _describe(spec: dict[str, Any]) -> str:
    if "enum" in spec:
        return "one of " + ", ".join(json.dumps(v) for v in spec["enum"])
    kind = str(spec.get("type"))
    if kind == "array" and isinstance(spec.get("items"), dict | str):
        items = spec["items"]
        inner = items if isinstance(items, str) else items.get("type", "any")
        return f"array of {inner}"
    return kind


def instructions(schema: dict[str, dict[str, Any]]) -> str:
    """Text appended to a task so the agent ends with the required JSON."""
    fields = "\n".join(
        f"- {key}: {_describe(spec)}"
        + (f" ({spec['description']})" if spec.get("description") else "")
        for key, spec in schema.items()
    )
    return (
        "\n\nWhen you are done, end your reply with a JSON object in a ```json code block, "
        f"with exactly these fields:\n{fields}"
    )


def extract_json(text: str) -> dict[str, Any] | None:
    """Return the last JSON object in ``text`` (fenced block first), if any."""
    for block in reversed(_FENCE.findall(text)):
        try:
            value = json.loads(block)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    decoder = json.JSONDecoder()
    for start in reversed([i for i, ch in enumerate(text) if ch == "{"]):
        try:
            value, _ = decoder.raw_decode(text[start:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    return None


def _type_ok(value: Any, kind: str) -> bool:
    if kind in ("number", "integer") and isinstance(value, bool):
        return False
    return isinstance(value, _TYPES.get(kind, (object,)))


def problems(schema: dict[str, dict[str, Any]], data: dict[str, Any] | None) -> list[str]:
    """Return what is wrong with ``data``; empty when it matches ``schema``."""
    if data is None:
        return ["no JSON object found in the reply"]
    found: list[str] = []
    for key, spec in schema.items():
        if key not in data:
            found.append(f"missing field {key!r}")
            continue
        value = data[key]
        if "enum" in spec and value not in spec["enum"]:
            found.append(f"{key!r} must be {_describe(spec)}, got {json.dumps(value)}")
        if "type" in spec and not _type_ok(value, str(spec["type"])):
            found.append(f"{key!r} must be {spec['type']}, got {type(value).__name__}")
        items = spec.get("items")
        item_type = (
            items
            if isinstance(items, str)
            else items.get("type")
            if isinstance(items, dict)
            else None
        )
        if (
            isinstance(value, list)
            and item_type
            and not all(_type_ok(v, str(item_type)) for v in value)
        ):
            found.append(f"{key!r} must contain only {item_type} items")
    return found


def retry_prompt(schema: dict[str, dict[str, Any]], issues: list[str]) -> str:
    """Follow-up prompt asking the agent to fix its JSON."""
    return (
        "Your last reply did not include valid JSON for the required fields: "
        + "; ".join(issues)
        + ". Reply with only the corrected JSON object in a ```json code block."
        + instructions(schema)
    )
