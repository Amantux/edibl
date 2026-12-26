"""Smoke tests for the shared in-memory fake transport fixture.

Covers the two behaviours the fixture must guarantee on its own:
  1. a scripted 301 redirect chain (hop 1 -> hop 2) resolves to the SECOND
     hop's scripted status;
  2. a connect failure scripted on hop 2 raises the scripted error.
"""
import httpx
import pytest

from fake_transport import FakeHopScript


def _client(transport):
    # The fake_transport fixture patches httpx.Client to inject this transport.
    return httpx.Client(follow_redirects=True, timeout=5)


def test_fake_transport_follows_a_scripted_redirect_chain(fake_transport):
    transport = fake_transport({
        "http://ollama.local:11434/api/tags": FakeHopScript(
            status=301, location="http://192.168.1.50:11434/api/tags"),
        "http://192.168.1.50:11434/api/tags": FakeHopScript(
            status=200, json_body={"models": [{"name": "llama3"}]}),
    })
    with _client(transport) as client:
        resp = client.get("http://ollama.local:11434/api/tags")
    assert resp.status_code == 200
    assert resp.json() == {"models": [{"name": "llama3"}]}


def test_fake_transport_raises_the_scripted_connect_failure_on_hop_two(fake_transport):
    transport = fake_transport({
        "http://ollama.local:11434/api/tags": FakeHopScript(
            status=301, location="http://169.254.169.254/latest/meta-data/"),
        "http://169.254.169.254/latest/meta-data/": FakeHopScript(
            status=200, connect_error="refused"),
    })
    with pytest.raises(httpx.ConnectError):
        with _client(transport) as client:
            client.get("http://ollama.local:11434/api/tags")
