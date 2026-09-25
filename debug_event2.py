import sys
from playwright.sync_api import sync_playwright
from automate_events import click_book_now, is_seated

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

URL = "https://in.bookmyshow.com/activities/epitome-live-presents-the-white-garba/ET00514067"

with sync_playwright() as p:
    browser = p.chromium.connect_over_cdp("http://localhost:9222")
    context = browser.contexts[0]
    page = context.new_page()
    page.goto(URL, wait_until="load")
    page.wait_for_timeout(2000)

    if click_book_now(page):
        page.wait_for_timeout(2500)
        print("URL after Book Now:", page.url)
        print("Seated:", is_seated(page))
        page.screenshot(path="debug_event2.png")
        text = page.evaluate("document.body.innerText.slice(0, 800)")
        print(text)
    else:
        print("No book now button")

    browser.close()
