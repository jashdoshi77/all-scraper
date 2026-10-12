"""Passive recorder for the Swiggy Chrome (port 9223): logs every tab that opens or
closes, and when the browser connection drops, with timestamps, to
swiggy_browser_events.log. Only observes; never opens, closes or clicks anything.
Run it alongside the scraper to find out what closes the browser if it ever does."""
import os
import time
from datetime import datetime

from playwright.sync_api import sync_playwright

LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "swiggy_browser_events.log")


def log(msg):
    line = f"{datetime.now().strftime('%H:%M:%S')}  {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


with sync_playwright() as p:
    browser = p.chromium.connect_over_cdp("http://localhost:9223")
    state = {"alive": True}
    browser.on("disconnected", lambda *_: (log("*** BROWSER DISCONNECTED / CLOSED ***"), state.update(alive=False)))
    ctx = browser.contexts[0]

    def watch(page):
        url = page.url
        log(f"tab opened: {url[:100]}")
        page.on("close", lambda *_: log(f"tab closed: {page.url[:100]}"))
        page.on("crash", lambda *_: log(f"TAB CRASHED: {page.url[:100]}"))
        page.on("popup", lambda pop: log(f"popup from {page.url[:60]} -> {pop.url[:60]}"))

    for pg in ctx.pages:
        log(f"existing tab: {pg.url[:100]}")
        pg.on("close", lambda *_, pg=pg: log(f"tab closed: {pg.url[:100]}"))
    ctx.on("page", watch)
    log("watching the Swiggy browser...")
    while state["alive"]:
        try:
            browser.contexts[0].pages  # keep the connection serviced
        except Exception:
            break
        time.sleep(1)
        # also notice a silent port death
        try:
            ctx.pages
        except Exception:
            log("*** lost the browser connection ***")
            break
    log("watcher exiting")
