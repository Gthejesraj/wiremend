from __future__ import annotations

import time
import uuid
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from types import TracebackType
from typing import cast
from urllib.parse import parse_qsl, urlparse

from wiremend.runtime.models import CaptureMode, RuntimeEvidence, RuntimeRequest, RuntimeResponse
from wiremend.runtime.recorder import RuntimeRecorder
from wiremend.runtime.redaction import redact_headers, safe_body
from wiremend.runtime.source_map import find_source_location

_PATCH_LOCK = RLock()
_ACTIVE = False


@contextmanager
def capture_http(
    *,
    output: str | Path = ".wiremend/runtime/events.jsonl",
    repository_root: str | Path = ".",
    capture_mode: str | CaptureMode = CaptureMode.STRUCTURE,
    provider: str | None = None,
    max_request_body_bytes: int = 64_000,
    max_response_body_bytes: int = 64_000,
) -> Iterator[None]:
    mode = CaptureMode(capture_mode)
    capture = _HttpCapture(
        output=Path(output),
        repository_root=Path(repository_root),
        capture_mode=mode,
        provider=provider,
        max_request_body_bytes=max_request_body_bytes,
        max_response_body_bytes=max_response_body_bytes,
    )
    with capture:
        yield


class _HttpCapture:
    def __init__(
        self,
        *,
        output: Path,
        repository_root: Path,
        capture_mode: CaptureMode,
        provider: str | None,
        max_request_body_bytes: int,
        max_response_body_bytes: int,
    ) -> None:
        self.recorder = RuntimeRecorder(output)
        self.repository_root = repository_root
        self.capture_mode = capture_mode
        self.provider = provider
        self.max_request_body_bytes = max_request_body_bytes
        self.max_response_body_bytes = max_response_body_bytes
        self._requests_original: Callable[..., object] | None = None
        self._httpx_original: Callable[..., object] | None = None
        self._httpx_async_original: Callable[..., Awaitable[object]] | None = None

    def __enter__(self) -> None:
        global _ACTIVE  # noqa: PLW0603
        with _PATCH_LOCK:
            if _ACTIVE:
                raise RuntimeError("WireMend HTTP capture is already active.")
            _ACTIVE = True
            self._patch_requests()
            self._patch_httpx()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        del exc_type, exc, traceback
        global _ACTIVE  # noqa: PLW0603
        with _PATCH_LOCK:
            self._restore_httpx()
            self._restore_requests()
            _ACTIVE = False

    def _patch_requests(self) -> None:
        try:
            import requests
        except ImportError:
            return
        original = cast(Callable[..., object], requests.sessions.Session.request)
        self._requests_original = original
        capture = self

        def wrapped(session: object, method: str, url: str, **kwargs: object) -> object:
            start = time.monotonic()
            response: object | None = None
            error: BaseException | None = None
            try:
                response = original(session, method, url, **kwargs)
                return response
            except BaseException as exc:
                error = exc
                raise
            finally:
                capture._record(
                    method=method,
                    url=str(url),
                    request_headers=_headers_from_kwargs(kwargs),
                    request_body=_body_from_kwargs(kwargs),
                    response=response,
                    error=error,
                    duration_ms=(time.monotonic() - start) * 1000,
                )

        _set_class_attribute(requests.sessions.Session, "request", wrapped)

    def _restore_requests(self) -> None:
        if self._requests_original is None:
            return
        import requests

        _set_class_attribute(requests.sessions.Session, "request", self._requests_original)

    def _patch_httpx(self) -> None:
        try:
            import httpx
        except ImportError:
            return
        original = cast(Callable[..., object], httpx.Client.request)
        async_original = cast(Callable[..., Awaitable[object]], httpx.AsyncClient.request)
        self._httpx_original = original
        self._httpx_async_original = async_original
        capture = self

        def wrapped(client: object, method: str, url: object, **kwargs: object) -> object:
            start = time.monotonic()
            response: object | None = None
            error: BaseException | None = None
            try:
                response = original(client, method, url, **kwargs)
                return response
            except BaseException as exc:
                error = exc
                raise
            finally:
                capture._record(
                    method=method,
                    url=str(url),
                    request_headers=_headers_from_kwargs(kwargs),
                    request_body=_body_from_kwargs(kwargs),
                    response=response,
                    error=error,
                    duration_ms=(time.monotonic() - start) * 1000,
                )

        async def async_wrapped(
            client: object,
            method: str,
            url: object,
            **kwargs: object,
        ) -> object:
            start = time.monotonic()
            response: object | None = None
            error: BaseException | None = None
            try:
                response = await async_original(client, method, url, **kwargs)
                return response
            except BaseException as exc:
                error = exc
                raise
            finally:
                capture._record(
                    method=method,
                    url=str(url),
                    request_headers=_headers_from_kwargs(kwargs),
                    request_body=_body_from_kwargs(kwargs),
                    response=response,
                    error=error,
                    duration_ms=(time.monotonic() - start) * 1000,
                )

        _set_class_attribute(httpx.Client, "request", wrapped)
        _set_class_attribute(httpx.AsyncClient, "request", async_wrapped)

    def _restore_httpx(self) -> None:
        if self._httpx_original is None:
            return
        import httpx

        _set_class_attribute(httpx.Client, "request", self._httpx_original)
        if self._httpx_async_original is not None:
            _set_class_attribute(httpx.AsyncClient, "request", self._httpx_async_original)

    def _record(
        self,
        *,
        method: str,
        url: str,
        request_headers: Mapping[str, object],
        request_body: object,
        response: object | None,
        error: BaseException | None,
        duration_ms: float,
    ) -> None:
        parsed = urlparse(url)
        response_headers = _response_headers(response)
        response_body = _response_body(response)
        response_status = _response_status(response, error)
        safe_request_body, request_truncated = safe_body(
            request_body,
            headers=request_headers,
            mode=self.capture_mode,
            max_body_bytes=self.max_request_body_bytes,
        )
        safe_response_body, response_truncated = safe_body(
            response_body,
            headers=response_headers,
            mode=self.capture_mode,
            max_body_bytes=self.max_response_body_bytes,
            preserve_error_message=True,
        )
        event = RuntimeEvidence(
            id=uuid.uuid4().hex,
            provider=self.provider,
            request=RuntimeRequest(
                method=method.upper(),
                url=url,
                path=parsed.path or None,
                headers=redact_headers(request_headers),
                query=dict(parse_qsl(parsed.query, keep_blank_values=True)),
                body=safe_request_body,
                truncated=request_truncated,
            ),
            response=RuntimeResponse(
                status_code=response_status,
                headers=redact_headers(response_headers),
                body=safe_response_body,
                truncated=response_truncated,
            ),
            duration_ms=duration_ms,
            timestamp=datetime.now(UTC),
            source_location=find_source_location(self.repository_root),
            capture_mode=self.capture_mode,
        )
        self.recorder.append(event)


def _headers_from_kwargs(kwargs: Mapping[str, object]) -> Mapping[str, object]:
    headers = kwargs.get("headers")
    return headers if isinstance(headers, Mapping) else {}


def _body_from_kwargs(kwargs: Mapping[str, object]) -> object:
    if "json" in kwargs:
        return kwargs["json"]
    if "data" in kwargs:
        return kwargs["data"]
    if "content" in kwargs:
        return kwargs["content"]
    return None


def _response_headers(response: object | None) -> Mapping[str, object]:
    headers = getattr(response, "headers", None)
    return headers if isinstance(headers, Mapping) else {}


def _response_body(response: object | None) -> object:
    if response is None:
        return None
    content = getattr(response, "content", None)
    if isinstance(content, bytes | bytearray):
        return bytes(content)
    text = getattr(response, "text", None)
    return text if isinstance(text, str) else None


def _response_status(response: object | None, error: BaseException | None) -> int:
    status = getattr(response, "status_code", None)
    if isinstance(status, int):
        return status
    return 0 if error is not None else 599


def _set_class_attribute(cls: type[object], name: str, value: object) -> None:
    setattr(cls, name, value)
