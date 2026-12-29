"""A published MCP port must ask for a credential: with app auth off and nothing to
ask for, the sidecar does not start. Edibl itself is a separate process."""
import os
import socket
import subprocess
import sys
import time

import pytest

import edibl_mcp
from app.settings import load_settings, published_beyond_host
from test_mcp_auth import _add_key

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WIDE = ["0.0.0.0", "::", "[::]", "192.168.1.10", "fd00::1", "nas.local"]
LOCAL = ["", "  ", "127.0.0.1", "127.0.0.2", "::1", "[::1]", "localhost"]


@pytest.fixture()
def sidecar(app, monkeypatch):
    """The sidecar's view of an app with auth off (or on), published on `bind`."""
    monkeypatch.setattr(edibl_mcp, "_app", app)
    monkeypatch.delenv("EDIBL_MCP_EXPOSE_EXTERNAL", raising=False)

    def _set(bind, disable_auth=True):
        app.config["DISABLE_AUTH"] = disable_auth
        monkeypatch.setenv("EDIBL_DISABLE_AUTH", "true" if disable_auth else "false")
        monkeypatch.setenv("EDIBL_MCP_BIND", bind)
    return _set


@pytest.mark.parametrize("bind,wide", [(b, True) for b in WIDE] + [(b, False) for b in LOCAL])
def test_which_addresses_reach_beyond_this_host(bind, wide):
    assert published_beyond_host(bind) is wide


@pytest.mark.parametrize("bind", WIDE)
def test_published_without_a_credential_refuses(sidecar, bind):
    sidecar(bind)
    assert edibl_mcp._should_refuse_to_serve("") is True


@pytest.mark.parametrize("bind", LOCAL)
def test_not_published_serves_as_before(sidecar, bind):
    sidecar(bind)
    assert edibl_mcp._should_refuse_to_serve("") is False
    assert edibl_mcp._auth_required("") is False


def test_a_server_token_is_enough(sidecar):
    sidecar("0.0.0.0")
    assert edibl_mcp._should_refuse_to_serve("tok") is False


def test_auth_on_already_demands_a_key(sidecar):
    sidecar("0.0.0.0", disable_auth=False)
    assert edibl_mcp._should_refuse_to_serve("") is False
    assert edibl_mcp._auth_required("") is True


@pytest.mark.parametrize("scope", ["mcp", "full"])
def test_a_usable_key_is_enough_and_is_then_demanded(app, sidecar, scope):
    # A Full key alone does not gate an unpublished open endpoint; here it must,
    # or its existence would let the server start and serve everyone.
    sidecar("0.0.0.0")
    _add_key(app, scope)
    assert edibl_mcp._should_refuse_to_serve("") is False
    assert edibl_mcp._auth_required("") is True


@pytest.mark.parametrize("scope", ["rest", "debug"])
def test_a_key_mcp_does_not_accept_is_not_enough(app, sidecar, scope):
    sidecar("0.0.0.0")
    _add_key(app, scope)
    assert edibl_mcp._should_refuse_to_serve("") is True


def test_config_check_names_the_problem():
    env = {"EDIBL_MCP_BIND": "0.0.0.0", "EDIBL_DISABLE_AUTH": "true"}

    def warned(**extra):
        return any("EDIBL_MCP_BIND" in w for w in
                   load_settings(env={**env, **extra}, ha_options={}).warnings)
    assert warned()
    assert not warned(EDIBL_MCP_BIND="127.0.0.1")
    assert not warned(EDIBL_DISABLE_AUTH="false")
    assert not warned(EDIBL_MCP_SERVER_TOKEN="tok")
    assert not warned(EDIBL_MCP_ENABLED="false")


def test_compose_tells_the_sidecar_the_address_it_publishes():
    with open(os.path.join(BACKEND, "..", "docker-compose.yml")) as fh:
        text = fh.read()
    assert '- "${EDIBL_MCP_BIND:-127.0.0.1}:7767:7767"' in text
    assert 'EDIBL_MCP_BIND: "${EDIBL_MCP_BIND:-127.0.0.1}"' in text


# --- the real process --------------------------------------------------------

def _start(tmp_path, **env):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    clean = {k: v for k, v in os.environ.items()
             if not k.startswith("EDIBL_") and k != "SUPERVISOR_TOKEN"}
    proc = subprocess.Popen(
        [sys.executable, "edibl_mcp.py"], cwd=BACKEND, text=True,
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        env={**clean, "EDIBL_DATA_DIR": str(tmp_path), "EDIBL_DISABLE_AUTH": "true",
             "EDIBL_MCP_HOST": "127.0.0.1", "EDIBL_MCP_PORT": str(port),
             "EDIBL_WORKER_ENABLED": "false", **env})
    return proc, port


def test_the_process_exits_and_says_what_to_set(tmp_path):
    proc, _port = _start(tmp_path, EDIBL_MCP_BIND="0.0.0.0")
    try:
        _, err = proc.communicate(timeout=120)
    finally:
        proc.kill()
    assert proc.returncode == 1
    for hint in ("EDIBL_MCP_SERVER_TOKEN", "Access & keys", "EDIBL_MCP_BIND=127.0.0.1"):
        assert hint in err


@pytest.mark.parametrize("env", [
    # Internal network, auth off, no EDIBL_MCP_BIND: Assist needs no key there.
    pytest.param({"SUPERVISOR_TOKEN": "x"}, id="home-assistant-addon"),
    pytest.param({"EDIBL_MCP_BIND": "0.0.0.0", "EDIBL_MCP_SERVER_TOKEN": "tok"},
                 id="published-with-a-server-token"),
])
def test_the_process_serves(tmp_path, env):
    proc, port = _start(tmp_path, **env)
    try:
        for _ in range(240):
            assert proc.poll() is None, proc.stderr.read()
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                time.sleep(0.5)
        else:
            pytest.fail("the MCP server never started listening")
    finally:
        proc.kill()
        proc.communicate()
