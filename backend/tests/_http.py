"""Test doubles for httpx, shared across suites.

Every outbound client is built on ``url_guard.pinned_client``, which hands its
own ``transport=`` to ``httpx.Client``. A suite that stubs ``httpx.Client`` to
answer with a MockTransport must therefore drop the transport the caller
supplies: the pin itself is exercised where it belongs, by the fake-resolver /
fake-pool tests in ``test_security_hardening`` and ``test_mymeal_ssrf``.
"""
import httpx


def mock_client(monkeypatch, handler):
    """Point ``httpx.Client`` at *handler* (an httpx.MockTransport handler).

    Returns nothing; the caller keeps whatever it records inside *handler*.
    """
    real = httpx.Client

    def _client(*args, **kwargs):
        kwargs.pop("transport", None)
        return real(*args, transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "Client", _client)
