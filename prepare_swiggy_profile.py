"""Run while the Swiggy Chrome is NOT running. Sets the profile to 'Continue where
you left off', which makes Chrome keep session-only cookies (Swiggy's sign-in)
across browser restarts, and marks the last exit as clean (no restore bubble)."""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
prefs_path = os.path.join(HERE, "swiggy_profile", "Default", "Preferences")
if not os.path.exists(prefs_path):
    print("profile has no Preferences yet (first run) - nothing to change")
    sys.exit(0)
with open(prefs_path, encoding="utf-8") as f:
    prefs = json.load(f)
prefs.setdefault("session", {})["restore_on_startup"] = 1
prefs.setdefault("profile", {})["exit_type"] = "Normal"
prefs["profile"]["exited_cleanly"] = True
with open(prefs_path, "w", encoding="utf-8") as f:
    json.dump(prefs, f)
print("Swiggy profile set to keep your sign-in across restarts")
