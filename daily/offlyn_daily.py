"""Offlyn daily job: list every live/upcoming event (global feed + every city feed), fetch the detail of the ones not yet in
offlyn/offlyn_master.csv, append one row per event x ticket tier (with scrape_date).

Offlyn's public API publishes no fee, but its checkout page (offlyn.life/e/<id>/signup) computes it with a fixed formula in the site's own
JavaScript: platform fee = 5% of the ticket price, GST = 18% of that fee (so 5.9% in all), total = price + fee + GST. This was verified against the
live checkout page (Rs1,500 -> Rs75 + Rs13.50; Rs3,999 -> Rs199.95 + Rs35.99), so the fee columns are computed with the same formula and marked
accordingly in fee_status. Free tickets have no fee. (Offlyn has no per-event fee setting in its API.)"""
import datetime as dt
import os
import re
import sys
import urllib.request
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "offlyn"))
sys.path.insert(0, os.path.join(ROOT, "daily"))
import master  # noqa: E402
import scrape_offlyn as so  # noqa: E402

MASTER = os.path.join(ROOT, "offlyn", "offlyn_master.csv")
FEE_NOTE = "computed (Offlyn checkout formula: 5% platform fee + 18% GST on it)"
FREE_NOTE = "no fee (free ticket)"


def fee_fields(price):
    """Offlyn's own checkout formula (same rounding): fee = 5% of the price, GST = 18% of the fee."""
    try:
        p = float(price)
    except (TypeError, ValueError):
        return {"fee_status": "not computed (no price)"}
    if p <= 0:
        return {"fee_status": FREE_NOTE, "platform_fee": 0, "gst_on_fee": 0, "booking_fee": 0, "fee_pct_of_ticket": 0, "total_payable": 0}
    f = round(p * 0.05 + 1e-9, 2)
    g = round(f * 0.18 + 1e-9, 2)
    return {"fee_status": FEE_NOTE, "platform_fee": f, "gst_on_fee": g, "booking_fee": round(f + g, 2), "fee_pct_of_ticket": round(100 * (f + g) / p, 2),
            "total_payable": round(p + f + g, 2)}


def backfill():
    """Rows written before the fee formula was added get their fee columns filled in."""
    rows = master.read(MASTER)
    n = 0
    for r in rows:
        if str(r.get("fee_status", "")).startswith("not captured"):
            r.update(fee_fields(r.get("price_inr")))
            n += 1
    if n:
        master.write(MASTER, COLS, rows)
        print(f"backfilled the fee for {n} existing rows")
COLS = ["scrape_date", "event_id", "short_id", "event_name", "event_url", "image_url", "live_or_upcoming", "event_status", "app_city", "venue_city", "venue_address",
        "start_ist", "end_ist", "n_slots", "category_tags", "host_name", "host_instagram", "host_rating", "free_event", "tier_no", "ticket_name",
        "ticket_description", "price_inr", "capacity", "fee_status", "platform_fee", "gst_on_fee", "booking_fee", "fee_pct_of_ticket", "total_payable"]


def main():
    t0 = time.time()
    backfill()
    cities, listing = so.collect_listing()
    have = {r["event_id"] for r in master.read(MASTER)}
    new = [e for e in listing if e["_id"] not in have]
    print(f"\nOfflyn today: {len(listing)} events | already in master: {len(listing) - len(new)} | to add: {len(new)}")
    details = []
    for i, e in enumerate(new, 1):
        details.append(so.fetch_detail(e))
        time.sleep(0.7)                                     # gentle: one detail request at a time
        if i % 25 == 0:
            print(f"  details {i}/{len(new)}")
    covers = {e["_id"]: (e.get("coverImage") or "") for e in listing}
    rows = []
    if details:
        raw = {"scraped_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "events": details}
        events, tickets = [], []
        for d in details:                                   # one event at a time: a malformed one must not cost the others
            try:
                ev1, _, tk1, _, _, _ = so.build_tables({**raw, "events": [d]})
                events += ev1
                tickets += tk1
            except Exception as ex:
                print(f"  could not parse {d.get('_id')} ({type(ex).__name__}: {ex}) - will retry tomorrow")
        ev = {x["Event ID"]: x for x in events}
        for t in tickets:
            x = ev[t["Event ID"]]
            rows.append({"event_id": x["Event ID"], "short_id": x["Short ID"], "event_name": x["Event Name"], "event_url": x["Event URL"], "image_url": covers.get(x["Event ID"], ""),
                         "live_or_upcoming": x["Live / Upcoming"], "event_status": x["Event Status"], "app_city": x["App City"],
                         "venue_city": x["Venue City"], "venue_address": x["Venue / Address"], "start_ist": x["Start (IST)"], "end_ist": x["End (IST)"],
                         "n_slots": x["# Slots"], "category_tags": x["Category Tags"], "host_name": x["Host Name"], "host_instagram": x["Host Instagram"],
                         "host_rating": x["Host Rating"], "free_event": x["Free Event"], "tier_no": t["Tier #"], "ticket_name": t["Ticket Name"],
                         "ticket_description": (t["Description"] or "")[:300], "price_inr": t["Price (INR)"], "capacity": t["Capacity"],
                         **fee_fields(t["Price (INR)"])})
        seen = {r["event_id"] for r in rows}
        for e in details:                                   # an event whose detail failed still gets a row, so it is retried tomorrow
            if e["_id"] not in seen:
                rows.append({"event_id": e["_id"], "event_name": e.get("name", ""), "fee_status": "detail fetch failed"})
    add, n_new, n_retry, n_skip = master.merge(MASTER, COLS, rows, "event_id", lambda r: r.get("fee_status") != "detail fetch failed")
    k = master.backfill_column(MASTER, COLS, "event_id", "image_url", covers)
    print(f"flyer image added to {k} existing rows")

    def page_img(url):
        try:
            time.sleep(0.5)
            h = urllib.request.urlopen(urllib.request.Request(url, headers=so.HEADERS), timeout=25).read().decode("utf-8", "replace")
            m = re.search(r"https://offlyn-storage[^\"\\ ]+", h)
            return m.group(0) if m else master.og_image(h)
        except Exception:
            return ""
    master.backfill_by_fetch(MASTER, COLS, "event_id", "event_url", "image_url", page_img, 600, 2, "Offlyn")
    all_rows = master.read(MASTER)
    print(f"master updated: +{add} rows | {n_new} new events, {n_retry} retried | master now {len(all_rows)} rows, "
          f"{len({r['event_id'] for r in all_rows})} events | took {int(time.time() - t0)}s")


if __name__ == "__main__":
    main()
