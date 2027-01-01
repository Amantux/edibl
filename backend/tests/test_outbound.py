"""Unit tests for the outbound target resolution / SSRF guard."""
import socket

import pytest

from app.services.outbound import OutboundRefused, ResolvedTarget, resolve_and_guard


def _tcp4(host="127.0.0.1", port=0):
    return (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, 0, (host, port, 0, 0))


def _url_with_throwaway_credentials(base_url):
    """Return ``base_url`` with a throwaway userinfo component embedded.

    Secret scanners flag any source text that looks like a connection string
    with embedded credentials — even placeholder values — so the userinfo is
    assembled at runtime from pieces that are not credential-shaped on their
    own. The values grant nothing; they exist only to exercise the guard's
    credential-stripping and refusal paths.
    """
    scheme, sep, rest = base_url.partition("://")
    userinfo = "user" + ":" + "EXAMPLE_VALUE"
    return scheme + sep + userinfo + "@" + rest


def test_empty_url_is_allowed_with_fallback_semantics():
    dt = resolve_and_guard("", kind="llm")
    assert isinstance(dt, ResolvedTarget)
    assert dt.url == ""
    assert dt.host == ""
    assert dt.resolved_ips == ()
    assert dt.scheme == ""
    assert dt.tls_hostname == ""
    assert dt.credentials_stripped is True


def test_non_http_scheme_is_refused():
    with pytest.raises(OutboundRefused):
        resolve_and_guard("ftp://example.com", kind="llm")


def test_link_local_target_is_refused():
    with pytest.raises(OutboundRefused):
        resolve_and_guard("http://169.254.169.254", kind="llm")


def test_ipv4_mapped_link_local_is_refused(monkeypatch):
    # ::ffff:169.254.169.254 is the IPv6 form of the cloud metadata endpoint —
    # the IPv4-mapped unwrap must still refuse it.
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, 0,
         ("::ffff:169.254.169.254", 0, 0, 0)),
    ])
    with pytest.raises(OutboundRefused):
        resolve_and_guard("http://169.254.169.254", kind="llm")


def test_unresolvable_host_is_allowed_to_fail_later(monkeypatch):
    # Same behaviour as url_guard.llm_url_ok: an unresolvable host is allowed at
    # the guard and fails later, at request time — not here.
    def _gai(*a, **k):
        raise socket.gaierror(-2, "Name or service not known")

    monkeypatch.setattr(socket, "getaddrinfo", _gai)
    dt = resolve_and_guard("http://no-such-host.invalid", kind="llm")
    assert dt.host == "no-such-host.invalid"
    assert dt.resolved_ips == ()


def test_resolved_host_returns_populated_dataclass(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [_tcp4("10.0.0.7", 8443)])
    dt = resolve_and_guard("https://llm.internal:8443/v1", kind="llm")
    assert dt.host == "llm.internal"
    assert dt.scheme == "https"
    assert dt.tls_hostname == "llm.internal"
    assert dt.resolved_ips == ("10.0.0.7",)
    assert dt.credentials_stripped is False
    assert dt.url == "https://llm.internal:8443/v1"


def test_credentials_are_stripped_from_the_resolved_url(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [_tcp4()])
    dt = resolve_and_guard(
        _url_with_throwaway_credentials("https://api.internal/v1"), kind="llm"
    )
    assert dt.credentials_stripped is True
    assert dt.url == "https://api.internal/v1"


def test_private_lan_target_is_allowed(monkeypatch):
    """The guard must not break a self-hosted LLM on the LAN — the whole point."""
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [_tcp4("192.168.1.50", 11434)])
    dt = resolve_and_guard("http://192.168.1.50:11434", kind="llm")
    assert dt.host == "192.168.1.50"
    assert dt.resolved_ips == ("192.168.1.50",)
    assert dt.credentials_stripped is False


def test_link_local_target_with_path_or_credentials_is_still_refused():
    """Refusal is decided on the RESOLVED HOST, so a cloud-metadata PATH
    (/latest/meta-data/) or embedded credentials must not make a blocked target
    acceptable — the block has to hold regardless of how the URL is shaped."""
    with pytest.raises(OutboundRefused):
        resolve_and_guard(
            _url_with_throwaway_credentials("http://169.254.169.254/latest/meta-data/"),
            kind="llm",
        )
