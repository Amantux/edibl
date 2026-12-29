"""Typed guard refusals and the connect-failure signal (from #114).

#114 described this as failing closed on a *pinned-IP* connect. There is no
pinned connect on master (the guard checks the resolved addresses, then httpx
resolves again — the DNS-rebinding residual ADR-0007 accepts), so what is
taken is the honest part: a refusal is a GuardRejected with code
"ssrf_blocked", and a connect failure to an allowed LLM endpoint is an
EndpointUnreachable with code "connect_failed" — one attempt, reason scrubbed,
and never labelled as a guard refusal.
"""
import logging
import socket
import ssl

import httpx
import pytest

from app.services import assistant
from app.services.url_guard import (GUARD_BLOCKED, GUARD_CONNECT_FAILED,
                                    EndpointUnreachable, GuardRejected,
                                    assert_url_ok, llm_url_ok)


def _cfg(url="http://127.0.0.1:11434"):
    return {"provider": "ollama", "base_url": url, "api_key": "", "model": "m",
            "timeout": 5, "allow_insecure_lan": False}


def _inject(monkeypatch, handler):
    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **k: real_client(
        transport=httpx.MockTransport(handler), **k))


def test_a_refused_base_url_is_a_typed_blocked_rejection():
    with pytest.raises(GuardRejected) as ei:
        assistant._complete(_cfg("http://169.254.169.254"), "s", "u", purpose="chat")
    assert ei.value.code == GUARD_BLOCKED
    with pytest.raises(GuardRejected) as ei:
        assert_url_ok("http://169.254.169.254", context="provisioner")
    assert ei.value.code == GUARD_BLOCKED


def test_an_unresolvable_host_is_not_a_guard_failure(monkeypatch):
    """A getaddrinfo failure is neither a refusal nor a connect failure: the
    guard passes the URL and the real request reports it, so the guard never
    invents a verdict for a host that does not resolve right now."""
    def _boom(host, port):
        raise OSError("name resolution failed")

    monkeypatch.setattr(socket, "getaddrinfo", _boom)
    assert llm_url_ok("http://no-such-host.invalid:11434") == (True, None)


@pytest.mark.parametrize("exc", [httpx.ConnectError("Connection refused"),
                                 httpx.ConnectTimeout("timed out"),
                                 ssl.SSLError("TLS handshake failed"),
                                 TimeoutError("timed out")])
def test_connect_failure_is_a_typed_connect_failed_signal(app, monkeypatch, exc):
    calls = []

    def handler(request):
        calls.append(str(request.url))
        raise exc

    _inject(monkeypatch, handler)
    with app.app_context(), pytest.raises(EndpointUnreachable) as ei:
        assistant._complete(_cfg(), "s", "u", purpose="chat")
    assert ei.value.code == GUARD_CONNECT_FAILED
    assert not isinstance(ei.value, GuardRejected)
    assert calls == ["http://127.0.0.1:11434/api/chat"]  # one attempt, no retry


def test_connect_failure_reason_is_scrubbed_in_log_and_message(app, monkeypatch, caplog):
    secret = "EXAMPLE_TOKEN"  # placeholder, never a real credential

    def handler(request):
        raise httpx.ConnectError(f"Connection refused: api_key={secret}")

    _inject(monkeypatch, handler)
    caplog.set_level(logging.WARNING, logger="edibl.assistant")
    with app.app_context(), pytest.raises(EndpointUnreachable) as ei:
        assistant._complete(_cfg(), "s", "u", purpose="chat")
    assert secret not in caplog.text and secret not in str(ei.value)
    assert "[redacted]" in str(ei.value)


def test_read_phase_errors_keep_their_own_type(app, monkeypatch):
    """Only the connect phase is re-labelled; a read timeout is not a connect
    failure and must not be reported as one."""
    def handler(request):
        raise httpx.ReadTimeout("read timed out")

    _inject(monkeypatch, handler)
    with app.app_context(), pytest.raises(httpx.ReadTimeout):
        assistant._complete(_cfg(), "s", "u", purpose="chat")


def test_chat_reply_carries_only_the_curated_reason(app, monkeypatch):
    """Across the API boundary run_chat returns the curated reason, not the
    raw exception text."""
    def handler(request):
        raise httpx.ConnectError("Connection refused: api_key=EXAMPLE_TOKEN")

    _inject(monkeypatch, handler)
    app.config["LLM_PROVIDER"] = "ollama"
    app.config["LLM_BASE_URL"] = "http://127.0.0.1:11434"
    from app.extensions import db
    from app.models import Group

    with app.app_context():
        g = Group(name="H")
        db.session.add(g)
        db.session.flush()
        out = assistant.run_chat(g.id, [{"role": "user", "content": "hi"}])
    assert "could not connect to the LLM endpoint" in out["reply"]
    assert "EXAMPLE_TOKEN" not in out["reply"]
    assert "GuardRejected" not in out["reply"]  # nothing was refused
