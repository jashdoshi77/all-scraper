"""
Skillbox (skillboxes.com): build the list of events to scrape.

Skillbox is an Angular app on a JSON API, so no browser is needed here:
  1. list EVERY upcoming event in India (the listing ignores the city), then
     union it with a fetch of every tag on its own, so no event can slip through;
  2. keep events in Delhi, Mumbai, Bengaluru, Hyderabad and Goa
     (Skillbox's vague labels "Delhi NCR" / "Bangalore City" are decided by the
     venue address);
  3. keep events with a music / nightlife / concert / club-gig / Navratri tag:
     the event's MAIN category, or one of its genre SUB-tags;
  4. keep events that are still to happen and start on or before 31 Dec 2026.

  python skillbox_events.py            # writes skillbox_events_scope.csv + prints a summary
"""
import csv
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
API = "https://www.skillboxes.com/servers/v3/api/"
LISTING_CACHE = os.path.join(HERE, "skillbox_events_cache.json")
SCOPE_CSV = os.path.join(HERE, "skillbox_events_scope.csv")
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
    "Content-Type": "application/json", "Accept": "application/json",
    "Origin": "https://www.skillboxes.com", "Referer": "https://www.skillboxes.com/",
}

CITY_ORDER = ["Delhi", "Mumbai", "Bengaluru", "Hyderabad", "Goa", "Gurugram", "Noida", "Faridabad"]
# Skillbox's own city label -> our city (None = decide from the venue address)
CITY_LABELS = {
    "new delhi": "Delhi", "delhi": "Delhi", "delhi ncr": None,
    "mumbai": "Mumbai",
    "bengaluru": "Bengaluru", "bangalore": "Bengaluru", "bangalore city": None,
    "hyderabad": "Hyderabad",
    "goa": "Goa", "north goa": "Goa", "south goa": "Goa",
    "gurugram": "Gurugram", "gurgaon": "Gurugram", "noida": "Noida", "greater noida": "Noida", "faridabad": "Faridabad",
}
# Skillbox labels some Goa events by town ("Anjuna") instead of "Goa"
for _t in ("anjuna", "vagator", "chapora", "calangute", "candolim", "baga", "arpora", "assagao", "morjim", "ashwem",
           "mandrem", "arambol", "panjim", "panaji", "mapusa", "margao", "palolem", "colva", "benaulim", "siolim",
           "saligao", "porvorim", "vasco", "utorda", "cavelossim"):
    CITY_LABELS[_t] = "Goa"
OTHER_NCR = re.compile(r"ghaziabad|sonipat", re.I)          # NCR cities that are NOT wanted
NCR_WANTED = [("Gurugram", re.compile(r"gurugram|gurgaon", re.I)), ("Noida", re.compile(r"noida", re.I)),
              ("Faridabad", re.compile(r"faridabad", re.I))]
OTHER_CITY = {  # an ambiguous-label event whose address clearly says somewhere else
    "Delhi": re.compile(r"mumbai|bengaluru|bangalore|hyderabad|\bgoa\b|pune|chennai|kolkata", re.I),
    "Bengaluru": re.compile(r"mumbai|delhi|hyderabad|\bgoa\b|pune|chennai|kolkata", re.I),
}
DATE_END = datetime(2026, 12, 31, 23, 59, 59)

# Main categories that count as music / nightlife / concerts / club gigs (exact site names)
MAIN_TAGS = {
    "club gigs - music", "club gigs music", "music concerts", "music festivals", "open air music festivals",
    "music event", "music events", "live music event", "live concert", "open mic event", "culture and music",
    "dance & music", "cafe gigs", "concert", "open air concert", "open air gig", "edm fest", "dj/producer",
    "musician/band", "party", "party or social gathering", "night", "lounge & chill evenings",
    "open air pool party", "boat party", "bar crawl", "coffee rave - music", "jamming", "interactive music show",
    "home concerts", "multi genre", "classical music", "album listening session", "album launch events",
    "musical poetry show", "live event",
    "navratri celebrations", "navratri celebration",
}
# ...or a genre sub-tag that says the same thing
SUB_TAG_RE = re.compile(
    r"\b(music|dj|techno|edm|trance|psytrance|rock|metal|jazz|blues|concert|gig|gigs|hip[- ]?hop|rap|club show|club sow|"
    r"live band|nightlife|rave|open mic|sufi|qawwali|garba|dandiya|navratri|house|disco|"
    r"halloween party|party|karaoke|singing)\b", re.I)
SUB_TAG_EXCLUDE = re.compile(r"pop culture|music video|music workshop|storytelling|poetry", re.I)


def post(ep, body, tries=4):
    last = None
    for k in range(tries):
        try:
            req = urllib.request.Request(API + ep, data=json.dumps(body).encode(), headers=HEADERS, method="POST")
            return json.loads(urllib.request.urlopen(req, timeout=45).read().decode("utf-8", "replace"))
        except Exception as e:
            last = e
            time.sleep(1.5 * (k + 1))
    raise last


def _page_all(extra, label=""):
    """Every item of one listing (paged), as {EventId: item}."""
    got, page = {}, 1
    while page <= 120:
        r = post("event-new/get-event-new", {"default_city": 5, "opcode": "search", "type": "fetchAll",
                                             "eventCityEnb": True, "page": page, **extra})
        items = r.get("items") or []
        for it in items:
            got[str(it["EventId"])] = it
        if not items or str(r.get("next")).lower() != "true":
            break
        page += 1
        time.sleep(0.3)
    return got


def list_all_events(log=print):
    """Whole upcoming catalogue: the plain listing UNION every tag fetched on its own."""
    events = _page_all({})
    log(f"  plain listing: {len(events)} events")
    tags = post("event-new/event-filter", {"opcode": ""})["data"]["tags"]
    added = 0
    for t in tags:
        for k, it in _page_all({"tagId": t["id"]}).items():
            if k not in events:
                events[k] = it
                added += 1
        time.sleep(0.3)
    log(f"  + {added} events found only through the {len(tags)} tag listings -> {len(events)} total")
    return events


def details_of(slug):
    return post("event-new/event-details", {"slug": slug}).get("data") or {}


def tickets_of(slug):
    return post("event-new/event-tickets", {"slug": slug})


def parse_dt(s):
    try:
        return datetime.strptime((s or "")[:19], "%Y-%m-%d %H:%M:%S")
    except Exception:
        return None


def decide_city(label, details, title):
    """-> (city or None, basis). None = not one of our five cities."""
    key = (label or "").strip().lower()
    if key not in CITY_LABELS:
        return None, f"label {label!r} is not one of the five cities"
    city = CITY_LABELS[key]
    text = " ".join(str(x or "") for x in (details.get("venue_address"), details.get("venue_name"), details.get("state_ldjson"), title))
    if city is not None:
        return city, f"label {label}"
    amb = "Delhi" if key == "delhi ncr" else "Bengaluru"
    if amb == "Delhi":
        for ncr_city, rx in NCR_WANTED:          # "Delhi NCR" event whose address is in Gurugram / Noida / Faridabad
            if rx.search(text):
                return ncr_city, "label Delhi NCR; address is in " + ncr_city
        if OTHER_NCR.search(text):
            return None, "label Delhi NCR but the address is in an unwanted NCR city"
    if OTHER_CITY[amb].search(text):
        return None, f"label {label} but the address names another city"
    has_addr = bool((details.get("venue_address") or "").strip())
    return amb, f"label {label}; " + ("address confirms it" if has_addr and re.search(amb if amb != "Delhi" else "delhi", text, re.I)
                                      else "no venue address yet (venue TBA)")


def tag_info(main, subs):
    """-> (matched?, how). Records WHICH tag matched, so every inclusion is explainable."""
    if (main or "").strip().lower() in MAIN_TAGS:
        return True, f"main:{main}"
    for s in subs:
        if SUB_TAG_RE.search(s) and not SUB_TAG_EXCLUDE.search(s):
            return True, f"sub:{s}"
    return False, ""


def build_scope(log=print, now=None):
    """The events to scrape, each with everything the scraper and the CSV need."""
    now = now or datetime.now()
    log("Listing every upcoming Skillbox event...")
    allev = list_all_events(log)
    json.dump({"fetched_at": now.isoformat(timespec="seconds"), "events": allev}, open(LISTING_CACHE, "w", encoding="utf-8"), ensure_ascii=False)
    cand = []
    for e in allev.values():
        if (e.get("city_name") or "").strip().lower() not in CITY_LABELS:
            continue
        subs = [s.get("name") for s in (e.get("subcategories") or []) if s.get("name")]
        ok, how = tag_info(e.get("category"), subs)
        if ok:
            cand.append((e, subs, how))
    log(f"{len(allev)} upcoming events in India -> {len(cand)} in the five cities with a music / nightlife tag; reading details...")
    scope, dropped = [], []
    for i, (e, subs, how) in enumerate(cand, 1):
        try:
            d = details_of(e["slug"])
        except Exception as ex:
            d = {}
            log(f"  (details failed for {e['slug']}: {ex}; using the listing data)")
        time.sleep(0.2)
        city, basis = decide_city(e.get("city_name"), d, e.get("event_display_name"))
        if city is None:
            dropped.append((e.get("event_display_name"), basis))
            continue
        start, end = parse_dt(d.get("date_from")), parse_dt(d.get("date_to"))
        if end and end < now:
            dropped.append((e.get("event_display_name"), "already over"))
            continue
        if start and start > DATE_END:
            dropped.append((e.get("event_display_name"), f"starts after 31 Dec 2026 ({start:%d %b %Y})"))
            continue
        all_subs = [s.get("name") for s in (d.get("subcategories") or e.get("subcategories") or []) if s.get("name")]
        scope.append({
            "event_id": str(e["EventId"]), "name": e.get("event_display_name"), "slug": e["slug"],
            "url": f"https://www.skillboxes.com/events/ticket/{e['slug']}",
            "event_url": f"https://www.skillboxes.com/events/{e['slug']}",
            "city": city, "city_label": e.get("city_name"), "city_basis": basis,
            "tag": e.get("category"), "tags": " | ".join([e.get("category") or ""] + all_subs), "tag_via": how,
            "venue": d.get("venue_name") or e.get("venue_name"), "address": d.get("venue_address") or e.get("venue_address"),
            "start": d.get("date_from") or "", "end": d.get("date_to") or "", "date_text": e.get("event_date"),
            "min_price": e.get("min_price"), "max_price": e.get("max_price"),
            "fee_setting_pct": d.get("ih_fees"), "fee_setting_type": d.get("ih_fees_type"),
        })
    scope.sort(key=lambda x: (CITY_ORDER.index(x["city"]), x["start"] or "9", x["name"] or ""))
    log(f"in scope: {len(scope)} events | dropped: {len(dropped)}")
    for n, why in dropped:
        log(f"  dropped: {n} -> {why}")
    return scope, dropped


COLS = ["event_id", "name", "city", "tag", "tags", "tag_via", "venue", "address", "start", "end", "date_text",
        "min_price", "max_price", "fee_setting_pct", "city_label", "city_basis", "event_url"]


def write_scope_csv(scope):
    with open(SCOPE_CSV, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=COLS, extrasaction="ignore")
        w.writeheader()
        w.writerows(scope)


if __name__ == "__main__":
    scope, _ = build_scope()
    write_scope_csv(scope)
    json.dump({"ts": time.time(), "scope": scope}, open(os.path.join(HERE, "skillbox_scope.json"), "w", encoding="utf-8"), ensure_ascii=False)
    from collections import Counter
    print("\nby city:", dict(Counter(e["city"] for e in scope)))
    print("by main tag:", dict(Counter(e["tag"] for e in scope).most_common()))
    print("included only through a sub-tag:", sum(1 for e in scope if e["tag_via"].startswith("sub:")))
    print("CSV:", SCOPE_CSV)
