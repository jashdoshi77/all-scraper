"""District daily job (runs on a laptop, NOT on GitHub Actions: District's WAF refuses GitHub's servers but serves ordinary requests
from a normal connection).

Source = District's own public pages, read with plain HTTP (no browser):
  * the public events sitemap lists every event page;
  * each event page carries schema.org Event data (name, dates, venue, address, coordinates, image, price range, availability) and
    the page's embedded event object (ticket price config, live / sale flags, number of shows).
Every upcoming or ongoing event gets one row in district/district_master.csv (grows only; scrape_date = first day added).
The public page has the price RANGE only, not per-tier prices or the convenience fee (those need checkout / District's own data).
If the site answers 403 the run stops cleanly and changes nothing (no workaround is attempted)."""
import json
import os
import re
import subprocess
import sys
import time
from datetime import date, datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "daily"))
import master  # noqa: E402

MASTER = os.path.join(ROOT, "district", "district_master.csv")                 # live Events + Comedy (what the app lists as events)
ACTIVITIES = os.path.join(ROOT, "district", "district_activities.csv")         # activities / attractions / workshops pages, kept apart
IN_SCOPE = {"event", "comedy"}
SITEMAP = "https://cdn.district.in/sitemap/event-detail-pages.xml"
COLS = ["scrape_date", "event_id", "event_name", "city", "venue", "address", "latitude", "longitude", "category", "start_date", "end_date",
        "price_min", "price_max", "price_type", "availability", "is_live", "sale_valid", "available_shows", "event_url", "image_url",
        "description", "organiser", "language", "duration", "age_limit", "show_count", "first_show", "last_show",
        "tier_count", "tiers", "convenience_fee_pct", "gst_pct", "tiers_read", "tab_type", "is_searchable", "event_state", "fetch_status"]
FINAL_OK = lambda r: r.get("fetch_status") == "ok" and r.get("tiers_read") == "yes"
WORKERS = int(os.environ.get("DISTRICT_WORKERS", "2"))
PAUSE = float(os.environ.get("DISTRICT_PAUSE", "0.4"))   # seconds each worker waits between pages (be gentle with the site)
ENDED = os.path.join(ROOT, "district", ".ended.json")    # local cache of pages already read and found over (not re-read daily)
# robots.txt (Disallow: /*test*, */sandbox-event*, /waterland/): pages matching these are not fetched
ROBOTS_SKIP = re.compile(r"test|sandbox-event|waterland", re.I)
HOURS = float(os.environ.get("DISTRICT_HOURS", "2"))
LIMIT = int(os.environ.get("DISTRICT_LIMIT", "0"))      # test only


class Blocked(Exception):
    pass


_pause_until = 0.0


def get(url, timeout=40):
    """-> (status, text) using curl (follows redirects). Retries on network errors / 5xx. A 403 means the site is rate-limiting us:
    every worker waits (5, then 10, then 20 minutes) and tries again with no change to the request; still 403 -> Blocked (run stops)."""
    global _pause_until
    code, blocks = 0, 0
    attempt = 0
    while attempt < 3:
        wait = _pause_until - time.time()
        if wait > 0:
            time.sleep(wait)
        time.sleep(PAUSE)
        p = subprocess.run(["curl", "-s", "-L", "--compressed", "-m", str(timeout), "-w", "\n%{http_code}", url], capture_output=True)
        out = p.stdout.decode("utf-8", "replace")
        body, _, code = out.rpartition("\n")
        code = int(code) if code.isdigit() else 0
        if code == 403:
            blocks += 1
            if blocks > 3:
                raise Blocked(url)
            _pause_until = time.time() + 300 * 2 ** (blocks - 1)
            print(f"  [403] site is rate-limiting; every worker pauses {int(_pause_until - time.time())}s then continues", flush=True)
            continue
        if code == 200:
            return code, body
        if code in (404, 410):
            return code, ""
        attempt += 1
        time.sleep(2 + attempt * 3)
    return code, ""


def slug_date(url):
    m = re.search(r"-([a-z]{3})(\d{1,2})-(20\d\d)-buy-tickets$", url)
    if not m:
        return None
    try:
        return datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", "%b %d %Y").date()
    except ValueError:
        return None


def sitemap_urls():
    code, xml = get(SITEMAP, 120)
    urls = re.findall(r"<loc>([^<]+)</loc>", xml)
    if code != 200 or len(urls) < 500:
        raise Blocked(f"sitemap gave {code}, {len(urls)} urls")
    extra = os.environ.get("DISTRICT_EXTRA")           # optional file of additional event page URLs (one per line)
    if extra and os.path.exists(extra):
        urls += [l.strip() for l in open(extra) if l.strip() and l.strip() not in set(urls)]
    return urls


def discover(known):
    """Event pages linked from District's public city / weekend / genre listing pages but missing from the sitemap."""
    pages = []
    for m in ("event-upcoming-city-pages", "event-weekend-city-pages", "event-genre-city-pages"):
        code, xml = get(f"https://cdn.district.in/sitemap/{m}.xml", 120)
        pages += re.findall(r"<loc>([^<]+)</loc>", xml)
    def links(p):
        code, h = get(p)
        h = h.replace("\\u002F", "/").replace("\\/", "/").replace('\\"', '"')
        return set("https://www.district.in/events/" + x for x in re.findall(r"/events/([a-z0-9\-]+-buy-tickets)", h))
    found = set()
    for i, p, l in master.parallel(pages, links, WORKERS, time.time() + 3600):
        found |= (l if isinstance(l, set) else set())
    return sorted(u for u in found if u not in known)


def parse(url, html):
    """One row for an event page, or None if the page has no Event data."""
    ld = None
    for m in re.finditer(r'<script type="application/ld\+json">(.*?)</script>', html, re.S):
        try:
            j = json.loads(m.group(1))
        except ValueError:
            continue
        if isinstance(j, dict) and j.get("@type") == "Event":
            ld = j
            break
    if not ld:
        return None
    s = html.replace('\\"', '"').replace("\\\\", "\\")
    cfg = re.search(r'"ticket_price_config":\{"min_price":(\d+(?:\.\d+)?),"max_price":(\d+(?:\.\d+)?)[^}]*?"ticket_price_type":"([A-Z_]+)"', s)
    off = ld.get("offers") or {}
    if isinstance(off, list):
        off = off[0] if off else {}
    loc = ld.get("location") or {}
    if isinstance(loc, list):
        loc = loc[0] if loc and isinstance(loc[0], dict) else {}
    if not isinstance(loc, dict):
        loc = {"name": str(loc)}
    addr = loc.get("address") or {}
    if not isinstance(addr, dict):
        addr = {"streetAddress": str(addr)}
    geo = loc.get("geo") or {}
    if not isinstance(off, dict):
        off = {}
    shows = re.search(r'"available_shows":(\d+)', s)
    live = re.search(r'"isLive":(true|false)', s)
    sale = re.search(r'"isSaleValid":(true|false)', s)
    city = addr.get("addressLocality", "")
    if not city:
        m = re.search(r'"city_name":"([^"]+)"', s) or re.search(r'"city":"([^"]+)"', s)
        city = m.group(1) if m else ""
    tiers, fees, gsts, seen = [], set(), set(), set()
    for m in re.finditer(r'\{(?:"__v":\d+,)?"_id":"[^"]+",(?:"id":"[^"]+",)?(?:"name":"([^"]*)",)?"price":(\d+(?:\.\d+)?),(.*?)"convenience_fee_percentage":([\d.]+)', s):
        seg = m.group(3)
        if len(seg) > 60000:
            continue
        name, price, fee = m.group(1) or "", m.group(2), m.group(4)
        gst = re.search(r'"gst":\[(.*?)\]', s[m.end():m.end() + 400])
        gp = sum(float(x) for x in re.findall(r'"percent":([\d.]+)', gst.group(1))) if gst else 0
        avail = re.search(r'"item_state":"(\w+)"', s[m.end():m.end() + 300])
        key = (name, price, fee)
        if key in seen:
            continue
        seen.add(key)
        fees.add(fee)
        gsts.add(f"{gp * 100:g}")
        tiers.append((bool(name), f"{(name or 'Ticket').replace('|', '/')}|{price}|fee {float(fee) * 100:g}%|{avail.group(1) if avail else ''}"))
    named = [t for ok_, t in tiers if ok_]      # unnamed entries are District's placeholders for recurring shows: used only if nothing else
    tiers = named or [t for _, t in tiers]
    stamps = sorted(int(x) for x in set(re.findall(r'"start_utc_timestamp":(\d{9,10})', s)))
    fmt = lambda t: datetime.utcfromtimestamp(t).strftime("%Y-%m-%d %H:%M") + " UTC"
    guide = lambda k: (re.search(r'\{"type":"' + k + r'","heading":"[^"]*","subheading":"([^"]*)"', s) or [None, ""])[1]
    img = ld.get("image")
    img = img[0] if isinstance(img, list) and img else (img or "")
    pmin = cfg.group(1) if cfg else off.get("lowPrice", off.get("price", ""))
    pmax = cfg.group(2) if cfg else off.get("highPrice", off.get("price", ""))
    return {
        "event_id": url.rsplit("/", 1)[-1].replace("-buy-tickets", ""),
        "event_name": ld.get("name", ""), "city": city, "venue": loc.get("name", ""),
        "address": addr.get("streetAddress", ""), "latitude": geo.get("latitude", ""), "longitude": geo.get("longitude", ""),
        "category": ld.get("keywords", ""), "start_date": ld.get("startDate", ""), "end_date": ld.get("endDate", ""),
        "price_min": pmin, "price_max": pmax, "price_type": cfg.group(3) if cfg else "",
        "availability": str(off.get("availability", "")).rsplit("/", 1)[-1], "is_live": live.group(1) if live else "",
        "sale_valid": sale.group(1) if sale else "", "available_shows": shows.group(1) if shows else "", "event_url": url,
        "image_url": img, "description": re.sub(r"\s+", " ", ld.get("description", ""))[:500],
        "organiser": (ld.get("organizer") or {}).get("name", ""),
        "language": guide("language"), "duration": guide("event_duration"), "age_limit": guide("age"),
        "show_count": len(stamps), "first_show": fmt(stamps[0]) if stamps else "", "last_show": fmt(stamps[-1]) if stamps else "",
        "tier_count": len(tiers), "tiers": "; ".join(tiers), "convenience_fee_pct": "/".join(sorted(f"{float(f) * 100:g}" for f in fees)),
        "gst_pct": "/".join(sorted(gsts)), "tiers_read": "yes", "event_state": "",
        "tab_type": (re.search(r'"tab_type":"(\w+)"', s) or [None, ""])[1], "is_searchable": (re.search(r'"is_searchable":(true|false)', s) or [None, ""])[1], "fetch_status": "ok",
    }


def state(row, today):
    """live if the event, or its last show, is still to come (page dates alone are unreliable for multi-show events)"""
    ds = [(row.get(k) or "")[:10] for k in ("end_date", "start_date", "last_show")]
    ds = [d for d in ds if d]
    return "live" if not ds or max(ds) >= today.isoformat() else "ended"


def upcoming(row, today):
    for k in ("end_date", "start_date"):
        v = (row.get(k) or "")[:10]
        if v:
            return v >= today.isoformat()
    return True


def one(url):
    code, html = get(url)
    if code != 200:
        return {"event_id": url.rsplit("/", 1)[-1].replace("-buy-tickets", ""), "event_url": url, "fetch_status": f"page {code or 'unreachable'}"}
    r = parse(url, html)
    if r:
        m = re.search(r'<link rel="canonical" href="([^"]+)"', html)
        if m and "/events/" in m.group(1):
            r["event_url"] = m.group(1)
            r["event_id"] = m.group(1).rsplit("/", 1)[-1].replace("-buy-tickets", "")
        return r
    return {"event_id": url.rsplit("/", 1)[-1].replace("-buy-tickets", ""), "event_url": url, "fetch_status": "no event data on page"}


def main():
    t0 = time.time()
    today = master.today()
    tdate = date.fromisoformat(today)
    old = master.read(MASTER)
    done = master.done_keys(old, "event_url", FINAL_OK)
    old_urls = {r["event_url"] for r in old}
    try:
        urls = sitemap_urls()
    except Blocked as e:
        print(f"District refused the request ({e}); nothing changed.")
        return 1
    # the date in the page address is NOT reliable (many pages with a past address date are still upcoming), so every page is read
    try:
        extra = discover(set(urls))
        print(f"listing pages: {len(extra)} event pages that the sitemap does not list", flush=True)
        urls += extra
    except Blocked as e:
        print(f"District refused a listing page ({e}); continuing with the sitemap list.")
    old_act = master.read(ACTIVITIES)
    done |= master.done_keys(old_act, "event_url", FINAL_OK)
    old_urls |= {r["event_url"] for r in old_act}
    skipped = [u for u in urls if ROBOTS_SKIP.search(u.split("/events/")[-1])]
    sk_set = set(skipped)
    todo = [u for u in dict.fromkeys(urls) if u not in done and u not in sk_set]
    todo.sort(key=lambda u: u in old_urls)       # unseen pages first, earlier placeholders after
    if LIMIT:
        todo = todo[:LIMIT]
    print(f"District pages: {len(urls)} | already final in master: {len(done)} | to fetch today: {len(todo)} | skipped by robots.txt: {len(skipped)}", flush=True)
    rows, acts, past, fails = [], [], 0, 0
    try:
        for i, url, r in master.parallel(todo, one, WORKERS, t0 + HOURS * 3600):
            if r["fetch_status"] == "ok":
                r["event_state"] = state(r, tdate)
                if r["event_url"] not in old_urls and r["is_searchable"] != "true":
                    past += 1                                        # not listed in the app when first seen (over / hidden): not stored
                    continue
                rows.append(r)
            else:
                fails += 1
                rows.append(r)
            if i % 100 == 0:
                print(f"  [{i}/{len(todo)}] {len(rows)} kept, {past} not searchable when first seen, {fails} placeholders", flush=True)
    except Blocked as e:
        print(f"District refused a page ({e}); stopping here and keeping what was read so far.")
    a, n, rt, sk = master.merge(MASTER, COLS, rows, "event_url", FINAL_OK)
    for path in (MASTER,):                                # events that ended since we stored them stay, marked ended
        cur = master.read(path)
        for r in cur:
            if r.get("fetch_status") == "ok":
                r["event_state"] = state(r, tdate)
        cur = [r for r in cur if r.get("fetch_status") == "ok"]       # placeholders are not data: they are simply retried next run
        master.write(path, COLS, cur)
    allrows = master.read(MASTER)
    print(f"master updated: +{a} rows ({n} new, {rt} retried), {past} pages were not searchable when first seen (not stored) | now {len(allrows)} rows | took {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
