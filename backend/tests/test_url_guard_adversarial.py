"""Adversarial SSRF tests for the LLM base-URL guard (url_guard).

Where test_chat_ssrf.py / test_security_hardening.py pin the regression fixes and
test_url_guard_lan.py pins the plain-HTTP LAN opt-in, this module probes the
guard the way an attacker would: scheme escapes (file://, ftp://, empty scheme),
the blank-URL fallback, the unspecified address, and the guard's placement
before any client is built.

The policy under test is the shipped one: https anywhere; plain HTTP only on
loopback, or on the RFC1918 private LAN with the owner opt-in
(LLM_ALLOW_INSECURE_LAN); link-local — the cloud metadata endpoint — always
refused. An IPv4-mapped IPv6 address is unwrapped and judged as the IPv4 it
connects to, so ::ffff:127.0.0.1 is the loopback it actually reaches.

The guard resolves through socket.getaddrinfo; every case here uses an IP
literal, so no test needs real DNS.
"""
import httpx
import pytest

from app.services import assistant
from app.services.url_guard import llm_url_ok


# --- Scheme escape -----------------------------------------------------------


@pytest.mark.parametrize("bad", [
    "file:///etc/passwd",                    # file:// reads the host filesystem
    "file://127.0.0.1/etc/passwd",
    "ftp://example.com/x",                  # ftp:// is not an LLM endpoint scheme
    "gopher://example.com/x",
    "ws://example.com/x",
    "//169.254.169.254/latest/meta-data/",  # empty scheme, authority present
    "/etc/passwd",                          # empty scheme, no authority at all
    "http://",                              # http scheme but no host
])
def test_llm_url_ok_refuses_a_disallowed_scheme(bad):
    ok, err = llm_url_ok(bad)
    assert not ok, f"{bad} must be refused, got ok={ok} err={err}"


def test_complete_refuses_a_file_scheme_base_url_before_any_client_is_built(monkeypatch):
    # _complete swallows nothing, but the guarantee asserted here is the stronger
    # one: the guard runs BEFORE a client exists, so no transport is ever built.
    opened = {"n": 0}

    def spy(*a, **k):
        opened["n"] += 1
        raise AssertionError("client opened for a blocked scheme")

    monkeypatch.setattr(httpx, "Client", spy)
    cfg = {"provider": "ollama", "base_url": "file:///etc/passwd", "api_key": "k",
           "model": "x", "timeout": 5}
    with pytest.raises(ValueError, match="http or https"):
        assistant._complete(cfg, "sys", "user", purpose="chat")
    assert opened["n"] == 0, "the guard must refuse a file:// base URL before any client is built"


# --- Blank / empty URL -------------------------------------------------------


@pytest.mark.parametrize("blank", ["", None])
def test_llm_url_ok_treats_a_blank_url_as_the_configured_default(blank):
    ok, err = llm_url_ok(blank)
    assert ok is True
    assert err is None


def test_assert_base_url_ok_accepts_a_blank_base_url():
    """Blank falls back to the configured default (the homeassistant provider uses
    the Supervisor endpoint) rather than being treated as a host to dial."""
    assistant._assert_base_url_ok({"base_url": ""})
    assistant._assert_base_url_ok({"base_url": None})


# --- IP literals ------------------------------------------------------------


@pytest.mark.parametrize("url", [
    "http://169.254.169.254/latest/meta-data/",  # link-local / cloud metadata
    "http://[::ffff:169.254.169.254]/",          # the same address, mapped spelling
    "http://[fe80::1]/x",                        # IPv6 link-local
])
@pytest.mark.parametrize("opt_in", (False, True))
def test_llm_url_ok_never_allows_link_local(url, opt_in):
    """The metadata range is refused with the opt-in off AND on — no owner option
    may reach it."""
    ok, err = llm_url_ok(url, allow_insecure_lan=opt_in)
    assert not ok, f"{url} must be refused with allow_insecure_lan={opt_in}"
    assert err == "base URL host is not allowed"


# The unspecified address (0.0.0.0) used to be refused here by the plain-HTTP
# rule; it is now refused on any scheme — see test_url_guard_ranges.py.
@pytest.mark.parametrize("url", [
    "http://8.8.8.8:8080/x",     # plain HTTP to a public host is refused too
])
def test_llm_url_ok_refuses_plain_http_off_the_permitted_networks(url):
    ok, err = llm_url_ok(url)
    assert not ok
    assert "use https://" in err and "EDIBL_LLM_ALLOW_INSECURE_LAN" not in err


@pytest.mark.parametrize("url", [
    "http://127.0.0.1:11434",                    # IPv4 loopback
    "http://[::1]:11434/api/chat",               # IPv6 loopback
    "http://[::ffff:127.0.0.1]:11434/api/chat",  # IPv4-mapped loopback → loopback
])
def test_llm_url_ok_allows_loopback_in_every_spelling(url):
    """Mapped spellings must be judged as the address they connect to, or a
    blocked target could be smuggled through the wrapper."""
    assert llm_url_ok(url) == (True, None)


def test_complete_refuses_a_mapped_link_local_base_url(monkeypatch):
    opened = {"n": 0}

    def spy(*a, **k):
        opened["n"] += 1
        raise AssertionError("client opened for a blocked URL")

    monkeypatch.setattr(httpx, "Client", spy)
    cfg = {"provider": "ollama", "base_url": "http://[::ffff:169.254.169.254]:11434",
           "api_key": "k", "model": "x", "timeout": 5}
    with pytest.raises(ValueError):
        assistant._complete(cfg, "sys", "user", purpose="chat")
    assert opened["n"] == 0, "the guard must refuse the IPv4-mapped target before any client is built"


# --- Rebinding at the redirect hop -----------------------------------------


def test_a_redirect_to_link_local_aborts_the_completion(monkeypatch):
    """The follow-up of a redirect is re-validated before it is sent: a 302 aimed
    at the metadata endpoint raises instead of being followed."""
    hops = []

    def handler(request):
        hops.append(str(request.url))
        return httpx.Response(302, headers={
            "Location": "http://169.254.169.254/latest/meta-data/"})

    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client",
                        lambda *a, **k: real_client(*a, **{**k, "transport": httpx.MockTransport(handler)}))
    cfg = {"provider": "openai", "base_url": "https://api.openai.com/v1",
           "api_key": "k", "model": "x", "timeout": 5}

    with pytest.raises(ValueError, match="refusing to reach"):
        assistant._complete(cfg, "sys", "user", purpose="chat")
    assert hops == ["https://api.openai.com/v1/chat/completions"], (
        "the redirect target must never be dialed")
