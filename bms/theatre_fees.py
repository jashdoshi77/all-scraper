"""
BookMyShow THEATRE (plays): cheapest + priciest ticket and its convenience fee, per event.

  1. Discover: every event on /explore/plays-<city> for each city, from the explore feed
     UNION the links rendered on the page, so no event is missed. Every discovered event
     gets a row in the results, with a status, even if it could not be measured.
  2. Per event: open it -> Book Now -> first venue/date/show -> list the ticket tiers.
     Seat-map events: quantity 1 -> click the tier -> click seats until the footer
     "Total" equals the tier's price (that check, not pixel colour, is what proves the
     right tier was chosen) -> Proceed -> order-summary.
     No-seat-map events: Add on the tier -> Proceed -> order-summary.
  3. Read ticket price / convenience fee / order total off the order-summary page.
  Never pays. Free (Rs 0) tiers are not taken to checkout.

  bms/launch_automation_chrome.sh        # once; sign in to BookMyShow in that window
  .venv/bin/python -u bms/theatre_fees.py            # all cities
  BMS_CITIES=mumbai,delhi .venv/bin/python -u bms/theatre_fees.py
  .venv/bin/python -u bms/theatre_fees.py --limit 5  # first 5 events only (smoke test)
"""
import os
os.environ["BMS_JOB"] = "theatre"
import argparse
import base64
import csv
import json
import re
import sys
import time

import automate_events as A
from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS_CSV = os.path.join(HERE, "theatre_fees.csv")
DISCOVERY_CACHE = os.path.join(HERE, "theatre_discovered_events.json")
CITIES = [c.strip() for c in os.environ.get("BMS_CITIES", ",".join(A.TARGET_CITIES)).split(",") if c.strip()]
SEAT_GAP_BASE = float(os.environ.get("BMS_SEAT_GAP", "20"))   # min seconds between seat-page loads (BMS rate-limits them)
SEAT_GAP = [SEAT_GAP_BASE]                                    # adaptive: doubles after a rate-limit, decays after successes
SEAT_GAP_MAX = 90.0
RATE_LIMIT_QUIET = [10 * 60, 15 * 60, 20 * 60, 30 * 60, 45 * 60, 60 * 60]   # seat-map-only phase: failed probes buy nothing   # silence after a 429, by attempt (more requests while limited only prolong it)
SEAT_STATS = {"seen": 0, "replayed": 0}       # throttled seat-map requests this event: all / answered from memory
SEAT_CACHE = {}                    # url -> (body, content-type) of this event's seat-map data, replayed on the 2nd tier's load
CURRENT_BOX = [None]               # the active event's response watcher (carries the 429 flag)
A.MIN_DELAY, A.MAX_DELAY = [float(x) for x in os.environ.get("BMS_PACE", "0.8,1.6").split(",")]   # pause between actions
PRICE_RE = re.compile(r"^₹\s?([\d,]+(?:\.\d+)?)$")
MONEY = r"₹\s?([\d,]+(?:\.\d+)?)"
LISTINGS = [("plays", "Theatre"), ("comedy-shows", "Comedy")]   # BMS explore slug -> category label
MAX_ATTEMPTS = 3                    # real failures per event, across restarts (rate-limited attempts do not count)
FAIL_STATUSES = ("partial", "error", "skipped_no_tiers", "skipped_no_date", "skipped_no_book_now", "skipped_booking_refused",
                 "skipped_no_bookable_show")
COLS = ["eventName", "category", "attempts", "city", "listedIn", "venueCity", "feedVenue", "feedLanguage", "flow", "status", "note",
        "showDateTime", "venueName",
        "feeModel", "minTier", "minPrice", "minFee", "minOrderTotal", "minFeeSource",
        "maxTier", "maxPrice", "maxFee", "maxOrderTotal", "maxFeeSource",
        "tiersSeen", "capturedAt", "url"]

_last_seat_load = [0.0]
REUSE_PAGE = [None]
CDP_SESSION = [None]


def num(s):
    return float(s.replace(",", "")) if s else None


# ------------------------------------------------------------------ results store
def load_state():
    p = os.path.join(HERE, "processed_theatre.json")
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}


def save_state(state):
    p = os.path.join(HERE, "processed_theatre.json")
    json.dump(state, open(p + ".tmp", "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    os.replace(p + ".tmp", p)


def write_csv(state):
    with open(RESULTS_CSV, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=COLS, extrasaction="ignore")
        w.writeheader()
        for url, e in state.items():
            w.writerow({**e, "url": url})


# ------------------------------------------------------------------ order summary
def read_order_summary(page):
    """-> dict(ticketsPrice, fee, orderTotal, showDateTime, venueName) or None."""
    for _ in range(10):
        txt = page.evaluate("document.body.innerText")
        fee = re.search(r"convenience\s*fees?[^₹\n]*\n?\s*" + MONEY, txt, re.I)
        if fee and "order-summary" in page.url:
            tix = re.search(r"ticket\(s\)\s*price[^₹\n]*\n?\s*" + MONEY, txt, re.I)
            tot = re.search(r"(?:order\s*total|amount\s*payable)[^₹\n]*\n?\s*" + MONEY, txt, re.I)
            line = next((l for l in txt.split("\n") if l.count("|") >= 2 and re.search(r"\d{1,2}:\d{2}\s?(AM|PM)", l, re.I)), "")
            parts = [x.strip() for x in line.split("|")]
            return {"ticketsPrice": num(tix.group(1)) if tix else None, "fee": num(fee.group(1)),
                    "orderTotal": num(tot.group(1)) if tot else None,
                    "showDateTime": " ".join(parts[1:3]) if len(parts) >= 3 else "", "venueName": parts[0]}
        page.wait_for_timeout(700)
    return None


# ------------------------------------------------------------------ seat-map helpers
def watch_showinfo(page):
    """Collect which prices are sold out, from the seat page's own showinfo call."""
    box = {"sold_out": set(), "seen": False, "limited": False, "book_err": 0}

    def on_resp(r):
        if any(k in r.url for k in ("seatLayout/showinfo", "v1/layoutDrawing", "v1/seatLayout?")):
            SEAT_STATS["seen"] += 1
        if "/tickets/book/" in r.url and r.request.method == "POST":
            box["book_err"] = r.status if r.status >= 400 else 0     # e.g. 424 / #76105: that seat could not be held
        if r.status == 429 and any(k in r.url for k in ("seatLayout", "layoutDrawing", "getEventTicketLock")):
            box["limited"] = True           # BMS: "Rate limit exceeded"
            return
        if "seatLayout/showinfo" not in r.url:
            return
        try:
            detail = r.json()["data"]["detail"]
        except Exception:
            return
        box["seen"] = True
        for price, areas in detail.items():
            if all(a.get("isSoldOut") or a.get("SeatsAvail") == "N" for a in areas.values()):
                box["sold_out"].add(float(price))
    def on_done(req):
        # cache the seat-map bodies once the request has fully finished (reading at header time fails for big bodies)
        if any(k in req.url for k in ("seatLayout/showinfo", "v1/layoutDrawing", "v1/seatLayout?")):
            try:
                resp = req.response()
                if resp and resp.status == 200:
                    SEAT_CACHE[_ckey(req.url)] = (resp.body(), resp.headers.get("content-type", "application/json"))
            except Exception:
                pass
    page.on("response", on_resp)
    page.on("requestfinished", on_done)
    box["handler"] = on_resp
    box["handler2"] = on_done
    return box


def seat_quantity_and_confirm(page):
    """Seat page: pick 1 in the 'How many people?' popup and confirm it (popup has its own Proceed)."""
    for _ in range(30):                      # popup, or (already confirmed) the tier list / footer
        txt = page.evaluate("document.body.innerText")
        if re.search(r"how many people|Category\s|\bTotal\b|\d+ seats", txt, re.I):
            break
        if A.seat_page_bounced(page):
            return False
        page.wait_for_timeout(500)
    else:
        return False
    for _ in range(3):
        if not re.search(r"how many people", page.evaluate("document.body.innerText"), re.I):
            return True
        box = page.evaluate(A._SEAT_QTY_JS, 1)
        if box:
            page.mouse.click(box["x"], box["y"])
            page.wait_for_timeout(500)
        try:
            page.get_by_text("Proceed", exact=True).first.click(timeout=3000)
        except PWTimeout:
            pass
        page.wait_for_timeout(1500)
    return not re.search(r"how many people", page.evaluate("document.body.innerText"), re.I)


def seat_tiers(page, sold_out):
    """[(name, price)] cheapest first, from the category cards ("Category 9" / "₹999")."""
    lines = [l.strip() for l in page.evaluate("document.body.innerText").split("\n") if l.strip()]
    out = {}
    for i in range(1, len(lines)):
        m = PRICE_RE.match(lines[i])
        if m and not PRICE_RE.match(lines[i - 1]) and lines[i - 1] not in ("Prices", "Total", "Sold Out", "Login to Proceed"):
            price = num(m.group(1))
            if price not in sold_out:
                out.setdefault(price, lines[i - 1])
    return sorted(((n, p) for p, n in out.items()), key=lambda t: t[1])


def seat_total(page):
    m = re.search(r"\bTotal\s*\n?\s*" + MONEY, page.evaluate("document.body.innerText"))
    return num(m.group(1)) if m else None


def seat_clear(page):
    try:
        page.get_by_text("Clear Selection", exact=True).first.click(timeout=2000)
        page.wait_for_timeout(700)
    except PWTimeout:
        pass


_SEAT_CELLS_JS = """async ([b64, cssW, minX, maxX, minY, cell, dens]) => {
    // Seats are pastel circles, one hue per price tier. Sold-out / background pixels are grey (r~g~b).
    const img = new Image(); img.src = 'data:image/png;base64,' + b64; await img.decode();
    const c = document.createElement('canvas'); c.width = img.width; c.height = img.height;
    const ctx = c.getContext('2d'); ctx.drawImage(img, 0, 0);
    const W = c.width, H = c.height, d = ctx.getImageData(0, 0, W, H).data, sc = W / cssW;
    const S = Math.round(cell * sc), cells = [];
    for (let y = Math.round(minY * sc); y + S <= H; y += S)
        for (let x = Math.round(minX * sc); x + S <= Math.min(W, maxX * sc); x += S) {
            let n = 0, r = 0, g = 0, b = 0;
            for (let yy = y; yy < y + S; yy += 2) for (let xx = x; xx < x + S; xx += 2) {
                const i = (yy * W + xx) * 4, R = d[i], G = d[i + 1], B = d[i + 2];
                const mx = Math.max(R, G, B), mn = Math.min(R, G, B);
                if (mx - mn >= 14 && mx > 140) { n++; r += R; g += G; b += B; }
            }
            if (n > (S / 2) * (S / 2) * dens) {
                r /= n; g /= n; b /= n;
                cells.push({n, x: (x + S / 2) / sc, y: (y + S / 2) / sc,
                            key: [r, g, b].map(v => Math.round(v / 28)).join('-')});
            }
        }
    return cells;
}"""


def seat_candidates(page, fine=False):
    """Seat-like cells on the visible map, grouped by colour: {colourKey: [(x, y), ...]} (page CSS px)."""
    rect = page.evaluate("""() => {
        const cs = Array.from(document.querySelectorAll('canvas')).map(c => c.getBoundingClientRect());
        cs.sort((a, b) => b.width * b.height - a.width * a.height);
        const r = cs[0]; if (!r) return null;
        // the tier panel is drawn over the right of the canvas: stop left of its thumbnails
        const card = Array.from(document.querySelectorAll('div,span')).find(e => e.children.length === 0 && /^Category\\b|^Row\\b/.test((e.textContent || '').trim()) && e.getBoundingClientRect().x > innerWidth * 0.5);
        return {x: r.x, y: r.y, w: r.width, h: r.height, panel: card ? card.getBoundingClientRect().x - 110 : r.width};
    }""")
    if not rect or rect["w"] < 50:
        return {}
    png = page.screenshot(clip={"x": rect["x"], "y": rect["y"], "width": rect["w"], "height": rect["h"]})
    # fine=True: smaller cells and a lower fill threshold, for odd seat shapes (sofas, boxes, small blocks)
    cells = page.evaluate(_SEAT_CELLS_JS, [base64.b64encode(png).decode(), rect["w"], 0, rect["panel"] - rect["x"], 100,
                                           5 if fine else 10, 0.3 if fine else 0.55])
    groups = {}
    for c in sorted(cells, key=lambda c: -c["n"]):
        pts = groups.setdefault(c["key"], [])
        px, py = rect["x"] + c["x"], rect["y"] + c["y"]
        if len(pts) < 4 and all(abs(px - a) + abs(py - b) > 60 for a, b in pts):
            pts.append((px, py))
    return groups


def seat_zoom_out(page):
    """The map opens (and zooms in after each click) on one block of seats; the tier we want may be off screen.
    The round "-" button sits just left of the tier panel, near the bottom."""
    pos = page.evaluate("""() => {
        const card = Array.from(document.querySelectorAll('div,span')).find(e => e.children.length === 0 && /^Category\\b|^Row\\b|^[A-Z]/.test((e.textContent || '').trim()) && e.getBoundingClientRect().x > innerWidth * 0.6);
        return card ? {x: card.getBoundingClientRect().x - 148, y: innerHeight - 40} : null;
    }""")
    if not pos:
        return False
    for _ in range(3):
        page.mouse.click(pos["x"], pos["y"])
        page.wait_for_timeout(350)
    return True


def _pick_exhaustive(page, target, tier_name=None, max_clicks=40):
    """Last resort: similar shades of one tier family (e.g. PLATINUM P1/P2/P3) quantise to the same colour, so a
    colour once learned as another price is never tried again. Click every distinct seat candidate instead
    (several per colour, zooming out between rounds) and keep the one whose footer Total equals the target."""
    tried, clicks = [], 0
    if tier_name:        # section maps: clicking the tier's card zooms the map into that section
        try:
            page.get_by_text(tier_name, exact=True).first.click(timeout=3000)
            page.wait_for_timeout(1500)
        except PWTimeout:
            pass
    for rnd in range(3):
        groups = seat_candidates(page, True)
        for key, pts in groups.items():
            for x, y in pts:
                if any(abs(x - a) + abs(y - b) < 24 for a, b in tried) or clicks >= max_clicks:
                    continue
                if page.evaluate("([x, y]) => { const e = document.elementFromPoint(x, y); return e ? e.tagName : null; }", [x, y]) != "CANVAS":
                    continue                       # a legend / button / panel is on top of this spot
                tried.append((x, y)); clicks += 1
                page.mouse.move(x - 4, y - 4)
                page.mouse.move(x, y)
                page.mouse.down(); page.wait_for_timeout(100); page.mouse.up()
                total = None
                for _ in range(8):
                    page.wait_for_timeout(250)
                    total = seat_total(page)
                    if total is not None:
                        break
                if total is None:
                    continue
                if abs(total - target) < 0.01:
                    return True
                seat_clear(page)
        if not seat_zoom_out(page):
            break
    return False


def seat_pick_price(page, target, known, nth=0, tier_name=None):
    return (_pick(page, target, known, False, nth) or _pick(page, target, known, True, nth)
            or _pick_exhaustive(page, target, tier_name))


def _pick(page, target, known, fine, nth=0):
    """Select one seat whose price is `target`. `known` maps colourKey -> price (learned from earlier clicks).
    Every click is verified by the footer Total, so a wrong tier is cleared and another colour is tried."""
    tried = set()
    _pick.zoomed = 0
    for _ in range(18):
        groups = seat_candidates(page, fine)
        order = [k for k, v in known.items() if v == target and k in groups] + \
                [k for k in groups if k not in known and k not in tried]
        if not order:
            zoomed = getattr(_pick, "zoomed", 0)
            if zoomed < 3 and seat_zoom_out(page):      # nothing new in view: zoom out and rescan
                _pick.zoomed = zoomed + 1
                continue
            return False
        key = order[0]
        tried.add(key)
        pts = groups[key]
        order_pts = (pts[nth:] + pts[:nth]) if pts else pts          # nth > 0: start from a different seat
        for x, y in order_pts[:3]:
            page.mouse.move(x - 4, y - 4)
            page.mouse.move(x, y)
            page.mouse.down(); page.wait_for_timeout(100); page.mouse.up()
            total = None
            for _ in range(8):                 # footer "Total" appears as soon as the seat is held
                page.wait_for_timeout(250)
                total = seat_total(page)
                if total is not None:
                    break
            if total is None:
                continue                      # click missed the seat circle
            known[key] = total
            if abs(total - target) < 0.01:
                return True
            seat_clear(page)                  # wrong tier: learned its colour, try another
            break
    return False


# While BMS is rate-limiting the seat pages we keep working on everything that is NOT throttled. The seat-map
# endpoints are blocked in the browser during the cooldown, so no seat request that BMS would count is sent;
# a seat-map event found in that window is deferred and measured after the cooldown.
COOLDOWN = {"until": 0.0, "limits": 0, "routed": False, "clean_seat_events": 0, "tried_deferred": set()}
SEAT_API_PATTERNS = ["**/api/le/v1/seatLayout**", "**/api/le/v1/layoutDrawing**", "**/api/le/seatLayout/showinfo**"]


def in_cooldown():
    return time.time() < COOLDOWN["until"]


def seat_blocked():
    """No seat-map page may be loaded right now: a rate-limit cooldown, or the pacing gap since the last seat load."""
    return in_cooldown() or (time.time() - _last_seat_load[0]) < SEAT_GAP[0]


def sync_cooldown_routes(page):
    if seat_blocked() and not COOLDOWN["routed"]:
        if CDP_SESSION[0]:
            CDP_SESSION[0].send("Network.setBypassServiceWorker", {"bypass": True})
        for pat in SEAT_API_PATTERNS:
            page.route(pat, lambda route: route.abort())
        COOLDOWN["routed"] = True
    elif not seat_blocked() and COOLDOWN["routed"]:
        for pat in SEAT_API_PATTERNS:
            page.unroute(pat)
        COOLDOWN["routed"] = False


def start_cooldown():
    COOLDOWN["limits"] += 1
    quiet = RATE_LIMIT_QUIET[min(COOLDOWN["limits"] - 1, len(RATE_LIMIT_QUIET) - 1)]
    COOLDOWN["until"] = time.time() + quiet
    COOLDOWN["clean_seat_events"] = 0
    COOLDOWN["tried_deferred"].clear()          # a new window: every deferred seat-map event may be tried again
    print(f"  RATE-LIMITED: no seat-map pages until {time.strftime('%H:%M', time.localtime(COOLDOWN['until']))} "
          f"({quiet // 60} min) - meanwhile only events without a seat map are measured", flush=True)


def pause(seconds, why):
    """Wall-clock pause that logs a heartbeat, so a sleeping Mac cannot stretch it and the log shows it is alive."""
    deadline = time.time() + seconds
    print(f"  {why}: pausing until {time.strftime('%H:%M', time.localtime(deadline))}", flush=True)
    while time.time() < deadline:
        time.sleep(min(30, max(1, deadline - time.time())))
        left = deadline - time.time()
        if left > 0 and int(left) % 120 < 31:
            print(f"    ...still paused, {left / 60:.0f} min left", flush=True)


def seat_throttle():
    gap = time.time() - _last_seat_load[0]
    if gap < SEAT_GAP[0]:
        time.sleep(SEAT_GAP[0] - gap)
    _last_seat_load[0] = time.time()


# ------------------------------------------------------------------ navigation
def finish_date_step(page):
    """Multi-date / multi-venue events can already show a seat-map URL while the page is still on the
    "Select Date / Select Time" step (Proceed disabled). Pick the first date + time and Proceed."""
    for _ in range(2):
        page.wait_for_timeout(600)
        txt = page.evaluate("document.body.innerText")
        if re.search(r"how many people|\bTotal\b|\d+ seats", txt, re.I) or not re.search(r"select (date|time)", txt, re.I):
            return
        try:
            A.select_first_date_and_proceed(page)
        except A.NoTargetVenue:
            return
        page.wait_for_timeout(1200)


_VENUES_JS = """() => {
    const leaves = [];
    document.querySelectorAll('body *').forEach(el => {
        if (el.children.length > 0) return;
        const t = (el.textContent || '').trim();
        if (t && t.length < 120) leaves.push(t);
    });
    const out = [];
    for (let i = 0; i < leaves.length - 1; i++) {
        const t = leaves[i], nxt = leaves.slice(i + 1, i + 3).join(' ');
        if (t.includes(':') && !t.includes('|') && /starting from|\\d{1,2}\\s[A-Za-z]{3}\\s\\d{4}/i.test(nxt)) out.push(t);
    }
    return out;
}"""


def choose_venue(page):
    """Multi-venue events open on a list of venue cards, and a card can be dead (no tickets on sale yet / sold
    out): clicking it does nothing. Try the venues in order until one actually opens.
    -> "n/a" (not a venue page) | "ok" | "no_bookable_venue". Raises A.NoTargetVenue if every venue is elsewhere."""
    if not re.search(r"/venue(/|\?|$)", page.url.lower()):
        return "n/a"
    page.wait_for_timeout(800)
    venues = page.evaluate(_VENUES_JS)
    if not venues:
        return "n/a"
    target = [v for v in venues if A.bucket_for_name(v)]
    if not target:
        if all(A.card_is_other_city(v) for v in venues):
            raise A.NoTargetVenue(", ".join(venues[:4]))
        target = venues
    for v in target[:8]:
        try:
            page.get_by_text(v, exact=True).first.click(timeout=4000)
        except PWTimeout:
            continue
        for _ in range(10):                      # up to 5s for the page to move on
            page.wait_for_timeout(500)
            if not re.search(r"/venue(/|\?|$)", page.url.lower()):
                return "ok"
    return "no_bookable_venue"


def open_booking(page, url, meta):
    """Event page -> Book Now -> (venue/date step) -> ticket page. Returns 'canvas' | 'ga' | failure reason."""
    page.goto(url, wait_until="load")
    A.set_city_hint(page, meta["city"])
    A.pace()
    if not A.click_book_now(page):
        return "no_book_now"
    A.pace()
    kind = A.classify_booking_page(page)
    if kind == "queue":
        return "queue"
    if kind == "other":
        try:
            if choose_venue(page) == "no_bookable_venue":
                return "no_bookable_show"
        except A.NoTargetVenue:
            return "wrong_city"
        kind = A.classify_booking_page(page)
        if kind == "other":
            try:
                ok = A.select_first_date_and_proceed(page)
            except A.NoTargetVenue:
                return "wrong_city"
            kind = A.classify_booking_page(page)
            if kind == "other" and not ok:
                return "no_date"
    if kind == "canvas":
        finish_date_step(page)
        return "canvas"
    return "ga"


def wait_order_summary(page, seconds=25):
    """After a successful booking call BMS can take several seconds to open the order summary.
    Returns "ok", "consent" (a Mandatory Consent pop-up wants permission to share the user's details with the
    organizer - that is the user's decision, so we never click it) or "" (neither happened)."""
    for _ in range(seconds * 2):
        if "order-summary" in page.url:
            return "ok"
        txt = page.evaluate("document.body.innerText")
        if re.search(r"mandatory consent|agree\s*&\s*proceed", txt, re.I):
            return "consent"
        if "registration" in page.url.lower() or re.search(r"please fill all mandatory details", txt, re.I):
            return "registration"           # asks for name / phone / email: we never submit personal details
        page.wait_for_timeout(500)
    return ""


def measure_ga(page, url, meta, idx, name):
    status = open_booking(page, url, meta)
    if status != "ga":
        return None, status
    if not A.add_category_by_index(page, idx):
        return None, "add_failed"
    A.pace()
    if not A.proceed_until_order_summary(page, name):
        if re.search(r"registration|fill all mandatory details", page.url + " " + page.evaluate("document.body.innerText"), re.I):
            return None, "registration_required"       # asks for name/phone/email: we never submit personal details
        got = wait_order_summary(page, 15)
        if got == "consent":
            return None, "consent_required"
        if got == "registration":
            return None, "registration_required"
        if got != "ok":
            return None, "no_order_summary"
    r = read_order_summary(page)
    return (r, "") if r else (None, "fee_not_found")


def _limited():
    return bool(CURRENT_BOX[0] and CURRENT_BOX[0]["limited"])


def _ckey(url):
    """Identity of a seat-map request: which endpoint, for which event / venue / session. Other query parameters
    (and the host) are ignored, so a load reached by in-app navigation matches the same page loaded directly."""
    m = re.search(r"/api/le/(?:v1/)?(seatLayout/showinfo|layoutDrawing|seatLayout)\b", url)
    if not m:
        return None
    q = dict((k.lower(), v.lower()) for k, v in re.findall(r"[?&]([^=&]+)=([^&]*)", url))
    ident = (q.get("eventcode") or q.get("eventid"), q.get("venuecode") or q.get("venueid"), q.get("sessionid"))
    return (m.group(1),) + ident


def _serve_from_cache(route):
    key = _ckey(route.request.url)
    hit = SEAT_CACHE.get(key) if key else None
    if key and not hit:
        print(f"    (cache miss for {key[0]}: have {[k[0] for k in SEAT_CACHE]})")
    if hit:
        SEAT_STATS["replayed"] += 1
        route.fulfill(status=200, body=hit[0], headers={"content-type": hit[1]})
    else:
        route.fallback()


def measure_seat(page, url, meta, target, known, first_page_ready, seat_url=None, tier_name=None):
    """One tier. The seat-map data is replayed from the first load (no throttled request goes to BMS); if that
    path fails for a seat-related reason it is retried once with a real load."""
    r, why = _measure_seat(page, url, meta, target, known, first_page_ready, seat_url, use_cache=True, tier_name=tier_name)
    if r is None and not first_page_ready and SEAT_CACHE and \
            why.startswith(("booking_refused", "seat_not_found", "no_quantity_popup")):
        print(f"  (retrying once with a real seat-page load: {why})")
        r, why = _measure_seat(page, url, meta, target, known, first_page_ready, seat_url, use_cache=False, tier_name=tier_name)
    return r, why


def _measure_seat(page, url, meta, target, known, first_page_ready, seat_url, use_cache, tier_name=None):
    if not first_page_ready:
        replay = bool(use_cache and seat_url and SEAT_CACHE)
        print(f"  (2nd tier: {'replaying ' + str(len(SEAT_CACHE)) + ' cached seat-map responses' if replay else 'real load'}; "
              f"direct url: {bool(seat_url)})")
        if not replay:
            seat_throttle()                # a real load: space it out. Replayed loads send no throttled request.
        if CURRENT_BOX[0]:
            CURRENT_BOX[0]["limited"] = False
        direct = False
        if seat_url:                       # straight to the seat page: skips event page, Book Now, venue/date steps
            try:
                if replay:
                    if CDP_SESSION[0]:      # Chrome can drop this when a page moves to another renderer: re-apply
                        CDP_SESSION[0].send("Network.enable")
                        CDP_SESSION[0].send("Network.setBypassServiceWorker", {"bypass": True})
                    try:                    # and make sure no worker is registered to answer the page's fetches
                        page.evaluate("navigator.serviceWorker.getRegistrations().then(rs => Promise.all(rs.map(r => r.unregister())))")
                    except Exception:
                        pass
                    page.route("**/api/le/**", _serve_from_cache)
                try:
                    page.goto(seat_url, wait_until="load")
                finally:
                    if replay:
                        page.unroute("**/api/le/**", _serve_from_cache)
                if "canvas" in page.url.lower():
                    finish_date_step(page)
                direct = "canvas" in page.url.lower() and A.seat_wait_ready(page, 12000)
            except PWTimeout:
                direct = False
            if not direct:
                print("  (direct seat URL did not open the seat page - using the full path)")
        if not direct:
            status = open_booking(page, url, meta)
            if status != "canvas":
                return None, status
    if _limited():
        return None, "rate_limited"
    if not seat_quantity_and_confirm(page):
        return None, "rate_limited" if (_limited() or A.seat_page_bounced(page)) else "no_quantity_popup"
    if _limited():
        return None, "rate_limited"
    if not seat_pick_price(page, target, known, tier_name=tier_name):
        return None, "rate_limited" if _limited() else "seat_not_found"
    if CURRENT_BOX[0]:
        CURRENT_BOX[0]["book_err"] = 0
    if not A.proceed_until_order_summary(page, f"₹{target:g}"):
        if CURRENT_BOX[0] and CURRENT_BOX[0]["book_err"]:       # BMS refused to hold the seat (HTTP 424 / error 76105)
            return None, f"booking_refused (HTTP {CURRENT_BOX[0]['book_err']})"
        got = wait_order_summary(page, 25)                      # booked fine, the page may just be slow to move on
        if got == "consent":
            return None, "consent_required"
        if got == "registration":
            return None, "registration_required"
        if got == "ok":
            r = read_order_summary(page)
            return (r, "") if r else (None, "fee_not_found")
        txt = page.evaluate("document.body.innerText")
        return None, "login_required" if re.search(r"login to proceed", txt, re.I) else "no_order_summary"
    r = read_order_summary(page)
    return (r, "") if r else (None, "fee_not_found")


# ------------------------------------------------------------------ per event
def process_event(context, url, meta, state):
    e = state.setdefault(url, {})
    e.update({"eventName": meta["name"], "city": meta["city"], "feedVenue": meta["venue"],
              "feedLanguage": meta["tag"], "status": "in_progress"})
    box = {"handler": lambda r: None, "sold_out": set()}
    page = REUSE_PAGE[0] or context.new_page()   # one reused tab: opening/closing tabs is what pulls Chrome to the front
    try:
        print(f"\n=== {meta['name']} [{meta['city']}] {url}")
        t0 = time.time()
        SEAT_CACHE.clear()
        SEAT_STATS.update(seen=0, replayed=0)
        blocked = seat_blocked()            # decided ONCE, before anything is loaded
        sync_cooldown_routes(page)          # blocked: the browser refuses the seat-map requests
        box = watch_showinfo(page)          # attached before navigating, so no reload is needed to see it
        CURRENT_BOX[0] = box
        status = open_booking(page, url, meta)
        if status == "canvas":
            if not blocked:
                _last_seat_load[0] = time.time()
            e["seatUrl"] = page.url
        if status not in ("canvas", "ga"):
            e.update(status="skipped_" + status, flow="", note=status)
            print("  ->", status)
            return
        e["flow"] = "seat_map" if status == "canvas" else "general"
        if status == "canvas" and blocked:
            e.update(status="rate_limited", note="deferred_cooldown")
            print("  -> seat-map event: deferred (cooldown or pacing gap; no seat request was sent)")
            return
        if status == "canvas" and (_limited() or A.seat_page_bounced(page)):
            e.update(status="rate_limited", note="rate_limited")
            print("  -> BMS rate-limited the seat page (HTTP 429)")
            return

        if status == "canvas":
            tiers = []
            if seat_quantity_and_confirm(page):
                tiers = seat_tiers(page, box["sold_out"])
        else:
            cats = A.get_ticket_categories(page)
            prices = [A.parse_price(p) for p in A.get_ticket_category_prices(page)]
            tiers = [(c, p) for c, p in zip(cats, prices) if p is not None]
            tiers_idx = {(c, p): i for i, (c, p) in enumerate(zip(cats, prices)) if p is not None}
            tiers = sorted(tiers, key=lambda t: t[1])
        if not tiers and status == "canvas" and (_limited() or A.seat_page_bounced(page)):
            e.update(status="rate_limited", note="rate_limited")
            print("  -> BMS rate-limited the seat page (HTTP 429)")
            return
        if not tiers:
            e.update(status="skipped_no_tiers", note="no priced tiers found (sold out or page not readable)")
            print("  -> no tiers")
            return
        e["tiersSeen"] = "; ".join(f"{n} ₹{p:g}" for n, p in tiers)
        paid = [t for t in tiers if t[1] > 0]
        if not paid:
            e.update(status="skipped_free", note="all tiers are free; not taken to checkout")
            print("  -> free event")
            return
        single = len(paid) == 1 or paid[0][1] == paid[-1][1]
        if single:
            picks = [("min", paid[0])]
        elif status == "canvas":
            picks = [("max", paid[-1]), ("min", paid[0])]   # priciest first: it is measured on the page already open
        else:
            picks = [("min", paid[0]), ("max", paid[-1])]
        print("  tiers:", e["tiersSeen"])
        known, ok_all, first = {}, True, True
        for which, (name, price) in picks:
            if e.get(f"{which}Price") == price and e.get(f"{which}Fee") is not None and e.get(f"{which}FeeSource") == "measured":
                print(f"  [{which}] {name} ₹{price:g}: already measured earlier (fee ₹{e[f'{which}Fee']:g}) - skipping")
                continue
            if status == "canvas":
                r, why = measure_seat(page, url, meta, price, known, first_page_ready=first, seat_url=e.get("seatUrl"), tier_name=name)
            else:
                r, why = measure_ga(page, url, meta, tiers_idx[(name, price)], name)
            first = False
            print(f"  [{which}] {name} ₹{price:g}: " + (f"fee ₹{r['fee']:g}, total ₹{r['orderTotal']}" if r else f"FAILED ({why})"))
            if r:
                e.update({f"{which}Tier": name, f"{which}Price": price, f"{which}Fee": r["fee"], f"{which}OrderTotal": r["orderTotal"],
                          f"{which}FeeSource": "measured",
                          "showDateTime": r["showDateTime"], "venueName": r["venueName"],
                          "venueCity": r["venueName"].split(":")[-1].split("(")[0].strip() if ":" in r["venueName"] else ""})
            else:
                ok_all = False
                e["note"] = f"{which}: {why}"
                if why.startswith(("consent_required", "registration_required", "booking_refused")):
                    break                       # the other tier would hit exactly the same wall
                if why == "login_required":
                    e["status"] = "login_required"
                    raise SystemExit("Not signed in to BookMyShow in the automation Chrome. Sign in and rerun (progress is saved).")
            A.pace()
        if len(picks) == 1 and picks[0][0] == "min" and "minPrice" in e:    # single priced tier: it is both the cheapest and the priciest
            e.update(maxTier=e["minTier"], maxPrice=e["minPrice"], maxFee=e["minFee"], maxOrderTotal=e["minOrderTotal"],
                     maxFeeSource="measured")
        if e.get("minFeeSource") == "measured" and e.get("maxFeeSource") == "measured" and not single:
            # how this event charges: a % of the ticket price, or something else (flat fee per ticket, tiered...)
            predicted = round(e["maxFee"] / e["maxPrice"] * e["minPrice"], 2)
            if abs(predicted - e["minFee"]) <= 0.03:
                e["feeModel"] = f"{e['maxFee'] / e['maxPrice'] * 100:.2f}% of ticket price"
            else:
                e["feeModel"] = "not proportional to price (flat or tiered fee)"
                print(f"  note: fee is not proportional to price here (measured min {e['minFee']:g}, a % would give {predicted:g})")
        elif single and e.get("minFee") is not None:
            e["feeModel"] = "single priced tier"
        note = e.get("note") or ""
        e["status"] = ("done" if ok_all else "skipped_registration" if "registration_required" in note
                       else "skipped_consent" if "consent_required" in note
                       else "skipped_booking_refused" if "booking_refused" in note
                       else "rate_limited" if "rate_limited" in note else "partial")
        e["capturedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        if ok_all:
            e["note"] = ""
            e.pop("attempts", None)
            if status == "canvas":          # a clean seat event: let the seat gap shrink back toward the base
                SEAT_GAP[0] = max(SEAT_GAP_BASE, SEAT_GAP[0] * 0.9)
                COOLDOWN["clean_seat_events"] += 1
                if COOLDOWN["clean_seat_events"] >= 10:       # a long clean streak: the next block starts from the short pause again
                    COOLDOWN["limits"] = 0
        print(f"  {e['status']} in {time.time() - t0:.0f}s (seat gap {SEAT_GAP[0]:.0f}s)"
              + (f" | seat-map requests: {SEAT_STATS['seen'] - SEAT_STATS['replayed']} sent to BMS, {SEAT_STATS['replayed']} replayed"
                 if SEAT_STATS["seen"] else ""))
    except SystemExit:
        raise
    except Exception as ex:
        if A._browser_is_gone(ex):
            raise A.BrowserGone(str(ex))
        print("  ERROR:", ex)
        e.update(status="error", note=str(ex)[:200])
    finally:
        if e.get("status") in FAIL_STATUSES:
            e["attempts"] = e.get("attempts", 0) + 1
        try:
            page.remove_listener("requestfinished", box.get("handler2"))
        except Exception:
            pass
        try:
            page.remove_listener("response", box["handler"])
        except Exception:
            pass
        if not REUSE_PAGE[0]:
            try:
                page.close()
            except Exception:
                pass
        save_state(state)
        write_csv(state)


# ------------------------------------------------------------------ discovery
def discover(page):
    """{url: meta} over every city and category: explore feed UNION page-rendered links.
    Also writes bms/theatre_discovered.json (counts per city/category) as an audit trail."""
    found, audit = {}, {}
    for city in CITIES:
        for slug, label in LISTINGS:
            listing = f"https://in.bookmyshow.com/explore/{slug}-{city}"
            api = A.collect_listing_via_api(page, listing, A.MAX_EVENTS) or []
            if not api:                       # one more go before believing a city has none
                page.wait_for_timeout(3000)
                api = A.collect_listing_via_api(page, listing, A.MAX_EVENTS) or []
            try:
                dom = A._collect_links_from_dom(page, listing, A.MAX_EVENTS)
            except Exception as ex:
                print(f"  DOM listing failed for {city}/{slug}: {ex}")
                dom = []
            if not api and not dom and city in ("delhi", "mumbai", "bengaluru"):
                raise SystemExit(f"{city}/{slug}: the listing returned 0 events (BMS page or feed changed, or not reachable). "
                                 f"Refusing to continue, so no events are silently skipped.")
            extra = [l for l in dom if l not in api]
            print(f"  {city}/{slug}: feed {len(api)} + {len(extra)} page-only = {len(set(api) | set(dom))}")
            audit[f"{city}/{slug}"] = {"feed": len(api), "page_only": len(extra)}
            for link in api + extra:
                m = A.CARD_META.get(link, {})
                meta = found.setdefault(link, {"city": city, "name": m.get("name") or link.rstrip("/").split("/")[-2],
                                               "venue": m.get("venue") or "", "tag": m.get("tag") or "",
                                               "cities": [], "categories": []})
                if city not in meta["cities"]:
                    meta["cities"].append(city)
                if label not in meta["categories"]:
                    meta["categories"].append(label)
    json.dump({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "unique_events": len(found), "by_listing": audit},
              open(os.path.join(HERE, "theatre_discovered.json"), "w"), indent=1)
    json.dump({"saved": time.time(), "cities": CITIES, "events": found}, open(DISCOVERY_CACHE, "w"), ensure_ascii=False)
    return found


def cached_discovery(max_age_hours=12):
    """Events found by a recent run with the same cities, or None. Lets a restart resume at once."""
    try:
        c = json.load(open(DISCOVERY_CACHE, encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if c.get("cities") != CITIES or time.time() - c.get("saved", 0) > max_age_hours * 3600 or not c.get("events"):
        return None
    return c["events"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--redo", action="store_true", help="re-measure events already done")
    ap.add_argument("--rediscover", action="store_true", help="crawl the listings again instead of using the cached event list")
    ap.add_argument("--only", default="", help="only events whose name/URL contains this text (case-insensitive); several: a|b")
    args = ap.parse_args()
    state = load_state()
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(A.CDP_URL)
        context = browser.contexts[0]
        page = context.pages[0] if context.pages else context.new_page()
        events = None if args.rediscover else cached_discovery()
        if events:
            print(f"Using the event list from the last discovery ({len(events)} events; --rediscover to refresh)")
        else:
            events = discover(page)
        REUSE_PAGE[0] = page
        # The listings differ a little from one discovery to the next (live events can be absent from one crawl),
        # so the universe is EVERYTHING ever discovered: events we already know stay in, new finds are added.
        carried = 0
        for u, e0 in state.items():
            if u not in events:
                events[u] = {"city": e0.get("city", ""), "name": e0.get("eventName", ""), "venue": e0.get("feedVenue", ""),
                             "tag": e0.get("feedLanguage", ""),
                             "cities": [c.strip() for c in (e0.get("listedIn") or e0.get("city", "")).split(",") if c.strip()],
                             "categories": [c.strip() for c in (e0.get("category") or "").split(",") if c.strip()]}
                carried += 1
        if carried:
            print(f"Kept {carried} event(s) found by earlier discoveries but missing from the latest crawl")
            json.dump({"saved": time.time(), "cities": CITIES, "events": events}, open(DISCOVERY_CACHE, "w"), ensure_ascii=False)
        # BMS's service worker handles the page's API fetches, and Playwright cannot intercept those. Bypass it,
        # so the seat-map replay and the cooldown blocking can work. (Keep the session referenced.)
        CDP_SESSION[0] = context.new_cdp_session(page)
        CDP_SESSION[0].send("Network.enable")
        CDP_SESSION[0].send("Network.setBypassServiceWorker", {"bypass": True})
        try:                                # and drop the registered worker, so nothing keeps answering the page's fetches
            page.goto("https://in.bookmyshow.com/explore/home/mumbai", wait_until="load", timeout=30000)
            page.evaluate("navigator.serviceWorker.getRegistrations().then(rs => Promise.all(rs.map(r => r.unregister())))")
            page.wait_for_timeout(500)
        except Exception as ex:
            print("  (could not unregister the service worker:", str(ex)[:80], ")")
        if os.environ.get("BMS_TEST_COOLDOWN"):       # test hook: behave as if BMS had just rate-limited us
            COOLDOWN["until"] = time.time() + float(os.environ["BMS_TEST_COOLDOWN"])
            print(f"[TEST] pretending to be in a rate-limit cooldown for {os.environ['BMS_TEST_COOLDOWN']}s")
        print(f"Discovered {len(events)} unique theatre + comedy events in {CITIES}")
        for url, m in events.items():          # every discovered event is in the CSV, measured or not
            state.setdefault(url, {"eventName": m["name"], "city": m["city"], "feedVenue": m["venue"],
                                   "feedLanguage": m["tag"], "status": "not_attempted"})
            state[url]["listedIn"] = ", ".join(m["cities"])
            state[url]["category"] = ", ".join(m["categories"])
        write_csv(state)
        todo = [u for u in events if args.redo or state[u].get("status") not in ("done", "skipped_free", "skipped_queue", "skipped_wrong_city", "skipped_registration", "skipped_consent")
                and (args.redo or state[u].get("status") not in FAIL_STATUSES or state[u].get("attempts", 0) < MAX_ATTEMPTS)]
        if args.only:                      # several names can be given, separated by |
            terms = [t.strip().lower() for t in args.only.split("|") if t.strip()]
            todo = [u for u in todo if any(t in (u + " " + state[u].get("eventName", "")).lower() for t in terms)]
        if args.limit:
            todo = todo[:args.limit]
        if args.redo:                      # forget old measurements so they are really re-measured
            for u in todo:
                for k in ("minTier", "minPrice", "minFee", "minOrderTotal", "maxTier", "maxPrice", "maxFee", "maxOrderTotal"):
                    state[u].pop(k, None)
        print(f"To process: {len(todo)}")
        # Anything that failed for a possibly transient reason is retried (2 extra passes), so a flaky
        # page load or a rate-limit does not leave an event unmeasured.
        retryable = lambda e: (e.get("status") in ("rate_limited", "in_progress", "not_attempted")
                               or (e.get("status") in FAIL_STATUSES and e.get("attempts", 0) < MAX_ATTEMPTS))
        scope = list(todo)                 # retries stay inside the same set (all events, unless --only/--limit)
        try:
            run_deadline = time.time() + float(os.environ.get("BMS_MAX_HOURS", "48")) * 3600
            for run in range(1000000):           # time-limited, not pass-limited: a pass can be a single seat event
                if run and time.time() > run_deadline:
                    print("  (reached the BMS_MAX_HOURS limit - stopping; the wrapper will restart if events are still open)")
                    break
                if run:
                    todo = [u for u in scope if retryable(state[u])]
                    if not todo:
                        break
                    if seat_blocked() and all(state[u].get("status") == "rate_limited" for u in todo):
                        left = max(COOLDOWN["until"] - time.time(), SEAT_GAP[0] - (time.time() - _last_seat_load[0]))
                        pause(left + 3, "only seat-map events are left; waiting for the next allowed seat page")
                    print(f"\n--- pass {run + 1}: {len(todo)} event(s) still to do or retry ---")
                for i, url in enumerate(todo, 1):
                    st = state[url]
                    # The pass list was built earlier: an event may have been finished meanwhile (the deferred-seat
                    # drain below handles them out of order). Never visit a finished event again.
                    if st.get("status") in ("done", "skipped_free", "skipped_queue", "skipped_wrong_city",
                                            "skipped_registration", "skipped_consent") and not args.redo:
                        continue
                    if st.get("status") in FAIL_STATUSES and st.get("attempts", 0) >= MAX_ATTEMPTS and not args.redo:
                        continue
                    # Seat pages are allowed right now: use that allowance on the deferred seat-map events (the
                    # allowance is wasted otherwise); ordinary events fill the cooldown windows.
                    if not seat_blocked():
                        d = next((u for u in scope if state[u].get("status") == "rate_limited"
                                  and state[u].get("flow") == "seat_map" and u not in COOLDOWN["tried_deferred"]), None)
                        if d:
                            COOLDOWN["tried_deferred"].add(d)
                            print(f"\n[deferred seat-map event]", end="")
                            process_event(context, d, events[d], state)
                            if state[d].get("status") == "rate_limited" and state[d].get("note") != "deferred_cooldown":
                                start_cooldown()
                    if seat_blocked() and st.get("flow") == "seat_map" and st.get("status") == "rate_limited":
                        continue                   # known seat-map event: not now
                    if st.get("flow") == "seat_map" and st.get("status") == "rate_limited" and url in COOLDOWN["tried_deferred"]:
                        continue                   # already tried in this window
                    print(f"\n[{i}/{len(todo)}]", end="")
                    process_event(context, url, events[url], state)
                    if state[url].get("status") == "rate_limited" and state[url].get("note") != "deferred_cooldown" \
                            and not in_cooldown():
                        start_cooldown()
        except A.BrowserGone:
            print("\n!! Lost the connection to Chrome - progress is saved; exiting with an error so the wrapper restarts me.")
            raise SystemExit(3)
        from collections import Counter
        print("\n=========== COVERAGE ===========")
        lost = [u for u in events if state[u].get("status") not in ("done", "skipped_free", "skipped_queue")]
        print(f"discovered {len(events)} | measured (done) {sum(1 for u in events if state[u].get('status') == 'done')} | "
              f"not measured {len(lost)}")
        with open(os.path.join(HERE, "theatre_not_measured.txt"), "w", encoding="utf-8") as f:
            for u in lost:
                gave_up = " (gave up after %d attempts)" % state[u]["attempts"] if state[u].get("attempts", 0) >= MAX_ATTEMPTS else ""
                line = f"[{state[u].get('status')}] {state[u].get('eventName')} | {state[u].get('note') or ''}{gave_up} | {u}"
                print("  " + line[:200]); f.write(line + "\n")
        print("\n=========== SUMMARY ===========")
        for s, n in Counter(e.get("status") for e in state.values()).most_common():
            print(f"  {s:28s}{n}")
        print("CSV:", RESULTS_CSV)


if __name__ == "__main__":
    main()
