"""Skillbox seat-map events (the seat canvas is seats.io): pick the cheapest available seats of the cheapest and of the priciest
category with real mouse clicks on the canvas, press Pay (which only opens the unpaid order summary), read the fee from the
event-book answer, and leave. Nothing is ever paid; the seat hold lapses by itself after a few minutes.

Browser: the logged-in Chrome on SB_CDP (default http://localhost:9224) if it answers, otherwise a Playwright Chromium that is
logged in from the SKILLBOX_AUTH secret ({"token":..., "ls": {localStorage key: value}})."""
import base64
import json
import os
import re
import urllib.request

SEAT_URL = "https://www.skillboxes.com/seat-selection/"
# finds the seat dots on a screenshot: groups saturated pixels by colour (one colour per price category), returns page coordinates
FIND = """async (b64)=>{const bin=atob(b64);const u=new Uint8Array(bin.length);for(let i=0;i<bin.length;i++)u[i]=bin.charCodeAt(i);
 const bm=await createImageBitmap(new Blob([u],{type:'image/png'}));const c=document.createElement('canvas');c.width=bm.width;c.height=bm.height;
 const x=c.getContext('2d');x.drawImage(bm,0,0);const d=x.getImageData(0,0,c.width,c.height).data;const W=c.width,H=c.height,S=W/window.innerWidth;
 const groups={};
 for(let y=Math.round(110*S);y<H-Math.round(70*S);y+=2)for(let X=0;X<W;X+=2){const i=(y*W+X)*4;const r=d[i],g=d[i+1],b=d[i+2];
   const mx=Math.max(r,g,b),mn=Math.min(r,g,b);if(mx-mn<60||mx>240)continue;
   const k=[r>>5,g>>5,b>>5].join(',');(groups[k]=groups[k]||[]).push([X/S,y/S]);}
 return Object.values(groups).map(v=>({n:v.length,pts:v.filter((_,i)=>i%7==0)})).sort((a,b)=>b.n-a.n)}"""


class SeatError(Exception):
    pass


def seat_config(sb, slug):
    req = urllib.request.Request(sb.API + "event-new/get-event-seat-config", data=json.dumps({"slug": slug}).encode(), headers=sb.HEADERS, method="POST")
    j = json.loads(urllib.request.urlopen(req, timeout=45).read().decode("utf-8", "replace"))
    d = j.get("data") or {}
    if not j.get("success") or not d.get("pricing"):
        raise SeatError("no seat config")
    return d


def _selected(pg):
    m = re.search(r"TOTAL SELECTED\s*:\s*(\d+)", pg.inner_text("body"))
    return int(m.group(1)) if m else -1


def _pay_amount(pg):
    m = re.search(r"PAY\s+([\d,]+)\s*RS", pg.inner_text("body"), re.I)
    return int(m.group(1).replace(",", "")) if m else None


def _open_chart(pg, slug, ncat):
    """Open the seat page fresh (nothing selected) -> the seat colour groups, biggest first."""
    pg.goto(SEAT_URL + slug, wait_until="domcontentloaded", timeout=60000)
    if "LOGIN/SIGN UP" in pg.inner_text("body")[:400]:
        raise SeatError("not logged in")
    for _ in range(30):                                        # the canvas is drawn a few seconds after the page
        pg.wait_for_timeout(1000)
        if any("seatsio" in f.url for f in pg.frames):
            break
    pg.wait_for_timeout(5000)
    groups = pg.evaluate(FIND, base64.b64encode(pg.screenshot()).decode())
    return [g for g in groups if g["n"] >= 12][:ncat + 4]


def _pick(pg, pts, need):
    picked = []
    for X, Y in pts:
        if any(abs(X - a) + abs(Y - b) < 22 for a, b in picked):
            continue
        pg.mouse.click(X, Y)
        pg.wait_for_timeout(1100)
        picked.append((X, Y))
        if _selected(pg) >= need:
            return True
    return False


def measure_seat_event(pg, sb, sf, e):
    """-> [(ticket_name, price_each, qty, parsed, seats)] for the cheapest and the priciest category; raises SeatError on failure."""
    slug = e["slug"]
    cfg = seat_config(sb, slug)
    need = max(1, int(cfg.get("minSelectedObjects") or 1), int(cfg.get("numberOfPlacesToSelect") or 0))
    prices = {str(p["category"]): float(p["price"]) for p in cfg["pricing"] if float(p["price"]) > 0}
    if not prices:
        raise SeatError("only free seats")
    want = {min(prices.values()), max(prices.values())}
    cats = cfg.get("ticketIdsPerCategory") or {}
    out, seen = [], set()
    n_groups = len(_open_chart(pg, slug, len(cfg["pricing"])))
    for gi in range(n_groups):
        groups = _open_chart(pg, slug, len(cfg["pricing"]))
        if gi >= len(groups) or not _pick(pg, groups[gi]["pts"], need):
            continue
        amount = _pay_amount(pg)
        if not amount:
            continue
        each = amount / need
        cat = next((c for c, p in prices.items() if abs(p - each) < 0.5), None)
        if cat is None or prices[cat] in seen or prices[cat] not in want:
            continue                                           # a category we do not need: reopen the chart for the next colour
        with pg.expect_response(lambda r: "event-new/event-book" in r.url, timeout=45000) as ri:
            pg.locator("button.ssio-pay-btn").click()
        resp = ri.value
        parsed, why = sf.parse_booking(resp.text(), {}, need)
        if parsed is None:
            raise SeatError(why)
        try:
            seats = ", ".join(resp.request.post_data_json["tickets"][0].get("booked_seat_no") or [])
        except Exception:
            seats = ""
        seen.add(prices[cat])
        out.append(((cats.get(cat) or {}).get("ticket_name") or f"category {cat}", prices[cat], need, parsed, seats))
        if seen == want:
            break
    if not out:
        raise SeatError("no seat could be selected on the canvas")
    return out


def get_page(p, auth):
    """-> (page, closer). Prefers the logged-in Chrome on SB_CDP, else a Playwright Chromium logged in from the secret."""
    cdp = os.environ.get("SB_CDP", "http://localhost:9224")
    try:
        urllib.request.urlopen(cdp + "/json/version", timeout=3)
        return p.chromium.connect_over_cdp(cdp).contexts[0].pages[0], (lambda: None)
    except Exception:
        pass
    ls = auth.get("ls") or {}
    if not ls:
        raise SeatError("no browser login in SKILLBOX_AUTH (re-export it with tools/export_skillbox_login.py)")
    b = p.chromium.launch(headless=True, args=["--no-sandbox"])
    ctx = b.new_context(viewport={"width": 1200, "height": 714}, device_scale_factor=2)
    ctx.add_init_script("(()=>{try{const o=" + json.dumps(ls) + ";for(const k in o)localStorage.setItem(k,o[k])}catch(e){}})()")
    return ctx.new_page(), b.close
