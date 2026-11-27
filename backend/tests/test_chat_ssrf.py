"""The LLM base URL is validated on the CHAT/completion path, not only at save.

llm_url_ok ran at save-time, in list_models, and in job opts — but NOT in the
run_chat / _complete path, so an env/add-on-options base_url reached the actual
LLM request with the API key attached. Internal targets (link-local,
loopback, private LAN) must be refused before any outbound request.
"""
from app.services import assistant


def _cfg_linklocal(monkeypatch):
    monkeypatch.setattr(assistant, "_cfg", lambda gid=None: {
        "provider": "ollama", "base_url": "http://169.254.169.254",
        "api_key": "secret", "model": "x", "agent_id": "",
        "timeout": 5, "max_steps": 3,
    })


def test_run_chat_refuses_a_link_local_base_url(monkeypatch):
    # run_chat swallows every exception into a friendly provider-error, so
    # asserting on the reply is vacuous — count client OPENS instead. The guard
    # must block BEFORE any client is built.
    import httpx
    opened = {"n": 0}

    def spy(*a, **k):
        opened["n"] += 1
        raise AssertionError("client opened for blocked URL")

    monkeypatch.setattr(httpx, "Client", spy)
    _cfg_linklocal(monkeypatch)

    assistant.run_chat("g", [{"role": "user", "content": "hi"}])
    assert opened["n"] == 0, "run_chat reached the network for a blocked base URL"


def test_complete_refuses_a_link_local_base_url(monkeypatch):
    import pytest
    import httpx
    monkeypatch.setattr(httpx, "Client",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("opened for blocked URL")))
    cfg = {"provider": "ollama", "base_url": "http://169.254.169.254",
           "api_key": "k", "model": "x", "timeout": 5}
    with pytest.raises(ValueError):
        assistant._complete(cfg, "sys", "user")


def test_a_private_lan_base_url_is_refused(monkeypatch):
    """A private-LAN LLM base URL is an internal address — refused before any
    client is built. (Loopback / private LAN are no longer allowed.)"""
    import httpx
    import pytest

    opened = {"n": 0}

    def spy(*a, **k):
        opened["n"] += 1
        raise AssertionError("client opened for blocked URL")

    monkeypatch.setattr(httpx, "Client", spy)
    cfg = {"provider": "ollama", "base_url": "http://192.168.1.5:11434",
           "api_key": "k", "model": "x", "timeout": 5}
    with pytest.raises(ValueError):
        assistant._complete(cfg, "sys", "user")
    assert opened["n"] == 0   # blocked BEFORE any client was constructed


def test_a_public_base_url_is_allowed(monkeypatch):
    """The broadened guard refuses internal addresses but must not block a public
    provider base URL — the legitimate remote-LLM case. The completion must go
    through to the (stubbed) HTTP client."""
    import httpx

    calls = {"url": None}

    class _Resp:
        status_code = 200
        def raise_for_status(self):
            pass
        def json(self):
            return {"choices": [{"message": {"content": "ok"}}]}

    class _Client:
        def __init__(self, *a, **k):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def post(self, url, **k):
            calls["url"] = url
            return _Resp()

    monkeypatch.setattr(httpx, "Client", _Client)
    cfg = {"provider": "openai", "base_url": "https://api.openai.com/v1",
           "api_key": "k", "model": "x", "timeout": 5}
    assert assistant._complete(cfg, "sys", "user") == "ok"
    assert calls["url"].startswith("https://api.openai.com/v1")


def test_a_blank_base_url_resolves_the_configured_default_and_refuses_it(monkeypatch):
    """A BLANK base_url means 'fall back to the configured default' — and that
    fallback goes through the SAME guard (loopback / private / metadata-like ->
    refused before any client is built)."""
    import httpx
    import pytest

    opened = {"n": 0}

    def spy(*a, **k):
        opened["n"] += 1
        raise AssertionError("client opened for blocked URL")

    monkeypatch.setattr(httpx, "Client", spy)
    with pytest.raises(ValueError, match="refusing to reach"):
        assistant._assert_base_url_ok({"provider": "ollama", "base_url": "",
                                      "api_key": "k", "model": "x", "timeout": 5})
    assert opened["n"] == 0   # the resolved default was refused BEFORE any client


def test_a_blank_base_url_with_a_public_default_is_allowed():
    """Same fallback path, public side: a blank base_url resolving to a public
    default (the provider default when nothing is configured) is allowed."""
    assistant._assert_base_url_ok({"provider": "openai", "base_url": "",
                                  "api_key": "k", "model": "x", "timeout": 5})
