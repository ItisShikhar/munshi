"""Render shared tool signatures from the registry models."""

import hashlib
import json


def tool_signature_entries(definitions, *, callable_tools=()):
    """Build descriptions from local models, including safe built-in default factories."""
    bound_models = {tool.name: tool.args_schema for tool in callable_tools}
    entries = []
    for definition in definitions:
        entry = definition.planner_description()
        if definition.name in bound_models:
            entry.pop("description")
            if bound_models[definition.name] is definition.input_model:
                entry.pop("arguments")
                entries.append(entry)
                continue
        properties = entry["arguments"].get("properties", {})
        for name, field in definition.input_model.model_fields.items():
            if field.default_factory in (list, dict, tuple) and name in properties:
                properties[name]["default"] = field.default_factory()
        entries.append(entry)
    return entries


def signatures(entries):
    """Represent tool inputs and results using shared types from recorded models."""
    shared = {}
    by_hash = {}

    def typename(schema, local_defs):
        if "$ref" in schema:
            key = schema["$ref"].rsplit("/", 1)[-1]
            target = local_defs[key]
            digest = hashlib.sha256(json.dumps(target, sort_keys=True).encode()).hexdigest()
            if digest not in by_hash:
                name = key if key not in shared else f"{key}_{digest[:6]}"
                by_hash[digest] = name
                shared[name] = None
                shared[name] = typename(target, local_defs)
            return by_hash[digest]
        if "anyOf" in schema:
            return " | ".join(typename(value, local_defs) for value in schema["anyOf"])
        if "enum" in schema:
            return (
                "enum("
                + json.dumps(schema["enum"], ensure_ascii=False, separators=(",", ":"))
                + ")"
            )
        if "const" in schema:
            return "literal(" + json.dumps(schema["const"], ensure_ascii=False) + ")"
        kind = schema.get("type", "any")
        if kind == "object" and "properties" in schema:
            required = set(schema.get("required", []))
            parts = []
            for name, value in schema["properties"].items():
                optional = "?" if name not in required else ""
                default = (
                    "=" + json.dumps(value["default"], ensure_ascii=False)
                    if "default" in value
                    else ""
                )
                field = f"{name}{optional}:{typename(value, local_defs)}{default}"
                description = value.get("description")
                if description:
                    field += " " + json.dumps(description, ensure_ascii=False)
                parts.append(field)
            return "{" + ", ".join(parts) + "}"
        if kind == "array":
            if "prefixItems" in schema:
                base = (
                    "tuple["
                    + ", ".join(typename(v, local_defs) for v in schema["prefixItems"])
                    + "]"
                )
            else:
                base = "list[" + typename(schema.get("items", {}), local_defs) + "]"
        else:
            base = str(kind)
        constraints = {
            k: schema[k]
            for k in (
                "minimum",
                "maximum",
                "exclusiveMinimum",
                "exclusiveMaximum",
                "minLength",
                "maxLength",
                "minItems",
                "maxItems",
                "pattern",
            )
            if k in schema
            and not (
                "prefixItems" in schema
                and k in {"minItems", "maxItems"}
                and schema[k] == len(schema["prefixItems"])
            )
        }
        return base + (
            json.dumps(constraints, ensure_ascii=False, separators=(",", ":"))
            if constraints
            else ""
        )

    lines = []
    for entry in entries:
        args, result = entry.get("arguments"), entry["result"]
        inputs = (
            typename(args, args.get("$defs", {}))
            if args is not None
            else "(arguments in callable schema)"
        )
        outputs = typename(result, result.get("$defs", {}))
        flags = []
        if entry.get("may_complete_task"):
            flags.append("may_complete_task")
        if entry.get("effect") == "may_change_screen_or_input":
            flags.append("invalidates_snapshots")
        line = f"{entry['name']} {inputs} -> {outputs} {' '.join(flags)}".rstrip()
        if "description" in entry:
            line += f"\n  {entry['description']}"
        lines.append(line)
    types = "\n".join(f"{key} = {value}" for key, value in shared.items())
    return (
        "Optional fields use ?; omitted fields use their local default. Fields without a "
        "displayed default have a tool-defined default. Quoted text after a field explains it. "
        'Every typed argument can use an exact {"$result":"step.result.path"} reference.\n'
        + "Shared types:\n"
        + types
        + "\nTools:\n"
        + "\n".join(lines)
    )
