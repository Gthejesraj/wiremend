from __future__ import annotations

from pathlib import Path

import yaml

from wiremend.models import ApiChange, ApiSpec, ChangeSeverity, ChangeType
from wiremend.openapi.diff import diff_openapi_specs
from wiremend.openapi.loader import load_openapi_spec


def test_endpoint_removal(tmp_path: Path) -> None:
    old = _load(tmp_path, "old.yaml", _spec(paths={"/v1/payments": _operation()}))
    new = _load(tmp_path, "new.yaml", _spec(paths={}))

    changes = diff_openapi_specs(old, new)

    assert _has(changes, ChangeType.ENDPOINT_REMOVED, ChangeSeverity.BREAKING, "/v1/payments")


def test_endpoint_addition(tmp_path: Path) -> None:
    old = _load(tmp_path, "old.yaml", _spec(paths={}))
    new = _load(tmp_path, "new.yaml", _spec(paths={"/v1/payments": _operation()}))

    changes = diff_openapi_specs(old, new)

    assert _has(changes, ChangeType.ENDPOINT_ADDED, ChangeSeverity.NON_BREAKING, "/v1/payments")


def test_required_parameter_addition(tmp_path: Path) -> None:
    old = _load(tmp_path, "old.yaml", _spec(paths={"/v1/payments": _operation()}))
    new = _load(
        tmp_path,
        "new.yaml",
        _spec(
            paths={
                "/v1/payments": _operation(
                    parameters=[
                        {
                            "name": "currency",
                            "in": "query",
                            "required": True,
                            "schema": {"type": "string"},
                        }
                    ]
                )
            }
        ),
    )

    changes = diff_openapi_specs(old, new)

    assert _has(changes, ChangeType.PARAMETER_ADDED, ChangeSeverity.BREAKING, "/v1/payments")


def test_optional_to_required_parameter(tmp_path: Path) -> None:
    old = _load(
        tmp_path,
        "old.yaml",
        _spec(paths={"/v1/payments": _operation(parameters=[_query_param(required=False)])}),
    )
    new = _load(
        tmp_path,
        "new.yaml",
        _spec(paths={"/v1/payments": _operation(parameters=[_query_param(required=True)])}),
    )

    changes = diff_openapi_specs(old, new)

    assert _has(
        changes,
        ChangeType.PARAMETER_REQUIRED_CHANGED,
        ChangeSeverity.BREAKING,
        "/v1/payments",
    )


def test_parameter_type_change(tmp_path: Path) -> None:
    old = _load(
        tmp_path,
        "old.yaml",
        _spec(paths={"/v1/payments": _operation(parameters=[_query_param(schema_type="string")])}),
    )
    new = _load(
        tmp_path,
        "new.yaml",
        _spec(paths={"/v1/payments": _operation(parameters=[_query_param(schema_type="integer")])}),
    )

    changes = diff_openapi_specs(old, new)

    assert _has(changes, ChangeType.PARAMETER_TYPE_CHANGED, ChangeSeverity.BREAKING, "/v1/payments")


def test_nested_schema_property_removal(tmp_path: Path) -> None:
    old = _load(
        tmp_path,
        "old.yaml",
        _spec(response_properties={"customer": _object_property({"address": {"type": "string"}})}),
    )
    new = _load(
        tmp_path,
        "new.yaml",
        _spec(response_properties={"customer": _object_property({})}),
    )

    changes = diff_openapi_specs(old, new)

    assert any(
        change.change_type is ChangeType.RESPONSE_PROPERTY_REMOVED
        and change.location == "200.customer.address"
        for change in changes
    )


def test_response_schema_change(tmp_path: Path) -> None:
    old = _load(tmp_path, "old.yaml", _spec(response_properties={"id": {"type": "string"}}))
    new = _load(tmp_path, "new.yaml", _spec(response_properties={"id": {"type": "integer"}}))

    changes = diff_openapi_specs(old, new)

    assert _has(
        changes,
        ChangeType.RESPONSE_PROPERTY_TYPE_CHANGED,
        ChangeSeverity.BREAKING,
        "/v1/payments",
    )


def _load(tmp_path: Path, name: str, spec: dict[str, object]) -> ApiSpec:
    spec_path = tmp_path / name
    spec_path.write_text(yaml.safe_dump(spec), encoding="utf-8")
    return load_openapi_spec(spec_path)


def _has(
    changes: tuple[ApiChange, ...],
    change_type: ChangeType,
    severity: ChangeSeverity,
    path: str,
) -> bool:
    return any(
        change.change_type is change_type and change.severity is severity and change.path == path
        for change in changes
    )


def _spec(
    *,
    paths: dict[str, object] | None = None,
    response_properties: dict[str, object] | None = None,
) -> dict[str, object]:
    return {
        "openapi": "3.0.0",
        "info": {"title": "Payment API", "version": "1.0.0"},
        "paths": paths
        if paths is not None
        else {"/v1/payments": _operation(response_properties=response_properties)},
    }


def _operation(
    *,
    parameters: list[dict[str, object]] | None = None,
    response_properties: dict[str, object] | None = None,
) -> dict[str, object]:
    return {
        "post": {
            "parameters": parameters or [],
            "requestBody": {
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "required": ["amount"],
                            "properties": {"amount": {"type": "integer"}},
                        }
                    }
                }
            },
            "responses": {
                "200": {
                    "description": "OK",
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "object",
                                "properties": response_properties
                                if response_properties is not None
                                else {"id": {"type": "string"}},
                            }
                        }
                    },
                }
            },
        }
    }


def _query_param(required: bool = False, schema_type: str = "string") -> dict[str, object]:
    return {
        "name": "currency",
        "in": "query",
        "required": required,
        "schema": {"type": schema_type},
    }


def _object_property(properties: dict[str, object]) -> dict[str, object]:
    return {"type": "object", "properties": properties}
