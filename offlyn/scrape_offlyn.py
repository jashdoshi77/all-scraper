"""
Offlyn event scraper (https://offlyn.life).

The website is a Next.js app whose "Discover" feed is filled client-side from a
public JSON API (https://api.offlyn.club/api). No browser / Playwright needed:
plain HTTP requests are enough and no login is required.

Endpoints used:
  GET /experiences/unique-cities        -> list of cities
  GET /utils/experiences                -> paginated feed (live + upcoming only)
  GET /experiences/{_id}                -> full event detail

Usage:  python scrape_offlyn.py              (fetch -> offlyn_raw.json + offlyn_events.xlsx)
        python scrape_offlyn.py --from-raw   (rebuild the Excel from the saved JSON)
"""
import datetime as dt
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

BASE = "https://api.offlyn.club/api"
HEADERS = {
    "accept": "application/json",
    "x-app-version": "2.1.99",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
    "Origin": "https://offlyn.life",
    "Referer": "https://offlyn.life/",
}
OUT_DIR = Path(__file__).parent
PAGE_LIMIT = 100

session = requests.Session()
session.headers.update(HEADERS)


def get_json(path, params=None, retries=4):
    for attempt in range(retries):
        try:
            r = session.get(BASE + path, params=params, timeout=30)
            if r.status_code == 200:
                return r.json()
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(1.5 * (attempt + 1))
                continue
            r.raise_for_status()
        except requests.RequestException:
            if attempt == retries - 1:
                raise
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"failed: {path} {params}")


def list_events(city=None):
    """Paginate the feed. city=None -> every city at once."""
    items, page = [], 1
    while True:
        params = {"page": page, "limit": PAGE_LIMIT}
        if city:
            params["city"] = city
        d = get_json("/utils/experiences", params)
        batch = d.get("experiences", [])
        items += batch
        if not batch or len(items) >= d.get("total", 0):
            return items, d.get("total", 0)
        page += 1


def collect_listing():
    cities = get_json("/experiences/unique-cities")
    by_id, bucket = {}, {}
    # Pass 1: global feed (no city filter)
    items, total = list_events()
    for e in items:
        by_id[e["_id"]] = e
    print(f"global feed: {len(items)} items (server total {total})")
    # Pass 2: per-city feed, to catch anything the global pass missed and to
    # learn which app city "bucket" each event is listed under
    for c in cities:
        items, total = list_events(c)
        new = [e for e in items if e["_id"] not in by_id]
        for e in items:
            by_id.setdefault(e["_id"], e)
            bucket[e["_id"]] = c
        print(f"  {c:20s} {len(items):4d} (server total {total}) new={len(new)}")
    for _id, e in by_id.items():
        e["_cityBucket"] = bucket.get(_id, "(not in any city list)")
    return cities, list(by_id.values())


def fetch_detail(listing_item):
    try:
        d = get_json(f"/experiences/{listing_item['_id']}")
    except Exception as ex:  # keep the listing data if detail fails
        print("detail failed", listing_item["_id"], ex)
        return {**listing_item, "_detail_error": str(ex)}
    d["_cityBucket"] = listing_item["_cityBucket"]
    return d


# ----------------------------------------------------------------- Excel ---
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
CELL_MAX = 32000  # Excel hard limit is 32767 chars per cell


def parse_dt(s):
    if not s:
        return None
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def to_ist(s):
    d = parse_dt(s)
    return d.astimezone(IST).replace(tzinfo=None) if d else None


def quill_to_text(about):
    """'about' is a Quill delta JSON string -> plain text."""
    try:
        ops = json.loads(about)["ops"]
    except Exception:
        return about or ""
    out = []
    for op in ops:
        ins = op.get("insert")
        if isinstance(ins, str):
            out.append(ins)
        elif isinstance(ins, dict):  # embeds (images, videos, ...)
            out.append("[" + ", ".join(f"{k}: {v}" for k, v in ins.items()) + "]")
    return "".join(out).strip()


ILLEGAL_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def clean(v):
    """Strip control characters Excel refuses to store."""
    return ILLEGAL_XML.sub("", v) if isinstance(v, str) else v


def clip(v):
    v = clean(v)
    return v[:CELL_MAX] if isinstance(v, str) and len(v) > CELL_MAX else v


def event_url(e):
    return f"https://offlyn.life/e/{e.get('customShortId') or e['shortId']}"


def build_tables(raw):
    now = parse_dt(raw["scraped_at"])
    events, slots, tickets, faqs, questions, discounts = [], [], [], [], [], []
    for e in raw["events"]:
        loc = e.get("location") or {}
        coords = (loc.get("coordinates") or {}).get("coordinates") or [None, None]
        sch = e.get("schedule") or {}
        host = e.get("hostDetails") or {}
        ha = host.get("hostAttributes") or {}
        sl = e.get("slots") or []
        live_slots = [s for s in sl if s.get("status") != "cancelled"]

        def started(s):
            d = parse_dt(s.get("startDate"))             # a slot without dates is treated as not started
            return bool(d) and d <= now

        def ended(s):
            d = parse_dt(s.get("endDate"))
            return bool(d) and d < now

        if any(started(s) and not ended(s) for s in live_slots):
            state = "Live now"
        else:
            state = "Upcoming"
        future = sorted((s for s in live_slots if not started(s) and s.get("startDate")), key=lambda s: s["startDate"])
        nxt = future[0] if future else None

        tiers = [{"ticketName": e.get("ticketName"), "ticketDescription": e.get("ticketDescription"),
                  "price": e.get("price"), "audienceStrength": e.get("audienceStrength"),
                  "variant": e.get("variant")}] + list(e.get("additionalVariants") or [])
        prices = [t["price"] for t in tiers if isinstance(t.get("price"), (int, float))]
        eid, ename, url = e["_id"], e.get("name"), event_url(e)
        ref = {"Event ID": eid, "Event Name": ename, "Event URL": url}

        for i, s in enumerate(sl, 1):
            slots.append({**ref, "Slot #": i, "Start (IST)": to_ist(s.get("startDate")),
                          "End (IST)": to_ist(s.get("endDate")), "Start (UTC)": s.get("startDate"),
                          "End (UTC)": s.get("endDate"), "Status": s.get("status")})
        for i, t in enumerate(tiers, 1):
            tickets.append({**ref, "Tier #": i, "Ticket Name": t.get("ticketName"),
                            "Description": clip(t.get("ticketDescription") or ""),
                            "Price (INR)": t.get("price"), "Capacity": t.get("audienceStrength"),
                            "Variant ID": t.get("variant")})
        for i, f in enumerate(e.get("faqs") or [], 1):
            faqs.append({**ref, "#": i, "Question": f.get("question"), "Answer": clip(f.get("answer") or "")})
        for i, q in enumerate(e.get("additionalQuestions") or [], 1):
            questions.append({**ref, "#": i, "Question": q.get("question"), "Type": q.get("type"),
                              "Options": " | ".join(map(str, q.get("options") or [])),
                              "Required": q.get("required")})
        bd = e.get("bulkDiscount")
        if bd:
            for t in bd.get("tiers") or []:
                discounts.append({**ref, "Active": bd.get("isActive"), "Min Qty": t.get("minQuantity"),
                                  "Max Qty": t.get("maxQuantity"), "Discount Type": t.get("discountType"),
                                  "Discount Value": t.get("discountValue"),
                                  "Applicable Variants": ", ".join(bd.get("applicableVariants") or [])})

        spotify = e.get("spotifyMetadata") or {}
        events.append({
            "Event ID": eid, "Short ID": e.get("shortId"), "Custom Short ID": e.get("customShortId"),
            "Event Name": ename, "Event URL": url,
            "Live / Upcoming": state, "Event Status": e.get("status"),
            "App City": e.get("_cityBucket"), "Venue City": loc.get("city"),
            "Venue / Address": loc.get("description"), "Location Visibility": loc.get("locationStatus"),
            "Latitude": coords[1] if len(coords) > 1 else None, "Longitude": coords[0],
            "Start (IST)": to_ist(sch.get("startDate")), "End (IST)": to_ist(sch.get("endDate")),
            "Next Slot Start (IST)": to_ist(nxt["startDate"]) if nxt else None,
            "# Slots": len(sl), "# Active Slots": sum(s.get("status") == "active" for s in sl),
            "RSVP End (IST)": to_ist(sch.get("rsvpEndDate")),
            "Start (UTC)": sch.get("startDate"), "End (UTC)": sch.get("endDate"),
            "Category Tags": ", ".join(e.get("tags") or []),
            "Description": clip(quill_to_text(e.get("about"))),
            "Price (INR) - Base": e.get("price"),
            "Min Price (INR)": min(prices) if prices else None, "Max Price (INR)": max(prices) if prices else None,
            "Free Event": bool(prices) and min(prices) == 0,
            "# Ticket Tiers": len(tiers),
            "Ticket Tiers": clip("; ".join(f"{t.get('ticketName')} - INR {t.get('price')} (cap {t.get('audienceStrength')})" for t in tiers)),
            "Base Capacity": e.get("audienceStrength"),
            "Total Capacity (all tiers)": sum(t.get("audienceStrength") or 0 for t in tiers),
            "Allow Multiple Tickets": e.get("allowMultipleTickets"),
            "Host Approval Required": e.get("requireHostApproval"),
            "Audience Type": e.get("audienceType"), "Private Event": e.get("privateExperience"),
            "Show Guest List": e.get("showGuestList"), "Guest Count": e.get("guestCount"),
            "Has Bulk Discount": bool(bd),
            "Reward Points": e.get("assignedRewardPoints"), "Diamond Points": e.get("assignedDiamondPoints"),
            "Host Name": e.get("hostName"), "Host ID": e.get("host"),
            "Host Instagram": ha.get("instagram"),
            "Host Rating": ha.get("rating"), "Host Ratings Count": ha.get("ratingsCount"),
            "Host People Engaged": ha.get("peopleEngaged"), "Host Events Hosted": ha.get("expHosted"),
            "Host Avatar URL": e.get("hostAvatar") or host.get("avatar"),
            "Co-hosts": ", ".join(c.get("name", "") for c in e.get("cohosts") or []),
            "# FAQs": len(e.get("faqs") or []), "# Registration Questions": len(e.get("additionalQuestions") or []),
            "Cover Image URL": e.get("coverImage"), "Gallery Image URLs": "\n".join(e.get("gallery") or []),
            "# Gallery Images": len(e.get("gallery") or []),
            "Theme Video URL": e.get("themeVideo"), "Theme Color": e.get("themeColor"),
            "Theme Font": e.get("themeFontFamily"),
            "Spotify Track": spotify.get("name"), "Spotify Artist": spotify.get("artistName"),
            "Spotify URL": spotify.get("externalUrl"),
            "Requirements (venue/sponsor/etc.)": ", ".join(k for k, v in (e.get("requirements") or {}).items() if v is True),
            "Cancellation Reason": e.get("cancellationReason"),
            "Created (IST)": to_ist(e.get("createdAt")), "Updated (IST)": to_ist(e.get("updatedAt")),
            "Detail Fetch Error": e.get("_detail_error"),
        })
    return events, slots, tickets, faqs, questions, discounts


def write_excel(raw, path):
    import pandas as pd
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    events, slots, tickets, faqs, questions, discounts = build_tables(raw)
    ev = pd.DataFrame(events)
    ev = ev.sort_values(["App City", "Start (IST)"]).reset_index(drop=True)
    city_sum = (ev.groupby("App City").agg(Events=("Event ID", "count"),
                                           Live_Now=("Live / Upcoming", lambda s: (s == "Live now").sum()),
                                           Free=("Free Event", "sum"),
                                           Avg_Min_Price=("Min Price (INR)", "mean"),
                                           Earliest_Start=("Start (IST)", "min"),
                                           Latest_Start=("Start (IST)", "max"))
                .reset_index().sort_values("Events", ascending=False))
    city_sum["Avg_Min_Price"] = city_sum["Avg_Min_Price"].round(0)
    notes = pd.DataFrame({"Notes": [
        f"Scraped at (UTC): {raw['scraped_at']}",
        "Source: https://offlyn.life  (public JSON API https://api.offlyn.club/api - no login used)",
        "Feed only exposes LIVE + UPCOMING events (the server drops past events).",
        "Times shown in IST (UTC+5:30); UTC originals kept in the *(UTC)* columns.",
        "'App City' = city bucket the website lists the event under; 'Venue City' = geocoded city of the venue.",
        "Hidden-location events have Venue/City = 'Unknown' until booked (host hides address on purpose).",
        "'Live now' = a non-cancelled slot has started and not yet ended at scrape time.",
        "Not included (needs login on the site): guest lists, host profile pages, reviews, ticket sales counts.",
        "Host broadcast messages ('blasts') are in offlyn_raw.json only. Full untouched API data is in offlyn_raw.json.",
        f"Cities offered by the app: {', '.join(raw['cities'])}",
    ]})

    # clean every remaining string cell (names, addresses, questions, ...)
    def scrub(df):
        return df.apply(lambda col: col.map(clean) if col.dtype == object else col)

    ev = scrub(ev)
    slots, tickets, faqs, questions, discounts = (
        [{k: clean(v) for k, v in row.items()} for row in rows]
        for rows in (slots, tickets, faqs, questions, discounts)
    )

    ev = ev.drop(columns=["Description"])
    sheets = {"Events": ev}
    with pd.ExcelWriter(path, engine="openpyxl", datetime_format="yyyy-mm-dd hh:mm") as xw:
        for name, df in sheets.items():
            df.to_excel(xw, sheet_name=name, index=False)
            ws = xw.sheets[name]
            ws.freeze_panes = "A2" if name != "Events" else "E2"
            if len(df):
                ws.auto_filter.ref = ws.dimensions
            for c in ws[1]:
                c.font = Font(bold=True, color="FFFFFF")
                c.fill = PatternFill("solid", fgColor="1F4E78")
                c.alignment = Alignment(vertical="center", wrap_text=True)
            for i, col in enumerate(df.columns, 1):
                longest = max([len(str(col))] + [len(str(v)) for v in df[col].head(300) if v is not None])
                ws.column_dimensions[get_column_letter(i)].width = min(max(10, longest + 2), 60)
            if name == "Events":
                for col in ("Event URL", "Cover Image URL", "Host Avatar URL"):
                    idx = list(df.columns).index(col) + 1
                    for r in range(2, len(df) + 2):
                        cell = ws.cell(r, idx)
                        if cell.value:
                            cell.hyperlink = cell.value
                            cell.font = Font(color="0563C1", underline="single")
    return {k: len(v) for k, v in sheets.items()}


def main(from_raw=False):
    raw_path = OUT_DIR / "offlyn_raw.json"
    if from_raw:
        raw = json.loads(raw_path.read_text(encoding="utf-8"))
    else:
        scraped_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        cities, listing = collect_listing()
        print(f"unique events: {len(listing)}")
        with ThreadPoolExecutor(max_workers=6) as ex:
            details = list(ex.map(fetch_detail, listing))
        raw = {"scraped_at": scraped_at, "cities": cities, "events": details}
        raw_path.write_text(json.dumps(raw, indent=1, ensure_ascii=False), encoding="utf-8")
        print("saved offlyn_raw.json")
    counts = write_excel(raw, OUT_DIR / "offlyn_events.xlsx")
    print("saved offlyn_events.xlsx", counts)


if __name__ == "__main__":
    import sys

    main(from_raw="--from-raw" in sys.argv)
