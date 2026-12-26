"""In-memory scripted HTTP transport for SSRF / redirect-chain tests.

A tiny httpx ``BaseTransport`` stand-in that plays a per-hop script instead of
touching the network. Each hop (an absolute URL) maps to a :class:`FakeHopScript`
carrying an optional ``status``, ``Location`` header, JSON body and/or a connect
failure point (``"refused"`` / ``"timeout"`` / ``"dns"``). Redirect responses
(3xx + ``Location``) are followed by the httpx client itself, which routes every
hop back through this transport, so a chain hop-1 -> hop-2 -> ... is scripted hop
by hop.

The resolver hook (``FakeTransport.resolve`` / injected ``resolver``) answers
``getaddrinfo`` per hop, so a test can script each hop's DNS answer: public, private,
mixed (public + link-local -> refuse, never accept-the-public-one), or a rebind
between validate and connect.

Shared by the failure-matrix tests and the pinned-IP chain work; deliberately
touches no production code.
"""
from __future__ import annotations

import socket
from typing import Any, Callable, Mapping, Optional, Sequence
from urllib.parse import urlparse

import httpx

DEFAULT_STATUS = 200

ResolverFn = Callable[[str, int, "FakeHopScript"], Sequence[tuple[str, int]]]


def _as_connect_error(connect_error: Any, url: str) -> Exception:
    request = httpx.Request("GET", url)
    if isinstance(connect_error, Exception):
        return connect_error
    kind = str(connect_error or "").strip().lower()
    if kind in {"timeout", "timed_out", "timedout"}:
        return httpx.ConnectTimeout(f"fake transport connect timeout: {url}", request=request)
    if kind in {"dns", "resolution", "resolve", "name-resolution"}:
        return httpx.ConnectError(f"fake transport DNS resolution failure: {url}", request=request)
    if kind in {"refused", "connection-refused", "connect-refused"}:
        return httpx.ConnectError(f"fake transport connect refused: {url}", request=request)
    return httpx.ConnectError(f"fake transport connect failure: {url}", request=request)


def _hostport(url) -> str:
    u = str(url)
    if "://" not in u:
        u = f"http://{u}"
    p = urlparse(u)
    host = (p.hostname or "").lower()
    port = p.port or (443 if (p.scheme or "").lower() == "https" else 80)
    return f"{host}:{port}"


def _bare(url) -> str:
    u = str(url)
    if "://" not in u:
        u = f"http://{u}"
    u = u.split("://", 1)[1]
    host = u.split("/", 1)[0].strip().lower()
    if ":" in host and not host.startswith("["):
        host = host.rsplit(":", 1)[0]
    return host


def _infos(answers: Sequence[tuple[str, int]]) -> list:
    """Turn scripted ``(address, port)`` answers into getaddrinfo-shaped tuples."""
    out = []
    for addr, port in answers or []:
        host = str(addr)
        family = socket.AF_INET6 if ":" in host else socket.AF_INET
        out.append((family, socket.SOCK_STREAM, 0, "", (host, port or 0)))
    return out


class FakeHopScript:
    """The scripted response / failure for a single hop.

    ``status`` is the scripted status code (default 200); ``location`` the
    ``Location`` header of a redirect; ``json_body`` the response body for
    ``status``; ``connect_error`` a scripted connect failure point
    (``"refused"`` / ``"timeout"`` / ``"dns"``) for the hop; ``answers`` the
    scripted ``getaddrinfo`` answers (``(address, port)`` tuples) for the hop.
    """

    def __init__(
        self,
        status: int | None = DEFAULT_STATUS,
        location: str | None = None,
        json_body: Any = None,
        headers: Mapping[str, str] | None = None,
        connect_error: Any = None,
        answers: Sequence[tuple[str, int]] | None = None,
    ) -> None:
        self.status = DEFAULT_STATUS if status is None else int(status)
        self.location = location
        self.json_body = json_body
        self.headers = dict(headers or {})
        self.connect_error = connect_error
        self.answers = answers


class FakeTransport(httpx.BaseTransport):
    """In-memory HTTP client playing a per-hop script.

    ``scripts`` maps hop keys (absolute URL or ``host:port`` / bare host) to
    :class:`FakeHopScript`; ``default`` is the response for unscripted hops;
    ``resolver`` overrides the per-hop ``getaddrinfo`` hook (public / private /
    mixed / rebind-between-validate-and-connect).
    """

    def __init__(
        self,
        scripts: Mapping[str, FakeHopScript] | None = None,
        resolver: ResolverFn | None = None,
        default: FakeHopScript | None = None,
    ) -> None:
        super().__init__()
        self._scripts: dict[str, FakeHopScript] = {}
        self._by_host: dict[str, FakeHopScript] = {}
        for key, script in (scripts or {}).items():
            k = str(key).rstrip("/") or str(key)
            self._scripts[k.lower()] = script
            self._by_host[_hostport(k)] = script
            self._by_host[_bare(k)] = script
        self._default = default if default is not None else FakeHopScript()
        self._resolver = resolver

    def _script_for(self, url) -> FakeHopScript:
        u = str(url)
        key = u.rstrip("/") or u
        script = self._scripts.get(key.lower())
        if script is None:
            script = self._by_host.get(_hostport(u)) or self._by_host.get(_bare(u))
        return script if script is not None else self._default

    def resolve(self, host: str, port: int | None = None, script: FakeHopScript | None = None) -> list:
        """Answer one ``getaddrinfo`` for ``host`` via the scripted resolver hook."""
        if script is None:
            script = self._script_for(f"{host}:{port}" if port else host)
        if self._resolver is not None:
            return _infos(self._resolver(host, port, script))
        return _infos(script.answers)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        script = self._script_for(url)
        if script.connect_error is not None:
            raise _as_connect_error(script.connect_error, url)
        self.resolve(request.url.host, request.url.port, script)
        json_body = {} if script.json_body is None else script.json_body
        headers = dict(script.headers or {})
        if script.location is not None:
            headers["Location"] = script.location
        return httpx.Response(
            script.status,
            headers=headers or None,
            json=json_body,
            request=request,
        )

    def close(self) -> None:
        super().close()
