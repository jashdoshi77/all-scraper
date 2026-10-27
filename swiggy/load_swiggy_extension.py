"""Load the Swiggy Fee Logger extension into the running Swiggy Chrome (port 9223).
Chrome ignores --load-extension in the normal build, so it is loaded through the
debug connection. Skips loading if it is already there (reloading a running
extension freezes open pages)."""
import os
import sys
import time

from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
EXT_DIR = os.path.join(HERE, "extension")
# Chrome derives an unpacked extension's id from its folder path (sha256 of the UTF-16 path -> a-p)
import hashlib
EXT_ID = "".join(chr(ord("a") + int(c, 16)) for c in hashlib.sha256(os.path.abspath(EXT_DIR).encode("utf-16-le")).hexdigest()[:32])

with sync_playwright() as p:
    browser = p.chromium.connect_over_cdp("http://localhost:9223")
    ctx = browser.contexts[0]
    probe = ctx.new_page()
    try:
        probe.goto(f"chrome-extension://{EXT_ID}/popup.html", wait_until="load", timeout=4000)
        print(f"extension already loaded (id {EXT_ID})")
    except Exception:
        probe.close()
        probe = None
        res = browser.new_browser_cdp_session().send("Extensions.loadUnpacked", {"path": EXT_DIR})
        print(f"extension loaded (id {res.get('id')})")
        time.sleep(2)
    if probe is not None:
        probe.close()
