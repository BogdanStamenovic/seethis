"""Compare two Chrome snapshots (cdp.snapshot) taken before and after a move. Prints one JSON verdict.
Checks, per http(s) tab matched by URL: form fields equal, focus+caret equal, scroll equal, back/forward
history equal, localStorage and sessionStorage equal, JS heap token equal, every media element at
currentTime >= before and playing if it was playing (sampled twice: it must advance). Cookies equal.
Usage: chrome_check.py BEFORE.json AFTER.json AFTER2.json"""
import json, os, sys


def by_url(s):
    return {t["url"]: t for t in s["tabs"] if t["url"].startswith("http")}


OWN_SITE = os.environ.get("E2E_CHROME_SITE", "http://192.168.1.139:47301")


def main(a, b, c):
    A, B, C = by_url(a), by_url(b), by_url(c)
    res = {"tabs": {}, "pass": True}
    for url, ta in A.items():
        tb, tc = B.get(url), C.get(url)
        r = {}
        if not tb:
            r["missing"] = True
        elif tb.get("error"):
            r["error"] = tb["error"][:160]
        else:
            pa, pb = ta.get("page") or {}, tb.get("page") or {}
            r["fields"] = pa.get("fields") == pb.get("fields")
            r["focus"] = pa.get("focus") == pb.get("focus")
            r["scroll"] = pa.get("scroll") == pb.get("scroll")
            r["history"] = ta.get("history") == tb.get("history")
            r["storage"] = ta.get("storage") == tb.get("storage")
            if not r["storage"]:
                sa, sb = ta.get("storage") or {}, tb.get("storage") or {}
                r["storage_diff"] = {k: {"added": sorted(set(sb.get(k, {})) - set(sa.get(k, {}))),
                                         "removed": sorted(set(sa.get(k, {})) - set(sb.get(k, {}))),
                                         "changed": sorted(x for x in sa.get(k, {}) if x in sb.get(k, {}) and sa[k][x] != sb[k][x])}
                                     for k in ("ls", "ss")}
                # a third-party page rewrites its own storage (YouTube: yt-player-bandwidth after the restore's
                # connection reset): there only a LOST key is a failure. The test site's values are exact.
                if not url.startswith(OWN_SITE):
                    r["storage"] = not any(d["removed"] for d in r["storage_diff"].values())
            r["js_token"] = (ta.get("extra") or [None])[0] == (tb.get("extra") or [None])[0]
            media = []
            for ma, mb, mc in zip(pa.get("media", []), pb.get("media", []), ((tc or {}).get("page") or {}).get("media", [])):
                ok = mb["t"] >= ma["t"] - 0.5 and (ma["paused"] or (not mb["paused"] and mc["t"] > mb["t"]))
                media.append({"before": round(ma["t"], 2), "after": round(mb["t"], 2), "later": round(mc["t"], 2),
                              "paused_before": ma["paused"], "paused_after": mb["paused"], "ok": ok})
            r["media"] = media
            r["ok"] = all(v for k, v in r.items() if k not in ("media", "storage_diff")) and all(m["ok"] for m in media)
        r.setdefault("ok", False)
        res["tabs"][url] = r
        res["pass"] &= r["ok"]
    ck = lambda s: sorted((x["name"], x["value"], x["domain"]) for x in s["cookies"])
    res["cookies"] = ck(a) == ck(b)
    res["pass"] &= res["cookies"]
    return res


if __name__ == "__main__":
    print(json.dumps(main(*(json.load(open(f)) for f in sys.argv[1:4])), indent=1))
