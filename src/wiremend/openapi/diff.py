from __future__ import annotations

from collections.abc import Iterable

from wiremend.models import (
    ApiChange,
    ApiOperation,
    ApiParameter,
    ApiSpec,
    ChangeSeverity,
    ChangeType,
    SchemaProperty,
)


def diff_openapi_specs(old_spec: ApiSpec, new_spec: ApiSpec) -> tuple[ApiChange, ...]:
    old_operations = old_spec.operation_map()
    new_operations = new_spec.operation_map()
    changes: list[ApiChange] = []

    old_paths = {path for path, _method in old_operations}
    new_paths = {path for path, _method in new_operations}

    for path in sorted(old_paths - new_paths):
        changes.append(
            ApiChange(
                change_type=ChangeType.ENDPOINT_REMOVED,
                severity=ChangeSeverity.BREAKING,
                path=path,
                explanation=f"Endpoint removed: {path}",
            )
        )

    for path in sorted(new_paths - old_paths):
        changes.append(
            ApiChange(
                change_type=ChangeType.ENDPOINT_ADDED,
                severity=ChangeSeverity.NON_BREAKING,
                path=path,
                explanation=f"Endpoint added: {path}",
            )
        )

    for path in sorted(old_paths & new_paths):
        old_methods = {
            method for operation_path, method in old_operations if operation_path == path
        }
        new_methods = {
            method for operation_path, method in new_operations if operation_path == path
        }

        for method in sorted(old_methods - new_methods, key=lambda item: item.value):
            changes.append(
                ApiChange(
                    change_type=ChangeType.METHOD_REMOVED,
                    severity=ChangeSeverity.BREAKING,
                    path=path,
                    method=method,
                    explanation=f"HTTP method removed: {method.value.upper()} {path}",
                )
            )

        for method in sorted(new_methods - old_methods, key=lambda item: item.value):
            changes.append(
                ApiChange(
                    change_type=ChangeType.METHOD_ADDED,
                    severity=ChangeSeverity.NON_BREAKING,
                    path=path,
                    method=method,
                    explanation=f"HTTP method added: {method.value.upper()} {path}",
                )
            )

        for method in sorted(old_methods & new_methods, key=lambda item: item.value):
            changes.extend(
                _diff_operations(old_operations[(path, method)], new_operations[(path, method)])
            )

    changes.extend(_warning_changes(old_spec.warnings, "old specification"))
    changes.extend(_warning_changes(new_spec.warnings, "new specification"))
    return tuple(changes)


def _diff_operations(old: ApiOperation, new: ApiOperation) -> Iterable[ApiChange]:
    yield from _diff_parameters(old, new)
    yield from _diff_request_properties(old, new)
    yield from _diff_response_statuses(old, new)
    yield from _diff_response_properties(old, new)


def _diff_parameters(old: ApiOperation, new: ApiOperation) -> Iterable[ApiChange]:
    old_parameters = {parameter.key: parameter for parameter in old.parameters}
    new_parameters = {parameter.key: parameter for parameter in new.parameters}

    for key in sorted(old_parameters):
        if key not in new_parameters:
            parameter = old_parameters[key]
            yield _parameter_change(
                old,
                ChangeType.PARAMETER_REMOVED,
                ChangeSeverity.BREAKING,
                parameter,
                f"Parameter removed: {parameter.location}.{parameter.name}",
                previous=parameter.schema_type,
            )

    for key in sorted(new_parameters):
        if key not in old_parameters:
            parameter = new_parameters[key]
            severity = (
                ChangeSeverity.BREAKING if parameter.required else ChangeSeverity.NON_BREAKING
            )
            required_label = "Required" if parameter.required else "Optional"
            yield _parameter_change(
                old,
                ChangeType.PARAMETER_ADDED,
                severity,
                parameter,
                f"{required_label} parameter added: {parameter.name}",
                new=parameter.schema_type,
            )

    for key in sorted(old_parameters.keys() & new_parameters.keys()):
        old_parameter = old_parameters[key]
        new_parameter = new_parameters[key]
        if old_parameter.required != new_parameter.required:
            severity = (
                ChangeSeverity.BREAKING if new_parameter.required else ChangeSeverity.NON_BREAKING
            )
            yield _parameter_change(
                old,
                ChangeType.PARAMETER_REQUIRED_CHANGED,
                severity,
                new_parameter,
                (
                    f"Parameter requirement changed: {new_parameter.name} "
                    f"{old_parameter.required} -> {new_parameter.required}"
                ),
                previous=str(old_parameter.required),
                new=str(new_parameter.required),
            )
        if old_parameter.schema_type != new_parameter.schema_type:
            yield _parameter_change(
                old,
                ChangeType.PARAMETER_TYPE_CHANGED,
                ChangeSeverity.BREAKING,
                new_parameter,
                (
                    f"Parameter type changed: {new_parameter.name} "
                    f"{old_parameter.schema_type} -> {new_parameter.schema_type}"
                ),
                previous=old_parameter.schema_type,
                new=new_parameter.schema_type,
            )


def _parameter_change(
    operation: ApiOperation,
    change_type: ChangeType,
    severity: ChangeSeverity,
    parameter: ApiParameter,
    explanation: str,
    *,
    previous: str | None = None,
    new: str | None = None,
) -> ApiChange:
    return ApiChange(
        change_type=change_type,
        severity=severity,
        path=operation.path,
        method=operation.method,
        location=f"{parameter.location}.{parameter.name}",
        previous_value=previous,
        new_value=new,
        explanation=explanation,
    )


def _diff_request_properties(old: ApiOperation, new: ApiOperation) -> Iterable[ApiChange]:
    old_properties = _property_map(old.request_properties)
    new_properties = _property_map(new.request_properties)

    for path in sorted(new_properties.keys() - old_properties.keys()):
        property_ = new_properties[path]
        severity = ChangeSeverity.BREAKING if property_.required else ChangeSeverity.NON_BREAKING
        label = "Required" if property_.required else "Optional"
        yield ApiChange(
            change_type=ChangeType.REQUEST_PROPERTY_ADDED,
            severity=severity,
            path=old.path,
            method=old.method,
            location=path,
            new_value=property_.schema_type,
            explanation=f"{label} request property added: {path}",
            new_schema=property_,
        )

    for path in sorted(old_properties.keys() - new_properties.keys()):
        property_ = old_properties[path]
        yield ApiChange(
            change_type=ChangeType.REQUEST_PROPERTY_REMOVED,
            severity=ChangeSeverity.BREAKING,
            path=old.path,
            method=old.method,
            location=path,
            previous_value=property_.schema_type,
            explanation=f"Request property removed: {path}",
            previous_schema=property_,
        )

    for path in sorted(old_properties.keys() & new_properties.keys()):
        old_property = old_properties[path]
        new_property = new_properties[path]
        if old_property.required != new_property.required:
            severity = (
                ChangeSeverity.BREAKING if new_property.required else ChangeSeverity.NON_BREAKING
            )
            yield ApiChange(
                change_type=ChangeType.REQUEST_PROPERTY_REQUIRED_CHANGED,
                severity=severity,
                path=old.path,
                method=old.method,
                location=path,
                previous_value=str(old_property.required),
                new_value=str(new_property.required),
                explanation=(
                    f"Request property requirement changed: {path} "
                    f"{old_property.required} -> {new_property.required}"
                ),
                previous_schema=old_property,
                new_schema=new_property,
            )
        if old_property.schema_type != new_property.schema_type:
            yield ApiChange(
                change_type=ChangeType.REQUEST_PROPERTY_TYPE_CHANGED,
                severity=ChangeSeverity.BREAKING,
                path=old.path,
                method=old.method,
                location=path,
                previous_value=old_property.schema_type,
                new_value=new_property.schema_type,
                explanation=(
                    f"Request property type changed: {path} "
                    f"{old_property.schema_type} -> {new_property.schema_type}"
                ),
                previous_schema=old_property,
                new_schema=new_property,
            )


def _diff_response_statuses(old: ApiOperation, new: ApiOperation) -> Iterable[ApiChange]:
    for status_code in sorted(set(old.response_statuses) - set(new.response_statuses)):
        yield ApiChange(
            change_type=ChangeType.RESPONSE_STATUS_REMOVED,
            severity=ChangeSeverity.BREAKING,
            path=old.path,
            method=old.method,
            location=status_code,
            previous_value=status_code,
            explanation=f"Response status code removed: {status_code}",
        )


def _diff_response_properties(old: ApiOperation, new: ApiOperation) -> Iterable[ApiChange]:
    for status_code in sorted(set(old.response_properties) & set(new.response_properties)):
        old_properties = _property_map(old.response_properties[status_code])
        new_properties = _property_map(new.response_properties[status_code])

        for path in sorted(old_properties.keys() - new_properties.keys()):
            property_ = old_properties[path]
            yield ApiChange(
                change_type=ChangeType.RESPONSE_PROPERTY_REMOVED,
                severity=ChangeSeverity.BREAKING,
                path=old.path,
                method=old.method,
                location=f"{status_code}.{path}",
                previous_value=property_.schema_type,
                explanation=f"Response property removed: {path}",
            )

        for path in sorted(old_properties.keys() & new_properties.keys()):
            old_property = old_properties[path]
            new_property = new_properties[path]
            if old_property.schema_type != new_property.schema_type:
                yield ApiChange(
                    change_type=ChangeType.RESPONSE_PROPERTY_TYPE_CHANGED,
                    severity=ChangeSeverity.BREAKING,
                    path=old.path,
                    method=old.method,
                    location=f"{status_code}.{path}",
                    previous_value=old_property.schema_type,
                    new_value=new_property.schema_type,
                    explanation=(
                        f"Response property type changed: {path} "
                        f"{old_property.schema_type} -> {new_property.schema_type}"
                    ),
                )


def _property_map(properties: Iterable[SchemaProperty]) -> dict[str, SchemaProperty]:
    return {property_.path: property_ for property_ in properties}


def _warning_changes(warnings: tuple[str, ...], source: str) -> list[ApiChange]:
    return [
        ApiChange(
            change_type=ChangeType.UNSUPPORTED_OPENAPI_FEATURE,
            severity=ChangeSeverity.WARNING,
            path="",
            explanation=f"{source}: {warning}",
        )
        for warning in warnings
    ]
