"""Checks canopy's JSON files against the schemas in schemas/."""

import json
from functools import cache
from pathlib import Path

from jsonschema import Draft202012Validator

FOLDER = Path(__file__).parent / "schemas"


class SchemaError(ValueError):
    pass


@cache
def validator(name: str) -> Draft202012Validator:
    schema = json.loads((FOLDER / f"{name}.schema.json").read_text())
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def check(name: str, data) -> None:
    """Raise SchemaError if data isn't a valid `name` (graph, view or project)."""
    error = next(iter(validator(name).iter_errors(data)), None)
    if error:
        where = "/".join(str(part) for part in error.absolute_path) or "top level"
        raise SchemaError(f"not a valid {name} file, at {where}: {error.message[:300]}")
