"""Tool Registry: the only operations the model can request.

Each Tool declares its schema, whether it changes data, whether it needs confirmation, its domain and the handler.
Model arguments are untrusted: ``validate_args`` checks them against the schema (types, enum, ranges, required,
unknown keys) before the handler runs, and every handler re-validates against the database and the user's words.
Internal names use dots (``inventory.get_stock``); the model sees ``inventory_get_stock`` (provider-safe).
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from ..llm.base import ImagePart, ToolSpec


@dataclass
class ToolContext:
    conn: sqlite3.Connection
    settings: Any
    session: Any                     # agent.session.Session
    utterance: str                   # the person's raw words for THIS turn ('' for media turns)
    provider: Any = None             # LLM provider (for tools that need a structured sub-call)
    images: list[ImagePart] = field(default_factory=list)
    now: Any = None                  # datetime in APP_TIMEZONE
    input_method: str = "device_stt"  # worklog transcription_method: device_stt | typed_hud
    sub_calls: list = field(default_factory=list)  # LLMResponse of structured sub-calls (usage/latency accounting)


@dataclass
class Outcome:
    """kind: data (feed back / render) | clarify | confirm | action | cancelled | error"""
    kind: str
    message: str = ""
    data: dict[str, Any] = field(default_factory=dict)
    terminal: bool = True            # False: result goes back to the model for another round
    confirmation: Optional[dict[str, Any]] = None
    action: Optional[dict[str, Any]] = None
    clarification: Optional[dict[str, Any]] = None
    error_code: Optional[str] = None
    for_model: Optional[dict[str, Any]] = None   # minimal data sent back to the model (None -> data)


@dataclass
class Tool:
    name: str                        # internal, e.g. inventory.get_stock
    description: str
    parameters: dict[str, Any]       # JSON schema (object)
    handler: Callable[[ToolContext, dict[str, Any]], Outcome]
    domain: str                      # inventory | meal | guide | worklog | agent
    mutates: bool = False            # True only for tools that PREPARE a data change (never execute it)
    needs_confirmation: bool = False

    @property
    def model_name(self) -> str:
        return self.name.replace(".", "_")

    def spec(self) -> ToolSpec:
        return ToolSpec(self.model_name, self.description, self.parameters)


class ToolArgError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def _check(value: Any, schema: dict[str, Any], path: str) -> Any:
    t = schema.get("type")
    if value is None:
        if schema.get("nullable"):
            return None
        raise ToolArgError(f"{path} is null")
    if t == "string":
        if not isinstance(value, str):
            raise ToolArgError(f"{path} must be a string")
        value = value.strip()
        if "enum" in schema and value not in schema["enum"]:
            raise ToolArgError(f"{path} must be one of {schema['enum']}")
        if len(value) > schema.get("maxLength", 500):
            raise ToolArgError(f"{path} is too long")
        if schema.get("minLength") and len(value) < schema["minLength"]:
            raise ToolArgError(f"{path} is empty")
        return value
    if t == "integer":
        # models sometimes send 2.0; a fractional value (0.5 개) is rejected, never rounded
        if isinstance(value, bool) or not isinstance(value, (int, float)) or (isinstance(value, float) and not value.is_integer()):
            raise ToolArgError(f"{path} must be a whole number")
        value = int(value)
    elif t == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ToolArgError(f"{path} must be a number")
    if t in ("integer", "number"):
        if "minimum" in schema and value < schema["minimum"]:
            raise ToolArgError(f"{path} must be >= {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            raise ToolArgError(f"{path} must be <= {schema['maximum']}")
        return value
    if t == "boolean":
        if not isinstance(value, bool):
            raise ToolArgError(f"{path} must be true/false")
        return value
    if t == "array":
        if not isinstance(value, list):
            raise ToolArgError(f"{path} must be a list")
        if len(value) > schema.get("maxItems", 20):
            raise ToolArgError(f"{path} has too many items")
        if len(value) < schema.get("minItems", 0):
            raise ToolArgError(f"{path} needs at least {schema['minItems']} item(s)")
        return [_check(v, schema.get("items", {}), f"{path}[{i}]") for i, v in enumerate(value)]
    if t == "object":
        return validate_args(value, schema, path)
    return value


def validate_args(args: Any, schema: dict[str, Any], path: str = "args") -> dict[str, Any]:
    if not isinstance(args, dict):
        raise ToolArgError(f"{path} must be an object")
    props = schema.get("properties", {})
    unknown = [k for k in args if k not in props]
    if unknown:
        raise ToolArgError(f"unknown argument(s): {', '.join(sorted(unknown))[:80]}")
    out = {}
    for k in schema.get("required", []):
        if args.get(k) is None or args.get(k) == "":
            raise ToolArgError(f"missing required argument: {k}")
    for k, v in args.items():
        if v is None and k not in schema.get("required", []):
            continue
        out[k] = _check(v, props[k], f"{path}.{k}" if path != "args" else k)
    return out


class Registry:
    def __init__(self):
        self._tools: dict[str, Tool] = {}

    def add(self, tool: Tool) -> Tool:
        if tool.model_name in self._tools:
            raise ValueError(f"duplicate tool {tool.name}")
        self._tools[tool.model_name] = tool
        return tool

    def get(self, model_name: str) -> Tool | None:
        return self._tools.get(model_name)

    def specs(self, capabilities=None) -> list[ToolSpec]:
        return [t.spec() for t in self._tools.values()]

    def all(self) -> list[Tool]:
        return list(self._tools.values())
