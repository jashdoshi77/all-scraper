"""
Quick test: attach Playwright to the already-running, already-logged-in
Chrome (started via launch_automation_chrome.ps1, remote debugging on
localhost:9222) and do one simple navigation, to see whether this approach
avoids Cloudflare's bot detection (unlike launching a fresh automated
browser, which got blocked immediately in earlier tests).
"""
from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.connect_over_cdp("http://localhost:9222")
    print("Connected. Contexts:", len(browser.contexts))

    context = browser.contexts[0]
    page = context.pages[0] if context.pages else context.new_page()

    print("Current URL before nav:", page.url)

    resp = page.goto("https://in.bookmyshow.com/explore/movies-mumbai", wait_until="load")
    print("Navigation status:", resp.status if resp else None)

    page.wait_for_timeout(3000)

    content = page.content()
    blocked = "challenge-platform" in content or "Just a moment" in content
    print("Cloudflare challenge detected in page:", blocked)

    title = page.title()
    print("Page title:", title)

    # Now check a real API call from within the page (same as the site's own JS would do)
    api_status = page.evaluate("""
        async () => {
            const r = await fetch('/api/explore/v1/discover/regions', { credentials: 'include' });
            return r.status;
        }
    """)
    print("API call status (regions):", api_status)

    synopsis_status = page.evaluate("""
        async () => {
            const r = await fetch('/api/movies/v1/synopsis/init/static?eventcode=ET00507738&channel=web&isdesktop=true&isRnROnly=false', { credentials: 'include' });
            return r.status;
        }
    """)
    print("API call status (synopsis):", synopsis_status)

    browser.close()
