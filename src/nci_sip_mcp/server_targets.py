"""Translate an inbound MCP tool request to the adapter's registry target."""

from collections.abc import Mapping
from dataclasses import dataclass

from .registry import ToolSpec

CALL_TOOL = "call_tool"


@dataclass(frozen=True, slots=True)
class ToolTargets:
    specs: Mapping[str, ToolSpec]
    compact: bool

    def dispatched_name(self, params: Mapping[str, object]) -> object:
        name = params.get("name", "")
        if not self.compact:
            return name
        envelope = params.get("arguments")
        return envelope.get("name") if name == CALL_TOOL and isinstance(envelope, dict) else None

    def resolve(self, params: Mapping[str, object]) -> ToolSpec | None:
        name = self.dispatched_name(params)
        return self.specs.get(name) if isinstance(name, str) else None

    def arguments(self, params: Mapping[str, object]) -> object:
        arguments = params.get("arguments", {})
        if self.compact and params.get("name") == CALL_TOOL and isinstance(arguments, dict):
            return arguments.get("arguments")
        return arguments
