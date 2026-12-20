"""Agents that still use the older ACP fields keep working."""

from __future__ import annotations

from src.adapters.acp_probe import session_options


def test_older_models_and_modes_fields_are_understood() -> None:
    options = session_options(
        {
            "models": {"availableModels": [{"modelId": "a", "name": "A"}], "currentModelId": "a"},
            "modes": {
                "availableModes": [{"id": "default"}, {"id": "yolo"}],
                "currentModeId": "default",
            },
        }
    )
    assert [(o.category, o.legacy, [c.value for c in o.choices]) for o in options] == [
        ("model", "set_model", ["a"]),
        ("mode", "set_mode", ["default", "yolo"]),
    ]
