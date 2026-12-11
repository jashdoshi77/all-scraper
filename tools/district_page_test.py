"""Reachability test: can a plain headless browser on this machine load District's public listing + one event page?"""
import re, sys
from playwright.sync_api import sync_playwright
URLS = ["https://www.district.in/events/music-in-mumbai-book-tickets",
        "https://www.district.in/events/rolling-loud-india-2026-buy-tickets"]
with sync_playwright() as p:
    b = p.chromium.launch(headless=True)
    pg = b.new_context(locale="en-IN").new_page()
    for u in URLS:
        try:
            r = pg.goto(u, timeout=45000, wait_until="domcontentloaded"); pg.wait_for_timeout(4000)
            h = pg.content()
            print(u, "status", r.status if r else None, "len", len(h), "event-jsonld", '"@type":"Event"' in h or '"@type":"ItemList"' in h, flush=True)
        except Exception as e:
            print(u, "ERROR", str(e)[:150], flush=True)
    b.close()
