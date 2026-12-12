"""Fresh Start (Thrift for Chat) in a real Chromium with the extension loaded.

claude.ai is replaced by a local mock page, so nothing is sent anywhere.
Skipped when Playwright or its Chromium is not installed (for example in CI).
"""

import pathlib
import tempfile

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

EXT = pathlib.Path(__file__).resolve().parents[1] / "extension" / "thrift-for-chat"
MOCK = (EXT / "test" / "mock_chat.html").read_text(encoding="utf-8")
EMPTY = "<!doctype html><html><body><main><p>A page with a new design.</p></main></body></html>"


@pytest.fixture(scope="module")
def browser_ctx():
    with sync_api.sync_playwright() as p:
        try:
            ctx = p.chromium.launch_persistent_context(
                tempfile.mkdtemp(), channel="chromium", headless=True,
                args=[f"--disable-extensions-except={EXT}", f"--load-extension={EXT}"])
        except Exception as exc:  # no Chromium in this environment
            pytest.skip(f"Chromium not available: {exc}")
        ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin="https://claude.ai")
        yield ctx
        ctx.close()


def open_page(ctx, body, outside_requests):
    ctx.unroute("https://claude.ai/**")
    ctx.route("https://claude.ai/**", lambda r: r.fulfill(status=200, content_type="text/html", body=body))
    page = ctx.new_page()
    # the extension's own icon (chrome-extension://) is a local file; anything else would be a network request
    page.on("request", lambda req: None if req.url.startswith(("https://claude.ai/chat/", "chrome-extension://"))
            else outside_requests.append(req.url))
    page.goto("https://claude.ai/chat/test")
    page.wait_for_selector("#thrift-for-chat-host", state="attached", timeout=10000)
    return page


def shadow(page, js):
    return page.evaluate(f"(() => {{ const r = document.getElementById('thrift-for-chat-host').shadowRoot; {js} }})()")


def test_full_journey_without_model_calls(browser_ctx):
    outside = []
    page = open_page(browser_ctx, MOCK, outside)
    assert shadow(page, "return r.querySelector('.label').textContent").startswith('≈ ')

    shadow(page, "r.querySelector('.badge').click()")
    info = shadow(page, "return r.querySelector('.size').textContent")
    assert "estimate" in info and "4 messages loaded" in info and "not your remaining allowance" in info

    # tick all four and choose sections: goal, decisions, constraints, next
    shadow(page, """
      const boxes = r.querySelectorAll('.list input[type=checkbox]');
      const sels = r.querySelectorAll('.list select');
      boxes.forEach(b => b.checked = true);
      sels[0].value = 'goal'; sels[1].value = 'decisions'; sels[2].value = 'constraints'; sels[3].value = 'next';
      r.querySelector('.build').click();""")
    text = shadow(page, "return r.querySelector('.handover').value")
    assert "## Goal\n\n- **I said:** Goal: build a quiz importer" in text
    assert "## Decisions\n\n- **Claude said:** Decision: we will use plain Python" in text
    assert '"1,3" must stay one cell' in text
    assert "## Relevant files\n\n(none selected)" in text
    assert "## Next action\n\n- **Claude said:** Next: write tests" in text

    # the user edits it, then copies
    shadow(page, "const t = r.querySelector('.handover'); t.value = t.value + '\\nMy own note.\\n';")
    shadow(page, "r.querySelector('.copy').click()")
    page.wait_for_function("document.getElementById('thrift-for-chat-host').shadowRoot.querySelector('.status').textContent.startsWith('Copied.')")
    assert page.evaluate("navigator.clipboard.readText()").endswith("My own note.\n")

    # closing forgets the handover
    shadow(page, "r.querySelector('.close').click()")
    assert shadow(page, "return r.querySelector('.handover').value") == ""
    assert outside == [], f"the extension made requests: {outside}"
    page.close()


def test_ticked_messages_stay_put_when_the_chat_changes_and_close_forgets_them(browser_ctx):
    outside = []
    page = open_page(browser_ctx, MOCK, outside)
    shadow(page, "r.querySelector('.badge').click()")
    shadow(page, "r.querySelectorAll('.list input[type=checkbox]')[0].checked = true;")
    # older messages load above: the badge refreshes, but the ticked box must keep its own message
    page.evaluate("""document.querySelector('main').insertAdjacentHTML('afterbegin',
        '<div data-test-render-count="1"><div data-testid="user-message"><p>An older message.</p></div></div>')""")
    page.wait_for_timeout(2200)
    shadow(page, "r.querySelector('.build').click()")
    text = shadow(page, "return r.querySelector('.handover').value")
    assert "Goal: build a quiz importer" in text and "An older message" not in text
    shadow(page, "r.querySelector('.close').click()")
    assert shadow(page, "return r.querySelectorAll('.list *').length") == 0       # copied text gone
    assert shadow(page, "return r.querySelector('.count').textContent") == ""
    assert outside == []
    page.close()


def test_unavailable_when_page_changes(browser_ctx):
    outside = []
    page = open_page(browser_ctx, EMPTY, outside)
    assert shadow(page, "return r.querySelector('.label').textContent") == "Thrift can't read this page"
    shadow(page, "r.querySelector('.badge').click()")
    assert "unavailable" in shadow(page, "return r.querySelector('.size').textContent")
    assert outside == []
    page.close()


def test_manifest_keeps_permissions_minimal():
    import json
    manifest = json.loads((EXT / "manifest.json").read_text(encoding="utf-8"))
    assert "permissions" not in manifest and "host_permissions" not in manifest
    assert manifest["web_accessible_resources"] == [{"resources": ["icons/icon48.png"], "matches": ["https://claude.ai/*"]}]
    assert "background" not in manifest
    assert manifest["content_scripts"][0]["matches"] == ["https://claude.ai/*"]
