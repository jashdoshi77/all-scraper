"""Data-quality audit of the theatre/comedy results:  .venv/bin/python bms/audit.py"""
import csv, json, os, collections
HERE = os.path.dirname(os.path.abspath(__file__))
s = json.load(open(os.path.join(HERE, "processed_theatre.json")))
rows = list(csv.DictReader(open(os.path.join(HERE, "theatre_fees.csv"), encoding="utf-8-sig")))
bad = collections.defaultdict(list)
done = {u: e for u, e in s.items() if e.get("status") == "done"}
for u, e in done.items():
    nm = e["eventName"][:40]
    for w in ("min", "max"):
        p, f, t = e.get(f"{w}Price"), e.get(f"{w}Fee"), e.get(f"{w}OrderTotal")
        if p is None or f is None or t is None:
            bad["missing price/fee/total"].append(nm); continue
        if abs((p + f) - t) > 0.06:
            bad["total != price + fee"].append(f"{nm} {w}: {p}+{f}!={t}")
        if f <= 0 or f / p > 0.20:
            bad["implausible fee"].append(f"{nm} {w}: fee {f} on {p}")
        if e.get(f"{w}FeeSource") != "measured":
            bad["fee not marked measured"].append(nm)
    if e.get("minPrice") is not None and e.get("maxPrice") is not None and e["minPrice"] > e["maxPrice"]:
        bad["min > max"].append(nm)
    if not e.get("venueName") or not e.get("showDateTime"):
        bad["no venue/show time"].append(nm)
# CSV vs state
if len(rows) != len(s): bad["csv rows != state"].append(f"{len(rows)} vs {len(s)}")
if len({r["url"] for r in rows}) != len(rows): bad["duplicate csv urls"].append("yes")
print(f"events {len(s)} | done {len(done)} | csv rows {len(rows)}")
print("ISSUES:" if bad else "no issues found in the done events")
for k, v in bad.items(): print(f"  {k}: {len(v)}", v[:4])
fm = collections.Counter(e.get("feeModel", "?").split(" of ")[0] if "%" in e.get("feeModel", "") else e.get("feeModel", "?") for e in done.values())
print("fee structures among done events:", dict(fm))
