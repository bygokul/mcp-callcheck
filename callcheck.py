"""Check saved MCP tool calls against two local tool catalogs."""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
import math
from pathlib import Path
import sys

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError


@dataclass(frozen=True)
class Finding:
    case: int
    tool: str
    reason: str
    path: str = ""


DIALECT = "https://json-schema.org/draft/2020-12/schema"

# Where Draft 2020-12 puts subschemas. Its meta-schema still describes the
# deprecated "definitions" and "dependencies" this way, so they stay strict.
ONE_SCHEMA = {"additionalProperties", "contains", "contentSchema", "else", "if", "items",
              "not", "propertyNames", "then", "unevaluatedItems", "unevaluatedProperties"}
SCHEMA_LISTS = {"allOf", "anyOf", "oneOf", "prefixItems"}
SCHEMA_MAPS = {"$defs", "definitions", "dependencies", "dependentSchemas",
               "patternProperties", "properties"}


def check_dialect(schema: object) -> None:
    """Refuse references and other dialects wherever 2020-12 expects a schema."""
    if not isinstance(schema, dict):
        return  # Booleans are complete schemas; check_schema judges other types.
    if "$ref" in schema or "$dynamicRef" in schema:
        raise ValueError("expand schema references before replay")
    if schema.get("$schema", DIALECT) != DIALECT:
        raise ValueError("expected JSON Schema 2020-12")
    for keyword, value in schema.items():
        if keyword in ONE_SCHEMA:
            check_dialect(value)
        elif keyword in SCHEMA_LISTS and isinstance(value, list):
            for item in value:
                check_dialect(item)
        elif keyword in SCHEMA_MAPS and isinstance(value, dict):
            for item in value.values():  # Keys are names, even "$ref".
                check_dialect(item)
        # Everything else is literal data or a keyword the validator ignores.


def catalog(document: object) -> dict[str, Draft202012Validator]:
    if not isinstance(document, dict) or not isinstance(document.get("tools"), list):
        raise ValueError("expected a tools/list result with a tools array")
    if document.get("nextCursor") is not None:
        raise ValueError("combine all pages of the catalog before comparing")
    validators = {}
    for i, tool in enumerate(document["tools"], 1):
        if not isinstance(tool, dict) or not isinstance(tool.get("name"), str):
            raise ValueError(f"tool {i} needs a name")
        name = tool["name"]
        if not name.strip() or name in validators:
            raise ValueError(f"tool {i} has an empty or duplicate name")
        schema = tool.get("inputSchema")
        if not isinstance(schema, dict) or schema.get("type") != "object":
            raise ValueError(f"tool {i} needs an object inputSchema")
        check_dialect(schema)
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError as exc:
            raise ValueError(f"tool {i} has an invalid inputSchema") from exc
        validators[name] = Draft202012Validator(schema)
    return validators


def pointer(parts) -> str:
    return "".join("/" + str(p).replace("~", "~0").replace("/", "~1") for p in parts)


def compare(before: dict, after: dict, calls: list) -> list[Finding]:
    """A regression is a previously valid call that the candidate rejects."""
    if not isinstance(calls, list) or not calls:
        raise ValueError("expected a nonempty array of tool calls")
    findings = []
    for i, call in enumerate(calls, 1):
        if not isinstance(call, dict) or not isinstance(call.get("name"), str):
            raise ValueError(f"case {i} needs a tool name")
        name = call["name"]
        args = call.get("arguments", {})
        if not isinstance(args, dict):
            raise ValueError(f"case {i} needs an arguments object")
        if name not in before or not before[name].is_valid(args):
            raise ValueError(f"case {i} did not pass the baseline")
        if name not in after:
            findings.append(Finding(i, name, "tool removed"))
            continue
        error = next(after[name].iter_errors(args), None)
        if error:
            # A raw validation message can contain the entire input object.
            findings.append(Finding(i, name, str(error.validator), pointer(error.path)))
    return findings


def read(path: Path):
    def finite_float(text):
        number = float(text)
        if not math.isfinite(number):
            raise ValueError("non-finite JSON number")
        return number

    def unambiguous(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate key in JSON input")
            result[key] = value
        return result

    try:
        return json.loads(path.read_text(encoding="utf-8"), parse_constant=finite_float,
                          parse_float=finite_float,
                          object_pairs_hook=unambiguous)
    except (OSError, ValueError) as exc:
        raise ValueError(f"cannot read {display(path.name)} as unambiguous JSON") from exc


def display(value: str) -> str:
    """Keep identifiers on one line, even when they contain control characters."""
    return value if value.isprintable() else json.dumps(value)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("baseline", "candidate", "calls"):
        parser.add_argument(key, type=Path)
    parser.add_argument("--json", action="store_true")
    options = parser.parse_args()
    try:
        old = catalog(read(options.baseline))
        new = catalog(read(options.candidate))
        calls = read(options.calls)
        findings = compare(old, new, calls)
    except ValueError as exc:
        print(f"Input error: {exc}", file=sys.stderr)
        return 2
    except (RecursionError, ArithmeticError, TypeError):
        print("Input error: schema or call could not be evaluated", file=sys.stderr)
        return 2

    uncovered = sorted(old.keys() - {call["name"] for call in calls})
    if options.json:
        print(json.dumps({
            "checked": len(calls),
            "regressions": [asdict(f) for f in findings],
            "uncovered": uncovered,
        }, indent=2))
    else:
        for f in findings:
            print(f"case {f.case}  {display(f.tool)}  {display(f.path) or '(root)'}  {f.reason}")
        if uncovered:
            print(f"No saved calls for {json.dumps(uncovered)}")
        print(f"{len(calls)} calls checked, {len(findings)} regressions")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
