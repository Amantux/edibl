"""Creating the first account on a fresh standalone install: sign-in on, and the
integration key minted before the server starts, as the container does."""
import subprocess

import pytest

from conftest import BACKEND, serve

# Same provisioning contract as the conftest: a module-level skip (allowed in a
# test module, unlike in conftest) instead of a collection error.
expect = pytest.importorskip("playwright.sync_api").expect

_MINT = ("from app import create_app; from app.integration_token import "
         "ensure_integration_token; assert ensure_integration_token(create_app())")


def _mint(py, env):
    subprocess.run([py, "-c", _MINT], cwd=BACKEND, env=env, check=True,
                   capture_output=True, timeout=120)


def test_first_account_asks_for_the_setup_code_and_later_ones_do_not(page, tmp_path):
    with serve(before=_mint, EDIBL_DISABLE_AUTH="0", EDIBL_DATA_DIR=str(tmp_path)) as url:
        page.goto(url + "/#/login")
        code = page.get_by_label("Setup code")
        expect(code).to_have_count(0)                      # not when signing in
        page.get_by_role("button", name="Need an account? Register").click()
        expect(code).to_be_visible()
        expect(page.get_by_text("container log")).to_be_visible()

        page.get_by_label("Email").fill("op@x.test")
        page.get_by_label("Password").fill("password")
        code.fill("AAAA-AAAA-AAAA-AAAA")
        page.get_by_role("button", name="Create account").click()
        expect(page.get_by_role("alert")).to_contain_text("setup code is missing or not correct")
        expect(page.get_by_label("Email")).to_have_value("op@x.test")

        code.fill((tmp_path / ".setup_code").read_text())
        page.get_by_role("button", name="Create account").click()
        expect(page.get_by_role("link", name="Stock", exact=False).first).to_be_visible()
        expect(page).to_have_url(url + "/#/")

        page.evaluate("localStorage.clear()")
        page.goto(url + "/#/login")
        page.reload()
        with page.expect_response("**/users/register/status"):
            page.get_by_role("button", name="Need an account? Register").click()
        expect(code).to_have_count(0)
