# Make a profile copied from a still-running (or killed) Chrome look cleanly exited, so the target
# restores its tabs instead of treating the start as crash recovery (which skips --restore-last-session).
import json, sys
root = sys.argv[1]
p = f"{root}/Default/Preferences"; d = json.load(open(p))
d.setdefault("profile", {})["exit_type"] = "Normal"; d["profile"]["exited_cleanly"] = True
json.dump(d, open(p, "w"))
p = f"{root}/Local State"; d = json.load(open(p))
d.setdefault("user_experience_metrics", {}).setdefault("stability", {})["exited_cleanly"] = True
json.dump(d, open(p, "w"))
