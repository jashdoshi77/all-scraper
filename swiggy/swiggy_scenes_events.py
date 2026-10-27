"""
Swiggy Scenes: list every event tagged "party-nightlife-music" and collect its
public details. No browser and no login needed - Swiggy publishes a sitemap of
all Scenes event pages, and each page ships its data as server-rendered JSON.

  1. Read https://www.swiggy.com/scenes/sitemap/ (daily-updated): URLs look like
       /scenes/<category>/<slug>/<city>/<event-id>
  2. Fetch each candidate event page (music + party-nightlife categories by
     default) politely: one request every 2-3.5 s, back off on 403/429/5xx.
  3. Keep events whose page metadata carries the Party_Nightlife_Music keyword
     (that keyword is the tag), and write a CSV.

Progress is cached in swiggy_scenes_cache.jsonl, so a rerun only fetches
events it hasn't seen. Usage:
  python swiggy_scenes_events.py                      # default: music + party-nightlife, all cities
  python swiggy_scenes_events.py --limit 5            # quick test
  python swiggy_scenes_events.py --cities delhi,mumbai,bangalore,hyderabad,goa
  python swiggy_scenes_events.py --all-categories     # scan every Scenes page for the tag (slow)
"""
import argparse
import csv
import gzip
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request
import zlib
from datetime import datetime, timedelta, timezone

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "swiggy_scenes_cache.jsonl")
OUT_CSV = os.path.join(HERE, "swiggy_scenes_party_nightlife_music.csv")
SITEMAP_INDEX = "https://www.swiggy.com/scenes/sitemap/sitemap.xml.gz"
TAG_KEYWORD = re.compile(r"Party_Nightlife_Music", re.IGNORECASE)
HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/153.0.0.0 Safari/537.36"),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-IN,en;q=0.9",
}
IST = timezone(timedelta(hours=5, minutes=30))
COLUMNS = [
    "event_id", "name", "category", "tags", "city", "venue", "area", "address", "lat", "long",
    "start_ist", "end_ist", "date_text", "is_upcoming", "from_price", "cta", "language",
    "duration", "seating", "layout", "offers", "phone", "url", "image", "fetched_at",
]


def http_get(url, timeout=30):
    """GET with browser-like headers; returns (status, bytes). Handles gzip."""
    req = urllib.request.Request(url, headers=HEADERS)
    try:
        r = urllib.request.urlopen(req, timeout=timeout)
        status, hdrs, raw = r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        status, hdrs, raw = e.code, dict(e.headers), e.read()
    enc = hdrs.get("Content-Encoding", "")
    try:
        if enc == "gzip":
            raw = gzip.decompress(raw)
        elif enc == "deflate":
            raw = zlib.decompress(raw)
    except Exception:
        pass
    return status, raw


def read_sitemap_urls():
    """All event page URLs, following the sitemap index to its children."""
    status, raw = http_get(SITEMAP_INDEX)
    if status != 200:
        raise SystemExit(f"Could not read the Scenes sitemap (HTTP {status})")
    text = gzip.decompress(raw).decode("utf-8") if raw[:2] == b"\x1f\x8b" else raw.decode("utf-8")
    urls = []
    for child in re.findall(r"<loc>(.*?)</loc>", text):
        if child.endswith(".xml.gz") or child.endswith(".xml"):
            s, r2 = http_get(child)
            if s != 200:
                print(f"  (sitemap) child {child} -> HTTP {s}, skipping")
                continue
            t2 = gzip.decompress(r2).decode("utf-8") if r2[:2] == b"\x1f\x8b" else r2.decode("utf-8")
            urls.extend(re.findall(r"<loc>(.*?)</loc>", t2))
        else:
            urls.append(child)
    return urls


def parse_event_url(url):
    m = re.match(r"https://www\.swiggy\.com/scenes/([^/]+)/([^/]+)/([^/]+)/(\d+)$", url)
    return m.groups() if m else None  # category, slug, city, event_id


def _g(d, *path):
    for p in path:
        if isinstance(d, dict):
            d = d.get(p)
        elif isinstance(d, list) and isinstance(p, int) and p < len(d):
            d = d[p]
        else:
            return None
    return d


def parse_event_page(html, url, category, city, event_id):
    nd = json.loads(re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S).group(1))
    succ = nd["props"]["pageProps"]["widgetResponse"]["success"]
    seo = succ.get("seo_metadata", {})
    keywords = seo.get("keywords", "") or ""

    # Every tag/keyword Swiggy attaches to the event, de-duplicated, in order.
    # "Party_Nightlife_Music_CoC" is the party-nightlife-music tag itself.
    tag_list = list(dict.fromkeys(k.strip() for k in keywords.split(",") if k.strip()))
    ev = {"event_id": event_id, "name": seo.get("name"), "category": category, "city": city,
          "url": url, "tag_match": bool(TAG_KEYWORD.search(keywords)),
          "tags": " | ".join(tag_list),
          "image": seo.get("hero_image_url")}

    for card in succ.get("cards", []):
        inner = _g(card, "card", "card") or {}
        ctype = (inner.get("@type") or "").split(".")[-1]
        if ctype == "EntityInfoWithMasthead":
            info = inner.get("info", {})
            loc = info.get("locationInfo", {})
            ev["venue"] = _g(loc, "text", "info") or _g(info, "entityAttributes", "eventEntityAttributes", "restaurantName")
            ev["area"] = _g(loc, "subtext", "info")
            ev["address"] = loc.get("formattedAddress")
            ev["lat"], ev["long"] = loc.get("lat"), loc.get("long")
            ev["date_text"] = _g(info, "timingsInfo", "message")
            acts = _g(info, "callDetail", "actions") or []
            ev["phone"] = acts[0].get("text") if acts else None
        elif ctype == "DealAndOfferInfo":
            offers = []
            for day in inner.get("dayWiseOfferInfo", []):
                for o in _g(day, "addOnOffer", "offers") or []:
                    if o.get("title"):
                        offers.append(o["title"])
            ev["offers"] = " | ".join(dict.fromkeys(offers))
        elif ctype == "RestaurantHighlights":
            for item in inner.get("content", []):
                title = _g(item, "title", "info")
                sub = _g(item, "subtitle", "info")
                key = {"Language": "language", "Duration": "duration",
                       "Seating Arrangement": "seating", "Layout": "layout"}.get(title)
                if key:
                    ev[key] = sub
        elif ctype == "CtaList":
            ev["from_price"] = _g(inner, "text", "subtitle")
            ev["cta"] = _g(inner, "ctas", 0, "text")

    ld = re.findall(r'<script type="application/ld\+json"[^>]*>(.*?)</script>', html, re.S)
    now = datetime.now(IST)
    for block in ld:
        try:
            j = json.loads(block)
        except json.JSONDecodeError:
            continue
        if j.get("@type") == "Event":
            for src, dst in (("startDate", "start_ist"), ("endDate", "end_ist")):
                if j.get(src):
                    dt = datetime.fromisoformat(j[src].replace("Z", "+00:00")).astimezone(IST)
                    ev[dst] = dt.strftime("%Y-%m-%d %H:%M")
                    if src == "startDate":
                        ev["is_upcoming"] = dt >= now
            break
    ev["_keywords_has_tag"] = ev["tag_match"]
    ev["fetched_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return ev


def load_cache():
    cache = {}
    if os.path.exists(CACHE):
        with open(CACHE, encoding="utf-8") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                    cache[str(rec["event_id"])] = rec
                except (json.JSONDecodeError, KeyError):
                    pass
    return cache


def write_csv(cache):
    rows = [r for r in cache.values() if r.get("tag_match")]
    rows.sort(key=lambda r: (r.get("city") or "", r.get("start_ist") or ""))
    with open(OUT_CSV, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    return len(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cities", default="", help="comma-separated Swiggy city slugs (default: all)")
    ap.add_argument("--categories", default="music,party-nightlife")
    ap.add_argument("--all-categories", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--min-delay", type=float, default=2.0)
    ap.add_argument("--max-delay", type=float, default=3.5)
    args = ap.parse_args()

    print("Reading the Scenes sitemap...")
    all_urls = read_sitemap_urls()
    parsed = [(u, parse_event_url(u)) for u in all_urls]
    parsed = [(u, p) for u, p in parsed if p]
    print(f"  {len(parsed)} event pages listed in the sitemap")

    cats = None if args.all_categories else set(args.categories.split(","))
    city_order = [c.strip() for c in args.cities.split(",") if c.strip()]
    cities = set(city_order)
    todo = [(u, p) for u, p in parsed
            if (cats is None or p[0] in cats) and (not cities or p[2] in cities)]
    if city_order:
        todo.sort(key=lambda x: city_order.index(x[1][2]))   # work through cities in the order given
    print(f"  {len(todo)} match the filter (categories={'ALL' if cats is None else sorted(cats)}, "
          f"cities={sorted(cities) or 'all'})")

    cache = load_cache()
    todo = [(u, p) for u, p in todo if p[3] not in cache]
    if args.limit:
        todo = todo[:args.limit]
    print(f"  {len(todo)} not fetched yet\n")

    failures = 0
    for i, (url, (category, slug, city, event_id)) in enumerate(todo, 1):
        status, raw = None, b""
        for attempt in range(4):
            try:
                status, raw = http_get(url)
            except Exception as e:
                status = f"net:{e.__class__.__name__}"
            if status == 200:
                break
            wait = 20 * (2 ** attempt)
            print(f"  [{i}/{len(todo)}] {event_id}: HTTP {status} - backing off {wait}s")
            time.sleep(wait)
        if status != 200:
            failures += 1
            if failures >= 5:
                print("Too many consecutive failures - stopping. Progress is saved; rerun later.")
                break
            continue
        failures = 0
        try:
            ev = parse_event_page(raw.decode("utf-8", "replace"), url, category, city, event_id)
        except Exception as e:
            print(f"  [{i}/{len(todo)}] {event_id}: could not parse page ({e.__class__.__name__}: {e})")
            ev = {"event_id": event_id, "url": url, "category": category, "city": city,
                  "tag_match": False, "error": str(e)[:120]}
        with open(CACHE, "a", encoding="utf-8") as f:
            f.write(json.dumps(ev, ensure_ascii=False) + "\n")
        cache[str(event_id)] = ev
        print(f"  [{i}/{len(todo)}] {city:11s} {category:16s} tag={'Y' if ev.get('tag_match') else 'n'} "
              f"from={ev.get('from_price') or '-':7s} {str(ev.get('name'))[:50]}")
        if i % 50 == 0:
            write_csv(cache)
        time.sleep(random.uniform(args.min_delay, args.max_delay))

    n = write_csv(cache)
    tagged = sum(1 for r in cache.values() if r.get("tag_match"))
    print(f"\nDone. {len(cache)} events fetched in total, {tagged} carry the party-nightlife-music tag.")
    print(f"CSV: {OUT_CSV} ({n} rows)")


if __name__ == "__main__":
    main()
