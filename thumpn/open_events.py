"""Prints how many events in the current event list are not finished yet (status not done / skipped_*)."""
import json, os
H = os.path.dirname(os.path.abspath(__file__))
try:
    scope = json.load(open(os.path.join(H, "thumpn_scope.json"), encoding="utf-8"))["scope"]
    st = json.load(open(os.path.join(H, "thumpn_events_status.json"), encoding="utf-8"))
except Exception:
    print(0); raise SystemExit
final = ("done", "skipped_not_live", "skipped_no_access", "skipped_sold_out", "skipped_free_only", "error_hung")
print(sum(1 for e in scope if st.get(e["event_id"], {}).get("status") not in final))
