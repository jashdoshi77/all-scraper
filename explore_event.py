"""
Retry clicking Proceed with a longer wait, check current state.
"""
from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.connect_over_cdp("http://localhost:9222")
    context = browser.contexts[0]
    page = context.pages[0] if context.pages else context.new_page()

    print("Current URL:", page.url)
    page.screenshot(path="event_current.png")

    proceed = page.locator("button:has-text('Proceed'), div:has-text('Proceed')").last
    proceed.click()
    page.wait_for_timeout(4000)
    print("URL after proceed:", page.url)
    page.screenshot(path="event_review_step2.png")
    print("Canvas count:", page.evaluate("document.querySelectorAll('canvas').length"))

    browser.close()
