"""Load versioned GenosArc archive and coordinate-index schemas."""

from __future__ import annotations

import json
from importlib.resources import files
from typing import Any

from jsonschema import Draft202012Validator


SCHEMA_FILES = {
    "archive": "archive-metadata-v1.schema.json",
    "archive-v2": "archive-metadata-v2.schema.json",
    "chunk-index": "chunk-coordinate-index-v1.schema.json",
    "global-index": "global-coordinate-index-v1.schema.json",
    "source-layout": "source-layout-v1.schema.json",
}


def load_schema(name: str) -> dict[str, Any]:
    try:
        filename = SCHEMA_FILES[name]
    except KeyError as exc:
        raise ValueError(f"unknown schema {name!r}") from exc
    resource = files("genosarc.schemas").joinpath(filename)
    return json.loads(resource.read_text(encoding="utf-8"))


def validate(instance: dict[str, Any], name: str) -> None:
    validator = Draft202012Validator(load_schema(name))
    errors = sorted(validator.iter_errors(instance), key=lambda error: list(error.path))
    if errors:
        details = "; ".join(
            f"{'.'.join(map(str, error.path)) or '<root>'}: {error.message}"
            for error in errors[:10]
        )
        raise ValueError(f"{name} schema validation failed: {details}")


def validate_archive_metadata(metadata: dict[str, Any]) -> None:
    validate(metadata, "archive-v2" if metadata.get("version") == 2 else "archive")


def validate_chunk_index(index: dict[str, Any]) -> None:
    validate(index, "chunk-index")


def validate_global_index(index: dict[str, Any]) -> None:
    validate(index, "global-index")

