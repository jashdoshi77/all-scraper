"""Does a saved thumpN login work from a GitHub runner? One real cycle: cart add -> fee -> cart clear (never pays)."""
import json, os, subprocess, sys, time, urllib.request
sys.path.insert(0, "thumpn")
from playwright.sync_api import sync_playwright
import thumpn_events as te
import thumpn_fees as tf

cookies = json.loads(os.environ["THUMPN_COOKIES"])
chrome = subprocess.Popen(["google-chrome", "--remote-debugging-port=9227", "--user-data-dir=/tmp/tpprof", "--no-first-run",
    "--no-sandbox", "--disable-dev-shm-usage", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
for _ in range(30):
    try: urllib.request.urlopen("http://localhost:9227/json/version", timeout=2); break
    except Exception: time.sleep(1)
ok = False
with sync_playwright() as p:
    b = p.chromium.connect_over_cdp(te.CDP); ctx = b.contexts[0]
    ctx.add_cookies(cookies)
    api = tf.Api(ctx)
    s, me = api.call("GET", "/api/auth/session")
    print("logged in on runner:", s == 200 and bool(me.get("authenticated")))
    if s == 200 and me.get("authenticated"):
        s, who = api.call("GET", "/api/invoice"); hints = who["userHints"]
        s, states = api.call("GET", "/api/states")
        smap = {x["name"].strip().lower(): x["id"] for x in (states if isinstance(states, list) else (states or {}).get("states") or (states or {}).get("items") or []) if isinstance(x, dict) and x.get("id") and x.get("name")}
        ev = {"event_id": "evt-K62VFY", "state": "Gujarat", "name": "test", "city": "Ahmedabad", "tag": "", "tags": "", "event_type": "", "start": "", "end": "", "url": "", "venue": "", "organiser": ""}
        s, det = api.call("GET", f"/api/events/{ev['event_id']}"); ev["uuid"] = det["event"]["id"]
        s, inv = api.call("GET", f"/api/events/{ev['event_id']}/inventories")
        tiers = tf.pick_tiers([t for t in tf.bookable(inv) if t["price"] > 0])
        sid = smap.get("gujarat") or next(iter(smap.values()))
        billing = {"billing_info": {"name": hints.get("name") or "thumpN", "email": hints.get("email"), "phone": hints.get("mobileNumber"), "state_id": sid},
                   "invoice_details": {"name": hints.get("name") or "thumpN", "mobileNumber": hints.get("mobileNumber"), "email": hints.get("email"), "state": sid}}
        row, why = tf.book_one(api, ev, tiers[0], billing)
        print("cart/fee cycle:", ("OK ticket %s fee %s (%s%%)" % (row["ticket_price_each"], row["booking_fee"], row["fee_pct_of_ticket"])) if row else "FAILED " + why)
        ok = bool(row)
        newc = [c["name"] for c in ctx.cookies("https://thumpn.com") if c["name"] in ("sid", "auth_state", "at")]
        print("cookies after run:", newc)
        s, me2 = api.call("GET", "/api/auth/session")
        print("sid changed after run:", [c["value"] for c in ctx.cookies("https://thumpn.com") if c["name"] == "sid"] != [c["value"] for c in cookies if c["name"] == "sid"])
chrome.terminate()
print("RESULT:", "PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
