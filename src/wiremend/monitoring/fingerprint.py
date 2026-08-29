from __future__ import annotations

import hashlib
import json
from typing import Any

import yaml


def canonical_spec_json(text: str) -> str:
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        parsed = yaml.safe_load(text)
    if not isinstance(parsed, dict):
        raise ValueError("OpenAPI specification must be a JSON/YAML object.")
    return json.dumps(parsed, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def canonical_spec_hash(text: str) -> str:
    return hashlib.sha256(canonical_spec_json(text).encode("utf-8")).hexdigest()


def pretty_canonical_json(text: str) -> str:
    parsed: Any = json.loads(canonical_spec_json(text))
    return json.dumps(parsed, sort_keys=True, indent=2, ensure_ascii=False) + "\n"


def change_fingerprint(api_name: str, old_hash: str, new_hash: str) -> str:
    material = f"{api_name}:{old_hash}:{new_hash}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:8]
