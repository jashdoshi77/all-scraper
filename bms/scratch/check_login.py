from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.connect_over_cdp("http://localhost:9222")
    context = browser.contexts[0]
    print("Number of open tabs:", len(context.pages))
    for i, pg in enumerate(context.pages):
        print(f"  tab {i}: {pg.url}")

    # Check the currently active/frontmost-ish page without navigating
    page = context.pages[0]
    page.screenshot(path="raw_current_state.png")
    print("Cookies for bookmyshow.com:")
    for c in context.cookies("https://in.bookmyshow.com"):
        if "sess" in c["name"].lower() or "auth" in c["name"].lower() or "token" in c["name"].lower() or "user" in c["name"].lower():
            print(" ", c["name"], "=", c["value"][:30])
    browser.close()
