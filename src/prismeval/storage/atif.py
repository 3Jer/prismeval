from __future__ import annotations

from typing import Any


def is_atif_turn(step: dict[str, Any]) -> bool:
    """Keep dispatch steps, but exclude a standalone final message."""
    if step.get("source") != "agent":
        return False
    if step.get("llm_call_count") != 0 or step.get("metrics"):
        return True
    observation = step.get("observation")
    results = observation.get("results") if isinstance(observation, dict) else None
    return any(
        isinstance(items, list) and any(isinstance(item, dict) for item in items)
        for items in (step.get("tool_calls"), results)
    )
