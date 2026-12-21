"""Verdict for a carry: A's captured state (chrome_carry_ctl start) vs two snapshots on B (chrome_carry_ctl snap).
usage: chrome_carry_check.py A.json B1.json B2.json  -> JSON {"pass", "tabs", "server_login"}"""
import json, sys


def main(a, b, c):
    a = a.get("state", a)
    res = {"server_login": b.get("server_login"), "found": b.get("found"), "tabs": {}}
    ok = b.get("server_login") == "alice"
    for t in a.get("tabs", []):
        if not t["url"].startswith("http"):
            continue
        tb = next((x for x in b.get("tabs", []) if x["url"] == t["url"]), None)
        tc = next((x for x in c.get("tabs", []) if x["url"] == t["url"]), None)
        if not tb:
            res["tabs"][t["url"]] = {"missing": True}; ok = False; continue
        pa, pb, pc = t.get("page") or {}, tb.get("page") or {}, (tc or {}).get("page") or {}
        r = {"fields": pa.get("fields") == pb.get("fields"), "scroll": pa.get("scroll") == pb.get("scroll"),
             "focus": pa.get("focus") == pb.get("focus"),
             "history": (t.get("history") or {}).get("urls") == (tb.get("history") or {}).get("urls")}
        r["media"] = [{"before": round(x["t"], 2), "after": round(y["t"], 2), "later": round(z["t"], 2), "playing": not y["paused"],
                       "ok": y["t"] >= x["t"] - 0.5 and z["t"] > y["t"] and not y["paused"]}
                      for x, y, z in zip(pa.get("media", []), pb.get("media", []), pc.get("media", []))]
        ok &= all(v for k, v in r.items() if k != "media") and all(m["ok"] for m in r["media"])
        res["tabs"][t["url"]] = r
    res["pass"] = ok
    return res


if __name__ == "__main__":
    print(json.dumps(main(*(json.load(open(f)) for f in sys.argv[1:4])), indent=1))
