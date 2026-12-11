"""Failure-matrix tests: the six adversarial redirect / pinned-IP guard failures.

Each case scripts one hop of an outbound LLM redirect chain (or a connect failure
on a later hop) through the in-memory fake transport
(:mod:`fake_transport.FakeTransport` + the ``fake_transport`` fixture in
``conftest``), so the real policy gate (``socket.getaddrinfo`` via the fake
per-hop resolver) and the real httpx redirect chain (the fake answers 3xx +
``Location`` and follows) run together.

Every case asserts the fail-closed contract of the outbound guard
(``app.services.url_guard``):

1. a 301/302 redirect onto a link-local (cloud metadata) target after the base
   URL validated clean is refused before the chain is followed;
2. a redirect whose target resolves to an IPv4-mapped IPv6 private address
   (::ffff:169.254.169.254) is refused;
3. a pinned-IP connect refused / timed out on hop 2 of a chain fails closed with
   the guard's own error instead of letting the transport error fall through;
4. a DNS answer that moved between validate and connect (rebind) is refused;
5. a mixed ``getaddrinfo`` answer (public + link-local) is refused, never
   accepted because one of the answers looked fine;
6. a unicode / percent-encoded host in the redirect ``Location`` is refused
   without crashing.

Red against the current resolve-once guard: none of the per-hop / pinned / rebind
guarantees exist yet, so each failure mode must be refused here.

Red/green matrix (recorded 2026-12-02, tip of `forge/edibl/t_7cac1c66`):

    `python3 -m pytest tests/ -k failure_matrix` -> 8 selected, ALL RED
    (full backend suite: 940 passed, 3 skipped, 8 failed — the 8 failures being
    exactly this matrix)

    test_failure_matrix_redirect_to_link_local_target_is_refused[301]       -> RED
    test_failure_matrix_redirect_to_link_local_target_is_refused[302]       -> RED
    test_failure_matrix_redirect_to_ipv4_mapped_ipv6_private_is_refused    -> RED
    test_failure_matrix_pinned_connect_failure_on_hop2_fails_closed[refused] -> RED
    test_failure_matrix_pinned_connect_failure_on_hop2_fails_closed[timeout] -> RED
    test_failure_matrix_dns_rebind_between_validate_and_connect_is_refused -> RED
    test_failure_matrix_mixed_getaddrinfo_answer_is_refused              -> RED
    test_failure_matrix_unicode_percent_encoded_redirect_host_is_refused -> RED

No case is green today (unexpected-pass audit: none) — all eight selections failed.

Per-case red symptom against the current resolve-once guard:

- 301/302 -> link-local target: `DID NOT RAISE ValueError` — the followed
  redirect was never re-checked against the guard.
- redirect -> IPv4-mapped IPv6 private: `DID NOT RAISE ValueError`.
- pinned-IP hop-2 connect refused/timeout: raw `httpx.ConnectError` /
  `httpx.ConnectTimeout` fell through instead of the guard's `ValueError`.
- DNS rebind between validate and connect: `DID NOT RAISE ValueError`.
- mixed getaddrinfo answer (public + link-local): `DID NOT RAISE ValueError`.
- unicode / percent-encoded redirect host: no crash, but the target was not
  refused (`DID NOT RAISE ValueError`).

Expected red: the per-hop re-validation / IP pinning / rebind handling land with
the ideas 60/63/65 fixes and turn the matrix green.
"""
import ipaddress

import pytest

from app.services import assistant
from fake_transport import FakeHopScript


# The operator-configured base URL answers with a public address. Loopback and
# private LAN remain allowed for that base URL itself (a self-hosted Ollama); a
# REDIRECT onto the cloud metadata / link-local range must be refused.
PUBLIC = "8.8.8.8"
LAN = "192.168.1.50"
LINK_LOCAL = "169.254.169.254"   # cloud metadata endpoint — link-local, never allowed


def _resolver(mapping):
    """Per-hop ``getaddrinfo`` hook: ``{host: [(address, port), ...]}``. The fake
    transport turns the scripted answers into real getaddrinfo-shaped results."""

    def _r(host, port, script):
        return list(mapping.get(host) or [(PUBLIC, port or 80)])

    return _r


def _rebind_resolver():
    """Answers the first resolution of the rebound name with a public address, the
    connect-time resolution with a private (blocked) one."""

    state = {"n": 0}

    def _r(host, port, script):
        if host == "rebind.local":
            state["n"] += 1
            return [(PUBLIC, port or 80)] if state["n"] == 1 else [(LAN, port or 80)]
        return [(PUBLIC, port or 80)]

    return _r


def _cfg(base_url="http://ollama.local:11434"):
    return {
        "provider": "ollama",
        "base_url": base_url,
        "api_key": "",
        "model": "x",
        "agent_id": "",
        "timeout": 5,
        "max_steps": 3,
    }


# --- 1. 301/302 redirect to a link-local/private URL after validation -> refuse ---

@pytest.mark.parametrize("status", [301, 302])
def test_failure_matrix_redirect_to_link_local_target_is_refused(fake_transport, status):
    fake_transport({
        "http://ollama.local:11434/api/tags": FakeHopScript(
            status=status, location=f"http://{LINK_LOCAL}:11434/api/tags"),
    }, resolver=_resolver({
        "ollama.local": [(PUBLIC, 11434)],
        LINK_LOCAL: [(LINK_LOCAL, 11434)],
    }))
    # The base URL validated clean; the redirect that follows must be refused
    # before the chain is allowed to reach the link-local target.
    with pytest.raises(ValueError, match="refusing to"):
        assistant._fetch_models(_cfg())


# --- 2. redirect target resolving to an IPv4-mapped IPv6 private address ----------


def test_failure_matrix_redirect_to_ipv4_mapped_ipv6_private_is_refused(fake_transport):
    mapped = str(ipaddress.IPv6Address("::ffff:169.254.169.254"))  # IPv4-mapped IPv6 -> cloud metadata IPv4
    fake_transport({
        "http://ollama.local:11434/api/tags": FakeHopScript(
            status=302, location="http://metadata-proxy.local:11434/latest/meta-data/"),
    }, resolver=_resolver({
        "ollama.local": [(PUBLIC, 11434)],
        "metadata-proxy.local": [(mapped, 11434)],
    }))
    # The mapped address is the address the guard unwraps for the IPv4-mapped
    # check, so a redirect onto it must be refused.
    with pytest.raises(ValueError, match="refusing to"):
        assistant._fetch_models(_cfg())


# --- 3. pinned connect refused / timed out on hop 2 -> fail closed, signal -------

@pytest.mark.parametrize("connect_error", ["refused", "timeout"])
def test_failure_matrix_pinned_connect_failure_on_hop2_fails_closed(fake_transport, connect_error):
    fake_transport({
        "http://ollama.local:11434/api/tags": FakeHopScript(
            status=301, location="http://backup-ollama.local:11434/api/tags"),
        "http://backup-ollama.local:11434/api/tags": FakeHopScript(
            status=200, connect_error=connect_error),
    }, resolver=_resolver({
        "ollama.local": [(PUBLIC, 11434)],
        "backup-ollama.local": [(PUBLIC, 11434)],
    }))
    # Hop 2 validated clean and then refused its pinned connect. The guard must
    # fail closed with its own error — not let the transport error fall through.
    with pytest.raises(ValueError):
        assistant._fetch_models(_cfg())


# --- 4. DNS answer differing between validate and connect (rebind) -> refuse ----

def test_failure_matrix_dns_rebind_between_validate_and_connect_is_refused(fake_transport):
    fake_transport({
        "http://ollama.local:11434/api/tags": FakeHopScript(
            status=301, location="http://rebind.local:11434/api/next"),
        "http://rebind.local:11434/api/next": FakeHopScript(
            status=200, json_body={"ok": True}),
    }, resolver=_rebind_resolver())
    with pytest.raises(ValueError, match="refusing to"):
        assistant._fetch_models(_cfg())


# --- 5. mixed getaddrinfo answer (public + link-local) -> refuse, never the public

def test_failure_matrix_mixed_getaddrinfo_answer_is_refused(fake_transport):
    fake_transport({
        "http://ollama.local:11434/api/tags": FakeHopScript(
            status=301, location="http://mixed.local:11434/api/next"),
        "http://mixed.local:11434/api/next": FakeHopScript(
            status=200, json_body={"ok": True}),
    }, resolver=_resolver({
        "ollama.local": [(PUBLIC, 11434)],
        "mixed.local": [(PUBLIC, 11434), ("fe80::1", 11434)],
    }))
    # A mixed answer set (public + link-local) must be refused — never accepted
    # because one of the answers looked fine.
    with pytest.raises(ValueError, match="refusing to"):
        assistant._fetch_models(_cfg())


# --- 6. unicode / percent-encoded host in redirect Location -> no crash, refuse -

def test_failure_matrix_unicode_percent_encoded_redirect_host_is_refused(fake_transport):
    fake_transport({
        "http://ollama.local:11434/api/tags": FakeHopScript(
            status=302, location="http://%E4%B8%96%9C.local:11434/api/tags"),
    })
    # Refuse, and do it with the guard's error rather than an httpx/Unicode crash.
    with pytest.raises(ValueError, match="refusing to"):
        assistant._fetch_models(_cfg())
