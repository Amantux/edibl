"""SSRF guard for the owner-supplied LLM base URL (app/services/url_guard.py).

llm_url_ok decides whether an outbound LLM/sibling request may be aimed at a host.
The boundary this suite pins:

  * refused — loopback, private, reserved, multicast and unspecified addresses
    (plus the link-local class, e.g. the cloud metadata endpoint);
  * allowed — public addresses, and hosts that do not resolve at all (the real
    request then fails later instead of the guard 500-ing).

Every refused address class carries its own regression test, so deleting the check
must fail the suite.
"""
import pytest

from app.services.url_guard import llm_url_ok


# --- refused: loopback / private / reserved / multicast / unspecified ----------

@pytest.mark.parametrize("url", [
    "http://127.0.0.1:11434",                       # IPv4 loopback — the single-box install
    "http://10.0.0.1:11434",                        # IPv4 private 10/8
    "http://192.168.1.1:11434",                    # IPv4 private 192.168/16
    "http://172.16.0.1:11434",                     # IPv4 private 172.16/12
    "http://[::1]:11434/",                          # IPv6 loopback
    "http://169.254.169.254/latest/meta-data/",   # link-local / cloud metadata (regression)
])
def test_llm_url_ok_refuses_loopback_private_and_link_local_hosts(url):
    ok, err = llm_url_ok(url)
    assert ok is False, err


def test_llm_url_ok_refuses_an_ipv4_mapped_loopback():
    """::ffff:127.0.0.1 is the IPv4-mapped form of the loopback address — the unwrap
    must test the mapped v4, not the v6 wrapper."""
    ok, _err = llm_url_ok("http://[::ffff:127.0.0.1]:11434/")
    assert ok is False


def test_llm_url_ok_refuses_multicast_and_unspecified_addresses():
    ok, _err = llm_url_ok("http://239.1.2.3:11434")   # multicast
    assert ok is False
    ok, _err = llm_url_ok("http://0.0.0.0:11434")     # unspecified
    assert ok is False


# --- allowed: public hosts and unresolvable hosts --------------------------------

@pytest.mark.parametrize("url", [
    "http://8.8.8.8:8443",           # public IPv4
    "http://1.1.1.1/v1",             # public IPv4
])
def test_llm_url_ok_allows_public_hosts(url):
    ok, err = llm_url_ok(url)
    assert ok is True
    assert err is None


def test_llm_url_ok_allows_an_unresolvable_host():
    """Unresolvable → let the real request fail rather than 500 in the guard."""
    ok, _err = llm_url_ok("http://edibl-host-that-does-not-exist.invalid:11434")
    assert ok is True


# --- blank input resolves the configured default and checks it -------------------

def test_blank_url_checks_the_configured_default():
    ok, err = llm_url_ok("", default_url="http://10.0.0.5")
    assert ok is False
    assert err


@pytest.mark.parametrize("default_url", [
    "http://127.0.0.1:11434",   # loopback default
    "http://10.0.0.1:11434",    # private 10/8 default
    "http://192.168.1.1:11434", # private 192.168/16 default
    "http://172.16.0.5:11434",  # private 172.16/12 default
    "http://[::1]:11434/",       # IPv6 loopback default
    "http://169.254.169.254",   # link-local / cloud-metadata default
])
def test_blank_url_with_an_internal_default_is_refused(default_url):
    ok, _err = llm_url_ok("", default_url=default_url)
    assert ok is False


def test_blank_url_with_a_public_default_is_allowed():
    ok, _err = llm_url_ok("", default_url="http://8.8.8.8:8443")
    assert ok is True


def test_blank_url_without_a_default_is_allowed():
    """Nothing configured to check (no provider / no default) — nothing to refuse."""
    ok, _err = llm_url_ok("")
    assert ok is True
