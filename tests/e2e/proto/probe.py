import sys, json
from seethis.adapters import cdp
P = int(sys.argv[1])
for t in cdp.pages(P):
    try:
        v = cdp.evaluate(P, t["id"], '[location.href, window.__live||null, (document.querySelector("video")||{}).currentTime, (document.querySelector("video")||{}).paused, document.readyState]', tries=8)
        print("OK ", v)
    except Exception as e:
        print("ERR", t["url"][:60], str(e)[:150])
