import sys
from playwright.sync_api import sync_playwright
from automate_events import (
    collect_event_links, click_book_now, is_seated,
    select_first_date_and_proceed, get_ticket_categories,
    add_category_and_proceed,
)

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

with sync_playwright() as p:
    browser = p.chromium.connect_over_cdp("http://localhost:9222")
    context = browser.contexts[0]
    page = context.pages[0] if context.pages else context.new_page()

    links = collect_event_links(page, "https://in.bookmyshow.com/explore/navratri-mumbai", limit=30)
    print("Found", len(links), "navratri events")
    for l in links:
        print(" ", l)

    if not links:
        print("No links found, stopping.")
        browser.close()
        raise SystemExit

    event_url = links[0]
    print("\nTesting with:", event_url)

    ep = context.new_page()
    ep.goto(event_url, wait_until="load")
    ep.wait_for_timeout(2000)
    ep.screenshot(path="navratri_event_page.png")

    if not click_book_now(ep):
        print("No Book Now button found")
    else:
        ep.wait_for_timeout(2000)
        print("URL after Book Now:", ep.url)
        ep.screenshot(path="navratri_after_book.png")

        if is_seated(ep):
            print("SEATED (canvas) - not automatable this way")
        else:
            ep.screenshot(path="navratri_before_date.png")
            if select_first_date_and_proceed(ep):
                ep.screenshot(path="navratri_ticket_step.png")
                cats = get_ticket_categories(ep)
                print("Categories:", cats)
                if cats:
                    ok = add_category_and_proceed(ep, 0)
                    print(f"Reached order-summary for [{cats[0]}]:", ok)
                    ep.screenshot(path="navratri_order_summary.png", full_page=True)
                    print("Final URL:", ep.url)
            else:
                print("Could not select date/proceed")
                ep.screenshot(path="navratri_date_fail.png")
                print("URL at failure:", ep.url)

    browser.close()
