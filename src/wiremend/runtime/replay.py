from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable

from wiremend.runtime.models import JsonLike, ReplayCassette, ReplayResult

DEFAULT_ALLOWED_HOSTS = {"localhost", "127.0.0.1", "::1"}


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


def replay_cassette(
    cassette: ReplayCassette,
    *,
    allowed_hosts: Iterable[str] = (),
    timeout_seconds: float = 10.0,
    max_redirects: int = 3,
) -> ReplayResult:
    url = cassette.url
    hosts = {*DEFAULT_ALLOWED_HOSTS, *allowed_hosts}
    opener = urllib.request.build_opener(NoRedirectHandler)
    start = time.monotonic()
    for _redirect in range(max_redirects + 1):
        _validate_replay_url(url, hosts)
        request = _request(cassette, url)
        try:
            with opener.open(request, timeout=timeout_seconds) as response:
                return ReplayResult(
                    status_code=response.status,
                    body=_response_body(response.read(), response.headers.get("Content-Type")),
                    duration_ms=(time.monotonic() - start) * 1000,
                )
        except urllib.error.HTTPError as exc:
            if exc.code in {301, 302, 303, 307, 308}:
                location = exc.headers.get("Location")
                if location:
                    url = urllib.parse.urljoin(url, location)
                    continue
            return ReplayResult(
                status_code=exc.code,
                body=_response_body(exc.read(), exc.headers.get("Content-Type")),
                duration_ms=(time.monotonic() - start) * 1000,
            )
        except urllib.error.URLError as exc:
            return ReplayResult(
                status_code=None,
                error=str(exc.reason),
                duration_ms=(time.monotonic() - start) * 1000,
            )
    return ReplayResult(
        status_code=None,
        error="Replay exceeded redirect limit.",
        duration_ms=(time.monotonic() - start) * 1000,
    )


def _request(cassette: ReplayCassette, url: str) -> urllib.request.Request:
    data = None
    headers = dict(cassette.request.headers)
    if cassette.request.body is not None:
        data = json.dumps(cassette.request.body).encode("utf-8")
        headers.setdefault("Content-Type", "application/json")
    return urllib.request.Request(url, data=data, headers=headers, method=cassette.method)


def _validate_replay_url(url: str, allowed_hosts: set[str]) -> None:
    parsed = urllib.parse.urlparse(url)
    hostname = parsed.hostname
    if parsed.scheme not in {"http", "https"} or hostname is None:
        raise ValueError("Replay URL must be HTTP(S) with a hostname.")
    if hostname.lower() not in {host.lower() for host in allowed_hosts}:
        raise ValueError(f"Replay host is not allowlisted: {hostname}")


def _response_body(data: bytes, content_type: str | None) -> JsonLike:
    text = data.decode("utf-8", errors="replace")
    if content_type and "json" in content_type.lower():
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return text
        if isinstance(parsed, dict | list | str | int | float | bool) or parsed is None:
            return parsed
        return str(parsed)
    return text
