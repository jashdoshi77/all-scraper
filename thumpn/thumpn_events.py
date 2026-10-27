"""
thumpN (thumpn.com): build the list of events to scrape - ALL of them, whatever their tags or city.

thumpN sits behind Cloudflare, which blocks browsers launched by automation tools but lets a
normally started Chrome through. So the data is read from inside that Chrome (over its debug
port) with ordinary same-origin requests to thumpN's own public API:
  /api/landing-page-events        every live event (id, slug, name, dates)
  /api/events/<evt-id>            city, venue, organiser, dates ("shows")
  /api/events/<evt-id>/inventories  every ticket type with its price and availability, per date
  /api/events/<evt-id>/similar     only used to learn each event's TAGS (MUSIC, NIGHTLIFE, ...):
                                   the tags live on this feed, which returns 20 events per call,
                                   so it is walked for every event; events that never appear in it
                                   have no tag and are recorded as such.

  python thumpn_events.py        # writes thumpn_events_scope.csv/json + prints a summary
Needs the thumpN Chrome from launch_thumpn_chrome.ps1 (port 9227).
"""
import csv
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone

from playwright.sync_api import sync_playwright

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
CDP = "http://localhost:9227"
SCOPE_JSON = os.path.join(HERE, "thumpn_scope.json")
SCOPE_CSV = os.path.join(HERE, "thumpn_events_scope.csv")
IST = timezone(timedelta(hours=5, minutes=30))
HOME_EVENT = "https://thumpn.com/event/9QNJYP/dandiya-nights-2026-police-hockey-stadium-begumpet-hyderabad"


def open_page(ctx):
    """A thumpN tab that has passed Cloudflare's check (same-origin API calls work from it)."""
    pg = ctx.new_page()
    pg.goto("https://thumpn.com/events", wait_until="domcontentloaded", timeout=60000)
    for _ in range(40):                       # wait for the Cloudflare check to finish
        txt = pg.evaluate("document.body ? document.body.innerText.slice(0, 300) : ''")
        if "verifying your browser" not in txt.lower() and len(txt) > 20:
            break
        pg.wait_for_timeout(1000)
    pg.wait_for_timeout(1500)
    return pg


def api(pg, path, tries=5):
    """GET a thumpN API path from inside the page -> (status, parsed json or text)."""
    last = (0, "")
    for k in range(tries):
        r = pg.evaluate("async (u) => { try { const r = await fetch(u, {headers: {'Accept': 'application/json'}}); return {s: r.status, t: await r.text()}; } catch (e) { return {s: 0, t: String(e)}; } }", path)
        last = (r["s"], r["t"])
        if r["s"] == 200:
            try:
                return 200, json.loads(r["t"])
            except Exception:
                return 200, r["t"]
        if r["s"] in (404, 401):
            return r["s"], r["t"]
        time.sleep(3 * (k + 1))               # 403 (Cloudflare) / 429 / 5xx: wait and retry
    return last


def dt(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).astimezone(IST)
    except Exception:
        return None


def tickets_from_inventories(inv):
    """Every (date, ticket, price) that can be bought now, from the inventories answer."""
    out = []
    for sh in inv.get("shows") or []:
        for it in sh.get("inventories") or []:
            if it.get("status") != "available":
                continue
            for pr in it.get("prices") or []:
                if pr.get("status") != "active" or (pr.get("available_count") or 0) <= 0:
                    continue
                amt = ((pr.get("cost") or {}).get("amount"))
                if amt is None:
                    continue
                out.append({"show_id": sh.get("external_id"), "show_start": sh.get("start_time"), "inventory_id": it.get("external_id"),
                            "ticket_name": (it.get("name") or "").strip(), "price_name": (pr.get("name") or "").strip(),
                            "price_id": pr.get("external_id"), "price": float(amt), "available": pr.get("available_count"),
                            "is_season": bool(it.get("is_season"))})
    return out


def pick_tiers(tickets):
    """Cheapest and priciest bookable ticket of the whole event (one if they cost the same)."""
    paid = sorted([t for t in tickets if t["price"] > 0], key=lambda t: (t["price"], t["show_start"] or ""))
    if not paid:
        return []
    if paid[0]["price"] == paid[-1]["price"]:
        return [paid[0]]
    return [paid[0], paid[-1]]


def build_scope(pg, log=print, now=None):
    now = now or datetime.now(IST)
    st, land = api(pg, "/api/landing-page-events")
    if st != 200:
        raise RuntimeError(f"landing list failed: {st} {str(land)[:100]}")
    log(f"{len(land)} events on thumpN")
    # tags: walk the "similar events" feed
    tagmap, seen, queue = {}, set(), [e["id"] for e in land]
    while queue:
        eid = queue.pop(0)
        if eid in seen:
            continue
        seen.add(eid)
        s, j = api(pg, f"/api/events/{eid}/similar?city=global&limit=100", tries=2)
        if s == 200 and isinstance(j, dict):
            for e in j.get("events") or []:
                k = e.get("core_event_external_id")
                if k and k not in tagmap:
                    tagmap[k] = e
                    if k not in seen:
                        queue.append(k)
        time.sleep(0.1)
    log(f"tags found for {sum(1 for e in land if e['id'] in tagmap)} of {len(land)} events")
    scope, dropped = [], []
    for i, e in enumerate(land, 1):
        eid = e["id"]
        s, det = api(pg, f"/api/events/{eid}")
        if s != 200 or not isinstance(det, dict):
            dropped.append((e.get("name"), f"details unavailable ({s})"))
            continue
        ev, loc = det.get("event") or {}, det.get("location") or {}
        venue = ev.get("venue") or {}
        shows = det.get("shows") or []
        starts = [dt(x.get("start_time")) for x in shows if dt(x.get("start_time"))]
        ends = [dt(x.get("end_time")) for x in shows if dt(x.get("end_time"))]
        start, end = (min(starts) if starts else None), (max(ends) if ends else None)
        if end and end < now:
            dropped.append((e.get("name"), "already over"))
            continue
        tg = tagmap.get(eid) or {}
        scope.append({
            "event_id": eid, "code": e.get("external_id"), "name": ev.get("name") or e.get("name"), "slug": ev.get("slug") or e.get("slug"),
            "url": e.get("url"), "city": loc.get("city_name") or venue.get("city") or "", "state": loc.get("state_name") or venue.get("state") or "",
            "venue": venue.get("name") or "", "address": venue.get("address") or "", "organiser": (det.get("organiser") or {}).get("name") or "",
            "event_type": ev.get("event_type") or "", "status": ev.get("status") or "", "n_shows": len(shows),
            "start": start.isoformat(timespec="minutes") if start else "", "end": end.isoformat(timespec="minutes") if end else "",
            "tags": " | ".join(tg.get("tags") or []), "tag": (tg.get("tags") or [""])[0], "tag_source": "similar-events feed" if tg else "none on thumpN",
            "price_label": tg.get("price_label") or "",
        })
        time.sleep(0.1)
        if i % 50 == 0:
            log(f"  details {i}/{len(land)}")
    scope.sort(key=lambda x: (x["city"], x["start"] or "9", x["name"] or ""))
    log(f"in scope: {len(scope)} events | dropped: {len(dropped)}")
    return scope, dropped


COLS = ["event_id", "name", "city", "state", "venue", "organiser", "tag", "tags", "tag_source", "event_type", "status", "n_shows",
        "start", "end", "price_label", "address", "url"]


def write_scope_csv(scope):
    with open(SCOPE_CSV, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=COLS, extrasaction="ignore")
        w.writeheader()
        w.writerows(scope)


if __name__ == "__main__":
    from collections import Counter
    with sync_playwright() as p:
        try:
            browser = p.chromium.connect_over_cdp(CDP)
        except Exception:
            print(f"!! No thumpN Chrome on {CDP}. Start launch_thumpn_chrome.ps1 first.")
            sys.exit(2)
        pg = open_page(browser.contexts[0])
        scope, dropped = build_scope(pg)
        pg.close()
    write_scope_csv(scope)
    json.dump({"ts": time.time(), "scope": scope}, open(SCOPE_JSON, "w", encoding="utf-8"), ensure_ascii=False)
    print("\nby city:", dict(Counter(e["city"] for e in scope).most_common()))
    print("by main tag:", dict(Counter(e["tag"] or "(no tag)" for e in scope).most_common()))
    for n, why in dropped[:10]:
        print("  dropped:", n, "->", why)
    print("CSV:", SCOPE_CSV)
