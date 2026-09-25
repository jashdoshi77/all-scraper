"""
Check if the seat map is canvas-based, and also re-check current page state
(maybe it navigated/changed).
"""
from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.connect_over_cdp("http://localhost:9222")
    context = browser.contexts[0]
    page = context.pages[0] if context.pages else context.new_page()

    print("Current URL:", page.url)
    print("Canvas count:", page.evaluate("document.querySelectorAll('canvas').length"))
    print("Iframe count:", page.evaluate("document.querySelectorAll('iframe').length"))
    print("Body text sample:", page.evaluate("document.body.innerText.slice(0, 500)"))

    page.screenshot(path="current_state.png")
    browser.close()
