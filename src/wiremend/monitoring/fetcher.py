from __future__ import annotations

import ipaddress
import socket
import urllib.error
import urllib.parse
import urllib.request
from typing import Protocol

from wiremend.monitoring.models import FetchedSpec


class SpecFetcher(Protocol):
    def fetch(self, url: str) -> FetchedSpec: ...


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


class HttpSpecFetcher:
    def __init__(
        self,
        *,
        timeout_seconds: float = 20.0,
        max_bytes: int = 2_000_000,
        max_redirects: int = 3,
    ) -> None:
        self.timeout_seconds = timeout_seconds
        self.max_bytes = max_bytes
        self.max_redirects = max_redirects
        self._opener = urllib.request.build_opener(NoRedirectHandler)

    def fetch(self, url: str) -> FetchedSpec:
        current = url
        for _redirect in range(self.max_redirects + 1):
            validate_fetch_url(current)
            request = urllib.request.Request(
                current,
                headers={"Accept": "application/json, application/yaml, text/yaml"},
                method="GET",
            )
            try:
                with self._opener.open(request, timeout=self.timeout_seconds) as response:
                    content_type = response.headers.get("Content-Type")
                    data = response.read(self.max_bytes + 1)
                    if len(data) > self.max_bytes:
                        raise ValueError("Remote OpenAPI specification is too large.")
                    return FetchedSpec(
                        url=current,
                        content=data.decode("utf-8"),
                        content_type=content_type,
                    )
            except urllib.error.HTTPError as exc:
                if exc.code in {301, 302, 303, 307, 308}:
                    location = exc.headers.get("Location")
                    if not location:
                        msg = "Remote specification redirected without Location."
                        raise ValueError(msg) from exc
                    current = urllib.parse.urljoin(current, location)
                    continue
                raise ValueError(f"Could not fetch remote specification: HTTP {exc.code}") from exc
            except urllib.error.URLError as exc:
                raise ValueError(f"Could not fetch remote specification: {exc.reason}") from exc
        raise ValueError("Remote specification exceeded redirect limit.")


def validate_fetch_url(url: str) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https":
        raise ValueError("Remote OpenAPI URLs must use HTTPS.")
    if not parsed.hostname:
        raise ValueError("Remote OpenAPI URL must include a hostname.")
    hostname = parsed.hostname.lower()
    if hostname in {"localhost"}:
        raise ValueError("Remote OpenAPI URL may not target localhost.")
    try:
        ip = ipaddress.ip_address(hostname.strip("[]"))
        _validate_public_ip(ip)
        return
    except ValueError:
        pass

    try:
        infos = socket.getaddrinfo(hostname, parsed.port or 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError(f"Could not resolve remote OpenAPI host: {hostname}") from exc
    for info in infos:
        address = info[4][0]
        _validate_public_ip(ipaddress.ip_address(address))


def _validate_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> None:
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        raise ValueError("Remote OpenAPI URL resolves to a non-public network address.")
