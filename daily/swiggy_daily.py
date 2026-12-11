"""Swiggy Scenes daily job: read the sitemap (EVERY Scenes event, all categories and cities), measure the booking fee of the events not yet
final in swiggy/swiggy_master.csv with the site's own cart API (POST payments.swiggy.com/api/v3/dineout/view/DINEOUT, the call the
Proceed button makes; it only builds a cart/bill and never pays), append the rows with scrape_date.

Env: SWIGGY_AUTH  JSON list of Swiggy cookies (tools/export_swiggy_login.py);  SW_HOURS (default 5);  SW_LIMIT test: only N events
Free tickets are never put in a cart; they are recorded as 'not measured'."""
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "swiggy"))
sys.path.insert(0, os.path.join(ROOT, "daily"))
import master  # noqa: E402
import swiggy_scenes_events as ev_lib  # noqa: E402

MASTER = os.path.join(ROOT, "swiggy", "swiggy_master.csv")
COLS = ["scrape_date", "event_id", "event_name", "category", "city", "tags", "venue", "area", "address", "start_ist", "end_ist", "from_price", "cta",
        "event_url", "image_url", "fee_status", "ticket_name", "quantity", "ticket_price_each", "ticket_total", "booking_fee", "total_to_pay", "discount",
        "fee_pct_of_ticket", "fee_flag", "captured_at"]
FINAL = ("measured", "not measured (free ticket)", "not measured (event over)")   # an ended event never comes back: no daily retry
is_done = lambda r: r.get("fee_status") in FINAL
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36"
LAT, LNG = "19.0748", "72.8856"


class SessionExpired(Exception):
    pass


def make_headers(ck):
    return {"User-Agent": UA, "Accept": "*/*", "Content-Type": "application/json", "Origin": "https://www.swiggy.com", "Referer": "https://www.swiggy.com/",
            "lat": "19.07480", "lng": "72.88560", "latitude": "19.07480", "longitude": "72.88560", "version-code": "504", "versioncode": "504",
            "platform": "Swiggy-Dweb", "client-id": "Swiggy-Dweb", "service-line": "DINEOUT", "m_id": "DINEOUT", "marketplacebusinessline": "dineout, dineout",
            "marketplacecategory": "dining, dining", "x-web-checkout-flow": "dineoutcart", "x-checkout-webview": "dweb", "x-client-id": "web-payment",
            "x-origin-id": "dweb", "agent-type": "webview", "x-ixp": "mti,jwt", "showsuccessscreen": "true", "isdarkmodesupported": "true",
            "deviceid": ck["_device_id"], "sid": ck["_sid"], "tid": ck["tid"], "token": ck["token"],
            "Cookie": "; ".join(f"{k}={v}" for k, v in ck.items())}


def post(url, body, headers, tries=4):
    last = ""
    for k in range(tries):
        try:
            req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method="POST")
            return json.loads(urllib.request.urlopen(req, timeout=45).read().decode("utf-8", "replace")), ""
        except urllib.error.HTTPError as e:
            txt = e.read().decode("utf-8", "replace")[:150]
            if e.code in (401, 403) and "waf" not in txt.lower() and "captcha" not in txt.lower():
                raise SessionExpired(f"HTTP {e.code} {txt}")
            last = f"http_{e.code}"
            time.sleep(10 * (k + 1))
        except Exception as e:
            last = str(e)[:80]
            time.sleep(5 * (k + 1))
    return None, last


def show_list(eid, venue, H):
    f = lambda d: d.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    now = datetime.now(timezone.utc)
    end = f(now + timedelta(days=500))
    body = {"request_context": {"request_id": "req_%d_x" % int(time.time() * 1000), "request_time": f(now), "client_id": "SCENES_WEB_CONSUMER_CLIENT"},
            "market_place_context": {"marketplace_id": "1", "business_line_id": "dineout"}, "location_context": {"lat_lng": {"latitude": float(LAT), "longitude": float(LNG)}},
            "event_id": eid, "venue_id": venue, "date_summary_timeRange": {"start_time": f(now), "end_time": end}, "show_timeRange": {"start_time": f(now), "end_time": end},
            "field_mask": "dateSummary,venueDetails,dateGroupedEventShow,dateGroupedEventShow.eventShow.images,dateGroupedEventShow.eventShow.tickets,eventInfo",
            "source": "TicketSelection"}
    return post("https://disc.swiggy.com/scenes/discovery/v1/show/list", body, H)


def cart_bill(venue, show_id, ticket_id, H):
    body = {"cartMetaData": {"requestTimestamp": int(time.time()), "restaurantId": venue, "type": "DineoutCartMetaData", "dealCategory": "EVENTS", "couponCode": None,
                             "restaurantTip": 0, "rewardsWidget": {"rewardsRedeemed": False, "redeemableRewards": 0}, "clientId": "portal"},
            "flowType": "EVENT_BOOKING_CART", "cartType": "DEAL_TICKET_PAYMENT",
            "items": [{"itemId": show_id, "meta": {"variantId": ticket_id}, "quantity": 1, "min": 1, "max": 10, "serviceLine": "DINEOUT"}],
            "location": {"latitude": LAT, "longitude": LNG}}
    return post("https://payments.swiggy.com/api/v3/dineout/view/DINEOUT", body, H)


def base_row(ev, status, url):
    return {"event_id": ev.get("event_id"), "event_name": ev.get("name"), "category": ev.get("category"), "city": ev.get("city"), "tags": ev.get("tags"),
            "venue": ev.get("venue"), "area": ev.get("area"), "address": ev.get("address"), "start_ist": ev.get("start_ist"), "end_ist": ev.get("end_ist"),
            "from_price": ev.get("from_price"), "cta": ev.get("cta"), "event_url": url, "image_url": ev.get("image") or "", "fee_status": status}


def measure(url, category, city, eid, H):
    status, raw = ev_lib.http_get(url)
    time.sleep(random.uniform(1.0, 2.0))
    if status != 200:
        return [{"event_id": eid, "category": category, "city": city, "event_url": url, "fee_status": f"not measured (event page HTTP {status})"}]
    ev = ev_lib.parse_event_page(raw.decode("utf-8", "replace"), url, category, city, eid)
    end = ev.get("end_ist") or ""
    if end and end < datetime.now(ev_lib.IST).strftime("%Y-%m-%d %H:%M"):
        return [base_row(ev, "not measured (event over)", url)]
    if not re.search(r"book", ev.get("cta") or "", re.I):
        return [base_row(ev, f"not measured (no booking button: {(ev.get('cta') or '').strip()[:30]})", url)]
    j, why = show_list(eid, "", H)
    venues = [v["id"] for v in ((j or {}).get("eventShowListing") or {}).get("venueDetails") or []]
    if not venues:
        return [base_row(ev, f"not measured (no venues: {why})", url)]
    tickets = []
    for v in venues:
        jj, why = show_list(eid, v, H)
        for g in ((jj or {}).get("eventShowListing") or {}).get("dateGroupedEventShow") or []:
            for s in g.get("eventShow") or []:
                for t in s.get("tickets") or []:
                    if t.get("status") != "ENTITIES_DISCOVERY_STATE_ON_SALE" or int(t.get("availableInventory") or 0) <= 0:
                        continue
                    price = float(((t.get("price") or {}).get("discountedPrice") or (t.get("price") or {}).get("price") or {}).get("units") or 0)
                    tickets.append({"venue": v, "show": s["id"], "id": t["id"], "name": t.get("name"), "price": price})
        time.sleep(random.uniform(0.5, 1.2))
    if not tickets:
        return [base_row(ev, "not measured (sold out / no ticket on sale)", url)]
    paid = sorted([t for t in tickets if t["price"] > 0], key=lambda t: t["price"])
    free = [t for t in tickets if t["price"] <= 0]
    rows = []
    if free and (not paid or True):
        rows.append({**base_row(ev, "not measured (free ticket)", url), "ticket_name": free[0]["name"], "quantity": 1, "ticket_price_each": 0})
    chosen = [] if not paid else ([paid[0]] if paid[0]["price"] == paid[-1]["price"] else [paid[0], paid[-1]])
    for t in chosen:
        time.sleep(random.uniform(1.5, 3.0))
        j, why = cart_bill(t["venue"], t["show"], t["id"], H)
        try:
            d = j["data"]; pr = d["bill"]["dineoutPricingInfo"]
        except Exception:
            rows.append({**base_row(ev, f"not measured (cart: {why or str(j)[:60]})", url), "ticket_name": t["name"], "ticket_price_each": t["price"]})
            continue
        total = pr.get("totalBillExcludingExtras")
        fee = pr.get("totalFee", 0.0)
        rows.append({**base_row(ev, "measured", url), "ticket_name": t["name"], "quantity": 1, "ticket_price_each": t["price"], "ticket_total": total, "booking_fee": fee,
                     "total_to_pay": pr.get("billToPay"), "discount": pr.get("totalDiscount"), "fee_pct_of_ticket": round(100 * fee / total, 2) if total else "",
                     "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    return rows


def backfill_images(budget_s):
    """Rows measured before the image column existed: read each event page's flyer (hero_image_url), within a time budget."""
    t_end = time.time() + budget_s
    rows = master.read(MASTER)
    todo = {}
    for r in rows:
        if r.get("event_id") and r.get("event_url") and not r.get("image_url"):
            todo.setdefault(r["event_id"], r["event_url"])
    got, tried = {}, 0

    blocked = {"n": 0}                                         # consecutive 403/429: Swiggy is rate-limiting us -> stop at once

    def grab(t):
        eid, url = t
        if blocked["n"] >= 3:
            return ""
        try:
            status, raw = ev_lib.http_get(url)
            time.sleep(random.uniform(1.5, 2.5))
            blocked["n"] = blocked["n"] + 1 if status in (403, 429) else 0
            if status == 200:
                return ev_lib.parse_event_page(raw.decode("utf-8", "replace"), url, "", "", eid).get("image") or ""
        except Exception:
            pass
        return ""
    for _, (eid, url), img in master.parallel(list(todo.items()), grab, 2, t_end):
        tried += 1
        if img:
            got[eid] = img
        if blocked["n"] >= 3:
            print("flyer images: Swiggy is rate-limiting (403/429) - stopping the image fill for today", flush=True)
            break
    n = master.backfill_column(MASTER, COLS, "event_id", "image_url", got)
    print(f"flyer images: {len(todo)} events lacked one, tried {tried}, filled {n} rows (rest tomorrow)", flush=True)


def main():
    t0 = time.time()
    ck = {c["name"]: c["value"] for c in json.loads(os.environ["SWIGGY_AUTH"])}
    H = make_headers(ck)
    entries = []
    for u in ev_lib.read_sitemap_urls():
        m = ev_lib.parse_event_url(u)
        if m:
            entries.append((u, *m[:1], m[2], m[3]))                 # url, category, city, event_id
    done = master.done_keys(master.read(MASTER), "event_id", is_done)
    todo = [e for e in entries if e[3] not in done]
    if os.environ.get("SW_LIMIT"):
        todo = todo[:int(os.environ["SW_LIMIT"])]
    print(f"\nSwiggy Scenes today: {len(entries)} events in the sitemap | already final in master: {len(entries) - len([e for e in entries if e[3] not in done])} | to measure: {len(todo)}", flush=True)
    deadline = t0 + float(os.environ.get("SW_HOURS", "2")) * 3600
    batch = []

    def work(t):
        url, cat, city, eid = t
        try:
            return measure(url, cat, city, eid, H)
        except SessionExpired:
            raise
        except Exception as ex:
            return [{"event_id": eid, "category": cat, "city": city, "event_url": url, "fee_status": f"not measured (error: {type(ex).__name__})"}]
    last = 0
    try:
        for i, (url, cat, city, eid), rows in master.parallel(todo, work, int(os.environ.get("WORKERS", "4")), deadline):
            last = i
            batch += rows
            print(f"[{i}/{len(todo)}] {city} / {cat} / {url.split('/')[-3][:40]} -> " + ", ".join(
                (f"fee {r['booking_fee']} ({r['fee_pct_of_ticket']}%)" if r["fee_status"] == "measured" else r["fee_status"]) for r in rows), flush=True)
            if i % 20 < 4 and len(batch) >= 20:
                master.merge(MASTER, COLS, batch, "event_id", is_done)
                batch = []
    except SessionExpired as ex:
        print(f"!! Swiggy login rejected ({ex}). Log in again and refresh the SWIGGY_AUTH secret.")
        if batch:
            master.merge(MASTER, COLS, batch, "event_id", is_done)
        sys.exit(3)
    if last < len(todo):
        print(f"-- deadline reached: {len(todo) - last} event(s) left for tomorrow --")
    master.merge(MASTER, COLS, batch, "event_id", is_done)
    backfill_images(float(os.environ.get("SW_IMG_MIN", "20")) * 60)
    print(f"zero-fee rows flagged: {master.flag_zero_fee(MASTER, COLS, 'booking_fee', 'ticket_price_each')}")
    rows = master.read(MASTER)
    print(f"master updated | master now {len(rows)} rows, {len({r['event_id'] for r in rows})} events, "
          f"{len({r['event_id'] for r in rows if is_done(r)})} final | took {int(time.time() - t0)}s")


if __name__ == "__main__":
    main()
