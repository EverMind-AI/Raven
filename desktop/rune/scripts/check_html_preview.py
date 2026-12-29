"""Exercise Rune's browser preview module in a fresh context with no live network."""

import sys
from pathlib import Path

from playwright.sync_api import Route, expect, sync_playwright

MODULE = Path(__file__).resolve().parents[1] / "src/app/html_preview.js"
HOST = "https://workspace.test/"
SAMPLE = """
<!doctype html><html><head>
<meta http-equiv="refresh" content="0;url=/refresh">
<base href="https://other.test/">
<link rel="preload" as="image" href="/preload">
<style>@import "/import"; h1 {color: rgb(21, 42, 63)} p {background:url(/image)}</style>
</head><body onload="parent.postMessage('ran', '*')">
<h1>Release &amp; notes</h1><table><tr><td>Pass</td></tr></table>
<script>parent.postMessage('ran', '*')</script>
<p onclick="parent.postMessage('ran', '*')">&lt;img src=/escaped&gt;</p>
<a href="/navigate" ping="/ping" target="_top">Read</a>
<iframe src="/nested"></iframe><img src="/pixel"><object data="/object"></object>
<form action="/submit"><input autofocus></form><svg><image href="/svg"/></svg>
</body></html>
"""


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def check(engine):
    unexpected = []

    def intercept(route: Route):
        if route.request.url == HOST:
            route.fulfill(
                content_type="text/html",
                body="""<script type="module">
                import {createHtmlPreview} from '/preview.js';
                window.preview = createHtmlPreview;
                window.messages = [];
                window.onmessage = e => messages.push(e.data);
                </script>""",
            )
        elif route.request.url == HOST + "preview.js":
            route.fulfill(content_type="text/javascript", path=MODULE)
        else:
            unexpected.append(route.request.resource_type)
            route.abort()

    browser = engine.launch()
    try:
        page = browser.new_page(service_workers="block")
        page.context.route("**/*", intercept)
        page.goto(HOST)
        require(page.evaluate("preview('<script>only()</script>', 'empty') === null"), "Expected empty state")
        page.evaluate("html => document.body.append(preview(html, 'Report'))", SAMPLE)
        frame = page.locator("iframe")
        expect(frame).to_have_attribute("sandbox", "")
        expect(frame).to_have_attribute("referrerpolicy", "no-referrer")
        require(frame.get_attribute("src") is None, "Unexpected frame URL")
        body = frame.content_frame
        expect(body.locator("h1")).to_have_text("Release & notes")
        expect(body.locator("h1")).to_have_css("color", "rgb(21, 42, 63)")
        expect(body.locator("td")).to_have_text("Pass")
        expect(body.locator("p")).to_have_text("<img src=/escaped>")
        expect(body.locator("script,base,[href],[src],form,iframe,[onclick],[onload]")).to_have_count(0)
        require(frame.evaluate("el => el.contentDocument === null"), "Preview shared the host origin")
        denied = body.locator("h1").evaluate(
            """() => {
                const blocked = access => {
                    try { access(); } catch (error) { return error.name === "SecurityError"; }
                    return false;
                };
                return blocked(() => parent.document) && blocked(() => window.localStorage);
            }"""
        )
        require(denied, "Preview could access the host document or persistent storage")
        body.locator("p").click()
        body.locator("a").click()
        page.wait_for_timeout(200)
        expect(page).to_have_url(HOST)
        require(len(page.frames) == 2 and page.frames[1].url == "about:srcdoc", "Unexpected navigation")
        require(page.evaluate("messages.length") == 0, "Unexpected message from the preview")
        require(not unexpected, f"Unexpected resource requests {unexpected}")
        print(f"{engine.name} static preview and isolation passed")
    finally:
        browser.close()


if __name__ == "__main__":
    with sync_playwright() as playwright:
        for name in sys.argv[1:] or ["chromium"]:
            check(getattr(playwright, name))
