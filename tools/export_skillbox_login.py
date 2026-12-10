"""One-time: read the Skillbox login (a Bearer token) from the logged-in Chrome (port 9224) and print it as JSON on stdout:
   python tools/export_skillbox_login.py | gh secret set SKILLBOX_AUTH -R <repo>"""
import json, sys
from playwright.sync_api import sync_playwright
got = {}
with sync_playwright() as p:
    pg = p.chromium.connect_over_cdp("http://localhost:9224").contexts[0].pages[0]
    pg.on("request", lambda q: got.setdefault("a", q.headers.get("authorization")) if "/servers/" in q.url and q.headers.get("authorization") else None)
    pg.goto("https://www.skillboxes.com/events", wait_until="domcontentloaded"); pg.wait_for_timeout(5000)
    pg.goto("https://www.skillboxes.com/", wait_until="domcontentloaded"); pg.wait_for_timeout(1500)
    # the site keeps its login in localStorage ("ng-*"): needed by the seat-map pass, which drives a real browser
    ls = pg.evaluate("Object.fromEntries(Object.keys(localStorage).filter(k=>k.startsWith('ng-currentUser')||k.startsWith('ng-login')||k==='sb_device_id').map(k=>[k,localStorage.getItem(k)]))")
if not got.get("a"):
    sys.exit("no authorization header seen - is Skillbox logged in?")
print(json.dumps({"token": got["a"], "ls": ls}))
