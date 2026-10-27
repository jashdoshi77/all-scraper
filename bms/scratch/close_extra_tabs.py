from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.connect_over_cdp("http://localhost:9222")
    context = browser.contexts[0]
    pages = context.pages
    print("Closing", len(pages) - 1, "extra tabs")
    for pg in pages[1:]:
        try:
            pg.close()
        except Exception:
            pass
    browser.close()
