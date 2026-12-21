"""seethis send / receive / list / term.

Exit codes: 0 moved (or listed), 1 the move failed (A's copy is running again
unless the message says otherwise), 2 usage, 3 nothing matched / nothing picked.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile

from . import providers


def log(msg: str) -> None:
    print(f"seethis: {msg}", file=sys.stderr, flush=True)


def discover(show_errors: bool = True):
    errs: list[str] = []
    ts = providers.discover(errs)
    if show_errors:
        for e in errs:
            log(f"provider error: {e}")
    return ts


def fmt_line(t) -> str:
    mark = "  " if t.movable else "x "
    return f"{mark}{t.id:<22} {t.title[:70]}"


def cmd_list(a) -> int:
    ts = discover()
    if not a.all:
        ts = [t for t in ts if t.movable or t.kind != "tree"]
    if a.json:
        print(json.dumps([t.to_json() for t in ts], indent=1))
        return 0
    if not ts:
        print("nothing movable found here (start something with `seethis term` or `seethis run`)")
    for t in ts:
        print(fmt_line(t))
        print(f"      {t.detail}")
        if not t.movable:
            print(f"      cannot move: {t.why_not}")
    return 0


def match(ts, q: str):
    q = q.lower()
    return [t for t in ts if q in t.id.lower() or q in t.title.lower() or q in t.detail.lower()]


def fzf_pick(ts, host: str, query: str = ""):
    with tempfile.TemporaryDirectory(prefix="seethis-pick-") as d:
        lines = []
        for i, t in enumerate(ts):
            with open(os.path.join(d, str(i)), "w") as f:
                f.write(f"{t.title}\n\nkind: {t.kind}   id: {t.id}\n{t.detail}\n")
                f.write("\nmovable\n" if t.movable else f"\nCANNOT MOVE: {t.why_not}\n")
            lines.append(f"{i}\t{'  ' if t.movable else 'x '}{t.kind:<12} {t.title}")
        r = subprocess.run(["fzf", "--delimiter", "\t", "--with-nth", "2..", "--query", query, "--select-1",
                            "--header", f"send to {host}: pick one (x = cannot move; see the preview)",
                            "--preview", f"cat {d}/{{1}}", "--preview-window", "down,40%,wrap"],
                           input="\n".join(lines), capture_output=False, stdout=subprocess.PIPE, text=True)
        if r.returncode or not r.stdout.strip():
            return None
        return ts[int(r.stdout.split("\t", 1)[0])]


def choose(a, ts):
    if a.pick:
        hit = [t for t in ts if t.id == a.pick] or ([ts[int(a.pick)]] if a.pick.isdigit() and int(a.pick) < len(ts) else [])
        if not hit:
            log(f"no target with id {a.pick!r}; `seethis list --all` shows them")
            return None, False
        return hit[0], True
    cand = match(ts, a.query) if a.query else ts
    movable = [t for t in cand if t.movable]
    if len(movable) == 1 and (a.query or len(cand) == 1):
        return movable[0], False
    interactive = sys.stdin.isatty() and sys.stderr.isatty() and shutil.which("fzf") and not a.json
    if interactive:
        return fzf_pick(cand or ts, a.host, a.query or ""), True
    if not cand:
        log(f"nothing matches {a.query!r}")
    else:
        log("several things match; use a narrower QUERY or --pick ID:")
        for t in cand:
            print(fmt_line(t), file=sys.stderr)
    return None, False


def cmd_send(a) -> int:
    from .remote import Remote
    from .mover import MoveError, send_criu
    from .wire import LinkError
    ts = discover(not a.json)
    if not a.all:
        ts = [t for t in ts if t.movable or t.kind != "tree" or (a.pick and t.id == a.pick)]
    t, picked = choose(a, ts)
    if not t:
        return 3
    if not t.movable:
        log(f"{t.id} cannot move: {t.why_not}")
        return 1
    if not (a.yes or picked or a.dry_run or a.json):
        if not sys.stdin.isatty():
            log(f"would move {t.id} ({t.title}); pass --yes to do it without a terminal")
            return 2
        ans = input(f"move {t.id} ({t.title[:60]}) to {a.host}? [Y/n] ").strip().lower()
        if ans not in ("", "y", "yes"):
            return 3
    prov = providers.get(t.kind)
    if not a.json:
        log(f"moving {t.id} ({t.title[:60]}) to {a.host}")
    out: dict = {"target": t.id, "host": a.host}
    try:
        r = Remote(a.host, "receive --stdio" + (f" --ports {os.environ['SEETHIS_BEAM_PORTS']}" if os.environ.get("SEETHIS_BEAM_PORTS") else ""))
        out["link"] = r.link.kind
        try:
            if getattr(prov, "criu", True):
                out.update(send_criu(r.link, t, prov, dry_run=a.dry_run))
            else:
                if a.dry_run:
                    out["dry_run"] = "carry provider: nothing sent"
                    r.link.send_json({"op": "bye"})
                else:
                    r.link.send_json({"op": "carry", "target": t.to_json()})
                    prov.send(t, r.link)
                    r.link.send_json({"op": "done"})
            out["ok"] = True
        finally:
            r.close()
    except (MoveError, LinkError, OSError) as e:
        out.update(getattr(e, "stats", {}))
        out["ok"] = False
        out["error"] = str(e)
    if a.json:
        print(json.dumps(out, indent=1))
    elif out["ok"]:
        if a.dry_run:
            dr = out.get("dry_run", {})
            print(f"dry run: {t.id} -> {a.host} ({out.get('link')} link)")
            if isinstance(dr, dict):
                print(f"  {out.get('files_mapped')} mapped files, {out.get('files_differ')} differ on B and would be pre-staged")
                for w in dr.get("warnings", []):
                    print(f"  note: {w}")
        else:
            rem = out.get("remote", {})
            print(f"moved {t.id} to {rem.get('host', a.host)}: now pid {rem.get('pid')} there "
                  f"(freeze -> running {out.get('freeze_to_running_s')} s; dump {out.get('dump_s')} s, "
                  f"image {out.get('image_wire', 0) / 1e6:.1f} MB on the wire in {out.get('transfer_s')} s, "
                  f"restore {rem.get('criu_s')} s; pre-staged {out.get('files_differ')} files, "
                  f"{out.get('prestage_wire', 0) / 1e6:.1f} MB)")
    else:
        log(f"move failed: {out['error']}")
        if "rollback" in out:
            rb = out["rollback"]
            log("it is running here again" if rb.get("ok") else f"ROLLBACK FAILED: {rb.get('error')}")
    return 0 if out["ok"] else 1


def cmd_receive(a) -> int:
    from .mover import serve
    from .remote import serve_stdio
    if a.ports:
        os.environ["SEETHIS_BEAM_PORTS"] = a.ports
    link, _hello = serve_stdio()
    return serve(link)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="seethis")
    sub = ap.add_subparsers(dest="verb", required=True)
    s = sub.add_parser("send", help="pick something running here and move it to HOST")
    s.add_argument("host")
    s.add_argument("query", nargs="?", default="")
    s.add_argument("--pick", help="target id (from `seethis list`) or index")
    s.add_argument("--yes", action="store_true")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--json", action="store_true")
    s.add_argument("--all", action="store_true", help="also offer trees that cannot move")
    l = sub.add_parser("list", help="what is movable here")
    l.add_argument("--json", action="store_true")
    l.add_argument("--all", action="store_true", help="include process trees that cannot move")
    r = sub.add_parser("receive", help="internal: the B side, run over ssh")
    r.add_argument("--stdio", action="store_true")
    r.add_argument("--ports")
    a = ap.parse_args(argv)
    try:
        return {"send": cmd_send, "list": cmd_list, "receive": cmd_receive}[a.verb](a)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
