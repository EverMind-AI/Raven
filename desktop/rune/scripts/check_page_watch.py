"""Run against a locally built Rune web directory to check foreground probes."""

import sys
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from playwright.sync_api import sync_playwright


def check(directory: Path) -> None:
    handler = partial(SimpleHTTPRequestHandler, directory=str(directory.resolve()))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server, sync_playwright() as playwright:
        Thread(target=server.serve_forever, daemon=True).start()
        browser = playwright.chromium.launch(args=["--enable-unsafe-swiftshader"])
        page = browser.new_page(service_workers="block")
        page.add_init_script("""
            window.probes = [];
            const send = window.fetch;
            window.fetch = (request, ...args) => {
                if (request.method === 'HEAD') {
                    probes.push([new URL(request.url).pathname, request.cache]);
                }
                return send(request, ...args);
            };
        """)
        page.goto(f"http://127.0.0.1:{server.server_port}/")
        page.wait_for_function("probes.length === 1")
        for hidden, count in [(True, 1), (False, 2), (True, 2), (False, 3)]:
            observed = page.evaluate("""
                async hidden => {
                    Object.defineProperties(document, {
                        hidden: {configurable: true, get: () => hidden},
                        visibilityState: {configurable: true, get: () => hidden ? 'hidden' : 'visible'}
                    });
                    document.dispatchEvent(new Event('visibilitychange'));
                    await new Promise(resolve => setTimeout(resolve, 0));
                    return probes;
                }
            """, hidden)
            assert observed == [["/", "no-store"]] * count, observed
        browser.close()
        server.shutdown()


if __name__ == "__main__":
    check(Path(sys.argv[1]))
