"""Can a GitHub Actions runner reach each platform's data? Read-only; prints one line per check."""
import gzip, json, subprocess, time, urllib.request, urllib.error
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"

def http(name, url, data=None, headers=None, show=None):
    h = {"User-Agent": UA, "Accept": "application/json", **(headers or {})}
    try:
        r = urllib.request.urlopen(urllib.request.Request(url, data=data, headers=h, method="POST" if data else "GET"), timeout=40)
        raw = r.read()
        if raw[:2] == b"\x1f\x8b": raw = gzip.decompress(raw)
        txt = raw.decode("utf-8", "replace")
        info = show(txt) if show else txt[:80]
        print(f"{name:14s} HTTP {r.status} | {info}")
        return txt
    except urllib.error.HTTPError as e:
        print(f"{name:14s} HTTP {e.code} BLOCKED/ERROR | {e.read()[:100]!r}")
    except Exception as e:
        print(f"{name:14s} FAILED | {str(e)[:120]}")

http("offlyn", "https://api.offlyn.club/api/experiences/unique-cities",
     headers={"x-app-version": "2.1.99", "Origin": "https://offlyn.life", "Referer": "https://offlyn.life/"},
     show=lambda t: f"{len(json.loads(t).get('data', json.loads(t)) if isinstance(json.loads(t), dict) else json.loads(t))} cities")
http("sortmyscene", "https://www.sortmyscene.com/events/all-v2?page=0", headers={"Referer": "https://www.sortmyscene.com/events"},
     show=lambda t: f"{len(json.loads(t).get('events') or [])} events on page 0")
http("skillbox", "https://www.skillboxes.com/servers/v3/api/event-new/get-event-new",
     data=json.dumps({"default_city": 5, "opcode": "search", "type": "fetchAll", "eventCityEnb": True, "page": 1}).encode(),
     headers={"Content-Type": "application/json", "Origin": "https://www.skillboxes.com", "Referer": "https://www.skillboxes.com/"},
     show=lambda t: f"{len(json.loads(t).get('items') or [])} events on page 1")
sm = http("swiggy sitemap", "https://www.swiggy.com/scenes/sitemap/sitemap.xml.gz", headers={"Accept": "*/*"}, show=lambda t: f"{len(t)} bytes")

# BMS + Swiggy event page need a real browser
from playwright.sync_api import sync_playwright
chrome = subprocess.Popen(["google-chrome", "--remote-debugging-port=9230", "--user-data-dir=/tmp/reachprof", "--no-first-run",
    "--no-sandbox", "--disable-dev-shm-usage", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
for _ in range(30):
    try: urllib.request.urlopen("http://localhost:9230/json/version", timeout=2); break
    except Exception: time.sleep(1)
with sync_playwright() as p:
    b = p.chromium.connect_over_cdp("http://localhost:9230"); pg = b.contexts[0].pages[0]
    for name, url in [("BMS home", "https://in.bookmyshow.com/explore/home/mumbai"),
                      ("BMS theatre", "https://in.bookmyshow.com/explore/plays-mumbai"),
                      ("BMS comedy", "https://in.bookmyshow.com/explore/comedy-shows-mumbai"),
                      ("swiggy scenes", "https://www.swiggy.com/scenes")]:
        try:
            r = pg.goto(url, wait_until="load", timeout=45000); pg.wait_for_timeout(4000)
            body = pg.evaluate("document.body.innerText.slice(0,150)").replace("\n", " ")
            n = pg.evaluate("document.querySelectorAll('a[href*=\"/events/\"],a[href*=\"/plays/\"],a[href*=\"scenes/\"]').length")
            blocked = any(w in (pg.title() + body).lower() for w in ("access denied", "just a moment", "blocked", "captcha", "forbidden"))
            print(f"{name:14s} HTTP {r.status if r else '?'} | title={pg.title()[:50]!r} links={n} {'BLOCKED' if blocked else ''}")
        except Exception as e:
            print(f"{name:14s} FAILED | {str(e)[:120]}")
chrome.terminate()
