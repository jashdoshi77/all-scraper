"""
Skillbox: collect the "Handling Fee" (Skillbox's convenience fee) for music /
nightlife / concert / club-gig / Navratri events in Delhi, Mumbai, Bengaluru,
Hyderabad and Goa, through to 31 Dec 2026. Never pays.

  skillbox_events.py   builds the event list (plain API, no browser)
  this script          for each event: cheapest + priciest bookable ticket ->
                       ticket page -> quantity 1 -> Checkout -> read the order
                       summary (the checkout call returns the fee) -> stop there.

Needs a signed-in Chrome with remote debugging on port 9224:
  launch_skillbox_chrome.ps1   (sign in to Skillbox once in that window)
Then:  run_skillbox.ps1   (restarts the script by itself if a browser call hangs)

Resumable: every event's progress is saved; done events and done tickets are skipped.
Results: skillbox_fees.csv (one row per event x ticket tier).
"""
import argparse
import csv
import json
import os
import random
import re
import sys
import time
from collections import Counter
from datetime import datetime, timezone

from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout, Error as PWError

import skillbox_events as sb

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
CDP = "http://localhost:9224"
STATUS_FILE = os.path.join(HERE, "skillbox_events_status.json")
ROWS_FILE = os.path.join(HERE, "skillbox_fees_rows.jsonl")
OUT_CSV = os.path.join(HERE, "skillbox_fees.csv")
COLUMNS = [
    "event_id", "event_name", "city", "tag", "tags", "tag_via", "venue", "address", "event_start", "event_end",
    "ticket_name", "quantity", "ticket_price_each", "ticket_total", "ticket_gst",
    "handling_fee", "handling_fee_base", "handling_fee_gst", "total_payable", "fee_pct_of_ticket",
    "fee_setting_pct", "cover_charge_note", "order_no", "city_label", "captured_at", "event_url",
]
HANG_SECONDS = 150
HANG_EXIT_CODE = 75
ATTEMPTS = 3

_beat = {"t": time.time(), "event": None}


def beat(event=None):
    _beat["t"] = time.time()
    if event is not None:
        _beat["event"] = event


def pace(a=1.5, b=3.0):
    beat()
    time.sleep(random.uniform(a, b))
    beat()


class SessionExpired(Exception):
    pass


class BrowserGone(Exception):
    pass


# --------------------------------------------------------------------------
# State files
# --------------------------------------------------------------------------
def load_status():
    if os.path.exists(STATUS_FILE):
        try:
            return json.load(open(STATUS_FILE, encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {}


def save_status(status):
    tmp = STATUS_FILE + ".tmp"
    json.dump(status, open(tmp, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    os.replace(tmp, STATUS_FILE)


def append_row(row):
    with open(ROWS_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def write_csv():
    rows = {}
    if os.path.exists(ROWS_FILE):
        for line in open(ROWS_FILE, encoding="utf-8"):
            try:
                r = json.loads(line)
                rows[(r["event_id"], r["ticket_name"])] = r       # one row per event x ticket; latest wins
            except (json.JSONDecodeError, KeyError):
                pass
    order = {c: i for i, c in enumerate(sb.CITY_ORDER)}
    ordered = sorted(rows.values(), key=lambda r: (order.get(r["city"], 99), r.get("event_start") or "9",
                                                  r.get("event_name") or "", r.get("ticket_price_each") or 0))
    with open(OUT_CSV, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction="ignore")
        w.writeheader()
        w.writerows(ordered)
    return len(ordered)


def _watchdog():
    """Playwright's evaluate/click have no timeout: a frozen tab can block forever.
    No progress for HANG_SECONDS -> note the event (two hangs = give up on it) and
    exit, so the supervisor restarts the script."""
    import threading

    def run():
        while True:
            time.sleep(5)
            if time.time() - _beat["t"] > HANG_SECONDS:
                eid = _beat["event"]
                try:
                    st = load_status()
                    if eid:
                        e = st.setdefault(str(eid), {})
                        e["hangs"] = e.get("hangs", 0) + 1
                        e["status"] = "error_hung" if e["hangs"] >= 2 else "error"
                        save_status(st)
                except Exception:
                    pass
                print(f"\n!! No progress for {HANG_SECONDS}s on event {eid} - restarting the script.", flush=True)
                os._exit(HANG_EXIT_CODE)
    threading.Thread(target=run, daemon=True).start()


# --------------------------------------------------------------------------
# Tickets of one event (API) and the UI helpers
# --------------------------------------------------------------------------
def bookable_tickets(resp):
    """Tickets that can be bought right now, cheapest first."""
    out = []
    for t in resp.get("data") or []:
        left = t.get("quantity_left")
        if not t.get("bookingStatus") or t.get("coming_soon"):
            continue
        if left is not None and int(left) <= 0:
            continue
        try:
            price = float(t.get("price") or 0)
        except (TypeError, ValueError):
            continue
        out.append({"id": t.get("ticket_id"), "name": re.sub(r"\s+", " ", (t.get("ticket_name") or "").strip()),
                    "price": price, "min_qty": int(t.get("min_purchase_quantity") or 1),
                    "max_qty": int(t.get("max_purchage_quantity") or 9), "free": bool(t.get("is_free_ticket")),
                    "note": (t.get("label_1") or "").strip()})
    out.sort(key=lambda t: t["price"])
    return out


def pick_tiers(tickets):
    """Cheapest and priciest (one if they cost the same)."""
    if not tickets:
        return []
    if len(tickets) == 1 or tickets[0]["price"] == tickets[-1]["price"]:
        return [tickets[0]]
    return [tickets[0], tickets[-1]]


_MARK_SELECT_JS = """(name) => {
    const norm = s => (s || '').replace(/\\s+/g, ' ').trim();
    document.querySelectorAll('[data-sbq]').forEach(e => e.removeAttribute('data-sbq'));
    for (const s of Array.from(document.querySelectorAll('select'))) {
        if (!s.offsetParent || s.disabled) continue;
        // climb while the container still holds only THIS select: the ticket's own row
        let el = s;
        for (let k = 0; k < 9 && el.parentElement; k++) {
            el = el.parentElement;
            if (el.querySelectorAll('select').length !== 1) break;
            const lines = (el.innerText || '').split('\\n').map(norm).filter(Boolean);
            if (lines.includes(name)) { s.setAttribute('data-sbq', '1'); return true; }
        }
    }
    return false;
}"""


def mark_ticket_select(page, name):
    return page.evaluate(_MARK_SELECT_JS, name)


def reveal_and_mark(page, name):
    """Find the quantity box of ticket `name`. Some events fold their tickets under
    day headers ("Day 1 Pass", "Season Pass"): open each header until it shows up."""
    if mark_ticket_select(page, name):
        return True
    heads = page.locator("h6.a-txt")
    n = heads.count()
    for k in range(n):
        beat()
        try:
            change = page.get_by_text("Change", exact=True)
            if change.count() and change.first.is_visible():
                change.first.click(timeout=5000)
                page.wait_for_timeout(600)
            heads = page.locator("h6.a-txt")
            if k >= heads.count():
                break
            heads.nth(k).click(timeout=5000)
            page.wait_for_timeout(900)
        except PWError:
            continue
        if mark_ticket_select(page, name):
            return True
    return False


def parse_booking(body, ticket, qty):
    """The checkout call's answer -> fee fields, or (None, reason)."""
    try:
        j = json.loads(body)
    except Exception:
        return None, "checkout_not_json"
    d = j.get("data") or {}
    if not j.get("success") or "sub_total" not in d:
        return None, f"checkout_rejected:{str(j.get('message') or j.get('guest_error_message') or '')[:60]}"
    fee = d.get("totalIH")
    note = ""
    if fee is None:
        fee = 0
        note = "no handling-fee line in the order"
    return {"fee": float(fee), "fee_base": float(d.get("baseIH") or 0), "fee_gst": float(d.get("taxIH") or 0),
            "sub_total": float(d.get("sub_total") or 0), "pay": float(d.get("pay_amount") or 0),
            "ticket_gst": float(d.get("total_gst_amt") or 0),
            "order_no": d.get("order_no"), "note": note}, ""


def book_one(ctx, page, ev, t, cart):
    """One ticket tier -> row dict, or (None, reason). Stops at the order summary."""
    if t["free"] or t["price"] <= 0:          # second guard: never open checkout for a free ticket
        return None, "free_ticket_not_submitted"
    qty = max(1, t["min_qty"])
    if qty > t["max_qty"]:
        return None, "min_qty_above_max"
    cart.pop("body", None)
    page.goto(ev["url"], wait_until="domcontentloaded", timeout=45000)
    page.wait_for_function("document.querySelectorAll('select').length > 0 || document.querySelectorAll('h6.a-txt').length > 0", timeout=30000)
    page.wait_for_timeout(1200)
    head = page.evaluate("document.body.innerText.slice(0, 500)")
    if "LOGIN/SIGN UP" in head:
        raise SessionExpired("header shows LOGIN/SIGN UP")
    if not reveal_and_mark(page, t["name"]):
        return None, "ticket_not_found_on_page"
    page.locator("select[data-sbq='1']").select_option(str(qty), timeout=8000)
    page.wait_for_timeout(1000)
    btn = page.locator("button:has-text('Checkout')").first
    for _ in range(10):
        if btn.is_enabled():
            break
        page.wait_for_timeout(300)
    btn.click(timeout=8000)
    for _ in range(50):
        beat()
        if cart.get("body"):
            break
        page.wait_for_timeout(400)
    if not cart.get("body"):
        return None, "no_checkout_response"
    parsed, why = parse_booking(cart["body"], t, qty)
    if parsed is None:
        return None, why
    try:
        page.wait_for_url("**/booking/**", timeout=8000)
        page.wait_for_timeout(1200)
        txt = page.evaluate("document.body.innerText")
        if "Continue" in txt and "Confirm & Pay" not in txt and "Confirm your account" in txt and "Sign out" not in txt:
            raise SessionExpired("booking page asks to log in")
    except PWTimeout:
        pass
    # Some events add GST on the ticket itself: sub_total = listed price + that GST.
    expected = t["price"] * qty
    base = parsed["sub_total"] - parsed["ticket_gst"]
    if abs(base - expected) > 1:
        parsed["note"] = (parsed["note"] + f" price on order {parsed['sub_total']:.0f} (GST {parsed['ticket_gst']:.0f}) vs listed {expected:.0f}").strip()
        base = parsed["sub_total"]
    parsed["sub_total"] = base
    pct = round(100 * parsed["fee"] / base, 2) if base else None
    return {
        "event_id": ev["event_id"], "event_name": ev["name"], "city": ev["city"], "tag": ev["tag"], "tags": ev["tags"],
        "tag_via": ev["tag_via"], "venue": ev["venue"], "address": ev["address"],
        "event_start": ev["start"], "event_end": ev["end"],
        "ticket_name": t["name"], "quantity": qty, "ticket_price_each": t["price"], "ticket_total": parsed["sub_total"],
        "ticket_gst": parsed["ticket_gst"], "handling_fee": parsed["fee"], "handling_fee_base": parsed["fee_base"], "handling_fee_gst": parsed["fee_gst"],
        "total_payable": parsed["pay"], "fee_pct_of_ticket": pct, "fee_setting_pct": ev.get("fee_setting_pct"),
        "cover_charge_note": (t["note"] + (" | " + parsed["note"] if parsed["note"] else "")).strip(" |"),
        "order_no": parsed["order_no"], "city_label": ev["city_label"],
        "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "event_url": ev["event_url"],
    }, ""


# --------------------------------------------------------------------------
# One event
# --------------------------------------------------------------------------
def process_event(ctx, ev, st):
    entry = st.setdefault(ev["event_id"], {"status": "in_progress", "tickets": {}})
    entry.setdefault("tickets", {})
    entry["name"], entry["city"] = ev["name"], ev["city"]
    resp = sb.tickets_of(ev["slug"])
    beat()
    tiers_all = bookable_tickets(resp)
    if not (resp.get("data") or []):
        entry["status"] = "skipped_no_tickets"
        print("  no ticket types listed (external / RSVP / not on sale) - skipping")
        return
    if not tiers_all or resp.get("event_sold_out"):
        entry["status"] = "skipped_sold_out"
        print("  nothing bookable right now (sold out / not yet on sale) - skipping")
        return
    # SAFETY: a FREE ticket's checkout completes the booking (no payment step), so
    # free tickets are never sent to checkout. Only paid tickets are, and those stop
    # at an unpaid order.
    free_tiers = [t for t in tiers_all if t["free"] or t["price"] <= 0]
    paid_tiers = [t for t in tiers_all if not (t["free"] or t["price"] <= 0)]
    chosen = pick_tiers(paid_tiers)
    print("  tickets:", [(t["name"], t["price"]) for t in tiers_all][:6], "..." if len(tiers_all) > 6 else "",
          "-> scraping", [t["name"] for t in chosen], ("| free (not submitted): " + str([t["name"] for t in free_tiers[:2]])) if free_tiers else "")
    if free_tiers and (not paid_tiers or free_tiers[0]["price"] <= tiers_all[0]["price"]):
        ft = free_tiers[0]
        if entry["tickets"].get(ft["name"]) != "ok":
            append_row({
                "event_id": ev["event_id"], "event_name": ev["name"], "city": ev["city"], "tag": ev["tag"], "tags": ev["tags"],
                "tag_via": ev["tag_via"], "venue": ev["venue"], "address": ev["address"],
                "event_start": ev["start"], "event_end": ev["end"], "ticket_name": ft["name"], "quantity": 1,
                "ticket_price_each": 0.0, "ticket_total": 0.0, "handling_fee": "", "handling_fee_base": "", "handling_fee_gst": "",
                "total_payable": "", "fee_pct_of_ticket": "", "fee_setting_pct": ev.get("fee_setting_pct"),
                "cover_charge_note": "FREE ticket - checkout deliberately not opened (it would register the booking); fee not measured",
                "order_no": "", "city_label": ev["city_label"],
                "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "event_url": ev["event_url"]})
            entry["tickets"][ft["name"]] = "ok"
        if not chosen:
            entry["status"] = "done"
            return

    page = ctx.new_page()
    page.set_viewport_size({"width": 1300, "height": 2600})
    page.set_default_timeout(20000)
    page.bring_to_front()
    cart = {}

    def on_resp(r):
        if "event-new/event-book" in r.url:
            try:
                cart["body"] = r.text()
            except Exception:
                pass
    page.on("response", on_resp)
    try:
        all_ok = True
        for t in chosen:
            if entry["tickets"].get(t["name"]) == "ok":
                continue
            reason, row = "", None
            for attempt in range(1, ATTEMPTS + 1):
                try:
                    row, reason = book_one(ctx, page, ev, t, cart)
                except SessionExpired:
                    raise
                except PWTimeout as e:
                    row, reason = None, "timeout"
                except PWError as e:
                    if "closed" in str(e):
                        raise BrowserGone(str(e))
                    row, reason = None, "page_error:" + str(e)[:60]
                if row:
                    break
                print(f"  [{t['name']}] attempt {attempt} failed ({reason})")
                pace(2, 4)
            if row:
                append_row(row)
                entry["tickets"][t["name"]] = "ok"
                print(f"  [{t['name']}] ticket Rs{row['ticket_total']:.0f} + handling fee Rs{row['handling_fee']:.0f} "
                      f"({row['fee_pct_of_ticket']}%) = Rs{row['total_payable']:.0f}")
            else:
                entry["tickets"][t["name"]] = "fail:" + reason
                all_ok = False
            pace()
        entry["status"] = "done" if all_ok else "partial"
    finally:
        try:
            page.close()
        except Exception:
            pass


# --------------------------------------------------------------------------
def coverage(scope, st):
    print("\n=== COVERAGE ===")
    for city in sb.CITY_ORDER:
        evs = [e for e in scope if e["city"] == city]
        c = Counter((st.get(e["event_id"], {}).get("status") or "NOT VISITED") for e in evs)
        print(f"  {city:10s} {len(evs):3d} events | " + ", ".join(f"{k}: {v}" for k, v in sorted(c.items())))
    left = [e for e in scope if st.get(e["event_id"], {}).get("status") not in ("done",)]
    if len(left) > 40:       # a partial / test run: don't list every event not visited yet
        left = [e for e in left if st.get(e["event_id"], {}).get("status")]
    for e in left:
        s = st.get(e["event_id"], {})
        print(f"   - {e['city']}: {e['name']} [{s.get('status', 'NOT VISITED')}] {s.get('tickets', '')}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--cities", default=",".join(sb.CITY_ORDER))
    ap.add_argument("--refresh", action="store_true", help="rebuild the event list even if it is recent")
    ap.add_argument("--ids", default="", help="comma-separated event ids (testing)")
    args = ap.parse_args()
    cities = [c.strip() for c in args.cities.split(",") if c.strip()]

    scope_file = os.path.join(HERE, "skillbox_scope.json")
    scope = None
    if os.path.exists(scope_file) and not args.refresh:
        j = json.load(open(scope_file, encoding="utf-8"))
        if time.time() - j.get("ts", 0) < 6 * 3600:
            scope = j["scope"]
            print(f"Using the event list built {int((time.time() - j['ts']) / 60)} min ago ({len(scope)} events).")
    if scope is None:
        scope, _ = sb.build_scope()
        json.dump({"ts": time.time(), "scope": scope}, open(scope_file, "w", encoding="utf-8"), ensure_ascii=False)
        sb.write_scope_csv(scope)
    scope = [e for e in scope if e["city"] in cities]
    if args.ids:
        want = {x.strip() for x in args.ids.split(",") if x.strip()}
        scope = [e for e in scope if e["event_id"] in want]

    status = load_status()
    todo = [e for e in scope if status.get(e["event_id"], {}).get("status") not in ("done", "error_hung")]
    if args.limit:
        todo = todo[:args.limit]
    print(f"{len(todo)} event(s) to process out of {len(scope)} (cities: {cities})\n")

    with sync_playwright() as p:
        try:
            browser = p.chromium.connect_over_cdp(CDP)
        except Exception:
            print(f"!! No Skillbox Chrome is listening on {CDP}. Start launch_skillbox_chrome.ps1, "
                  f"sign in to Skillbox in that window, then rerun.")
            sys.exit(2)
        ctx = browser.contexts[0]
        keepalive = ctx.new_page()           # closing the LAST tab would quit Chrome
        for old in list(ctx.pages):
            if old != keepalive and ("skillboxes.com/events/ticket/" in old.url or "skillboxes.com/booking/" in old.url):
                try:
                    old.close()
                except Exception:
                    pass
        beat()
        _watchdog()

        def run_list(items, label):
            consecutive = 0
            for i, ev in enumerate(items, 1):
                print(f"[{label} {i}/{len(items)}] {ev['city']} / {ev['tag']} / {ev['name'][:60]} ({ev['event_id']})")
                beat(ev["event_id"])
                try:
                    for attempt in (1, 2):
                        try:
                            process_event(ctx, ev, status)
                            break
                        except (SessionExpired, PWTimeout):
                            raise
                        except Exception as e:
                            if not browser.is_connected() or "has been closed" in str(e):
                                raise BrowserGone(str(e))
                            if attempt == 2:
                                raise
                            print(f"  retrying once after {e.__class__.__name__}: {str(e)[:80]}")
                            time.sleep(3)
                    consecutive = 0
                except SessionExpired as e:
                    print(f"\n!! Signed out of Skillbox ({e}). Sign in again in the Skillbox Chrome, then rerun.")
                    save_status(status)
                    return False
                except BrowserGone as e:
                    if status.get(ev["event_id"], {}).get("status") == "in_progress":
                        status.pop(ev["event_id"], None)
                    print(f"\n!! The Skillbox Chrome was closed or crashed ({str(e)[:80]}). Stopping so nothing is wrongly "
                          f"marked as failed. Start it again, sign in, rerun.")
                    save_status(status)
                    return False
                except Exception as e:
                    consecutive += 1
                    status.setdefault(ev["event_id"], {})["status"] = "error"
                    print(f"  ERROR: {e.__class__.__name__}: {str(e)[:150]}")
                    if consecutive >= 6:
                        print("Too many errors in a row - stopping. Progress is saved; rerun to resume.")
                        save_status(status)
                        return False
                save_status(status)
                write_csv()
                pace(3, 5)
            return True

        ok = run_list(todo, "main")
        if ok:
            retry = [e for e in scope if status.get(e["event_id"], {}).get("status") in ("partial", "error", "skipped_sold_out", "skipped_no_tickets")
                     and e in todo]
            if retry and not args.limit:
                print(f"\n--- second pass over {len(retry)} event(s) that were partial / failed / not bookable ---")
                run_list(retry, "retry")
        try:
            keepalive.close()
        except Exception:
            pass
    n = write_csv()
    coverage(scope, status)
    print(f"\nDone for now. CSV: {OUT_CSV} ({n} rows)")


if __name__ == "__main__":
    main()
