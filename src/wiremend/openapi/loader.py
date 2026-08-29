from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import yaml

from wiremend.models import ApiSpec
from wiremend.openapi.normalizer import normalize_openapi


class OpenApiLoadError(Exception):
    """Raised when an OpenAPI document cannot be loaded or normalized."""


JsonObject = dict[str, Any]


def load_openapi_spec(path: Path) -> ApiSpec:
    if not path.exists():
        msg = f"OpenAPI specification does not exist: {path}"
        raise OpenApiLoadError(msg)
    if not path.is_file():
        msg = f"OpenAPI specification is not a file: {path}"
        raise OpenApiLoadError(msg)

    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError as exc:
        msg = f"Could not read OpenAPI specification {path}: {exc}"
        raise OpenApiLoadError(msg) from exc

    try:
        parsed = (
            json.loads(raw_text) if path.suffix.lower() == ".json" else yaml.safe_load(raw_text)
        )
    except (json.JSONDecodeError, yaml.YAMLError) as exc:
        msg = f"Could not parse OpenAPI specification {path}: {exc}"
        raise OpenApiLoadError(msg) from exc

    if not isinstance(parsed, dict):
        msg = f"OpenAPI specification must be a JSON/YAML object: {path}"
        raise OpenApiLoadError(msg)

    document = cast(JsonObject, parsed)
    version = document.get("openapi")
    if not isinstance(version, str) or not version.startswith("3."):
        msg = f"Only OpenAPI 3.x specifications are supported: {path}"
        raise OpenApiLoadError(msg)

    paths = document.get("paths")
    if not isinstance(paths, dict):
        msg = f"OpenAPI specification must contain a 'paths' object: {path}"
        raise OpenApiLoadError(msg)

    try:
        return normalize_openapi(document, path)
    except ValueError as exc:
        msg = f"Malformed OpenAPI specification {path}: {exc}"
        raise OpenApiLoadError(msg) from exc
