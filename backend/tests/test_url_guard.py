"""The single SSRF policy: validate_url, plus the save-time and point-of-use wrappers.

Every caller funnels through :func:`app.services.url_guard.validate_url`; the wrappers
are thin and must not re-implement policy. These tests pin the policy behaviour the
LLM base URL (and any sibling URL) is held to.
"""
import pytest

from app.services.url_guard import assert_url_ok, llm_url_ok, validate_url


# --- validate_url: the single policy function ---------------------------------

def test_validate_url_allows_a_blank_url():
    # Nothing configured → nothing to reach (the homeassistant provider uses the
    # Supervisor; an unset default falls back to the configured one).
    assert validate_url("", allow_private=True, context="base URL") == (True, None)


def test_validate_url_rejects_a_scheme_other_than_http_or_https():
    ok, err = validate_url("ftp://example.com", allow_private=True, context="base URL")
    assert ok is False
    assert err == "base URL must be http or https"


def test_validate_url_rejects_a_url_without_a_host():
    ok, err = validate_url("http:///api", allow_private=True, context="base URL")
    assert ok is False
    assert err == "base URL has no host"


def test_validate_url_allows_an_unresolvable_host():
    # Unresolvable → OK: let the real request fail rather than 500 at validation.
    ok, err = validate_url("http://no-such-host.invalid", allow_private=True, context="base URL")
    assert ok is True
    assert err is None


@pytest.mark.parametrize("url", [
    "http://169.254.169.254",                     # cloud metadata endpoint
    "http://169.254.169.254/latest/meta-data/",  # metadata with a path
])
def test_validate_url_blocks_link_local_ipv4(url):
    ok, err = validate_url(url, allow_private=True, context="base URL")
    assert ok is False
    assert err == "base URL host is not allowed"


def test_validate_url_blocks_an_ipv4_mapped_ipv6_link_local():
    # ::ffff:169.254.169.254 is the IPv4-mapped form of the metadata endpoint; the
    # policy must unwrap it and still refuse.
    ok, err = validate_url("http://[::ffff:169.254.169.254]/", allow_private=True, context="base URL")
    assert ok is False
    assert err == "base URL host is not allowed"


@pytest.mark.parametrize("url", [
    "http://127.0.0.1:11434",   # loopback — the single-box install
    "http://192.168.1.50:11434",  # private LAN — a NAS running Ollama
])
def test_validate_url_allows_loopback_and_private_when_allow_private(url):
    ok, err = validate_url(url, allow_private=True, context="base URL")
    assert ok is True
    assert err is None


def test_validate_url_allow_private_false_blocks_loopback():
    ok, err = validate_url("http://127.0.0.1:11434", allow_private=False, context="base URL")
    assert ok is False
    assert err == "base URL host is not allowed"


def test_validate_url_allow_private_false_blocks_private_lan():
    ok, _err = validate_url("http://192.168.1.50:11434", allow_private=False, context="base URL")
    assert ok is False


def test_validate_url_allow_private_false_still_allows_a_public_host():
    ok, _err = validate_url("http://8.8.8.8", allow_private=False, context="base URL")
    assert ok is True


# --- the wrappers delegate to the policy -----------------------------------------

def test_llm_url_ok_is_the_save_time_wrapper():
    # Save-time semantics: blank → OK, bad scheme → refused, link-local → refused,
    # loopback/private → allowed.
    assert llm_url_ok("") == (True, None)
    assert llm_url_ok("ftp://example.com")[0] is False
    assert llm_url_ok("http://169.254.169.254")[0] is False
    ok, _err = llm_url_ok("http://127.0.0.1:11434")
    assert ok is True


def test_llm_url_ok_honours_allow_private():
    # allow_private=True (the save-time default) keeps loopback/private allowed.
    assert llm_url_ok("http://192.168.1.50:11434", allow_private=True)[0] is True
    # allow_private=False refuses them.
    assert llm_url_ok("http://192.168.1.50:11434", allow_private=False)[0] is False


def test_assert_url_ok_raises_on_failure_and_is_fine_for_a_blank_url():
    # Point-of-use: same policy, but a hard error instead of a soft result.
    assert_url_ok("", context="base URL")  # blank → OK
    with pytest.raises(ValueError, match="refusing to reach"):
        assert_url_ok("http://169.254.169.254", context="base URL")


def test_the_wrappers_delegate_to_validate_url():
    # The wrappers are thin: they must not drift from the single policy function.
    url = "http://127.0.0.1:11434"
    assert llm_url_ok(url) == validate_url(url, allow_private=True, context="base URL")
    assert_url_ok("http://8.8.8.8", context="base URL")  # allowed → no raise
    with pytest.raises(ValueError, match="refusing to reach"):
        assert_url_ok("http://169.254.169.254", context="base URL")
