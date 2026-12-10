"""Cloud test: can a real Chrome on a GitHub runner read BookMyShow's listing feed (/api/explore/v1/discover/...)?
Per attempt: open the city home page, click through to the listing (the feed call fires on that client-side navigation), then page the feed."""
import json, subprocess, time, urllib.request
from playwright.sync_api import sync_playwright
chrome = subprocess.Popen(["google-chrome", "--remote-debugging-port=9231", "--user-data-dir=/tmp/bmsprof", "--no-first-run", "--no-sandbox",
                           "--disable-dev-shm-usage", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
for _ in range(30):
    try: urllib.request.urlopen("http://localhost:9231/json/version", timeout=2); break
    except Exception: time.sleep(1)
CASES = [("mumbai", "plays"), ("delhi-ncr", "comedy-shows"), ("bengaluru", "music-shows"), ("mumbai", "club-gigs"), ("hyderabad", "plays")]
with sync_playwright() as p:
    pg = p.chromium.connect_over_cdp("http://localhost:9231").contexts[0].pages[0]
    ok = tot = 0
    for rnd in range(3):
        for city, cat in CASES:
            tot += 1
            seen = {}
            def on_req(r):
                if "/api/explore/v1/discover/" in r.url and "u" not in seen:
                    seen["u"] = r.url; seen["h"] = {k: v for k, v in r.headers.items() if k.lower() not in ("host", "content-length", "cookie", "connection")}
            pg.on("request", on_req)
            res = "home blocked"
            try:
                r = pg.goto(f"https://in.bookmyshow.com/explore/home/{city}", wait_until="load", timeout=45000); pg.wait_for_timeout(2000)
                t = pg.title()
                if "Cloudflare" in t or (r and r.status == 403):
                    res = f"home 403 ({t[:30]})"
                else:
                    try:
                        pg.locator(f"a[href*='explore/{cat}-{city}']").first.click(timeout=8000)
                    except Exception:
                        pg.goto(f"https://in.bookmyshow.com/explore/{cat}-{city}", wait_until="load", timeout=45000)
                    for _ in range(30):
                        if "u" in seen: break
                        pg.wait_for_timeout(500)
                    if "u" not in seen:
                        res = f"home ok, no feed call (title {pg.title()[:30]!r})"
                    else:
                        j = pg.evaluate("async ([u,h])=>{const r=await fetch(u,{credentials:'include',headers:h});return {s:r.status,b:(await r.text()).slice(0,200000)}}", [seen["u"], seen["h"]])
                        if j["s"] == 200:
                            ok += 1; res = f"FEED OK 200 ({len(j['b'])} chars read)"
                        else:
                            res = f"feed HTTP {j['s']}"
            except Exception as e:
                res = "error " + str(e)[:80]
            pg.remove_listener("request", on_req)
            print(f"round {rnd+1} {city:10s} {cat:13s} -> {res}", flush=True)
            time.sleep(4)
    print(f"\nRESULT: feed read OK {ok}/{tot}")
chrome.terminate()
