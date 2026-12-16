"""Build provider-enforced strict schemas for model tool calls."""

from __future__ import annotations

from copy import deepcopy
from typing import Any


class StrictToolSchemaError(ValueError):
    """A tool schema cannot be represented by the supported strict JSON Schema subset."""


def strict_tool_definitions(
    tools: list[object] | tuple[object, ...],
    *,
    schema_overrides: dict[str, dict[str, Any]] | None = None,
    enforce_provider_strict: bool = True,
) -> list[dict[str, Any]]:
    """Convert LangChain tools to OpenAI-compatible function definitions."""
    overrides = schema_overrides or {}
    definitions = []
    names: set[str] = set()
    for tool in tools:
        name = getattr(tool, "name", None)
        description = getattr(tool, "description", "")
        args_schema = getattr(tool, "args_schema", None)
        if not isinstance(name, str) or args_schema is None:
            raise StrictToolSchemaError("tool_schema_unavailable")
        if name in names:
            raise StrictToolSchemaError(f"duplicate_tool_definition:{name}")
        names.add(name)
        try:
            parameters = args_schema.model_json_schema()
        except (AttributeError, TypeError, ValueError) as exc:
            raise StrictToolSchemaError("tool_schema_unavailable") from exc
        parameters = _expand_references(parameters)
        properties = parameters.get("properties")
        if not isinstance(properties, dict):
            raise StrictToolSchemaError("tool_parameters_must_be_object")
        for property_name, schema in overrides.get(name, {}).items():
            if property_name not in properties:
                raise StrictToolSchemaError("tool_schema_override_unknown_property")
            properties[property_name] = deepcopy(schema)
        parameters = _strictify(parameters, require_all=enforce_provider_strict)
        if "description" in parameters and parameters["description"] == description:
            del parameters["description"]
        definitions.append(
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": description,
                    "parameters": parameters,
                    **({"strict": True} if enforce_provider_strict else {}),
                },
            }
        )
    return definitions


def model_parameters_schema(model: type, *, enforce_provider_strict: bool = True) -> dict[str, Any]:
    """Return a fully expanded parameter schema for a Pydantic model."""
    try:
        schema = model.model_json_schema()
    except (AttributeError, TypeError, ValueError) as exc:
        raise StrictToolSchemaError("tool_schema_unavailable") from exc
    return _strictify(_expand_references(schema), require_all=enforce_provider_strict)


def compact_conditional_plan_schema(
    plan_model: type,
    definitions: tuple[object, ...],
) -> dict[str, Any]:
    """List available tools once. The registry validates each tool's arguments locally."""
    if not definitions:
        raise StrictToolSchemaError("conditional_plan_tools_unavailable")

    schema = model_parameters_schema(plan_model, enforce_provider_strict=False)
    step = schema["properties"]["steps"]["items"]["properties"]
    names = [definition.name for definition in definitions]
    if len(names) != len(set(names)):
        raise StrictToolSchemaError("duplicate_conditional_tool_definition")
    step["tool_name"] = {"type": "string", "enum": names}
    step["arguments"] = {
        "type": "string",
        "description": (
            "JSON-encoded object containing this tool's arguments, including any $result references. "
            "Use {} for no arguments. The local tool schema validates the decoded object."
        ),
    }
    return schema


def _expand_references(schema: dict[str, Any]) -> dict[str, Any]:
    """Inline local Pydantic definitions and merge object intersections."""
    definitions = schema.get("$defs") or schema.get("definitions") or {}

    def expand(value: Any, active: frozenset[str] = frozenset()) -> Any:
        if isinstance(value, list):
            return [expand(item, active) for item in value]
        if not isinstance(value, dict):
            return value

        reference = value.get("$ref")
        if isinstance(reference, str):
            prefix = "#/$defs/" if reference.startswith("#/$defs/") else "#/definitions/"
            if not reference.startswith(prefix):
                raise StrictToolSchemaError("external_schema_reference_unsupported")
            name = reference.removeprefix(prefix).replace("~1", "/").replace("~0", "~")
            if name in active or name not in definitions:
                raise StrictToolSchemaError("recursive_or_missing_schema_reference")
            resolved = expand(definitions[name], active | {name})
            siblings = {key: expand(item, active) for key, item in value.items() if key != "$ref"}
            return _merge_schema(resolved, siblings)

        result = {
            key: expand(item, active)
            for key, item in value.items()
            if key not in {"$defs", "definitions"}
        }
        all_of = result.pop("allOf", None)
        if isinstance(all_of, list):
            merged: dict[str, Any] = {}
            for item in all_of:
                merged = _merge_schema(merged, item)
            result = _merge_schema(merged, result)
        return result

    return expand(schema)


def _merge_schema(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    merged = deepcopy(left)
    for key, value in right.items():
        if key == "properties" and isinstance(merged.get(key), dict) and isinstance(value, dict):
            merged[key] = {**merged[key], **deepcopy(value)}
        elif key == "required" and isinstance(merged.get(key), list) and isinstance(value, list):
            merged[key] = list(dict.fromkeys([*merged[key], *value]))
        elif isinstance(merged.get(key), dict) and isinstance(value, dict):
            merged[key] = _merge_schema(merged[key], value)
        else:
            merged[key] = deepcopy(value)
    return merged


def _strictify(schema: dict[str, Any], *, require_all: bool) -> dict[str, Any]:
    """Normalize the schema and enforce closed, required properties in strict mode."""
    result = deepcopy(schema)
    result.pop("title", None)
    result.pop("default", None)
    result.pop("examples", None)

    constant = result.pop("const", None)
    if constant is not None:
        result["enum"] = [constant]

    prefix_items = result.pop("prefixItems", None)
    if isinstance(prefix_items, list):
        items = [_strictify(item, require_all=require_all) for item in prefix_items]
        if items and any(item != items[0] for item in items[1:]):
            result["items"] = {"anyOf": items}
        elif items:
            result["items"] = items[0]
        else:
            result["items"] = {}
        result["minItems"] = len(items)
        result["maxItems"] = len(items)

    for key in ("anyOf", "oneOf"):
        if isinstance(result.get(key), list):
            branches = [_strictify(item, require_all=require_all) for item in result[key]]
            if key == "oneOf":
                result.pop("oneOf")
                result["anyOf"] = branches
            else:
                result[key] = branches
    if isinstance(result.get("items"), dict):
        result["items"] = _strictify(result["items"], require_all=require_all)

    properties = result.get("properties")
    if result.get("type") == "object" or isinstance(properties, dict):
        if not require_all and not isinstance(properties, dict):
            return result
        if not isinstance(properties, dict):
            properties = {}
            result["properties"] = properties
        additional = result.get("additionalProperties")
        if require_all and additional not in (None, False):
            raise StrictToolSchemaError("unbounded_object_schema_unsupported")
        result["properties"] = {
            key: _strictify(value, require_all=require_all) for key, value in properties.items()
        }
        if require_all:
            result["required"] = list(properties)
            result["additionalProperties"] = False
        else:
            result.setdefault("additionalProperties", False)

    return result
