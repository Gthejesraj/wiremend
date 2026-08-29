from __future__ import annotations

import json
from collections.abc import Mapping

from wiremend.runtime.models import CaptureMode, JsonLike

REDACTED = "[REDACTED]"

SENSITIVE_HEADERS = {
    "authorization",
    "proxy-authorization",
    "cookie",
    "set-cookie",
    "x-api-key",
    "api-key",
    "apikey",
    "x-auth-token",
    "x-access-token",
}

SENSITIVE_KEYS = {
    "password",
    "passwd",
    "secret",
    "api_key",
    "apikey",
    "access_token",
    "refresh_token",
    "token",
    "authorization",
    "credential",
    "credentials",
    "client_secret",
    "private_key",
    "session_token",
}

BINARY_CONTENT_TYPES = (
    "application/octet-stream",
    "multipart/form-data",
    "image/",
    "audio/",
    "video/",
)


def redact_headers(headers: Mapping[str, object] | None) -> dict[str, str]:
    if not headers:
        return {}
    result: dict[str, str] = {}
    for key, value in headers.items():
        value_text = ", ".join(value) if isinstance(value, list | tuple) else str(value)
        result[str(key)] = REDACTED if str(key).lower() in SENSITIVE_HEADERS else value_text
    return result


def safe_body(
    body: object,
    *,
    headers: Mapping[str, object] | None,
    mode: CaptureMode,
    max_body_bytes: int,
    preserve_error_message: bool = False,
) -> tuple[JsonLike, bool]:
    content_type = _content_type(headers)
    byte_size = _body_size(body)
    if _is_binary_content_type(content_type):
        return f"<binary {byte_size} bytes>", False
    if byte_size > max_body_bytes:
        return f"<truncated {byte_size} bytes>", True

    parsed = _parse_body(body, content_type)
    if mode is CaptureMode.STRUCTURE:
        return _structure(parsed, preserve_error_message=preserve_error_message), False
    return _redact_json(parsed), False


def sanitize_for_cassette(value: object) -> JsonLike:
    return _redact_json(value)


def normalize_structure(value: object) -> JsonLike:
    return _structure(value, preserve_error_message=False)


def _content_type(headers: Mapping[str, object] | None) -> str:
    if not headers:
        return ""
    for key, value in headers.items():
        if str(key).lower() == "content-type":
            return str(value).split(";", maxsplit=1)[0].strip().lower()
    return ""


def _is_binary_content_type(content_type: str) -> bool:
    return any(content_type.startswith(prefix) for prefix in BINARY_CONTENT_TYPES)


def _body_size(body: object) -> int:
    if body is None:
        return 0
    if isinstance(body, bytes | bytearray | memoryview):
        return len(body)
    if isinstance(body, str):
        return len(body.encode("utf-8"))
    return len(json.dumps(body, default=str).encode("utf-8"))


def _parse_body(body: object, content_type: str) -> object:
    if body is None:
        return None
    if isinstance(body, bytes | bytearray | memoryview):
        data = bytes(body)
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return f"<binary {len(data)} bytes>"
        if content_type.endswith("json") or _looks_like_json(text):
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return text
        return text
    if isinstance(body, str):
        if content_type.endswith("json") or _looks_like_json(body):
            try:
                return json.loads(body)
            except json.JSONDecodeError:
                return body
        return body
    return body


def _looks_like_json(text: str) -> bool:
    stripped = text.strip()
    return stripped.startswith("{") or stripped.startswith("[")


def _redact_json(value: object) -> JsonLike:
    if isinstance(value, Mapping):
        return {
            str(key): REDACTED if str(key).lower() in SENSITIVE_KEYS else _redact_json(item)
            for key, item in value.items()
        }
    if isinstance(value, list | tuple):
        return [_redact_json(item) for item in value]
    if isinstance(value, str | int | float | bool) or value is None:
        return value
    return str(value)


def _structure(value: object, *, preserve_error_message: bool) -> JsonLike:
    return _structure_at_path(value, path=(), preserve_error_message=preserve_error_message)


def _structure_at_path(
    value: object,
    *,
    path: tuple[str, ...],
    preserve_error_message: bool,
) -> JsonLike:
    if isinstance(value, Mapping):
        return {
            str(key): (
                REDACTED
                if str(key).lower() in SENSITIVE_KEYS
                else _structure_at_path(
                    item,
                    path=(*path, str(key).lower()),
                    preserve_error_message=preserve_error_message,
                )
            )
            for key, item in value.items()
        }
    if isinstance(value, list | tuple):
        return [
            _structure_at_path(
                item,
                path=path,
                preserve_error_message=preserve_error_message,
            )
            for item in value
        ]
    if isinstance(value, str):
        if preserve_error_message and path and path[-1] in {"message", "error_description"}:
            return value
        return "<string>"
    if isinstance(value, bool):
        return "<boolean>"
    if isinstance(value, int):
        return "<integer>"
    if isinstance(value, float):
        return "<number>"
    if value is None:
        return None
    return f"<{type(value).__name__}>"
