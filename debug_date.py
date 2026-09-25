import sys
from playwright.sync_api import sync_playwright

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

with sync_playwright() as p:
    browser = p.chromium.connect_over_cdp("http://localhost:9222")
    context = browser.contexts[0]
    print("Tabs:")
    target = None
    for i, pg in enumerate(context.pages):
        print(f"  {i}: {pg.url}")
        if "date-time" in pg.url:
            target = pg

    if target is None:
        print("No date-time tab found")
        browser.close()
        raise SystemExit

    page = target
    matches = page.evaluate(
        """() => {
            const all = Array.from(document.querySelectorAll('div, button'));
            const found = all.filter(el => /^[A-Za-z]{3}\\s\\d{1,2}\\s[A-Za-z]{3}$/.test(el.textContent.trim()));
            return found.map(el => ({ text: el.textContent.trim(), tag: el.tagName, childCount: el.children.length }));
        }"""
    )
    print("Matches:", matches)
    browser.close()
