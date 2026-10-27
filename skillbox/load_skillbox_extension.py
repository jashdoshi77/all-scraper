"""Load the Skillbox Fee Logger extension into the running Skillbox Chrome (port 9224).
Needs Chrome started with --enable-unsafe-extension-debugging (launch_skillbox_chrome.ps1
does that). Skips loading if it is already there (reloading a running extension
freezes open pages). If this Chrome was started without the flag, load the
folder by hand: chrome://extensions -> Developer mode -> Load unpacked -> the extension folder next to this script."""
import os
import sys
import time

from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
EXT_DIR = os.path.join(HERE, "extension")

with sync_playwright() as p:
    browser = p.chromium.connect_over_cdp("http://localhost:9224")
    try:
        res = browser.new_browser_cdp_session().send("Extensions.loadUnpacked", {"path": EXT_DIR})
        print(f"extension loaded (id {res.get('id')})")
        time.sleep(2)
    except Exception as e:
        print(f"could not load the extension through the debug connection: {str(e)[:150]}")
        print("-> load it by hand: chrome://extensions -> Developer mode -> Load unpacked -> " + EXT_DIR)
        sys.exit(1)
