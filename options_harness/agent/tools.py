"""Small typed tool boundary. Permissions are enforced here, not in prompts."""

import json
import math
from dataclasses import dataclass
from typing import Callable


def loads(text):
    def invalid(value):
        raise ValueError("Non-finite JSON number: " + value)
    return json.loads(text, parse_constant=invalid)


def validate(value, schema, path="arguments"):
    """Validate the JSON Schema subset used by this registry."""
    kind = schema["type"]
    matches = {
        "object": isinstance(value, dict),
        "array": isinstance(value, list),
        "string": isinstance(value, str),
        "integer": type(value) is int,
        "number": type(value) is int or (type(value) is float and math.isfinite(value)),
        "boolean": type(value) is bool,
    }
    if not matches.get(kind, False):
        raise ValueError("%s must be %s" % (path, kind))
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError("%s must be one of %s" % (path, schema["enum"]))
    if kind == "object":
        properties = schema.get("properties", {})
        missing = set(schema.get("required", [])) - set(value)
        if missing:
            raise ValueError("%s missing fields: %s" % (path, sorted(missing)))
        unknown = set(value) - set(properties)
        if unknown:
            raise ValueError("%s unknown fields: %s" % (path, sorted(unknown)))
        for key, item in value.items():
            validate(item, properties[key], path + "." + key)
    elif kind == "array":
        if not schema.get("minItems", 0) <= len(value) <= schema.get("maxItems", 100):
            raise ValueError("%s has invalid item count" % path)
        for index, item in enumerate(value):
            validate(item, schema["items"], "%s[%d]" % (path, index))
    elif kind == "string":
        if not schema.get("minLength", 0) <= len(value) <= schema.get("maxLength", 4096):
            raise ValueError("%s has invalid length" % path)
    elif kind in ("integer", "number"):
        if value < schema.get("minimum", -math.inf) or value > schema.get("maximum", math.inf):
            raise ValueError("%s is outside its allowed range" % path)


def object_schema(properties=None, required=()):
    return {"type": "object", "properties": properties or {},
            "required": list(required), "additionalProperties": False}


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict
    permission: str
    handler: Callable

    def spec(self):
        return {"type": "function", "function": {
            "name": self.name, "description": self.description, "parameters": self.parameters,
        }}


class Registry:
    def __init__(self):
        self.tools = {}

    def register(self, tool):
        if tool.name in self.tools:
            raise ValueError("Duplicate tool: " + tool.name)
        if tool.permission not in ("read", "paper", "memory"):
            raise ValueError("Unsupported permission: " + tool.permission)
        self.tools[tool.name] = tool

    def specs(self, mode):
        return [t.spec() for t in self.tools.values() if self.allowed(t, mode)]

    @staticmethod
    def allowed(tool, mode):
        return tool.permission in ("read", "memory") or (mode == "paper" and tool.permission == "paper")

    def execute(self, name, arguments, mode, context):
        tool = self.tools.get(name)
        if tool is None:
            return {"ok": False, "error": "unknown_tool", "message": name}
        if not self.allowed(tool, mode):
            return {"ok": False, "error": "permission_denied", "message": tool.permission + " mode required"}
        try:
            validate(arguments, tool.parameters)
        except (ValueError, TypeError) as error:
            return {"ok": False, "error": "invalid_arguments", "message": str(error)}
        try:
            return {"ok": True, "data": tool.handler(arguments, context)}
        except ValueError as error:
            return {"ok": False, "error": "invalid_input", "message": str(error)}
        except Exception as error:
            # Do not copy provider/network exception bodies or credentials into model context.
            return {"ok": False, "error": "tool_failed", "message": type(error).__name__}
