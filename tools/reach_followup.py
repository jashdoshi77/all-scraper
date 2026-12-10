import gzip, re, subprocess, time, urllib.request, urllib.error
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/153.0.0.0 Safari/537.36"
def get(u):
    try:
        r = urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": UA, "Accept-Language": "en-IN,en;q=0.9"}), timeout=40)
        raw = r.read(); raw = gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw
        return r.status, raw.decode("utf-8", "replace")
    except urllib.error.HTTPError as e: return e.code, ""
    except Exception as e: return 0, str(e)
s, sm = get("https://www.swiggy.com/scenes/sitemap/sitemap-0.xml.gz")
urls = re.findall(r"<loc>(https://www\.swiggy\.com/scenes/[^<]+/\d+)</loc>", sm)
print(f"swiggy sitemap-0: HTTP {s}, {len(urls)} event urls")
for u in urls[:5]:
    s, t = get(u); print(f"swiggy event page HTTP {s} {len(t)} bytes has_data={'Party_Nightlife_Music' in t or '__NEXT_DATA__' in t or 'application/json' in t} {u[-60:]}"); time.sleep(2)
from playwright.sync_api import sync_playwright
chrome = subprocess.Popen(["google-chrome", "--remote-debugging-port=9231", "--user-data-dir=/tmp/bmsprof", "--no-first-run", "--no-sandbox", "--disable-dev-shm-usage", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
for _ in range(30):
    try: urllib.request.urlopen("http://localhost:9231/json/version", timeout=2); break
    except Exception: time.sleep(1)
with sync_playwright() as p:
    pg = p.chromium.connect_over_cdp("http://localhost:9231").contexts[0].pages[0]
    for i in range(4):
        for u in ["https://in.bookmyshow.com/explore/home/mumbai", "https://in.bookmyshow.com/explore/comedy-shows-mumbai", "https://in.bookmyshow.com/explore/plays-delhi-ncr", "https://in.bookmyshow.com/explore/home/bengaluru"]:
            try:
                r = pg.goto(u, wait_until="load", timeout=45000); pg.wait_for_timeout(3000)
                print(f"BMS round {i+1} HTTP {r.status} {pg.title()[:45]!r} {u[-34:]}")
            except Exception as e: print("BMS FAILED", str(e)[:80])
            pg.wait_for_timeout(2500)
chrome.terminate()
