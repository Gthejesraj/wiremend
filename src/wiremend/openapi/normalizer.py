from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any, cast

from wiremend.models import (
    HTTP_METHODS,
    ApiOperation,
    ApiParameter,
    ApiSpec,
    HttpMethod,
    ScalarValue,
    SchemaProperty,
)

JsonObject = dict[str, Any]


def normalize_openapi(document: JsonObject, source_path: Path) -> ApiSpec:
    normalizer = _OpenApiNormalizer(document)
    return ApiSpec(
        source_path=source_path,
        openapi_version=cast(str, document["openapi"]),
        operations=tuple(normalizer.operations()),
        warnings=tuple(normalizer.warnings),
    )


class _OpenApiNormalizer:
    def __init__(self, document: JsonObject) -> None:
        self.document = document
        self.warnings: list[str] = []

    def operations(self) -> Iterable[ApiOperation]:
        paths = self._object_at(self.document, "paths")
        for path, path_item in sorted(paths.items()):
            if not isinstance(path, str) or not isinstance(path_item, dict):
                self.warnings.append(f"Skipping malformed path item: {path!r}")
                continue

            path_parameters = self._parameters(path_item.get("parameters"), path)
            for method_name, operation_data in sorted(path_item.items()):
                if method_name not in HTTP_METHODS:
                    continue
                if not isinstance(operation_data, dict):
                    self.warnings.append(
                        f"Skipping malformed operation: {method_name.upper()} {path}"
                    )
                    continue

                request_properties = self._request_properties(operation_data, path, method_name)
                operation_parameters = self._parameters(operation_data.get("parameters"), path)
                yield ApiOperation(
                    path=path,
                    method=HttpMethod(method_name),
                    parameters=tuple(self._merge_parameters(path_parameters, operation_parameters)),
                    request_properties=tuple(request_properties),
                    response_properties=self._response_properties(
                        operation_data, path, method_name
                    ),
                    response_statuses=tuple(self._response_statuses(operation_data)),
                )

    def _parameters(self, raw_parameters: Any, path: str) -> list[ApiParameter]:
        if raw_parameters is None:
            return []
        if not isinstance(raw_parameters, list):
            self.warnings.append(f"Parameters for {path} are not an array")
            return []

        parameters: list[ApiParameter] = []
        for raw_parameter in raw_parameters:
            parameter = self._resolve_ref(raw_parameter)
            if not isinstance(parameter, dict):
                self.warnings.append(f"Skipping malformed parameter on {path}")
                continue

            name = parameter.get("name")
            location = parameter.get("in")
            if not isinstance(name, str) or not isinstance(location, str):
                self.warnings.append(f"Skipping parameter with missing name/in on {path}")
                continue

            schema = self._resolve_ref(parameter.get("schema"))
            schema_type = self._schema_type(schema)
            required = bool(parameter.get("required", location == "path"))
            parameters.append(
                ApiParameter(
                    name=name,
                    location=location,
                    required=required,
                    schema_type=schema_type,
                )
            )
        return parameters

    def _merge_parameters(
        self,
        path_parameters: list[ApiParameter],
        operation_parameters: list[ApiParameter],
    ) -> list[ApiParameter]:
        merged = {parameter.key: parameter for parameter in path_parameters}
        for parameter in operation_parameters:
            merged[parameter.key] = parameter
        return sorted(merged.values(), key=lambda parameter: parameter.key)

    def _request_properties(
        self,
        operation: JsonObject,
        path: str,
        method_name: str,
    ) -> list[SchemaProperty]:
        request_body = self._resolve_ref(operation.get("requestBody"))
        if request_body is None:
            return []
        if not isinstance(request_body, dict):
            self.warnings.append(f"Skipping malformed requestBody for {method_name.upper()} {path}")
            return []
        schema = self._schema_from_content(request_body.get("content"))
        if schema is None:
            return []
        context = f"request body for {method_name.upper()} {path}"
        return self._schema_properties(schema, context=context)

    def _response_properties(
        self,
        operation: JsonObject,
        path: str,
        method_name: str,
    ) -> dict[str, tuple[SchemaProperty, ...]]:
        responses = operation.get("responses")
        if responses is None:
            return {}
        if not isinstance(responses, dict):
            self.warnings.append(f"Responses for {method_name.upper()} {path} are not an object")
            return {}

        normalized: dict[str, tuple[SchemaProperty, ...]] = {}
        for status_code, response in sorted(responses.items()):
            if not isinstance(status_code, str):
                continue
            response_object = self._resolve_ref(response)
            if not isinstance(response_object, dict):
                self.warnings.append(
                    f"Skipping malformed response {status_code} for {method_name.upper()} {path}"
                )
                continue
            schema = self._schema_from_content(response_object.get("content"))
            if schema is None:
                normalized[status_code] = ()
                continue
            normalized[status_code] = tuple(
                self._schema_properties(
                    schema,
                    context=f"response {status_code} for {method_name.upper()} {path}",
                )
            )
        return normalized

    def _response_statuses(self, operation: JsonObject) -> list[str]:
        responses = operation.get("responses")
        if not isinstance(responses, dict):
            return []
        return sorted(str(status_code) for status_code in responses)

    def _schema_from_content(self, raw_content: Any) -> JsonObject | None:
        if raw_content is None:
            return None
        if not isinstance(raw_content, dict):
            self.warnings.append("Skipping content object that is not a map")
            return None
        content = cast(JsonObject, raw_content)
        media = content.get("application/json")
        if media is None and content:
            first_media_type = sorted(content)[0]
            self.warnings.append(
                f"Using {first_media_type} schema because application/json is not present"
            )
            media = content[first_media_type]
        if not isinstance(media, dict):
            return None
        schema = self._resolve_ref(media.get("schema"))
        return schema if isinstance(schema, dict) else None

    def _schema_properties(self, schema: JsonObject, context: str) -> list[SchemaProperty]:
        resolved = self._resolve_ref(schema)
        if not isinstance(resolved, dict):
            return []
        return list(self._flatten_schema(resolved, prefix="", required=False, context=context))

    def _flatten_schema(
        self,
        schema: JsonObject,
        prefix: str,
        required: bool,
        context: str,
    ) -> Iterable[SchemaProperty]:
        resolved = self._resolve_ref(schema)
        if not isinstance(resolved, dict):
            return

        schema_type = self._schema_type(resolved)
        if prefix:
            yield SchemaProperty(
                path=prefix,
                schema_type=schema_type,
                required=required,
                default_provided="default" in resolved,
                default_value=self._scalar_value(resolved.get("default")),
                enum_values=self._enum_values(resolved.get("enum")),
            )

        properties = resolved.get("properties")
        if properties is None:
            if "oneOf" in resolved or "anyOf" in resolved or "allOf" in resolved:
                self.warnings.append(f"Composed schemas are not supported in {context}")
            return
        if not isinstance(properties, dict):
            self.warnings.append(f"Schema properties are not an object in {context}")
            return

        required_names = resolved.get("required", [])
        if not isinstance(required_names, list):
            self.warnings.append(f"Schema required field is not an array in {context}")
            required_names = []
        required_set = {name for name in required_names if isinstance(name, str)}

        for property_name, property_schema in sorted(properties.items()):
            if not isinstance(property_name, str):
                continue
            resolved_property = self._resolve_ref(property_schema)
            if not isinstance(resolved_property, dict):
                self.warnings.append(
                    f"Skipping malformed schema property {property_name} in {context}"
                )
                continue
            child_path = property_name if not prefix else f"{prefix}.{property_name}"
            yield from self._flatten_schema(
                resolved_property,
                prefix=child_path,
                required=property_name in required_set,
                context=context,
            )

    def _schema_type(self, schema: Any) -> str | None:
        resolved = self._resolve_ref(schema)
        if not isinstance(resolved, dict):
            return None
        raw_type = resolved.get("type")
        if isinstance(raw_type, str):
            return raw_type
        if "properties" in resolved:
            return "object"
        if "items" in resolved:
            return "array"
        return None

    def _scalar_value(self, value: Any) -> ScalarValue:
        if value is None or isinstance(value, str | int | float | bool):
            return value
        self.warnings.append("Structured schema defaults are not supported for autofix")
        return None

    def _enum_values(self, value: Any) -> tuple[ScalarValue, ...]:
        if value is None:
            return ()
        if not isinstance(value, list):
            self.warnings.append("Schema enum field is not an array")
            return ()

        values: list[ScalarValue] = []
        for item in value:
            if item is None or isinstance(item, str | int | float | bool):
                values.append(item)
            else:
                self.warnings.append("Structured schema enum values are not supported for autofix")
                return ()
        return tuple(values)

    def _resolve_ref(self, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        ref = value.get("$ref")
        if not isinstance(ref, str):
            return value
        if not ref.startswith("#/"):
            self.warnings.append(f"Remote references are not supported: {ref}")
            return None

        current: Any = self.document
        for raw_part in ref[2:].split("/"):
            part = raw_part.replace("~1", "/").replace("~0", "~")
            if not isinstance(current, dict) or part not in current:
                msg = f"Unresolvable local reference: {ref}"
                raise ValueError(msg)
            current = current[part]
        return current

    def _object_at(self, document: JsonObject, key: str) -> JsonObject:
        value = document.get(key)
        if not isinstance(value, dict):
            msg = f"'{key}' must be an object"
            raise ValueError(msg)
        return cast(JsonObject, value)
