"""Checks canopy's JSON files against the schemas in schemas/."""

import json
from functools import cache
from pathlib import Path

import jsonschema_rs

FOLDER = Path(__file__).parent / "schemas"


class SchemaError(ValueError):
    pass


def load(name: str) -> dict:
    return json.loads((FOLDER / f"{name}.schema.json").read_text(encoding="utf-8"))


@cache
def validator(name: str) -> jsonschema_rs.Draft202012Validator:
    # Compiled, because a graph can have hundreds of thousands of values
    return jsonschema_rs.Draft202012Validator(load(name))


def check(name: str, data) -> None:
    """Raise SchemaError if data isn't a valid `name` (graph, view or project)."""
    error = next(iter(validator(name).iter_errors(data)), None)
    if error:
        where = "/".join(str(part) for part in error.instance_path) or "top level"
        raise SchemaError(f"not a valid {name} file, at {where}: {error.message[:300]}")


def check_against(shape: dict, data) -> None:
    """The same, for a schema that isn't in a file."""
    error = next(iter(jsonschema_rs.Draft202012Validator(shape).iter_errors(data)), None)
    if error:
        where = "/".join(str(part) for part in error.instance_path)
        raise SchemaError(f"{where + ': ' if where else ''}{error.message[:300]}")
