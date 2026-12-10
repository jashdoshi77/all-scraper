import os, sys, tempfile
sys.path.insert(0, os.path.dirname(__file__))
import master as m
d = tempfile.mkdtemp(); p = os.path.join(d, "m.csv"); cols = ["scrape_date", "id", "status"]
ok = lambda r: r["status"] == "measured"
print(m.merge(p, cols, [{"id": "a", "status": "measured"}, {"id": "b", "status": "sold out"}], "id", ok, "2026-01-01"))   # 2 new
print(m.merge(p, cols, [{"id": "a", "status": "measured"}, {"id": "b", "status": "measured"}, {"id": "c", "status": "measured"}], "id", ok, "2026-01-02"))  # a skipped, b retried, c new
rows = m.read(p); print([(r["id"], r["status"], r["scrape_date"]) for r in rows])
assert [(r["id"], r["scrape_date"]) for r in rows] == [("a", "2026-01-01"), ("b", "2026-01-02"), ("c", "2026-01-02")]
print(m.merge(p, cols, [{"id": "a", "status": "measured"}], "id", ok)); print("OK")
