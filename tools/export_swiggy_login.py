"""One-time: print the Swiggy login cookies from the logged-in Chrome (port 9223) as JSON on stdout:
   python tools/export_swiggy_login.py | gh secret set SWIGGY_AUTH -R <repo>"""
import json
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    ck = p.chromium.connect_over_cdp("http://localhost:9223").contexts[0].cookies("https://www.swiggy.com")
keep = [c for c in ck if c["name"] in ("_device_id", "_is_logged_in", "_session_tid", "_sid", "aws-waf-token", "tid", "token", "__SW", "x-web-checkout-flow")]
print(json.dumps(keep))
