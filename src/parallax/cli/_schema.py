"""parallax schema — prints brief.yaml and plan.yaml field reference."""
from __future__ import annotations

import json
import sys
from enum import Enum
from pathlib import Path
from typing import Any, Optional

import typer


def _command_info(command: Any) -> dict:
    """Command tree as plain data. Duck-typed: typer >= 0.27 vendors click and has no `to_info_dict`."""
    info: dict = {
        "name": command.name,
        "help": command.help,
        "params": [
            {
                "name": p.name,
                "param_type_name": p.param_type_name,
                "opts": p.opts,
                "required": p.required,
                "is_flag": getattr(p, "is_flag", False),
                "help": getattr(p, "help", None),
            }
            for p in command.params
        ],
    }
    if getattr(command, "commands", None):
        info["commands"] = {name: _command_info(sub) for name, sub in command.commands.items()}
    return info


class SchemaTarget(str, Enum):
    brief = "brief"
    plan = "plan"
    analysis = "analysis"
    cli = "cli"


def register_schema(app: typer.Typer) -> None:
    app.command("schema")(_schema_cmd)


def _schema_cmd(
    target: Optional[SchemaTarget] = typer.Argument(default=None, help="Which schema to emit. Omit to print a human-readable field overview of both."),
    output: Optional[str] = typer.Option(None, "--output", metavar="FILE", help="Write schema to FILE instead of stdout (requires a target)."),
) -> int:
    """Print the brief, plan, analysis, or CLI schema (`schema brief`, `schema plan`, `schema analysis`, `schema cli`)."""
    from ..analysis import Analysis
    from ..brief import Brief
    from ..plan import Plan

    if output is not None and target is None:
        print(
            "error: --output requires a target: `parallax schema brief --output f.json` or `parallax schema plan --output f.json`",
            file=sys.stderr,
        )
        return 1

    if target == SchemaTarget.cli:
        # Lazy import to avoid circular dependency
        from parallax import cli as _cli_mod
        print(json.dumps(_command_info(typer.main.get_group(_cli_mod.app)), indent=2))
        return 0

    if target is not None:
        model = {SchemaTarget.brief: Brief, SchemaTarget.plan: Plan, SchemaTarget.analysis: Analysis}[target]
        schema = model.model_json_schema()
        if target == SchemaTarget.brief:
            schema["$defs"]["BriefScene"]["properties"].pop("brand_ref", None)
            schema["$defs"].pop("BrandRef", None)
        text = json.dumps(schema, indent=2)
        if output is not None:
            Path(output).write_text(text)
            print(f"Wrote {target.value} schema to {output}", file=sys.stderr)
        else:
            print(text)
        return 0

    # Bare `parallax schema` — human-readable overview of both
    brief_model = Brief
    plan_model = Plan
    print("brief.yaml — human spec (what to make; authored by you or the agent)")
    print("plan.yaml  — engine spec (how to make it; locked assets, model picks, per-scene detail)")
    print()
    _print_schema("brief", brief_model)
    print()
    _print_schema("plan", plan_model)
    return 0


def _print_schema(name: str, model) -> None:
    schema = model.model_json_schema()
    defs = schema.get("$defs", {})
    required = set(schema.get("required", []))
    properties = schema.get("properties", {})

    print(f"# {name}.yaml")
    _print_fields(properties, defs, required, prefix="")


def _print_fields(
    properties: dict[str, Any],
    defs: dict[str, Any],
    required: set[str],
    prefix: str,
) -> None:
    for name, prop in properties.items():
        full_name = f"{prefix}{name}" if prefix else name
        _print_field(full_name, prop, defs, name in required)

        # Recurse into nested object models
        resolved = _resolve_ref(prop, defs)
        if resolved and resolved.get("type") == "object":
            sub_props = resolved.get("properties", {})
            sub_req = set(resolved.get("required", []))
            _print_fields(sub_props, defs, sub_req, prefix=f"{full_name}.")

        # Recurse into array-of-object items
        elif resolved and resolved.get("type") == "array":
            items = resolved.get("items", {})
            item_resolved = _resolve_ref(items, defs)
            if item_resolved and item_resolved.get("type") == "object":
                sub_props = item_resolved.get("properties", {})
                sub_req = set(item_resolved.get("required", []))
                _print_fields(sub_props, defs, sub_req, prefix=f"{full_name}[].")

        # Recurse if the property itself is a $ref to an object
        elif "$ref" in prop and resolved and resolved.get("type") == "object":
            pass  # already handled above via resolved check


def _print_field(name: str, prop: dict, defs: dict, is_required: bool) -> None:
    resolved = _resolve_ref(prop, defs)
    effective = resolved if resolved else prop
    type_str = _type_label(effective, defs)
    default = _default_label(prop)
    req_str = "(required)" if is_required else default
    print(f"  {name:<45} {type_str:<30} {req_str}")


def _resolve_ref(prop: dict, defs: dict) -> dict | None:
    """Follow a $ref one level into $defs. Returns None if not a ref."""
    ref = prop.get("$ref")
    if not ref:
        return None
    # $ref format: "#/$defs/ModelName"
    key = ref.split("/")[-1]
    return defs.get(key)


def _type_label(prop: dict, defs: dict) -> str:
    if "enum" in prop:
        return "enum: " + " | ".join(str(v) for v in prop["enum"])

    typ = prop.get("type")
    if typ == "string":
        return "string"
    if typ == "integer":
        return "int"
    if typ == "number":
        return "float"
    if typ == "boolean":
        return "bool"
    if typ == "null":
        return "null"
    if typ == "object":
        return "object"
    if typ == "array":
        items = prop.get("items", {})
        item_resolved = _resolve_ref(items, defs)
        item = item_resolved if item_resolved else items
        if item.get("type") == "object":
            return "list[object]"
        return f"list[{_type_label(item, defs)}]"

    # anyOf / oneOf — common for nullable fields
    any_of = prop.get("anyOf") or prop.get("oneOf")
    if any_of:
        types = [_type_label(t, defs) for t in any_of if t.get("type") != "null"]
        nullable = any(t.get("type") == "null" for t in any_of)
        base = " | ".join(types) if types else "any"
        return f"{base}?" if nullable else base

    return "any"


def _default_label(original: dict) -> str:
    # Default lives on the original (un-resolved) prop in Pydantic v2 JSON Schema
    if "default" in original:
        val = original["default"]
        if val is None:
            return "[default: null]"
        if isinstance(val, (list, dict)):
            return f"[default: {json.dumps(val)}]"
        return f"[default: {val!r}]"
    return ""
