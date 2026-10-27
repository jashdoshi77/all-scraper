"""
SortMyScene (sortmyscene.com): build the list of events to scrape.

SortMyScene is a React app on a JSON API, so no browser is needed here:
  1. page through EVERY upcoming event (/events/all-v2?page=N; Cloudflare sometimes
     answers with a challenge - the request is retried after a wait);
  2. keep events in Delhi, Mumbai, Bengaluru, Hyderabad, Goa, Gurugram, Noida, Faridabad;
  3. keep events whose organiser tags say music / nightlife (techno, house, bollywood,
     live music, hip hop, ... plus Navratri nights); workshops, wellness, sports, comedy,
     art, networking, kids etc. are left out;
  4. keep events that have not finished yet and start on or before 31 Dec 2026.

Organisers type their tags freely (about 400 different ones), so the match is by
keyword and every event records WHICH tag matched (tag_via).

  python sortmyscene_events.py        # writes sortmyscene_events_scope.csv + prints a summary
"""
import csv
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = "https://www.sortmyscene.com"
LISTING_CACHE = os.path.join(HERE, "sortmyscene_events_cache.json")
SCOPE_JSON = os.path.join(HERE, "sortmyscene_scope.json")
SCOPE_CSV = os.path.join(HERE, "sortmyscene_events_scope.csv")
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
    "Accept": "application/json", "Referer": BASE + "/events",
}

IST = timezone(timedelta(hours=5, minutes=30))
DATE_END = datetime(2026, 12, 31, 23, 59, tzinfo=IST)
CITY_ORDER = ["Delhi", "Mumbai", "Bengaluru", "Hyderabad", "Goa", "Gurugram", "Noida", "Faridabad"]
CITY_LABELS = {"mumbai": "Mumbai", "delhi": "Delhi", "new delhi": "Delhi", "bengaluru": "Bengaluru", "bangalore": "Bengaluru",
               "hyderabad": "Hyderabad", "goa": "Goa", "gurgaon": "Gurugram", "gurugram": "Gurugram", "noida": "Noida",
               "faridabad": "Faridabad"}
for _t in ("anjuna", "vagator", "calangute", "candolim", "baga", "panjim", "panaji", "mapusa", "margao", "arpora", "assagao", "morjim",
           "ashwem", "arambol", "chapora", "north goa", "south goa", "juna"):
    CITY_LABELS[_t] = "Goa"

# Music / nightlife genre keywords (matched on each tag the organiser typed)
STRONG = re.compile(
    r"\b(bollywood|bollytech|commercial|live music|live gigs|hip[- ]?hop|rap|techno|electronic|house|edm|psychedelic|psy|psytrance|"
    r"darkpsy|psycore|trance|rave|raves|disco|afro|afrobeat|progressive|punjabi|hollywood|indie|rock|metal|jazz|dj|djnight|dj night|"
    r"nightlife|party|club|concert|music|jam|jamming|jammimg|karaoke|karoke|open mic|dancehall|reggae|latin|salsa|bachata|kizomba|"
    r"dubstep|dnb|d&b|jungle|breaks|minimal|hi-tech|hardgroove|hypnotic|sufi|retro|bar crawl|pub|rnb|batida|kuduro|gqom|soca|baithak|"
    r"folk music|global sounds?|rooftop parties|pool parties|house parties|beach party|regional night|girls night|girls.? night out|"
    r"live dhol|singing|melodic bollywood|tollywood|k-pop|pop)\b", re.I)
MEDIUM = re.compile(r"\b(garba|dandiya|dhandiya|dandia|navratri|navaratri|navrtri|halloween|festival|music festivals|dance)\b", re.I)
# Tags that mean "not a nightlife event" (a strong music tag alongside them can still win, below)
NOT_NIGHTLIFE = re.compile(
    r"workshop|worksshops|yoga|wellness|pilates|meditation|breathing|sound healing|healing|fitness|sports|football|cricket|badminton|"
    r"running|turf|trek|camp|kayak|watersport|exhibi|flea|painting|pottery|craft|\bdiy\b|storytelling|reading|book|literary|networking|"
    r"founder|startup|entrepreneur|screening|comedy|theatre|drama|magic show|kids|children|family|parent|retreat|guided tour|walking tour|"
    r"day tours|hobbies|games|pet event|garba masterclass|garba choreography|garba dance lessons|pro garba moves|fashion|shopping|"
    r"diwali market|pop[- ]?up", re.I)
OVERRIDE = re.compile(r"techno|house|edm|hip hop|live music|bollywood|commercial|rave|dj", re.I)


def get_json(path, tries=8):
    last = None
    for k in range(tries):
        try:
            return json.loads(urllib.request.urlopen(urllib.request.Request(BASE + path, headers=HEADERS), timeout=45).read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:      # 429 = Cloudflare challenge, 503 = busy: wait and retry
            last = e
            time.sleep(15 * (k + 1))
        except Exception as e:
            last = e
            time.sleep(5 * (k + 1))
    raise RuntimeError(f"gave up on {path}: {last}")


def post_json(path, body, tries=6):
    last = None
    for k in range(tries):
        try:
            req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(), headers={**HEADERS, "Content-Type": "application/json"}, method="POST")
            return json.loads(urllib.request.urlopen(req, timeout=45).read().decode("utf-8", "replace"))
        except Exception as e:
            last = e
            time.sleep(10 * (k + 1))
    raise RuntimeError(f"gave up on {path}: {last}")


def list_all_events(log=print):
    events, page = {}, 0
    while page < 300:
        r = get_json(f"/events/all-v2?page={page}")
        items = r.get("events") or []
        for e in items:
            events[e["_id"]] = e
        if page % 10 == 0:
            log(f"  page {page}: {len(events)} events so far")
        if not items or not r.get("hasMore"):
            break
        page += 1
        time.sleep(1.2)
    return events


def tags_of(e):
    return [str(c).strip() for c in (e.get("event_category") or []) if str(c).strip()]


def classify(e):
    """-> (matched?, which tag / why not)."""
    ts = tags_of(e)
    strong = [t for t in ts if STRONG.search(t) and not re.search(r"pop[- ]?up", t, re.I)]
    medium = [t for t in ts if MEDIUM.search(t)]
    blockers = [t for t in ts if NOT_NIGHTLIFE.search(t)]
    if strong and not (blockers and not any(OVERRIDE.search(t) for t in strong)):
        return True, "tag:" + strong[0]
    if medium and not blockers:
        return True, "tag:" + medium[0]
    return False, ("excluded tag: " + blockers[0]) if blockers else "no music/nightlife tag"


def ms_to_dt(v):
    try:
        return datetime.fromtimestamp(int(v) / 1000, IST)
    except Exception:
        try:
            return datetime.fromisoformat(str(v).replace("Z", "+00:00")).astimezone(IST)
        except Exception:
            return None


def build_scope(log=print, now=None):
    now = now or datetime.now(IST)
    log("Listing every upcoming SortMyScene event...")
    allev = list_all_events(log)
    json.dump({"fetched_at": now.isoformat(timespec="seconds"), "events": allev}, open(LISTING_CACHE, "w", encoding="utf-8"), ensure_ascii=False)
    scope, dropped = [], []
    in_cities = 0
    for e in allev.values():
        city = CITY_LABELS.get(str(e.get("location") or "").strip().lower())
        if not city:
            continue
        in_cities += 1
        ok, how = classify(e)
        if not ok:
            dropped.append((e.get("event_name"), how))
            continue
        start, end = ms_to_dt(e.get("rawStartTime")), ms_to_dt(e.get("rawEndTime"))
        if end and end < now:
            dropped.append((e.get("event_name"), "already over"))
            continue
        if start and start > DATE_END:
            dropped.append((e.get("event_name"), f"starts after 31 Dec 2026 ({start:%d %b %Y})"))
            continue
        ts = tags_of(e)
        scope.append({
            "event_id": e["_id"], "name": e.get("event_name"), "slug": e.get("event_url"),
            "url": f"{BASE}/event/{e.get('event_url')}",
            "city": city, "city_label": e.get("location"), "venue": e.get("club"),
            "tag": ts[0] if ts else "", "tags": " | ".join(ts), "tag_via": how,
            "start": start.isoformat(timespec="minutes") if start else "", "end": end.isoformat(timespec="minutes") if end else "",
            "date_text": e.get("dateLabel") or e.get("date"), "start_time": e.get("start_time"), "end_time": e.get("end_time"),
            "price_label": e.get("priceLabel"), "from_price": e.get("l_price"), "recurring": str(e.get("repeatEveryWeek")),
        })
    scope.sort(key=lambda x: (CITY_ORDER.index(x["city"]), x["start"] or "9", x["name"] or ""))
    log(f"{len(allev)} upcoming events in India -> {in_cities} in the 8 cities -> {len(scope)} in scope "
        f"({in_cities - len(scope)} left out: not music/nightlife, already over, or after 31 Dec)")
    return scope, dropped


COLS = ["event_id", "name", "city", "tag", "tags", "tag_via", "venue", "city_label", "start", "end", "date_text", "start_time", "end_time",
        "price_label", "from_price", "recurring", "url"]


def write_scope_csv(scope):
    with open(SCOPE_CSV, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=COLS, extrasaction="ignore")
        w.writeheader()
        w.writerows(scope)


if __name__ == "__main__":
    scope, dropped = build_scope()
    write_scope_csv(scope)
    json.dump({"ts": time.time(), "scope": scope}, open(SCOPE_JSON, "w", encoding="utf-8"), ensure_ascii=False)
    from collections import Counter
    print("\nby city:", dict(Counter(e["city"] for e in scope)))
    print("most common matched tags:", dict(Counter(e["tag_via"] for e in scope).most_common(12)))
    print("left out because:", dict(Counter(w.split(":")[0] if w.startswith("excl") else w for _, w in dropped).most_common(8)))
    print("CSV:", SCOPE_CSV)
