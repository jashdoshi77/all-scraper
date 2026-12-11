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

MASTER = os.path.join(ROOT, "district", "district_master.csv")
SITEMAP = "https://cdn.district.in/sitemap/event-detail-pages.xml"
COLS = ["scrape_date", "event_id", "event_name", "city", "venue", "address", "latitude", "longitude", "category", "start_date", "end_date",
        "price_min", "price_max", "price_type", "availability", "is_live", "sale_valid", "available_shows", "event_url", "image_url",
        "description", "organiser", "fetch_status"]
FINAL = {"ok"}
WORKERS = int(os.environ.get("DISTRICT_WORKERS", "4"))
HOURS = float(os.environ.get("DISTRICT_HOURS", "2"))
LIMIT = int(os.environ.get("DISTRICT_LIMIT", "0"))      # test only


class Blocked(Exception):
    pass


def get(url, timeout=40):
    """-> (status, text) using curl (follows redirects). Retries a few times on network errors / 5xx."""
    for attempt in range(3):
        p = subprocess.run(["curl", "-s", "-L", "--compressed", "-m", str(timeout), "-w", "\n%{http_code}", url], capture_output=True)
        out = p.stdout.decode("utf-8", "replace")
        body, _, code = out.rpartition("\n")
        code = int(code) if code.isdigit() else 0
        if code == 403:
            raise Blocked(url)
        if code == 200:
            return code, body
        if code in (404, 410):
            return code, ""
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
    return urls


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
        "organiser": (ld.get("organizer") or {}).get("name", ""), "fetch_status": "ok",
    }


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
    return parse(url, html) or {"event_id": url.rsplit("/", 1)[-1].replace("-buy-tickets", ""), "event_url": url, "fetch_status": "no event data on page"}


def main():
    t0 = time.time()
    today = master.today()
    tdate = date.fromisoformat(today)
    old = master.read(MASTER)
    done = master.done_keys(old, "event_url", lambda r: r.get("fetch_status") in FINAL)
    old_urls = {r["event_url"] for r in old}
    try:
        urls = sitemap_urls()
    except Blocked as e:
        print(f"District refused the request ({e}); nothing changed.")
        return 1
    # skip pages whose own address date is already past; keep undated ones (the page itself says if it is over)
    todo = [u for u in urls if u not in done and not ((slug_date(u) or tdate) < tdate)]
    # events seen before only as past/no-data are not re-fetched every day: retry unseen ones first, then earlier placeholders
    todo.sort(key=lambda u: u in old_urls)
    if LIMIT:
        todo = todo[:LIMIT]
    print(f"District sitemap: {len(urls)} event pages | already final in master: {len(done)} | to fetch today: {len(todo)}", flush=True)
    rows, past, fails = [], 0, 0
    try:
        for i, url, r in master.parallel(todo, one, WORKERS, t0 + HOURS * 3600):
            if r["fetch_status"] == "ok" and not upcoming(r, tdate):
                past += 1
                continue
            if r["fetch_status"] != "ok":
                fails += 1
            rows.append(r)
            if i % 100 == 0:
                print(f"  [{i}/{len(todo)}] {len(rows)} kept, {past} already over, {fails} placeholders", flush=True)
    except Blocked as e:
        print(f"District refused a page ({e}); stopping here and keeping what was read so far.")
    a, n, rt, sk = master.merge(MASTER, COLS, rows, "event_url", lambda r: r.get("fetch_status") in FINAL)
    allrows = master.read(MASTER)
    print(f"master updated: +{a} rows ({n} new, {rt} retried), {past} pages were for events already over | now {len(allrows)} rows | took {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
