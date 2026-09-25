import sys
from playwright.sync_api import sync_playwright

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

EXT_ID = "ihldmnlggejkdneodnhfkokejcgpklph"

with sync_playwright() as p:
    browser = p.chromium.connect_over_cdp("http://localhost:9222")
    context = browser.contexts[0]
    page = context.new_page()
    page.goto(f"chrome-extension://{EXT_ID}/popup.html", wait_until="load")
    page.wait_for_timeout(500)
    text = page.evaluate("document.body.innerText")
    print(text)
    page.close()
    browser.close()
