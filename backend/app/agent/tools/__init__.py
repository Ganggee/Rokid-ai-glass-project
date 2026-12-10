from . import common, drug, guide, inventory, meal, worklog
from .registry import Outcome, Registry, Tool, ToolArgError, ToolContext, validate_args

_REGISTRY: Registry | None = None


def registry() -> Registry:
    global _REGISTRY
    if _REGISTRY is None:
        reg = Registry()
        for mod in (common, inventory, meal, guide, worklog, drug):
            mod.register(reg)
        _REGISTRY = reg
    return _REGISTRY


__all__ = ["Outcome", "Registry", "Tool", "ToolArgError", "ToolContext", "registry", "validate_args"]
