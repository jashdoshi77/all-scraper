"""BookMyShow daily job (runs on the laptop, NOT on GitHub Actions: Cloudflare refuses GitHub's servers and automation browsers).

Uses the user's own Google Chrome (hidden, own profile, debug port 9222, started by bms/launch_bms_chrome.sh) - the same browser a person
would use. It only READS public pages:
  1. listing feeds: for every city, the all-events feed plus the category feeds (the page's own /api/explore/v1/discover call, paged);
  2. the event page of every event not yet final in bms/bms_master.csv: its schema.org data gives dates, venue, address, coordinates,
     language, age limit, image, lowest/highest price and the price of every ticket tier.
No fee is measured (nothing is added to a cart). One row per event; the master only grows (scrape_date = first day added).
If Cloudflare shows a challenge / 403 the run stops, keeps what it has and changes nothing else (no workaround is attempted)."""
import fcntl
import json
import os
import re
import signal
import sys
import time
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "daily"))
import master  # noqa: E402

MASTER = os.path.join(ROOT, "bms", "bms_master.csv")
CDP = os.environ.get("BMS_CDP", "http://localhost:9222")
HOURS = float(os.environ.get("BMS_HOURS", "5.5"))
CITY_LIMIT = int(os.environ.get("BMS_CITIES", "0"))        # test only
EVENT_LIMIT = int(os.environ.get("BMS_EVENTS", "0"))       # test only
# BMS region slug per city (the 26 cities the project tracks; more can be added)
CITIES = ["mumbai", "national-capital-region-ncr", "bengaluru", "hyderabad", "pune", "chennai", "kolkata", "ahmedabad", "goa", "jaipur",
          "chandigarh", "vadodara", "surat", "indore", "lucknow", "kanpur", "ludhiana", "kochi", "dehradun", "nagpur", "coimbatore",
          "bhubaneswar", "guwahati", "raipur", "nashik", "udaipur"]
SHARD_K, SHARD_N = (int(x) for x in os.environ.get("BMS_SHARD", "0/1").split("/"))   # several workers may split the event pages
FEEDS = ["events", "music-shows", "comedy-shows", "plays", "workshops", "activities", "kids", "exhibitions", "sports", "meetups"]
COLS = ["scrape_date", "event_code", "event_name", "city", "city_region", "venue", "address", "latitude", "longitude", "listing_category", "listing_genre",
        "language", "age_limit", "start_date", "end_date", "door_time", "duration", "price_from_listing", "price_min", "price_max", "tier_count",
        "tiers", "availability", "event_url", "image_url", "description", "listed_in", "fetch_status", "event_state"]
FINAL = {"ok"}


class Blocked(Exception):
    pass


def check(pg):
    t = pg.title() or ""
    if "Cloudflare" in t or "Attention Required" in t or "Just a moment" in t:
        raise Blocked(t)


def text_of(card):
    out = []
    for blk in card.get("text") or []:
        for c in blk.get("components") or []:
            if c.get("text"):
                out.append(str(c["text"]).strip())
    return out


def cards_of(d):
    for x in d.get("listings") or []:
        if isinstance(x, dict):
            for c in x.get("cards") or []:
                if c.get("ctaUrl"):
                    yield c


def run_feed(pg, city, feed, deadline):
    """All cards of one listing feed (paged). Returns {event_url: card}. Missing feed (category not offered in the city) -> {}."""
    box = {}

    def on(r):
        if "/api/explore/v1/discover/" in r.url and "r" not in box:
            box["r"] = r
    pg.on("request", on)
    try:
        pg.goto(f"https://in.bookmyshow.com/explore/{feed}-{city}", wait_until="load", timeout=45000)
        check(pg)
        for _ in range(10):
            if "r" in box:
                break
            pg.mouse.wheel(0, 2500)
            pg.wait_for_timeout(1200)
    finally:
        pg.remove_listener("request", on)
    r = box.get("r")
    if not r:
        return {}
    hdr = {k: v for k, v in r.headers.items() if k.lower() not in ("host", "content-length", "cookie", "connection")}
    url, out = r.url, {}
    for page_no in range(120):
        if time.time() > deadline:
            break
        j = None
        for attempt in range(3):                                   # a dropped connection must not end the run
            try:
                j = pg.evaluate("async ([u,h])=>{const c=new AbortController();setTimeout(()=>c.abort(),40000);const r=await fetch(u,{credentials:'include',headers:h,signal:c.signal});return {s:r.status,b:await r.text()}}", [url, hdr])
                break
            except Exception as e:
                print(f"    feed call failed ({str(e)[:60]}), retry {attempt + 1}", flush=True)
                time.sleep(5 + attempt * 5)
        if j is None:
            break
        if j["s"] == 403:
            raise Blocked("feed 403")
        if j["s"] != 200:
            break
        d = json.loads(j["b"])
        new = 0
        for c in cards_of(d):
            if c["ctaUrl"] not in out:
                out[c["ctaUrl"]] = c
                new += 1
        if not d.get("scrollId") or (new == 0 and page_no > 0):
            break
        url = re.sub(r"scrollId=[^&]*", "scrollId=" + str(d["scrollId"]), url)
        url = re.sub(r"pageId=\d+", "pageId=" + str(d.get("pageId", page_no + 2)), url)
        time.sleep(1.2)
    return out


def listing_row(url, card, city, feed):
    t = text_of(card)
    an = card.get("analytics") or {}
    price = next((x for x in t if "₹" in x or "Free" in x), "")
    venue = next((x for x in t[1:3] if ":" in x), t[1] if len(t) > 1 else "")
    return {"event_url": url, "event_code": (an.get("event_code") or url.rsplit("/", 1)[-1]).upper(), "event_name": (t[0] if t else an.get("title", "")).strip(),
            "venue": venue.split(":")[0].strip(), "city": (venue.split(":")[1].strip() if ":" in venue else ""), "listing_category": an.get("category", ""),
            "listing_genre": an.get("genre", ""), "language": an.get("language", ""), "price_from_listing": price,
            "image_url": (card.get("image") or {}).get("url", ""), "listed_in": f"{feed}-{city}", "city_region": city}


HOME_URL = "https://in.bookmyshow.com/explore/events-mumbai"
SKIP_TYPES = {"BreadcrumbList", "ViewAction", "WebSite", "Organization", "FAQPage", "ItemList", "ImageObject"}


def parse_page(html):
    """The event's (or open-ended activity's) schema.org data -> fields, or None."""
    ld = None
    for m in re.finditer(r'<script type="application/ld\+json">(.*?)</script>', html, re.S):
        try:
            j = json.loads(m.group(1))
        except ValueError:
            continue
        for x in (j if isinstance(j, list) else [j]):
            if isinstance(x, dict) and x.get("@type") not in SKIP_TYPES and ("startDate" in x or "offers" in x or "address" in x or "geo" in x):
                ld = x
                break
        if ld:
            break
    if not ld:
        return None
    off = ld.get("offers") or {}
    if isinstance(off, list):
        off = off[0] if off else {}
    if not isinstance(off, dict):
        off = {}
    loc = ld.get("location") or {}
    if isinstance(loc, list):
        loc = loc[0] if loc else {}
    if not isinstance(loc, dict) or not loc:
        loc = ld                                                  # activities keep address / geo on the item itself
    addr = loc.get("address") or ld.get("address") or {}
    if not isinstance(addr, dict):
        addr = {"streetAddress": str(addr)}
    geo = loc.get("geo") or ld.get("geo") or {}
    tiers = []
    for o in (off.get("offers") or []):
        if isinstance(o, dict):
            tiers.append(f"{o.get('name', 'ticket')}: {o.get('price', '')}")
    img = ld.get("image")
    img = img[0] if isinstance(img, list) and img else (img or "")
    lang = ld.get("inLanguage") or ld.get("availableLanguage")
    lang = ", ".join(lang) if isinstance(lang, list) else (lang or "")
    door = ld.get("doorTime", "")
    oh = ld.get("openingHoursSpecification")
    if not door and isinstance(oh, list) and oh and isinstance(oh[0], dict):
        door = f"open {oh[0].get('opens', '')}-{oh[0].get('closes', '')} daily"
    place = loc.get("name", "") if loc is not ld else ""
    return {"event_name": ld.get("name", ""), "city": addr.get("addressLocality", ""), "venue": place, "address": addr.get("streetAddress", ""),
            "latitude": geo.get("latitude", ""), "longitude": geo.get("longitude", ""), "language": lang, "age_limit": ld.get("typicalAgeRange", ""),
            "start_date": ld.get("startDate", ""), "end_date": ld.get("endDate", ""), "door_time": door, "duration": ld.get("duration", ""),
            "price_min": off.get("lowPrice", off.get("price", "")), "price_max": off.get("highPrice", off.get("price", "")), "tier_count": off.get("offerCount", ""),
            "tiers": " | ".join(tiers), "availability": str(off.get("availability", "")).rsplit("/", 1)[-1], "image_url": img,
            "description": re.sub(r"\s+", " ", ld.get("description", ""))[:500]}


def bg_page(ctx):
    """Open a tab IN THE BACKGROUND (Chrome's own background flag), so the user's screen focus is never taken.
    (Playwright's new_page() activates the new tab and brings Chrome to the front, which is why it is not used.)"""
    before = list(ctx.pages)
    cdp = ctx.browser.new_browser_cdp_session()
    tid = cdp.send("Target.createTarget", {"url": "about:blank", "background": True})["targetId"]
    for _ in range(40):
        for t in ctx.pages:
            if t not in before and not t.is_closed():
                try:
                    if ctx.new_cdp_session(t).send("Target.getTargetInfo")["targetInfo"]["targetId"] == tid:
                        t.set_default_timeout(45000)
                        return t
                except Exception:
                    pass
        time.sleep(0.25)
    raise RuntimeError("background tab did not appear")


class master_lock:
    """Exclusive lock so parallel workers never rewrite the master CSV at the same time."""
    def __enter__(self):
        self.f = open(MASTER + ".lock", "w")
        fcntl.flock(self.f, fcntl.LOCK_EX)

    def __exit__(self, *a):
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()


def live(ctx, pg):
    """The worker's tab. Tabs are REUSED (navigating an existing tab never takes the user's focus; opening a new one does).
    Worker k uses the k-th existing tab; a new tab is only opened when none is left."""
    try:
        if pg is not None and not pg.is_closed():
            return pg
    except Exception:
        pass
    tabs = [t for t in ctx.pages if not t.is_closed()]
    t = tabs[SHARD_K % len(tabs)] if tabs else ctx.new_page()
    t.set_default_timeout(45000)
    return t


def over(row, today):
    v = (row.get("end_date") or row.get("start_date") or "")[:10]
    return bool(v) and v < today


def _alarm(signum, frame):
    raise TimeoutError("event took too long")


def main():
    signal.signal(signal.SIGALRM, _alarm)
    t0 = time.time()
    today = master.today()
    deadline = t0 + HOURS * 3600
    from playwright.sync_api import sync_playwright
    old = master.read(MASTER)
    done = master.done_keys(old, "event_url", lambda r: r.get("fetch_status") in FINAL)
    found = {}
    blocked = None
    rows, past, bad, flushed = [], 0, 0, 0
    todo_done_marker = []
    cache = os.path.join(ROOT, "bms", f".listing_{today}.json")
    cities_done = []
    if os.path.exists(cache) and not CITY_LIMIT:
        c = json.load(open(cache))
        found, cities_done = c.get("found", {}), c.get("done", [])
        print(f"listing cache of today reused: {len(found)} events, {len(cities_done)} cities already listed", flush=True)
    with sync_playwright() as p:
        ctx = p.chromium.connect_over_cdp(CDP).contexts[0]
        pg = live(ctx, None)
        pg.set_default_timeout(45000)
        try:
            cities = [c for c in (CITIES[:CITY_LIMIT] if CITY_LIMIT else CITIES) if c not in cities_done]
            for ci, city in enumerate(cities, 1):
                before = len(found)
                listing_ok = True
                for feed in FEEDS:
                    if time.time() > deadline:
                        break
                    got_cards = None
                    for attempt in range(2):
                        try:
                            pg = live(ctx, pg)
                            got_cards = run_feed(pg, city, feed, deadline)
                            break
                        except Blocked:
                            raise
                        except Exception as e:
                            print(f"    feed {feed}-{city} failed ({str(e)[:70]}), attempt {attempt + 1}", flush=True)
                            time.sleep(5)
                    if got_cards is None:
                        print(f"    feed {feed}-{city} skipped today", flush=True)
                        got_cards = {}
                        listing_ok = False
                    for url, card in got_cards.items():
                        if url not in found:
                            found[url] = listing_row(url, card, city, feed)
                    time.sleep(1.5)
                print(f"[city {ci}/{len(cities)}] {city}: +{len(found) - before} events (total {len(found)})", flush=True)
                if not CITY_LIMIT and listing_ok and time.time() <= deadline:
                    cities_done.append(city)
                    json.dump({"done": cities_done, "found": found}, open(cache, "w"))
            todo = [u for u in found if u not in done]
            todo_done_marker.extend(todo)
            if SHARD_N > 1:
                todo = [u for i, u in enumerate(todo) if i % SHARD_N == SHARD_K]
            if EVENT_LIMIT:
                todo = todo[:EVENT_LIMIT]
            print(f"BMS listings: {len(found)} events | already final in master: {len(found) - len([u for u in found if u not in done])} | event pages to read: {len(todo)}", flush=True)
            for i, url in enumerate(todo, 1):
                if time.time() > deadline:
                    print("time budget reached; the rest continues tomorrow")
                    break
                row = dict(found[url])
                got = None
                pg = live(ctx, pg)
                signal.alarm(150)                                    # one event may never take longer than this (a hung tab is replaced)
                try:
                    if not pg.url.startswith("https://in.bookmyshow.com"):    # page reads only work from a BookMyShow page (same site)
                        pg.goto(HOME_URL, wait_until="domcontentloaded", timeout=45000)
                        check(pg)
                    j = pg.evaluate("async (u)=>{const c=new AbortController();setTimeout(()=>c.abort(),40000);const r=await fetch(u,{credentials:'include',signal:c.signal});return {s:r.status,b:await r.text()}}", url)
                    if j["s"] == 403 or "Just a moment" in j["b"][:3000] or "Attention Required" in j["b"][:3000]:
                        raise Blocked("event page 403")
                    got = parse_page(j["b"])
                    why = f"HTTP {j['s']}"
                    if got is None:                                   # not in the raw page: open it for real and wait for it to render
                        pg.goto(url, wait_until="domcontentloaded", timeout=45000)
                        check(pg)
                        for _ in range(16):                           # the data block usually appears within ~1-2 s of rendering
                            pg.wait_for_timeout(500)
                            got = parse_page(pg.content())
                            if got:
                                break
                    if got is None:                                   # slower second try: reload and wait longer
                        pg.goto(url, wait_until="domcontentloaded", timeout=60000)
                        check(pg)
                        for _ in range(10):
                            pg.wait_for_timeout(1500)
                            got = parse_page(pg.content())
                            if got:
                                break
                    if got is None:
                        body = re.sub(r"\s+", " ", pg.inner_text("body"))[:160]
                        why = f"title={pg.title()[:60]!r} body={body!r}"
                        print(f"  PLACEHOLDER [w{SHARD_K + 1}]", url, why, flush=True)
                        row["fetch_status"] = "no event data on page"
                        row["description"] = why[:200]
                except Blocked:
                    raise
                except Exception as e:
                    row["fetch_status"] = "page error: " + (str(e) or type(e).__name__)[:60]
                    try:
                        pg.goto(HOME_URL, wait_until="domcontentloaded", timeout=30000)   # reset a hung tab in place (no new tab, no focus change)
                    except Exception:
                        pg = live(ctx, None)
                    time.sleep(3)
                finally:
                    signal.alarm(0)
                if got:
                    row.update({k: v for k, v in got.items() if v not in ("", None) or k not in row})
                    if row.get("price_min") in ("", None):
                        nums = [float(x.replace(",", "")) for x in re.findall(r"\d[\d,]*", row.get("price_from_listing", ""))]
                        if nums:
                            row["price_min"] = row["price_max"] = nums[0]
                        elif "free" in row.get("price_from_listing", "").lower():
                            row["price_min"] = row["price_max"] = 0
                    row["fetch_status"] = "ok"
                    row["event_state"] = "ended" if over(row, today) else "live"      # ended events are kept, never dropped
                    past += row["event_state"] == "ended"
                else:
                    if not row.get("fetch_status"):
                        row["fetch_status"] = "no event data on page"
                    bad += 1                                          # every event that could not be read counts here
                rows.append(row)
                if len(rows) - flushed >= 100:                     # save as we go: a crash or a stop loses nothing
                    with master_lock():
                        master.merge(MASTER, COLS, rows[flushed:], "event_url", lambda r: r.get("fetch_status") in FINAL)
                    flushed = len(rows)
                if i % 50 == 0:
                    print(f"  [w{SHARD_K + 1}] [{i}/{len(todo)}] {len(rows)} kept, {past} already over, {bad} placeholders", flush=True)
                time.sleep(0.4)
        except Blocked as e:
            blocked = str(e)
            print(f"BookMyShow showed a block page ({e}); stopping, keeping what was read so far.")
    # events found in listings but not read yet (time budget / block) are not stored, so tomorrow reads them
    with master_lock():
        a, n, rt, sk = master.merge(MASTER, COLS, rows[flushed:], "event_url", lambda r: r.get("fetch_status") in FINAL)
        allrows = master.read(MASTER)
        fixed = 0
        for r in allrows:
            if r.get("fetch_status") == "ok" and not r.get("event_state"):
                r["event_state"] = "ended" if over(r, today) else "live"
                fixed += 1
        if fixed:
            master.write(MASTER, COLS, allrows)
        total = len(allrows)
    if len(todo_done_marker) and bad > max(20, 0.15 * len(todo_done_marker)):
        print(f"[ALERT] worker {SHARD_K + 1}: {bad} of {len(todo_done_marker)} events could NOT be read - the data for them is incomplete", flush=True)
    print(f"[worker {SHARD_K + 1}/{SHARD_N}] master updated: +{a} rows ({n} new, {rt} retried) | now {total} rows | took {time.time() - t0:.0f}s")
    return 2 if blocked else 0


if __name__ == "__main__":
    sys.exit(main())
