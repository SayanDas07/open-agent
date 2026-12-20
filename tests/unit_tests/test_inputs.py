"""Parsing what you type: workflow inputs and session references."""

from __future__ import annotations

import pytest

from src.engine.service import parse_inputs
from src.engine.spec import InputSpec
from src.harness.exec_service import SessionRef
from src.utils.errors import UserError


def test_parse_inputs_types_and_defaults() -> None:
    specs = {
        "n": InputSpec(type="number"),
        "flag": InputSpec(type="boolean", default=False),
        "name": InputSpec(required=False),
    }
    assert parse_inputs(specs, {"n": "3"}) == {"n": 3, "flag": False}
    assert parse_inputs(specs, {"n": "2.5", "flag": "yes"}) == {"n": 2.5, "flag": True}
    with pytest.raises(UserError, match="must be a number"):
        parse_inputs(specs, {"n": "x"})
    with pytest.raises(UserError, match="unknown input"):
        parse_inputs(specs, {"n": "1", "zzz": "1"})


def test_session_ref_parsing() -> None:
    assert SessionRef.parse("r1", "main") == SessionRef("r1", "main")
    assert SessionRef.parse("r1:planner", "main") == SessionRef("r1", "planner")
    with pytest.raises(UserError):
        SessionRef.parse(":x", "main")
    with pytest.raises(UserError):
        SessionRef.parse("r1:bad name", "main")
