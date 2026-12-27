"""Checks canopy's JSON files against the schemas in schemas/."""

import json
from functools import cache
from pathlib import Path

import jsonschema_rs

FOLDER = Path(__file__).parent / "schemas"


class SchemaError(ValueError):
    pass


@cache
def validator(name: str) -> jsonschema_rs.Draft202012Validator:
    # Compiled, because a graph can have hundreds of thousands of values
    return jsonschema_rs.Draft202012Validator(json.loads((FOLDER / f"{name}.schema.json").read_text()))


def check(name: str, data) -> None:
    """Raise SchemaError if data isn't a valid `name` (graph, view or project)."""
    error = next(iter(validator(name).iter_errors(data)), None)
    if error:
        where = "/".join(str(part) for part in error.instance_path) or "top level"
        raise SchemaError(f"not a valid {name} file, at {where}: {error.message[:300]}")
