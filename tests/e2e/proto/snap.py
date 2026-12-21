import json, sys
from seethis.adapters import cdp
X = '[window.__live||null, (document.querySelector("video")||{}).currentTime, (document.querySelector("video")||{}).paused]'
s = cdp.snapshot(int(sys.argv[1]), X)
if len(sys.argv) > 2: json.dump(s, open(sys.argv[2], "w"), indent=1)
for t in s["tabs"]:
    print(t["url"][:60], t.get("history", {}).get("index"), t.get("extra"), "fields", len(t.get("page", {}).get("fields", [])), "focus", t.get("page", {}).get("focus"), "scroll", t.get("page", {}).get("scroll"))
