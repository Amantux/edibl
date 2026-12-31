"""A base URL may not carry a query string or fragment.

The app appends a path to a base URL (`/api/chat`, `/api/v1/plan/ingredients`).
A `?` or `#` in the base swallows that path, so whoever sets the URL picks the
real request path: `http://supervisor/host/reboot?` + `/api/conversation/process`
is a request to /host/reboot. Refused at save and at the point of use, for the
LLM base URL and the connected-app URL. A redirect TARGET may still carry a
query string.
"""
import httpx
import pytest

from app.services import assistant, integrations
from app.services.url_guard import llm_target_ok, llm_url_ok

BAD = ["http://127.0.0.1:11434/?", "http://127.0.0.1:11434/x?a=1",
       "https://api.example.com/v1#", "https://api.example.com/v1#frag"]


@pytest.mark.parametrize("url", BAD)
def test_llm_base_url_with_query_or_fragment_is_refused(url):
    ok, err = llm_url_ok(url)
    assert not ok and "query string" in err


@pytest.mark.parametrize("url", BAD)
def test_refused_at_save(auth_client, url):
    r = auth_client.put("/api/v1/assistant/settings",
                        json={"provider": "ollama", "baseUrl": url})
    assert r.status_code == 422 and "query string" in r.get_json()["error"]
    r = auth_client.put("/api/v1/integrations/mymeal", json={"url": url})
    assert r.status_code == 422 and "query string" in r.get_json()["error"]


@pytest.mark.parametrize("url", BAD)
def test_refused_at_use_before_any_client(monkeypatch, url):
    def spy(*a, **k):
        raise AssertionError("client built for a refused base URL")

    monkeypatch.setattr(httpx, "Client", spy)
    cfg = {"provider": "ollama", "base_url": url, "api_key": "", "model": "m",
           "timeout": 5}
    with pytest.raises(ValueError, match="query string"):
        assistant._complete(cfg, "s", "u", purpose="chat")
    res = integrations._get(url, "t", "/units")
    assert res["reachable"] is False and "query string" in res["error"]


def test_a_redirect_target_may_carry_a_query_string():
    assert llm_target_ok("http://127.0.0.1:11434/api/chat?page=2") == (True, None)


def test_a_followed_redirect_with_a_query_string_works(monkeypatch):
    hops = []

    def handler(request):
        hops.append(str(request.url))
        if len(hops) == 1:
            return httpx.Response(302, headers={"Location": "/api/chat?retry=1"})
        return httpx.Response(200, json={"message": {"content": "ok"}})

    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **k: real(
        **{**k, "transport": httpx.MockTransport(handler)}))
    cfg = {"provider": "ollama", "base_url": "http://127.0.0.1:11434", "api_key": "",
           "model": "m", "timeout": 5}
    assert assistant._complete(cfg, "s", "u", purpose="chat") == "ok"
    assert hops[1] == "http://127.0.0.1:11434/api/chat?retry=1"
