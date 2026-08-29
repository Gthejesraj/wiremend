from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from wiremend.openapi.loader import OpenApiLoadError, load_openapi_spec


def test_yaml_spec_loading(tmp_path: Path) -> None:
    spec_path = _write_yaml_spec(tmp_path, "spec.yaml", _minimal_spec())

    spec = load_openapi_spec(spec_path)

    assert spec.openapi_version == "3.0.0"
    assert len(spec.operations) == 1
    assert spec.operations[0].path == "/v1/payments"


def test_json_spec_loading(tmp_path: Path) -> None:
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps(_minimal_spec()), encoding="utf-8")

    spec = load_openapi_spec(spec_path)

    assert spec.operations[0].method.value == "post"


def test_invalid_spec_handling(tmp_path: Path) -> None:
    spec_path = tmp_path / "spec.yaml"
    spec_path.write_text("info:\n  title: Missing OpenAPI\n", encoding="utf-8")

    with pytest.raises(OpenApiLoadError, match="OpenAPI 3.x"):
        load_openapi_spec(spec_path)


def test_remote_ref_returns_warning(tmp_path: Path) -> None:
    spec = _minimal_spec()
    paths = spec["paths"]
    assert isinstance(paths, dict)
    path_item = paths["/v1/payments"]
    assert isinstance(path_item, dict)
    operation = path_item["post"]
    assert isinstance(operation, dict)
    request_body = operation["requestBody"]
    assert isinstance(request_body, dict)
    content = request_body["content"]
    assert isinstance(content, dict)
    media = content["application/json"]
    assert isinstance(media, dict)
    media["schema"] = {"$ref": "https://example.com/schema.yaml#/Payment"}
    spec_path = _write_yaml_spec(tmp_path, "spec.yaml", spec)

    loaded = load_openapi_spec(spec_path)

    assert loaded.warnings == (
        "Remote references are not supported: https://example.com/schema.yaml#/Payment",
    )


def _write_yaml_spec(tmp_path: Path, name: str, spec: dict[str, object]) -> Path:
    spec_path = tmp_path / name
    spec_path.write_text(yaml.safe_dump(spec), encoding="utf-8")
    return spec_path


def _minimal_spec() -> dict[str, object]:
    return {
        "openapi": "3.0.0",
        "info": {"title": "Payment API", "version": "1.0.0"},
        "paths": {
            "/v1/payments": {
                "post": {
                    "requestBody": {
                        "content": {
                            "application/json": {
                                "schema": {"$ref": "#/components/schemas/PaymentRequest"}
                            }
                        }
                    },
                    "responses": {
                        "200": {
                            "description": "OK",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/Payment"}
                                }
                            },
                        }
                    },
                }
            }
        },
        "components": {
            "schemas": {
                "PaymentRequest": {
                    "type": "object",
                    "required": ["amount"],
                    "properties": {"amount": {"type": "integer"}},
                },
                "Payment": {
                    "type": "object",
                    "properties": {"id": {"type": "string"}},
                },
            }
        },
    }
