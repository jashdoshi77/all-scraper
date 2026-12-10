"""Does Cloudflare let a GitHub Actions runner reach thumpN? Prints what it sees; changes nothing."""
import json, subprocess, sys, time, urllib.request
from playwright.sync_api import sync_playwright

try:
    ip = urllib.request.urlopen("https://api.ipify.org", timeout=15).read().decode()
except Exception as e:
    ip = f"? ({e})"
print("runner IP:", ip)

# real Chrome started like a normal browser, then driven over the debug port (same method as the Mac scraper)
chrome = subprocess.Popen(["google-chrome", "--remote-debugging-port=9227", "--user-data-dir=/tmp/cfprof", "--no-first-run",
                           "--no-default-browser-check", "--no-sandbox", "--disable-dev-shm-usage", "about:blank"],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
for _ in range(30):
    try:
        urllib.request.urlopen("http://localhost:9227/json/version", timeout=2); break
    except Exception:
        time.sleep(1)
with sync_playwright() as p:
    b = p.chromium.connect_over_cdp("http://localhost:9227")
    pg = b.contexts[0].pages[0] if b.contexts[0].pages else b.contexts[0].new_page()
    pg.goto("https://thumpn.com/events", wait_until="domcontentloaded", timeout=60000)
    for i in range(40):
        t = pg.evaluate("document.body ? document.body.innerText.slice(0,200) : ''")
        if "verifying" not in t.lower() and "just a moment" not in pg.title().lower() and len(t) > 20:
            break
        pg.wait_for_timeout(1000)
    print("page title:", pg.title(), "| waited", i + 1, "s")
    r = pg.evaluate("async()=>{const r=await fetch('/api/landing-page-events',{headers:{Accept:'application/json'}});return {s:r.status,t:(await r.text()).slice(0,120)}}")
    print("landing API:", r)
    r2 = pg.evaluate("async()=>{const r=await fetch('/api/search?q=a&limit=20');return {s:r.status,t:(await r.text()).slice(0,80)}}")
    print("search API:", r2)
    pg.screenshot(path="cf_test.png")
    ok = r["s"] == 200
    print("RESULT:", "PASS - Cloudflare lets this runner through" if ok else "BLOCKED by Cloudflare")
chrome.terminate()
sys.exit(0 if ok else 1)
