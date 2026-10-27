"""
SortMyScene: collect the "Booking Fees" (SortMyScene's convenience fee) for music /
nightlife events in Delhi, Mumbai, Bengaluru, Hyderabad, Goa, Gurugram, Noida and
Faridabad, through 31 Dec 2026. NEVER pays (never presses "Pay Now").

  sortmyscene_events.py   builds the event list (plain API, no browser)
  this script             for each event: cheapest + priciest PAID ticket -> event page
                          -> Get Tickets -> quantity 1 -> Proceed -> read the Payment
                          summary (the order call returns the fee) -> stop there.

FREE tickets are never taken to the Payment step: a free ticket's order completes the
booking. They are listed in the CSV with the fee marked "not measured".

Needs a signed-in Chrome with remote debugging on port 9225:
  launch_sortmyscene_chrome.ps1   (sign in to SortMyScene once in that window)
Then:  run_sortmyscene.ps1   (restarts the script by itself if a browser call hangs)

Resumable: every event's progress is saved; done events and done tickets are skipped.
Results: sortmyscene_fees.csv (one row per event x ticket tier).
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

import sortmyscene_events as sm

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
CDP = "http://localhost:9225"
STATUS_FILE = os.path.join(HERE, "sortmyscene_events_status.json")
ROWS_FILE = os.path.join(HERE, "sortmyscene_fees_rows.jsonl")
OUT_CSV = os.path.join(HERE, "sortmyscene_fees.csv")
COLUMNS = [
    "event_id", "event_name", "city", "tag", "tags", "tag_via", "venue", "event_start", "event_end", "ticket_name", "ticket_type",
    "quantity", "ticket_price_each", "ticket_total", "booking_fee", "booking_fee_base", "booking_fee_gst", "discount", "total_payable", "pay_at_venue",
    "fee_pct_of_ticket", "fee_setting_pct", "ticket_note", "order_id", "city_label", "captured_at", "event_url",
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
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(status, f, indent=1, ensure_ascii=False)
    for attempt in range(20):        # Windows refuses the swap while another program has the file open
        try:
            os.replace(tmp, STATUS_FILE)
            return
        except PermissionError:
            time.sleep(0.5)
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
    order = {c: i for i, c in enumerate(sm.CITY_ORDER)}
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
# Tickets of one event (API)
# --------------------------------------------------------------------------
def bookable_tickets(ev_json):
    """Paid tickets that can be bought right now, cheapest first. -> (paid, free_names, reason_if_none)"""
    paid, free = [], []
    now = datetime.now(sm.IST)
    all_t = {x.get("_id"): x for x in (ev_json.get("tickets") or [])}

    def sold_out(x):
        cap = x.get("maxQty")
        return cap is not None and (cap - (x.get("soldQty") or 0) - (x.get("heldQty") or 0)) <= 0

    for t in ev_json.get("tickets") or []:
        if not t.get("isActive", True) or t.get("markComing") or t.get("showTicket") is False or t.get("onGround"):
            continue
        # a later phase ("Phase 2 ...") only appears once the ticket it follows is sold out
        prev = t.get("activateAfterTicketID")
        if prev and prev in all_t and not sold_out(all_t[prev]):
            continue
        cap = t.get("maxQty")
        if cap is not None and (cap - (t.get("soldQty") or 0) - (t.get("heldQty") or 0)) <= 0:
            continue
        exp = t.get("expiryTime") if t.get("showExpiry") else None   # expiryTime alone is often a stale past date
        if exp:
            d = sm.ms_to_dt(exp)
            if d and d < now:
                continue
        try:
            price = float(t.get("ticket_price") or 0)
        except (TypeError, ValueError):
            continue
        item = {"id": t.get("_id"), "name": re.sub(r"\s+", " ", (t.get("ticket_name") or "").strip()), "price": price,
                "type": t.get("ticketType"), "note": re.sub(r"\s+", " ", (t.get("extra_info") or "").strip())[:160],
                "cover": t.get("cover_amount") or 0}
        (free if price <= 0 else paid).append(item)
    paid.sort(key=lambda t: t["price"])
    return paid, free


def pick_tiers(tickets):
    """Cheapest and priciest (one if they cost the same)."""
    if not tickets:
        return []
    if len(tickets) == 1 or tickets[0]["price"] == tickets[-1]["price"]:
        return [tickets[0]]
    return [tickets[0], tickets[-1]]


_MARK_SELECT_JS = """([name, price]) => {
    const norm = s => (s || '').replace(/\\s+/g, ' ').trim().toLowerCase();
    const want = norm(name);
    document.querySelectorAll('[data-smq]').forEach(e => e.removeAttribute('data-smq'));
    // every ticket row on the page whose name matches (names can repeat with different prices)
    const cands = [];
    for (const s of Array.from(document.querySelectorAll('select'))) {
        if (!s.offsetParent || s.disabled) continue;
        // climb while the container still holds only THIS select: the ticket's own row
        let el = s;
        for (let k = 0; k < 9 && el.parentElement; k++) {
            el = el.parentElement;
            if (el.querySelectorAll('select').length !== 1) break;
            const lines = (el.innerText || '').split('\\n').map(norm).filter(Boolean);
            if (lines.includes(want)) { cands.push({s: s, text: (el.innerText || '').replace(/,/g, '')}); break; }
        }
    }
    if (!cands.length) return false;
    let pick = null;
    if (price != null) {
        const re = new RegExp('rs\\\\.?\\\\s*' + Math.round(price) + '(?![0-9])', 'i');
        pick = cands.find(c => re.test(c.text));
    }
    if (!pick && cands.length === 1) pick = cands[0];     // a unique name: the price shown may be formatted differently
    if (!pick) return false;
    pick.s.setAttribute('data-smq', '1');
    return true;
}"""


_TABS_JS = """() => {
    const out = [];
    for (const e of document.querySelectorAll('*')) {
        if (e.children.length) continue;
        const t = (e.innerText || '').replace(/\\s+/g, ' ').trim();
        if (/^(tables|festival pass|season pass|all days|all passes|passes|\\d{1,2}(st|nd|rd|th)\\s+[a-z]{3,9})$/i.test(t) && e.offsetParent && !out.includes(t)) out.push(t);
    }
    return out;
}"""

_SOLD_OUT_JS = """(name) => {
    const norm = s => (s || '').replace(/\\s+/g, ' ').trim().toLowerCase();
    const want = norm(name);
    for (const e of document.querySelectorAll('*')) {
        if (e.children.length || norm(e.innerText) !== want) continue;
        let el = e;
        for (let k = 0; k < 8 && el.parentElement; k++) {
            el = el.parentElement;
            if (el.querySelectorAll('select').length > 0) break;
            if (/sold out/i.test(el.innerText || '') && (el.innerText || '').length < 900) return true;
        }
    }
    return false;
}"""


def find_ticket(page, name, price=None):
    """Find the quantity box of ticket `name`. Tickets can sit on other tabs: "Tables",
    "Festival Pass", or one tab per day ("31st Oct", "1st Nov"): open each until it shows up.
    -> (True, "") | (False, "sold_out_on_page" | "ticket_not_found_on_page")"""
    if page.evaluate(_MARK_SELECT_JS, [name, price]):
        return True, ""
    labels = page.evaluate(_TABS_JS)
    # day chips ("14th Oct") and pass tabs first, the "Tables" tab last: from the Tables tab
    # the day chips no longer switch the ticket list
    labels.sort(key=lambda s: (s.lower() == "tables"))
    for label in labels:
        beat()
        try:
            if label.lower() == "tables" or re.match(r"^\d", label):
                try:      # make sure we are on the Tickets tab before picking a day
                    page.locator("text='Tickets'").last.click(timeout=1500)
                    page.wait_for_timeout(300)
                except PWError:
                    pass
            page.get_by_text(label, exact=True).first.click(timeout=4000)
            page.wait_for_timeout(1000)
        except PWError:
            continue
        if page.evaluate(_MARK_SELECT_JS, [name, price]):
            return True, ""
    if page.evaluate(_SOLD_OUT_JS, name):
        return False, "sold_out_on_page"
    return False, "ticket_not_found_on_page"


def parse_order(body, ticket, qty):
    try:
        j = json.loads(body)
    except Exception:
        return None, "order_not_json"
    if "totalConv" not in j and "amount" not in j:
        return None, "order_rejected:" + str(j.get("message") or j.get("error") or "")[:60]
    sales = float(j.get("sales") or 0)
    if sales <= 0:
        # a free order: not the paid ticket we wanted (e.g. a free ticket with the same name). Never recorded as a fee.
        return None, "free_order_rejected"
    fee = float(j.get("totalConv") or 0)
    base = float(j.get("base") or 0)
    amount = float(j.get("amount") or 0)
    # amount = ticket + booking fee - discount (SortMyScene's "smsDiscount" / offers)
    return {"sales": sales, "fee": fee, "base": base, "gst": round(fee - base, 2), "amount": amount,
            "discount": max(0.0, round(sales + fee - amount, 2)), "offline": float(j.get("offlineAmount") or 0),
            "order_id": j.get("orderID")}, ""


def book_one(page, ev, t, order):
    """One paid ticket tier -> (row, "") or (None, reason). Stops at the Payment summary: never pays."""
    if t["price"] <= 0:                                  # second guard: never take a free ticket to Payment
        return None, "free_ticket_not_submitted"
    order.pop("body", None)
    page.goto(ev["url"], wait_until="domcontentloaded", timeout=45000)
    page.wait_for_function("document.body && document.body.innerText.length > 80", timeout=30000)
    page.wait_for_timeout(1200)
    head = page.evaluate("document.body.innerText.slice(0, 400)")
    if "Logout" not in page.evaluate("document.body.innerText.slice(0, 1500)") and "Login" in head:
        raise SessionExpired("header shows Login")
    page.get_by_text("Get Tickets", exact=True).first.click(timeout=15000)
    try:
        page.wait_for_function("document.querySelectorAll('select').length > 0", timeout=25000)
    except PWTimeout:
        pass            # an event with only table tickets has no quantity box on the first tab
    page.wait_for_timeout(1000)
    found, why = find_ticket(page, t["name"], t["price"])
    if not found:
        return None, why
    page.locator("select[data-smq='1']").select_option("1", timeout=8000)
    page.wait_for_timeout(1000)
    page.get_by_text("Proceed", exact=True).last.click(timeout=10000)
    for _ in range(50):
        beat()
        if order.get("body"):
            break
        page.wait_for_timeout(400)
    if not order.get("body"):
        return None, "no_order_response"
    parsed, why = parse_order(order["body"], t, 1)
    if parsed is None:
        return None, why
    shown = ""
    try:
        page.wait_for_timeout(1500)
        m = re.search(r"Booking Fees\s*₹\s*([\d,.]+)", page.evaluate("document.body.innerText"))
        shown = m.group(1) if m else ""
        if "Pay Now" not in page.evaluate("document.body.innerText"):
            pass
    except PWError:
        pass
    note = t["note"]
    if abs(parsed["sales"] - t["price"]) > 1 and parsed["offline"] <= 0 and t.get("type") != "Table":
        # not a pay-now / pay-at-venue split, yet the price differs: probably a different ticket with the same name
        return None, f"wrong_ticket_selected (order {parsed['sales']:.0f} vs listed {t['price']:.0f})"
    if abs(parsed["sales"] - t["price"]) > 1:
        note = (note + f" | price on order {parsed['sales']:.0f} vs listed {t['price']:.0f}").strip(" |")
    if shown and abs(float(shown.replace(",", "")) - parsed["fee"]) > 0.6:
        note = (note + f" | page shows fee {shown}").strip(" |")
    pct = round(100 * parsed["fee"] / parsed["sales"], 2) if parsed["sales"] else None
    return {
        "event_id": ev["event_id"], "event_name": ev["name"], "city": ev["city"], "tag": ev["tag"], "tags": ev["tags"],
        "tag_via": ev["tag_via"], "venue": ev["venue"], "event_start": ev["start"], "event_end": ev["end"],
        "ticket_name": t["name"], "ticket_type": t["type"], "quantity": 1, "ticket_price_each": t["price"],
        "ticket_total": parsed["sales"], "booking_fee": parsed["fee"], "booking_fee_base": parsed["base"],
        "booking_fee_gst": parsed["gst"], "discount": parsed["discount"], "total_payable": parsed["amount"], "pay_at_venue": parsed["offline"], "fee_pct_of_ticket": pct,
        "fee_setting_pct": ev.get("fee_setting_pct"), "ticket_note": note, "order_id": parsed["order_id"],
        "city_label": ev["city_label"], "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "event_url": ev["url"],
    }, ""


# --------------------------------------------------------------------------
# One event
# --------------------------------------------------------------------------
def process_event(ctx, ev, st):
    entry = st.setdefault(ev["event_id"], {"status": "in_progress", "tickets": {}})
    entry.setdefault("tickets", {})
    entry["name"], entry["city"] = ev["name"], ev["city"]
    raw = sm.get_json("/events/tickets?name=" + ev["slug"])
    data = raw.get("event") or {}
    beat()
    if not data and raw.get("redirect"):
        entry["status"] = "skipped_redirect"
        print("  SortMyScene redirects this event elsewhere (no tickets sold on SortMyScene) - skipping")
        return
    if data.get("eventSoldOut"):
        entry["status"] = "skipped_sold_out"
        print("  event is sold out - skipping")
        return
    if data.get("inviteOnly") or str(data.get("purchaseMode", "open")).lower() != "open":
        entry["status"] = "skipped_not_open"
        print(f"  not open for purchase (purchaseMode={data.get('purchaseMode')}, inviteOnly={data.get('inviteOnly')}) - skipping")
        return
    if str(data.get("paymentMode", "Online")).lower() != "online":
        entry["status"] = "skipped_offline_payment"
        print(f"  payment mode is {data.get('paymentMode')!r} (no online checkout) - skipping")
        return
    try:
        ev["fee_setting_pct"] = round(100 * float(sm.post_json("/events/eventId-v2", {"name": ev["slug"], "draft": None}).get("fees")), 2)
    except Exception:
        ev["fee_setting_pct"] = ""
    paid, free = bookable_tickets(data)
    if not (data.get("tickets") or []):
        entry["status"] = "skipped_no_tickets"
        print("  no ticket types listed - skipping")
        return
    # SAFETY: free tickets are never sent to Payment (their order completes the booking).
    if free and (not paid or free[0]["price"] <= paid[0]["price"]):
        ft = free[0]
        if entry["tickets"].get(ft["name"]) != "ok":
            append_row({
                "event_id": ev["event_id"], "event_name": ev["name"], "city": ev["city"], "tag": ev["tag"], "tags": ev["tags"],
                "tag_via": ev["tag_via"], "venue": ev["venue"], "event_start": ev["start"], "event_end": ev["end"],
                "ticket_name": ft["name"], "ticket_type": ft["type"], "quantity": 1, "ticket_price_each": 0.0, "ticket_total": 0.0,
                "booking_fee": "", "booking_fee_base": "", "booking_fee_gst": "", "total_payable": "", "fee_pct_of_ticket": "",
                "fee_setting_pct": ev.get("fee_setting_pct"),
                "ticket_note": "FREE ticket - Payment step deliberately not opened (it would complete the booking); fee not measured",
                "order_id": "", "city_label": ev["city_label"],
                "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "event_url": ev["url"]})
            entry["tickets"][ft["name"]] = "ok"
    if not paid:
        entry["status"] = "done" if free else "skipped_sold_out"
        print("  only free tickets" if free else "  nothing bookable right now - skipping")
        return
    sold_out = set()          # tickets that turn out to be unavailable on the page (this run only)
    chosen = pick_tiers([t for t in paid if t["name"] not in sold_out])
    print("  tickets:", [(t["name"], t["price"]) for t in paid][:6], "..." if len(paid) > 6 else "",
          "-> scraping", [t["name"] for t in chosen], ("| free (not submitted): " + str([t["name"] for t in free[:2]])) if free else "")

    page = ctx.new_page()
    page.set_viewport_size({"width": 1300, "height": 2600})
    page.set_default_timeout(20000)
    page.bring_to_front()
    order = {}

    def on_resp(r):
        if "/payment/generate-order" in r.url:
            try:
                order["body"] = r.text()
            except Exception:
                pass
    page.on("response", on_resp)
    try:
        all_ok = True
        rounds = 0
        while chosen and rounds < 8:
            rounds += 1
            swapped = False
            for t in chosen:
                if entry["tickets"].get(t["name"]) == "ok":
                    continue
                reason, row = "", None
                for attempt in range(1, ATTEMPTS + 1):
                    try:
                        row, reason = book_one(page, ev, t, order)
                    except SessionExpired:
                        raise
                    except PWTimeout:
                        row, reason = None, "timeout"
                    except PWError as e:
                        if "closed" in str(e):
                            raise BrowserGone(str(e))
                        row, reason = None, "page_error:" + str(e)[:60]
                    if row or reason == "sold_out_on_page" or (reason == "ticket_not_found_on_page" and attempt >= 2):
                        break
                    print(f"  [{t['name']}] attempt {attempt} failed ({reason})")
                    pace(2, 4)
                if row:
                    append_row(row)
                    entry["tickets"][t["name"]] = "ok"
                    print(f"  [{t['name']}] ticket Rs{row['ticket_total']:.0f} + booking fee Rs{row['booking_fee']:.2f} "
                          f"({row['fee_pct_of_ticket']}%) = Rs{row['total_payable']:.2f}")
                elif reason in ("sold_out_on_page", "ticket_not_found_on_page"):
                    # the API lists it as available but the page doesn't offer it (sold out, or a later phase
                    # that hasn't opened): use the next cheapest / priciest that IS on the page instead
                    entry["tickets"][t["name"]] = "sold_out" if reason == "sold_out_on_page" else "not_on_page"
                    sold_out.add(t["name"])
                    print(f"  [{t['name']}] is not available on the page ({reason}) - choosing the next one")
                    swapped = True
                    break
                else:
                    entry["tickets"][t["name"]] = "fail:" + reason
                    all_ok = False
                pace()
            if not swapped:
                break
            chosen = pick_tiers([x for x in paid if x["name"] not in sold_out])
            all_ok = True
        if not chosen:
            entry["status"] = "skipped_sold_out"
            print("  every paid ticket is sold out on the page - skipping")
        else:
            entry["status"] = "done" if all_ok else "partial"
    finally:
        try:
            page.goto("about:blank")      # leave the Payment page; nothing is ever paid
        except Exception:
            pass
        try:
            page.close()
        except Exception:
            pass


# --------------------------------------------------------------------------
def coverage(scope, st):
    print("\n=== COVERAGE ===")
    for city in sm.CITY_ORDER:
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
    ap.add_argument("--cities", default=",".join(sm.CITY_ORDER))
    ap.add_argument("--refresh", action="store_true", help="rebuild the event list even if it is recent")
    ap.add_argument("--ids", default="", help="comma-separated event ids (testing)")
    args = ap.parse_args()
    cities = [c.strip() for c in args.cities.split(",") if c.strip()]

    scope = None
    if os.path.exists(sm.SCOPE_JSON) and not args.refresh:
        j = json.load(open(sm.SCOPE_JSON, encoding="utf-8"))
        if time.time() - j.get("ts", 0) < 6 * 3600:
            scope = j["scope"]
            print(f"Using the event list built {int((time.time() - j['ts']) / 60)} min ago ({len(scope)} events).")
    if scope is None:
        scope, _ = sm.build_scope()
        json.dump({"ts": time.time(), "scope": scope}, open(sm.SCOPE_JSON, "w", encoding="utf-8"), ensure_ascii=False)
        sm.write_scope_csv(scope)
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
            print(f"!! No SortMyScene Chrome is listening on {CDP}. Start launch_sortmyscene_chrome.ps1, "
                  f"sign in to SortMyScene in that window, then rerun.")
            sys.exit(2)
        ctx = browser.contexts[0]
        keepalive = ctx.new_page()           # closing the LAST tab would quit Chrome
        for old in list(ctx.pages):
            if old != keepalive and re.search(r"sortmyscene\.com/event/", old.url):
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
                    print(f"\n!! Signed out of SortMyScene ({e}). Sign in again in the SortMyScene Chrome, then rerun.")
                    save_status(status)
                    return False
                except BrowserGone as e:
                    if status.get(ev["event_id"], {}).get("status") == "in_progress":
                        status.pop(ev["event_id"], None)
                    print(f"\n!! The SortMyScene Chrome was closed or crashed ({str(e)[:80]}). Stopping so nothing is wrongly "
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
