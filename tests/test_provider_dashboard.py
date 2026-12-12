"""Test the account picker against a local dashboard without sending prompts to providers."""
import threading
from http.server import ThreadingHTTPServer

import pytest

from thrift_router import Thrift
from thrift_router.web import make_handler


def test_single_and_dual_dashboard(monkeypatch, tmp_path):
    browser_api = pytest.importorskip("playwright.sync_api")
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "fake")
    monkeypatch.setenv("THRIFT_BACKEND", "openai")
    t = Thrift(config={"openai_models": ["gpt-small"], "prices_usd_per_million_tokens": {"models": {
        "gpt-small": dict(input=1, output=2, cache_read_multiplier=0.5)}}})
    with browser_api.sync_playwright() as pw:
        try:
            chrome = pw.chromium.launch(channel="chromium", headless=True)
        except browser_api.Error as exc:
            pytest.skip(str(exc))
        with ThreadingHTTPServer(("127.0.0.1", 0), None) as server:
            port = server.server_address[1]
            server.RequestHandlerClass = make_handler(t, port, tmp_path)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                page = chrome.new_page()
                page.set_default_timeout(5000)
                page.route("https://**/*", lambda route: route.abort())
                errors = []
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                page.goto(f"http://127.0.0.1:{port}")
                page.wait_for_selector("#providers option", state="attached")
                assert page.locator("#providers option").all_text_contents() == [
                    "OpenAI API · spec routes", "OpenAI API · direct models"]
                page.uncheck("#benchDemo")
                page.click("#benchRun")
                page.wait_for_selector("#benchOut .b-bad")
                assert "confirmation" in page.inner_text("#benchOut")
                page.click('[data-tab="spend"]')
                page.wait_for_selector("#spendOut .card")
                assert "Provider spending" in page.inner_text("#spendOut")
                monkeypatch.setenv("ANTHROPIC_API_KEY", "fake")
                page.reload()
                page.wait_for_selector("#providers option[value=both]", state="attached")
                page.uncheck("#benchDemo")
                page.check("#benchPaid")
                page.select_option("#providers", "both")
                assert not page.is_checked("#benchPaid")
                assert not errors
            finally:
                server.shutdown()
                chrome.close()
