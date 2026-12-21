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
        hidden = [t for t in ts if t.kind == "tree" and not t.meta.get("near")]
        ts = [t for t in ts if t not in hidden]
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
    if not a.all and not a.json and hidden:
        print(f"({len(hidden)} other process trees of yours not shown: `seethis list --all`, or name one in `seethis send HOST QUERY`)")
    return 0


def match(ts, q: str):
    q = q.lower()
    return [t for t in ts if q in t.id.lower() or q in t.title.lower() or q in t.detail.lower()]


def est_size(t) -> int:
    """About what the image will be: the private memory of the target's processes."""
    from . import proc
    pids = list(t.meta.get("pids") or [])
    if not pids and t.root_pid:
        todo = [t.root_pid]
        while todo and len(pids) < 500:
            p = todo.pop()
            pids.append(p)
            todo += proc.children(p)
    return sum(proc.anon_bytes(p) for p in pids)


def pick_line(t) -> str:
    mb = est_size(t) / 1e6 if t.root_pid else 0
    size = f"{mb:6.0f} MB" if mb >= 1 else "      -  "
    why = f"  x {t.why_not[:60]}" if not t.movable else ""
    return f"{'  ' if t.movable else 'x '}{t.kind:<11} {t.title[:52]:<52} {size}{why}"


def fzf_pick(ts, host: str, query: str = ""):
    with tempfile.TemporaryDirectory(prefix="seethis-pick-") as d:
        lines = []
        for i, t in enumerate(ts):
            with open(os.path.join(d, str(i)), "w") as f:
                f.write(f"{t.title}\n\nkind: {t.kind}   id: {t.id}\n{t.detail}\n")
                f.write("\nmovable\n" if t.movable else f"\nCANNOT MOVE: {t.why_not}\n")
            lines.append(f"{i}\t{pick_line(t)}")
        r = subprocess.run(["fzf", "--delimiter", "\t", "--with-nth", "2..", "--query", query, "--select-1",
                            "--header", f"send to {host}: type to filter, Enter sends, Esc quits  (size = about what is copied; x = cannot move)",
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
    if not (a.all or a.query or a.pick):
        # bare picker: plain process trees only when near the caller (see tree.py); a QUERY searches all
        ts = [t for t in ts if t.kind != "tree" or t.meta.get("near")]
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
        picked = True  # a person confirmed this exact target
    # How the target was chosen, for providers that move something only when chosen on purpose
    # (chrome-carry refuses the everyday browser profile unless "id" or "interactive"): an exact --pick ID,
    # the fzf picker or the [Y/n] prompt; "index" for --pick N, "query" for a QUERY auto-pick.
    if a.pick:
        os.environ["SEETHIS_PICKED"] = "id" if a.pick == t.id else "index"
    else:
        os.environ["SEETHIS_PICKED"] = "interactive" if picked else "query"
    prov = providers.get(t.kind)
    if a.no_view:
        os.environ["SEETHIS_NO_VIEW"] = "1"  # read by the session provider's pre_dump, carried to B in meta
    if not a.json:
        log(f"moving {t.id} ({t.title[:60]}) to {a.host}")
    out: dict = {"target": t.id, "host": a.host}
    real_stdout = None
    if a.json:
        # --json: stdout carries exactly one JSON object. Hooks and the programs they start (on A, and
        # B's output relayed by ssh) may print; send all of that to stderr until the result is ready.
        sys.stdout.flush()
        real_stdout = os.dup(1)
        os.dup2(2, 1)
    try:
        rargs = "receive --stdio"
        if os.environ.get("SEETHIS_BEAM_PORTS"):
            rargs += f" --ports {os.environ['SEETHIS_BEAM_PORTS']}"
        if os.environ.get("SEETHIS_FAULT"):
            rargs += f" --fault {os.environ['SEETHIS_FAULT']}"
        from .remote import VersionMismatch
        try:
            r = Remote(a.host, rargs)
        except VersionMismatch as e:
            interactive = not a.json and sys.stdin.isatty() and sys.stderr.isatty()
            if interactive:
                log(str(e))  # shown before the offer; otherwise the failure line below says it once
            if not interactive or not offer_update(a.host):
                raise
            r = Remote(a.host, rargs)  # nothing was frozen yet: just try again with the updated B
        out["link"] = r.link.kind
        try:
            if getattr(prov, "criu", True):
                out.update(send_criu(r.link, t, prov, dry_run=a.dry_run, host=a.host))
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
            try:
                r.close()
            except Exception as ce:  # the move's outcome is already decided; closing ssh cannot change it
                out.setdefault("warnings", []).append(f"closing the link: {type(ce).__name__}: {ce}")
    except (MoveError, LinkError, OSError) as e:
        out.update(getattr(e, "stats", {}))
        out["ok"] = False
        out["error"] = str(e)
    except Exception as e:
        # any other error still yields one result (--json callers parse it) instead of a bare traceback;
        # send_criu has already rolled back or, after the commit, turned it into a warning
        out.update(getattr(e, "stats", {}))
        out["ok"] = False
        out["error"] = f"{type(e).__name__}: {e}"
        if os.environ.get("SEETHIS_DEBUG"):
            import traceback
            traceback.print_exc()
    if a.json:
        sys.stdout.flush()
        os.dup2(real_stdout, 1)
        os.close(real_stdout)
        print(json.dumps(out, indent=1), flush=True)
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
            print(f"running on {rem.get('host', a.host)} (pid {rem.get('pid')}); "
                  f"stopped for {out.get('freeze_to_running_s')} s")
            print(f"  {t.id}: "  # details
                  f"(freeze -> running {out.get('freeze_to_running_s')} s; dump {out.get('dump_s')} s, "
                  f"image {out.get('image_wire', 0) / 1e6:.1f} MB on the wire in {out.get('transfer_s')} s, "
                  f"restore {rem.get('criu_s')} s; pre-staged {out.get('files_differ')} files, "
                  f"{out.get('prestage_wire', 0) / 1e6:.1f} MB)")
            if t.meta.get("hint"):
                print(f"  {t.meta['hint']} (on {a.host})")
            ac = out.get("after_commit") or {}
            if ac.get("view_hint"):
                print(f"  {ac['view_hint']}")
            for w in out.get("warnings", []) + ([ac["warning"]] if ac.get("warning") else []):
                print(f"  warning: {w}")
    else:
        log(f"move failed: {out['error']}")
        if "UNRESOLVED" in out["error"]:
            log(f"nothing runs twice; it is frozen here until: seethis resolve {a.host} {out.get('id')}")
        if "rollback" in out:
            rb = out["rollback"]
            log("it is running here again" if rb.get("ok") else f"ROLLBACK FAILED: {rb.get('error')}")
    return 0 if out["ok"] else 1


def cmd_receive(a) -> int:
    from .mover import b_resolve_cli, serve
    from .remote import serve_stdio
    if a.resolve:
        return b_resolve_cli(a.resolve, a.decision)
    if a.ports:
        os.environ["SEETHIS_BEAM_PORTS"] = a.ports
    if a.fault:
        os.environ["SEETHIS_FAULT"] = a.fault
    link, _hello = serve_stdio()
    return serve(link)


def cmd_restore_kept(a) -> int:
    from .mover import restore_kept
    try:
        r = restore_kept(a.id)
    except (OSError, ValueError, KeyError) as e:
        r = {"ok": False, "error": f"no usable kept image {a.id}: {e}"}
    print(json.dumps(r) if a.json else
          (f"running again here (pid {r['pid']})" if r["ok"] else f"restore failed: {r['error']}"))
    return 0 if r["ok"] else 1


def cmd_resolve(a) -> int:
    """Finish a move whose link died while ownership was undecided (A's copy is frozen)."""
    from . import handover
    rec = handover.read(f"out-{a.id}")
    if not rec:
        log(f"no record of move {a.id} here ({handover.STATE}/out-{a.id}.json)")
        return 2
    host = a.host or rec.get("host")
    b = handover.ask_b(host, a.id, rec["decision"])
    r = handover.a_apply(rec, b)
    if r["owner"] == "B":
        from .target import Target
        t = Target.from_json(rec["target"])
        hook = getattr(providers.get(t.kind), "post_send", None)
        if hook:
            try:
                hook(t)
            except Exception as e:
                log(f"post_send hook failed: {e}")
    print(json.dumps({"id": a.id, "decision": rec["decision"], "b": b, **r}) if a.json else f"{a.id}: {r['how']}")
    return 0 if r["owner"] in ("A", "B") else 1


def offer_update(host: str) -> bool:
    """On a protocol mismatch with a terminal: offer to run the fix. True if B was updated."""
    from .version import fix_for
    if not (sys.stdin.isatty() and sys.stderr.isatty()):
        return False
    ans = input(f"run it now ({fix_for(host)})? [Y/n] ").strip().lower()
    if ans not in ("", "y", "yes"):
        return False
    r = subprocess.run(fix_for(host).split())
    return r.returncode == 0


def cmd_doctor(a) -> int:
    from . import doctor
    from .remote import Remote, VersionMismatch
    from .wire import LinkError
    host, me = a.host, os.uname().nodename
    out = {"host": host, "A": doctor.local_checks("A")}
    lines = [f"seethis doctor: {me} -> {host}"] + doctor.render(out["A"], me)
    ssh = doctor.ssh_probe(host)
    out["ssh"] = ssh
    lines += doctor.render([ssh], "ssh")
    if ssh["ok"]:
        for attempt in (1, 2):
            try:
                r = Remote(host)
                link_chk = doctor.chk("data link", True if r.link.kind == "tcp" else None,
                                      f"direct TCP to {r.info.get('addr')}" if r.link.kind == "tcp" else
                                      "direct TCP blocked; data goes through ssh (works, slower)",
                                      "" if r.link.kind == "tcp" else
                                      f"allow TCP {os.environ.get('SEETHIS_BEAM_PORTS', 'ephemeral ports')} into {host}")
                r.link.send_json({"op": "doctor"})
                b = r.link.recv_json()
                r.link.send_json({"op": "bye"})
                r.close()
                out["B"] = b["checks"] + [link_chk]
                if r.info.get("kernel") != os.uname().release:
                    out["B"].append(doctor.chk("same kernel as here", None, f"{r.info.get('kernel')} there, {os.uname().release} here: "
                                               "usually fine; if a restore fails, the kernel difference is a suspect"))
                lines += doctor.render(out["B"], host)
                break
            except VersionMismatch as e:
                out["B"] = [doctor.chk("same seethis protocol", False, str(e).split("; update")[0], __import__(
                    "seethis.beam.version", fromlist=["fix_for"]).fix_for(host))]
                if attempt == 1 and not a.json and offer_update(host):
                    continue
                lines += doctor.render(out["B"], host)
                break
            except (LinkError, OSError) as e:
                out["B"] = [doctor.chk("seethis on " + host, False, str(e))]
                lines += doctor.render(out["B"], host)
                break
    fails = [c for k in ("A", "B") for c in out.get(k, [])] + [ssh]
    bad = sum(c["ok"] is False for c in fails)
    out["ok"] = bad == 0
    if a.json:
        print(json.dumps(out, indent=1))
    else:
        print("\n".join(lines))
        print(f"{'ready' if not bad else str(bad) + ' problem(s)'}: "
              f"{'seethis send ' + host + ' should work' if not bad else 'fix the FAIL lines above, then rerun seethis doctor ' + host}")
    return 0 if not bad else 1


def cmd_term(a) -> int:
    from .. import term
    if a.action == "ls" or (a.action is None and a.name is None and not sys.stdin.isatty()):
        for n in term.ls():
            print(n)
        return 0
    if a.action == "attach":
        names = term.ls()
        name = a.name or (names[0] if len(names) == 1 else None)
        if not name:
            log("which one? " + (", ".join(names) or "none running here"))
            return 2
        term.attach(term.resolve(name))
        return 0
    # `seethis term NAME -- CMD...`: argparse spreads CMD over name/cmd
    name = a.action or f"t{os.getpid() % 1000}"
    cmd = ([a.name] if a.name else []) + list(a.cmd) or [os.environ.get("SHELL", "/bin/bash"), "-i"]
    sock = term.new(name, cmd, cwd=os.getcwd())
    if sys.stdin.isatty():
        log(f"terminal {name}: movable with `seethis send HOST {name}`; Ctrl-] detaches, `seethis term attach {name}` comes back")
        term.attach(sock)
    else:
        print(sock)
    return 0


def cmd_gc(a) -> int:
    from . import staging
    if a.status:
        st = staging.store_status()
        used, _ = staging.in_use()
        print(f"pre-stage store /dev/shm/seethis-cas: {st['entries']} files, {st['bytes'] / 1e6:.1f} MB "
              f"({len(used)} in use by restored trees); {st['overlays']} overlay dirs")
        return 0
    r = staging.gc(cap=None if a.max_mb is None else int(a.max_mb * 1024 * 1024), dry_run=a.dry_run)
    from .mover import lock_sweep, scope_sweep, session_sweep
    r["criu_locks"] = lock_sweep(a.dry_run)
    r["scopes"] = scope_sweep(a.dry_run)
    from .mover import kept_list
    r["kept_images"] = [{"id": k.get("id"), "path": k["path"]} for k in kept_list()]
    if r["kept_images"] and not a.json:
        print(f"KEPT IMAGES of programs whose rollback failed (never removed by gc): "
              + ", ".join(f"{k['id']} (seethis restore-kept {k['id']})" for k in r["kept_images"]))
    r["sessions"] = session_sweep(a.dry_run)
    ss = r["sessions"]
    if not a.json:
        if "error" in ss:
            print(f"session leftovers: not swept: {ss['error']}")
        else:
            print(f"session leftovers (no process left in their netns): {len(ss['removed'])} "
                  f"{'found' if a.dry_run else 'removed'}" + (f" ({', '.join(ss['removed'])})" if ss["removed"] else "")
                  + (f"; left alone, no record here: {', '.join(ss['unknown_netns'])}" if ss["unknown_netns"] else "")
                  + (f"; live but the record names a dead pid: {', '.join(ss['stale_pid'])}" if ss["stale_pid"] else ""))
    sc = r["scopes"]
    if not a.json:
        print(f"restored copies of aborted moves: {len(sc['stopped'])} {'found' if a.dry_run else 'stopped'}"
              + (f" ({', '.join(sc['stopped'])})" if sc["stopped"] else "")
              + (f"; {len(sc['unknown'])} seethis scopes without a move record left alone: {', '.join(sc['unknown'])}"
                 if sc["unknown"] else ""))
    lk = r["criu_locks"]
    if not a.json:
        print(f"CRIU network lock rules: {lk.get('stale', '?')} stale "
              f"{'found' if a.dry_run else 'removed (' + str(lk.get('removed')) + ')'}, {lk.get('left', '?')} left"
              if lk.get("ok") else f"CRIU network lock rules: not swept: {lk.get('error')}")
    print(json.dumps(r) if a.json else
          f"store {r['store_bytes_before'] / 1e6:.1f} -> {r['store_bytes_after'] / 1e6:.1f} MB "
          f"(cap {r['cap_bytes'] / 1e6:.0f} MB, {r['evicted']} evicted, {r['in_use']} in use kept), "
          f"{r['overlays_removed']} stale overlay dirs removed{' (dry run)' if a.dry_run else ''}")
    return 0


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
    s.add_argument("--no-view", action="store_true", help="GUI session: do not open a viewer window on HOST")
    l = sub.add_parser("list", help="what is movable here")
    l.add_argument("--json", action="store_true")
    l.add_argument("--all", action="store_true", help="include process trees that cannot move")
    r = sub.add_parser("receive", help="internal: the B side, run over ssh")
    r.add_argument("--stdio", action="store_true")
    r.add_argument("--ports")
    r.add_argument("--fault", help=argparse.SUPPRESS)  # tests: make B fail on purpose
    r.add_argument("--resolve", metavar="MID", help=argparse.SUPPRESS)  # A asks after a lost link
    r.add_argument("--decision", choices=["commit", "abort"], default="abort", help=argparse.SUPPRESS)
    dr = sub.add_parser("doctor", help="check that a move to HOST can work, and say what to run if not")
    dr.add_argument("host")
    dr.add_argument("--json", action="store_true")
    rk = sub.add_parser("restore-kept", help="restore here a program whose rollback failed (its image was kept)")
    rk.add_argument("id")
    rk.add_argument("--json", action="store_true")
    rs = sub.add_parser("resolve", help="finish a move whose link died mid-handover (asks B, then thaws or retires the copy here)")
    rs.add_argument("host", nargs="?", help="B (default: from the record)")
    rs.add_argument("id", help="move id (printed when the move failed)")
    rs.add_argument("--json", action="store_true")
    tm = sub.add_parser("term", help="start a shell that can be moved, or attach to one")
    tm.add_argument("action", nargs="?", help="attach | ls | NAME of a new terminal")
    tm.add_argument("name", nargs="?")
    tm.add_argument("cmd", nargs="*", help="after --: command to run instead of $SHELL")
    g = sub.add_parser("gc", help="trim the pre-stage store in /dev/shm (LRU, files in use are kept)")
    g.add_argument("--max-mb", type=float, help="cap (default SEETHIS_CAS_MAX_MB or 1024); 0 = evict all unused")
    g.add_argument("--status", action="store_true")
    g.add_argument("--dry-run", action="store_true")
    g.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if getattr(a, "host", None) is not None and not a.host.strip():
        # `seethis send "" tk` used to go on with an empty host and take tk as the thing to move
        print(f"seethis {a.verb}: HOST is empty", file=sys.stderr)
        print(f"usage: seethis {a.verb} HOST" + (" [QUERY]" if a.verb == "send" else ""), file=sys.stderr)
        return 2
    try:
        return {"send": cmd_send, "list": cmd_list, "receive": cmd_receive, "resolve": cmd_resolve, "restore-kept": cmd_restore_kept, "doctor": cmd_doctor, "term": cmd_term, "gc": cmd_gc}[a.verb](a)
    except KeyboardInterrupt:
        return 130
    except Exception as e:
        # one plain sentence and the detail; the traceback only on request
        log(f"{a.verb} failed: {type(e).__name__}: {e}")
        if os.environ.get("SEETHIS_DEBUG") == "1":
            import traceback
            traceback.print_exc()
        else:
            log("(SEETHIS_DEBUG=1 shows where)")
        return 1


if __name__ == "__main__":
    sys.exit(main())
