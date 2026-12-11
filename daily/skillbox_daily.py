"""Skillbox daily job: list EVERY upcoming event (all cities, all categories, no date cap), measure the handling fee of the events not
yet final in skillbox/skillbox_master.csv with the site's own order API (POST event-new/event-book, the call the Checkout button makes;
it creates an unpaid order and never pays), append the rows with scrape_date.

Env: SKILLBOX_AUTH JSON {token}  (tools/export_skillbox_login.py);  SB_HOURS (default 5);  SB_LIMIT test: only N events
Free tickets are never sent to event-book (a free order completes the booking): recorded as 'not measured'."""
import json
import os
import random
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "skillbox"))
sys.path.insert(0, os.path.join(ROOT, "daily"))
import master  # noqa: E402
import skillbox_events as sb  # noqa: E402
import skillbox_fees as sf  # noqa: E402
import skillbox_seats as ss  # noqa: E402

MASTER = os.path.join(ROOT, "skillbox", "skillbox_master.csv")
COLS = ["scrape_date", "event_id", "event_name", "city", "venue", "address", "tags", "event_start", "event_end", "event_url", "image_url", "fee_status",
        "ticket_name", "quantity", "ticket_price_each", "ticket_total", "ticket_gst", "handling_fee", "handling_fee_base", "handling_fee_gst",
        "total_payable", "fee_pct_of_ticket", "ticket_note", "fee_flag", "order_no", "captured_at"]
SEAT_PENDING = "seat-map event (seat pass pending)"
FINAL = ("measured", "not measured (free ticket)")
is_done = lambda r: r.get("fee_status") in FINAL


class SessionExpired(Exception):
    pass


def book_call(auth, slug, t, qty):
    body = {"slug": slug, "tickets": [{"ticketId": t["id"], "quantity": qty, "ticket_price": t["price"], "ticket_name": t["name"], "is_show_inr": True,
                                       "currency_symbol": "INR", "is_value_required": 0}], "is_show_inr": True, "quantity": None,
            "entry_coupon_code": 0, "uuid": None, "payment_mode": None}
    h = {**sb.HEADERS, "Authorization": auth["token"]}
    last = ""
    for k in range(4):
        try:
            req = urllib.request.Request(sb.API + "event-new/event-book", data=json.dumps(body).encode(), headers=h, method="POST")
            return urllib.request.urlopen(req, timeout=45).read().decode("utf-8", "replace"), ""
        except urllib.error.HTTPError as e:
            txt = e.read().decode("utf-8", "replace")[:150]
            if e.code == 401:
                raise SessionExpired(txt)
            last = f"http_{e.code}"
            time.sleep(10 * (k + 1))
        except Exception as e:
            last = str(e)[:80]
            time.sleep(5 * (k + 1))
    return None, last


def base_row(e, d, status):
    return {"event_id": str(e["EventId"]), "event_name": e.get("event_display_name"), "city": e.get("city_name"),
            "venue": (d or {}).get("venue_name") or e.get("venue_name"), "address": (d or {}).get("venue_address") or e.get("venue_address"),
            "tags": " | ".join([e.get("category") or ""] + [s.get("name") for s in (e.get("subcategories") or []) if s.get("name")]),
            "event_start": (d or {}).get("date_from") or "", "event_end": (d or {}).get("date_to") or "",
            "event_url": f"https://www.skillboxes.com/events/{e['slug']}", "image_url": master.first_url(e.get("image_path") or e.get("image_path_app")),
            "fee_status": status}


def measure(auth, e):
    d = {}
    try:
        d = sb.details_of(e["slug"])
    except Exception:
        pass
    tk = sb.tickets_of(e["slug"])
    tickets = sf.bookable_tickets(tk)
    if not tickets:
        return [base_row(e, d, "not measured (sold out / no bookable ticket)")]
    paid = [t for t in tickets if not t["free"] and t["price"] > 0]
    free = [t for t in tickets if t["free"] or t["price"] <= 0]
    rows = []
    if free and (not paid or min(f["price"] for f in free) <= min(p["price"] for p in paid)):
        rows.append({**base_row(e, d, "not measured (free ticket)"), "ticket_name": free[0]["name"], "quantity": 1, "ticket_price_each": 0})
    for t in sf.pick_tiers(paid):
        qty = max(1, t["min_qty"])
        if qty > t["max_qty"]:
            rows.append({**base_row(e, d, "not measured (min quantity above max)"), "ticket_name": t["name"], "ticket_price_each": t["price"]})
            continue
        time.sleep(random.uniform(1.5, 3.0))
        body, why = book_call(auth, e["slug"], t, qty)
        parsed, why2 = sf.parse_booking(body, t, qty) if body else (None, why)
        if parsed is None:
            seated = bool(d.get("seating_enabled") or d.get("enable_seat"))
            rows.append({**base_row(e, d, SEAT_PENDING if seated else f"not measured ({why2})"), "ticket_name": t["name"], "ticket_price_each": t["price"]})
            if seated:
                break                                           # every tier of a seat-map event needs a seat: do not retry the other tier
            continue
        sub = parsed["sub_total"] - parsed["ticket_gst"]
        note = (t["note"] + " | " + parsed["note"]).strip(" |")
        if abs(sub - t["price"] * qty) > 1:
            sub = parsed["sub_total"]
            note = (note + f" | price on order {sub:.0f} vs listed {t['price'] * qty:.0f}").strip(" |")
        rows.append({**base_row(e, d, "measured"), "ticket_name": t["name"], "quantity": qty, "ticket_price_each": t["price"], "ticket_total": sub,
                     "ticket_gst": parsed["ticket_gst"], "handling_fee": parsed["fee"], "handling_fee_base": parsed["fee_base"],
                     "handling_fee_gst": parsed["fee_gst"], "total_payable": parsed["pay"], "fee_pct_of_ticket": round(100 * parsed["fee"] / sub, 2) if sub else "",
                     "ticket_note": note, "order_no": parsed["order_no"], "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    return rows


def seat_pass(auth, events, deadline):
    """After the normal run: the seat-map events, measured by picking seats on the canvas in a real browser. -> rows."""
    from playwright.sync_api import sync_playwright
    rows = []
    with sync_playwright() as p:
        try:
            pg, close = ss.get_page(p, auth)
        except Exception as ex:
            print(f"seat pass skipped: no browser ({str(ex)[:120]}) - the events stay pending for tomorrow", flush=True)
            return rows
        try:
            for i, e in enumerate(events, 1):
                if time.time() > deadline:
                    print("-- deadline reached: remaining seat-map events wait for tomorrow --")
                    break
                d = {}
                try:
                    d = sb.details_of(e["slug"])
                except Exception:
                    pass
                try:
                    res = ss.measure_seat_event(pg, sb, sf, e)
                except Exception as ex:
                    why = f"{type(ex).__name__}: {str(ex)[:80]}"
                    rows.append({**base_row(e, d, f"not measured (seat pass failed: {why})")})
                    print(f"[seat {i}/{len(events)}] {str(e.get('event_display_name'))[:50]} -> failed ({why})", flush=True)
                    continue
                for name, price, qty, parsed, seats in res:
                    sub = parsed["sub_total"] - parsed["ticket_gst"]
                    rows.append({**base_row(e, d, "measured"), "ticket_name": name, "quantity": qty, "ticket_price_each": price, "ticket_total": sub,
                                 "ticket_gst": parsed["ticket_gst"], "handling_fee": parsed["fee"], "handling_fee_base": parsed["fee_base"],
                                 "handling_fee_gst": parsed["fee_gst"], "total_payable": parsed["pay"],
                                 "fee_pct_of_ticket": round(100 * parsed["fee"] / sub, 2) if sub else "",
                                 "ticket_note": f"seat-map event: cheapest seats picked on the seat map ({seats}); min {qty} seats per order",
                                 "order_no": parsed["order_no"], "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
                print(f"[seat {i}/{len(events)}] {str(e.get('event_display_name'))[:50]} -> " + ", ".join(
                    f"{n}: fee {pr['fee']} on {qty}x{price:g}" for n, price, qty, pr, _ in res), flush=True)
                time.sleep(random.uniform(3, 6))
        finally:
            close()
    return rows


def main():
    t0 = time.time()
    auth = json.loads(os.environ["SKILLBOX_AUTH"])
    allev = sb.list_all_events()
    done = master.done_keys(master.read(MASTER), "event_id", is_done)
    todo = [e for e in allev.values() if str(e["EventId"]) not in done and e.get("slug")]
    if os.environ.get("SB_SLUG"):
        todo = [e for e in allev.values() if e.get("slug") == os.environ["SB_SLUG"]]
    if os.environ.get("SB_LIMIT"):
        todo = todo[:int(os.environ["SB_LIMIT"])]
    print(f"\nSkillbox today: {len(allev)} upcoming events | already final in master: {len(allev) - len([e for e in allev.values() if str(e['EventId']) not in done])} | to measure: {len(todo)}", flush=True)
    deadline = t0 + float(os.environ.get("SB_HOURS", "2")) * 3600
    batch = []

    def work(e):
        try:
            return measure(auth, e)
        except SessionExpired:
            raise
        except Exception as ex:
            return [base_row(e, {}, f"not measured (error: {type(ex).__name__})")]
    last = 0
    try:
        for i, e, rows in master.parallel(todo, work, int(os.environ.get("WORKERS", "4")), deadline):
            last = i
            batch += rows
            print(f"[{i}/{len(todo)}] {e.get('city_name')} / {str(e.get('event_display_name'))[:50]} -> " + ", ".join(
                (f"fee {r['handling_fee']} ({r['fee_pct_of_ticket']}%)" if r["fee_status"] == "measured" else r["fee_status"]) for r in rows), flush=True)
            if i % 20 < 4 and len(batch) >= 20:
                master.merge(MASTER, COLS, batch, "event_id", is_done)
                batch = []
    except SessionExpired as ex:
        print(f"!! Skillbox login rejected ({ex}). Log in again and refresh the SKILLBOX_AUTH secret.")
        if batch:
            master.merge(MASTER, COLS, batch, "event_id", is_done)
        sys.exit(3)
    if last < len(todo):
        print(f"-- deadline reached: {len(todo) - last} event(s) left for tomorrow --")
    seat_ids = {r["event_id"] for r in batch if r.get("fee_status") == SEAT_PENDING}
    if seat_ids:                                                # seat-map events: second pass, after everything else is done
        seat_events = [e for e in todo if str(e["EventId"]) in seat_ids]
        print(f"\nSeat pass: {len(seat_events)} seat-map event(s)", flush=True)
        try:
            got = seat_pass(auth, seat_events, t0 + float(os.environ.get("SB_HOURS", "2")) * 3600 + 1800)
        except Exception as ex:
            print(f"seat pass failed: {type(ex).__name__}: {str(ex)[:150]}")
            got = []
        done_ids = {r["event_id"] for r in got}
        batch = [r for r in batch if r["event_id"] not in done_ids] + got
    master.merge(MASTER, COLS, batch, "event_id", is_done)
    k = master.backfill_column(MASTER, COLS, "event_id", "image_url", {str(e["EventId"]): master.first_url(e.get("image_path") or e.get("image_path_app")) for e in allev.values()})
    print(f"flyer image added to {k} existing rows")

    def page_img(url):
        try:
            time.sleep(random.uniform(0.5, 1.0))
            d = sb.details_of(url.rsplit("/", 1)[-1])
            return master.first_url(d.get("event_cover_image")) or master.first_url(d.get("meta_event_cover_image")) or master.first_url(d.get("event_cover_image_app"))
        except Exception:
            return ""
    master.backfill_by_fetch(MASTER, COLS, "event_id", "event_url", "image_url", page_img, 600, 2, "Skillbox")
    print(f"zero-fee rows flagged: {master.flag_zero_fee(MASTER, COLS, 'handling_fee', 'ticket_price_each')}")
    rows = master.read(MASTER)
    print(f"master updated | master now {len(rows)} rows, {len({r['event_id'] for r in rows})} events, "
          f"{len({r['event_id'] for r in rows if is_done(r)})} final | took {int(time.time() - t0)}s")


if __name__ == "__main__":
    main()
