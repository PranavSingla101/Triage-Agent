import json
from agent.utils.config import API_SPECS_PATH

with open(API_SPECS_PATH) as f:
    TOOL_SPECS: list[dict] = json.load(f)

TOOL_NAMES: set[str] = {t["name"] for t in TOOL_SPECS}


def build_action(name: str, **params) -> dict:
    """Build a validated actions_taken entry conforming to internal_tools.json."""
    if name not in TOOL_NAMES:
        raise ValueError(f"Unknown tool: '{name}'. Allowed: {sorted(TOOL_NAMES)}")
    spec = next(t for t in TOOL_SPECS if t["name"] == name)
    required = spec["parameters"].get("required", [])
    missing = [r for r in required if r not in params]
    if missing:
        raise ValueError(f"Tool '{name}' missing required params: {missing}")
    return {"action": name, "parameters": params}
