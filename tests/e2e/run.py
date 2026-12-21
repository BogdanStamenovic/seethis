#!/usr/bin/env python3
"""End-to-end suite for `seethis send`: start real software on one machine, move it with the real CLI,
check on the other machine by program that its state came along and that it keeps running.

  tests/e2e/run.py [--cases a,b,...] [--dirs a2l,l2a] [--list] [--keep] [--no-write]

Machines: archserver ("a", local, this checkout) and the laptop ("l", `ssh arch`, a dev checkout at
~/seethis-dev/<branch>, rsynced by the runner unless --no-sync). Each case runs once per direction, on a
fresh instance started on the source. The table goes to stdout and tests/e2e/RESULTS.md (and .json).

A case is a class with start(src) -> ctx (ctx["pick"] is the `seethis send --pick` id), before(src, ctx)
-> state, after(dst, ctx, state) -> (ok, detail), stop(host, ctx). Cases owned by other workers live in
tests/e2e/cases/*.py and export CASES = [instance, ...]; they are picked up automatically.
Stdlib only: it runs with the system python3.
"""
from __future__ import annotations

import argparse
import datetime
import glob
import importlib.util
import json
import os
import shlex
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
BRANCH = subprocess.run(["git", "-C", REPO, "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True).stdout.strip()


class Host:
    def __init__(self, key, name, ssh, repo, peer_name):
        self.key, self.name, self.ssh, self.repo, self.peer_name = key, name, ssh, repo, peer_name

    def sh(self, cmd: str, check=True, timeout=300) -> subprocess.CompletedProcess:
        argv = ["bash", "-c", cmd] if not self.ssh else ["ssh", "-o", "BatchMode=yes", self.ssh, "bash -c " + shlex.quote(cmd)]
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        if check and r.returncode != 0:
            raise CaseError(f"[{self.name}] {cmd}\nrc={r.returncode}\n{r.stdout[-2000:]}{r.stderr[-2000:]}")
        return r

    def py(self, script: str, *args, check=True, timeout=300) -> str:
        return self.sh(" ".join(["python3", shlex.quote(f"{self.repo}/{script}"), *map(shlex.quote, map(str, args))]),
                       check=check, timeout=timeout).stdout

    def gctl(self, *args):
        out = self.py("tests/e2e/games/gctl.py", *args)
        return json.loads(out) if out.strip() else None

    @property
    def seethis(self):
        return f"{self.repo}/bin/seethis"


A = Host("a", "archserver", None, REPO, "archserver")
L_HOME = os.environ.get("E2E_LAPTOP_HOME", "/home/bodas")
L = Host("l", "laptop", "arch", f"{L_HOME}/seethis-dev/{BRANCH}", "arch")
# the test VM (tests/e2e/vm.sh): sees the host's files, so it runs this very checkout
# the VM sees host checkouts through a stale overlay: E2E_VM_REPO points it at a copy rsynced into the guest
V = Host("v", "seethis-vm", "seethis-vm", os.environ.get("E2E_VM_REPO", REPO), "seethis-vm")
DIRS = {"a2l": (A, L), "l2a": (L, A), "a2v": (A, V), "v2a": (V, A), "a2v2a": (A, V, A), "a2l2a": (A, L, A)}


class CaseError(Exception):
    pass


REAL_PROFILES = ("/.config/google-chrome", "/.config/chromium", "/.config/BraveSoftware", "/.mozilla/")


def guard(src: Host, pick: str) -> None:
    """Never let a test move a real browser profile (Bogdan's own Chrome runs on archserver): look the picked
    target up on the source and refuse if anything in it points at a real profile dir."""
    r = src.sh(f"{src.seethis} list --all --json", check=False, timeout=120)
    try:
        targets = json.loads(r.stdout)
    except ValueError:
        raise CaseError(f"guard: cannot read `seethis list --json` on {src.name}; refusing to send blind")
    t = next((t for t in targets if t.get("id") == pick), None)
    if t is None:
        raise CaseError(f"guard: target {pick} is not listed on {src.name}; refusing (tests pick by explicit id only)")
    blob = json.dumps(t)
    hit = [p for p in REAL_PROFILES if p in blob]
    if hit:
        raise CaseError(f"guard: target {pick} references a real browser profile ({hit}); refusing")


def send(src: Host, dst: Host, pick: str, extra_env: str = "") -> dict:
    # the source runs the real CLI; B runs the destination's dev checkout (SEETHIS_REMOTE)
    guard(src, pick)
    remote = f"{dst.repo}/bin/seethis"
    cmd = (f"SEETHIS_REMOTE='{remote}' SEETHIS_NS_PREFIX=bg {extra_env} "
           f"{src.seethis} send {dst.peer_name} --pick {shlex.quote(pick)} --yes --json")
    t0 = time.time()
    r = src.sh(cmd, check=False, timeout=900)
    wall = time.time() - t0
    out = r.stdout
    # every send's full output, for when the result line is not enough (batch 6: no JSON at all, cause unseen)
    logd = os.environ.get("E2E_SEND_LOGS", "/mnt/offload/bg-e2e-logs/sends")
    try:
        os.makedirs(logd, exist_ok=True)
        stem = f"{logd}/{time.strftime('%H%M%S')}-{src.name}-to-{dst.name}-{pick.replace(':', '_')}"
        with open(stem + ".txt", "w") as f:
            f.write(f"$ {cmd}\nrc={r.returncode} wall={wall:.2f}s\n--- stdout\n{out}\n--- stderr\n{r.stderr}\n")
    except OSError:
        stem = None
    # the result is the first JSON object on stdout; anything printed after it (a viewer hint on a headless
    # B, 2026-12-21) must not turn a committed move into "send failed" with half a sentence as the error
    res = None
    for i in (k for k, c in enumerate(out) if c == "{" and (k == 0 or out[k - 1] == "\n")):
        try:
            res, end = json.JSONDecoder().raw_decode(out, i)
            if out[end:].strip():
                res["stdout_after_json"] = out[end:].strip()[-300:]
            break
        except ValueError:
            continue
    if res is None:
        res = {"ok": False, "error": f"no JSON result on stdout (rc={r.returncode}, full output {stem}.txt); "
                                     f"stderr tail: " + r.stderr.strip()[-400:]}
    if pick.startswith("session:") and res.get("ok"):
        # what a committed session move left on A: its helper, its netns, its run dir (must all be 0;
        # batch 7 left all three after a KeyError after the commit). Only this session's id is counted.
        sid = pick.split(":", 1)[1]
        lr = src.sh(f"echo $(pgrep -fc 'session.py _helper {sid}$') $(ip netns list | grep -c '^st-{sid}\\b') "
                    f"$(test -e /run/seethis/sessions/{sid} && echo 1 || echo 0)", check=False)
        try:
            h, n, d = (int(x) for x in lr.stdout.split()[:3])
            res["left_on_a"] = {"helpers": h, "netns": n, "dirs": d}
        except ValueError:
            res["left_on_a"] = {"error": (lr.stdout + lr.stderr).strip()[-200:]}
    if pick.startswith("session:") and res.get("ok"):
        # core's own leftover finder on both sides (manager-27): `seethis gc --dry-run --json`, field "sessions"
        sid = pick.split(":", 1)[1]
        res["gc_sessions"] = {}
        for h in (src, dst):
            g = h.sh(f"{h.repo}/bin/seethis gc --dry-run --json", check=False, timeout=120)
            try:
                sess = json.loads(g.stdout[g.stdout.index("{"):]).get("sessions")
            except ValueError:
                sess = {"error": (g.stdout + g.stderr).strip()[-200:]}
            res["gc_sessions"][h.name] = sess
    res["wall_s"] = round(wall, 2)
    res["rc"] = r.returncode
    res["cmd"] = cmd
    res["stderr"] = r.stderr.strip()[-800:]
    return res


# ------------------------------------------------------------------ game cases

def thumb_diff(a: dict, b: dict) -> float:
    """mean absolute difference of two 160x100 grayscale thumbnails, 0..1"""
    x, y = bytes.fromhex(a["thumb"]), bytes.fromhex(b["thumb"])
    if len(x) != len(y):
        return 1.0
    return sum(abs(p - q) for p, q in zip(x, y)) / (255 * len(x))


class GameCase:
    def __init__(self, game):
        self.game = game
        self.name = f"game-{game}"

    def start(self, h):
        ctx = h.gctl("start", self.game)
        ctx["pick"] = f"session:{ctx['sid']}"
        return ctx

    def before(self, h, ctx):
        g, sid = self.game, ctx["sid"]
        if g == "aliens":
            h.gctl("drive", g, sid, "play")
            f0 = h.gctl("state", g, sid)
            time.sleep(1.5)
            st = h.gctl("state", g, sid)
            st["fps"] = (st["frames"] - f0["frames"]) / (st["wall"] - f0["wall"])
            return st
        if g == "bsu":
            h.gctl("drive", g, sid, "play")
            h.gctl("drive", g, sid, "pause")
            s1 = h.gctl("state", g, sid)
            time.sleep(0.5)
            s2 = h.gctl("state", g, sid)
            return {"f1": s1, "noise": thumb_diff(s1, s2)}
        if g == "nethack":
            h.gctl("drive", g, sid, "play")
            return h.gctl("state", g, sid)

    def after(self, h, ctx, pre):
        g, sid = self.game, ctx["sid"]
        if g == "aliens":
            s1 = h.gctl("state", g, sid)
            time.sleep(1.5)
            s1b = h.gctl("state", g, sid)
            fps = (s1b["frames"] - s1["frames"]) / (s1b["wall"] - s1["wall"])
            moved_ok = False
            for _ in range(4):    # a death in between resets x; only a move within one round counts
                m0 = h.gctl("state", g, sid)
                h.gctl("drive", g, sid, "right")
                s2 = h.gctl("state", g, sid)
                if s2["rounds"] == m0["rounds"] and s2["player_x"] is not None and m0["player_x"] is not None \
                        and s2["player_x"] != m0["player_x"]:
                    moved_ok = True
                    break
            # fps again ~5 s after arrival: tells an arrival transient (cold pages, B's post-move work) from a busy
            # box (v2a showed 40 -> 23 and 16 -> 13 in batch 15 while a2v held 40). Detail only, not a check.
            time.sleep(max(0.0, 5 - (time.time() - s1["wall"])))
            l0 = h.gctl("state", g, sid); time.sleep(1.5); l1 = h.gctl("state", g, sid)
            fps_late = (l1["frames"] - l0["frames"]) / (l1["wall"] - l0["wall"])
            load = h.sh("cut -d' ' -f1 /proc/loadavg", check=False).stdout.strip()
            checks = {
                "same process (token)": s1["token"] == pre["token"],
                "score kept (>=)": s1["score"] >= pre["score"],
                "frames continued, not restarted": s1["frames"] >= pre["frames"] and s1["rounds"] >= pre["rounds"],
                "advances after move": s2["frames"] > s1["frames"],
                "input works after move (Right moves the player right)": moved_ok,
                # pygame caps aliens at 40 fps with Clock.tick; a game clock that jumps at restore breaks the cap
                # only a speed-UP is the bug (40 -> 245 seen once); fps below the cap just means a busy box
                # (13-40 measured even in rollbacks that never left archserver)
                f"game not sped up (fps {pre['fps']:.0f} -> {fps:.0f}, cap 40)": fps <= 1.3 * max(40, pre["fps"]),
            }
            detail = (f"score {pre['score']}->{s1['score']}, frames {pre['frames']}->{s1['frames']}->{s2['frames']}, "
                      f"Right/Left key: player_x {m0['player_x']}->{s2['player_x']}, fps {pre['fps']:.0f}->{fps:.0f} (+5 s: {fps_late:.0f}, load {load}), "
                      f"mono +{s1['mono'] - pre['mono']:.1f} s / ticks +{(s1['ticks'] - pre['ticks']) / 1000:.1f} s "
                      f"over wall {s1['wall'] - pre['wall']:.1f} s, timens {pre['timens']}->{s1['timens']}")
        elif g == "bsu":
            s1 = h.gctl("state", g, sid)
            d1 = thumb_diff(pre["f1"], s1)
            h.gctl("drive", g, sid, "unpause")
            h.gctl("drive", g, sid, "move")
            s2 = h.gctl("state", g, sid)
            time.sleep(0.3)
            s3 = h.gctl("state", g, sid)
            dmoved = thumb_diff(pre["f1"], s3)
            # paused: the frame after the move must match the frame before it as closely as two paused
            # frames on the source match each other (the "paused" text pulses, the fps counter changes)
            lim = max(3 * pre["noise"], 0.01)
            checks = {
                f"paused frame equal (diff {d1:.4f} <= {lim:.4f})": d1 <= lim,
                "advances after unpause": s2["sha256"] != s3["sha256"],
                "differs from pre-move frame once played": dmoved > d1,
            }
            detail = f"frame diff pre/post {d1:.4f} (noise {pre['noise']:.4f}), after play {dmoved:.4f}"
        else:
            s1 = h.gctl("state", g, sid)
            h.gctl("drive", g, sid, "play")
            s2 = h.gctl("state", g, sid)
            checks = {
                "screen identical": s1["screen"] == pre["screen"],
                "turns advance after input": (s2["turn"] or 0) > (s1["turn"] or 0),
            }
            detail = f"turn {pre['turn']}->{s1['turn']}->{s2['turn']}"
        bad = [k for k, v in checks.items() if not v]
        return not bad, detail + ("" if not bad else "; FAILED: " + ", ".join(bad))

    def stop(self, h, ctx):
        h.gctl("stop", ctx["sid"])


# ------------------------------------------------------------------ CLI tree case

class CliTreeCase:
    """A plain background program (no session): a Python counter, its count read through SIGUSR1."""
    name = "cli-tree"

    def start(self, h):
        out = h.py("tests/e2e/cli_counter.py", "start")
        ctx = json.loads(out)
        ctx["pick"] = f"tree:{ctx['pid']}"
        time.sleep(1)
        return ctx

    def repick(self, h, ctx):
        # restored into a fresh pid ns: on the new host the tree has another pid, so another target id
        ctx["pick"] = "tree:" + h.py("tests/e2e/cli_counter.py", "pid", ctx["token"]).strip()

    def before(self, h, ctx):
        return json.loads(h.py("tests/e2e/cli_counter.py", "state", ctx["token"]))

    def after(self, h, ctx, pre, moved=True):
        s1 = json.loads(h.py("tests/e2e/cli_counter.py", "state", ctx["token"]))
        time.sleep(0.5)
        s2 = json.loads(h.py("tests/e2e/cli_counter.py", "state", ctx["token"]))
        # the program's monotonic clock must continue: never backwards, and not ahead by more than the real
        # (wall) time that passed plus 1 s (both machines' wall clocks are NTP/kvmclock synced)
        dm, dw = s1["mono"] - pre["mono"], s1["wall"] - pre["wall"]
        checks = {"same process (token)": s1["token"] == pre["token"], "count kept": s1["n"] >= pre["n"],
                  f"monotonic continues (+{dm:.1f} s over {dw:.1f} s wall)": 0 <= dm <= dw + 1,
                  "keeps counting": s2["n"] > s1["n"],
                  ("runs on the destination" if moved else "still on the source"): (s1["host"] != pre["host"]) == moved}
        bad = [k for k, v in checks.items() if not v]
        return not bad, f"n {pre['n']}->{s1['n']}->{s2['n']} on {s1['host']}, monotonic +{dm:.1f} s / wall {dw:.1f} s, timens {pre['timens']}->{s1['timens']}" + ("" if not bad else "; FAILED: " + ", ".join(bad))

    def stop(self, h, ctx):
        h.sh(f"pkill -f 'cli_counter.py run {ctx['token']}$'", check=False)


class TermCase:
    """A shell under `seethis term`, moved with a command half typed: the destination's new client sees the
    partial line, finishes it, and the shell (same variables, same cwd) runs it there."""
    name = "term"

    def start(self, h):
        n = f"bgt{int(time.time() * 1000) % 100000}"
        h.sh(f"mkdir -p /dev/shm/bg-e2e && cd /dev/shm/bg-e2e && {h.seethis} term {n} -- bash --norc --noprofile -i </dev/null")
        return {"name": n, "sock": f"/run/user/1000/seethis-term/{n}.sock", "pick": f"term:{n}",
                "tag": str(int(time.time()) % 100000)}

    def drive(self, h, ctx, *steps):
        return h.sh(f"/usr/bin/python3 {h.repo}/src/seethis/term.py drive {ctx['sock']} "
                    + " ".join(shlex.quote(x) for x in steps), check=False)

    def before(self, h, ctx):
        r = self.drive(h, ctx, f"send:export V=t{ctx['tag']}; x=$((6*7)); echo set-ok\\r", "expect:set-ok",
                       'send:echo "V=$V x=$x PWD=$PWD HOST=$(una', r"expect:HOST=..una")
        if r.returncode != 0:
            raise CaseError(f"term setup failed: {r.stdout[-300:]}{r.stderr[-300:]}")
        return {"host": h.name}

    def after(self, h, ctx, pre):
        host = h.sh("uname -n").stdout.strip()
        r = self.drive(h, ctx, "expect:HOST=..una@5", 'send:me -n)"\\r',
                       f"expect:V=t{ctx['tag']} x=42 PWD=/dev/shm/bg-e2e HOST={host}@10")
        ok = r.returncode == 0
        return ok, (f"partial line replayed and finished: V, x, cwd kept, ran on {host}" if ok
                    else f"FAILED: {(r.stdout + r.stderr)[-300:]}")

    def stop(self, h, ctx):
        h.sh(f"pkill -f '^/usr/bin/python3 -I .*term.py holder {ctx['sock']}'", check=False)


class RollbackCase:
    """A move that fails on purpose (SEETHIS_FAULT, one attempt): the send must report failure, the original
    must be running again on the SOURCE with its state, and the destination must hold nothing of it."""

    def __init__(self, inner, fault, how=""):
        # how: "" = the provider's default rollback (sessions thaw A's frozen tree); "restore" =
        # SEETHIS_ROLLBACK=restore, A kills its frozen tree and restores it from the image (core 825e73f)
        self.inner, self.fault, self.how = inner, fault, how
        self.name = f"rollback-{fault}-{inner.name}" + (f"-by-{how}" if how else "")
        self.send_env = f"SEETHIS_FAULT={fault} SEETHIS_ATTEMPTS=1" + (f" SEETHIS_ROLLBACK={how}" if how else "")
        self.expect_fail = True

    def start(self, h):
        return self.inner.start(h)

    def before(self, h, ctx):
        return self.inner.before(h, ctx)

    def after(self, h, ctx, pre):          # h is the SOURCE here
        if isinstance(self.inner, CliTreeCase):
            return self.inner.after(h, ctx, pre, moved=False)
        ok, detail = self.inner.after(h, ctx, pre)
        sid = str(ctx.get("pick", "")).split("session:", 1)[-1] if str(ctx.get("pick", "")).startswith("session:") else ""
        if sid:
            # after a rollback the record must name a LIVE pid (a restore gives the tree new pids)
            r = h.sh(f"p=$(python3 -c \"import json;print(json.load(open('/run/seethis/sessions/{sid}/meta.json'))['pid'])\"); "
                     f"test -e /proc/$p && echo live $p || echo dead $p", check=False)
            live = r.stdout.startswith("live")
            detail += f"; meta pid {r.stdout.strip().split()[-1] if r.stdout.strip() else '?'} {'live' if live else 'DEAD'}"
            ok = ok and live
        return ok, detail

    def leftovers(self, dst, ctx):
        if "sid" in ctx:
            r = dst.sh(f"ls -d /run/seethis/sessions/{ctx['sid']} 2>/dev/null; ip netns list | grep -c {ctx['sid']} || true", check=False)
            return [x for x in r.stdout.split() if x not in ("0",)]
        r = dst.sh(f"pgrep -af 'cli_counter.py run {ctx['token']}$'", check=False)
        return [r.stdout.strip()] if r.stdout.strip() else []

    def stop(self, h, ctx):
        self.inner.stop(h, ctx)


BUILTIN = [CliTreeCase(), TermCase(), GameCase("aliens"), GameCase("bsu"), GameCase("nethack"),
           RollbackCase(CliTreeCase(), "restore"), RollbackCase(GameCase("aliens"), "restore"),
           RollbackCase(GameCase("aliens"), "transfer"), RollbackCase(GameCase("aliens"), "restore", "restore")]


def load_cases():
    cases = list(BUILTIN)
    for f in sorted(glob.glob(os.path.join(HERE, "cases", "*.py"))):
        spec = importlib.util.spec_from_file_location(f"e2e_case_{os.path.basename(f)[:-3]}", f)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        cases += getattr(mod, "CASES", [])
    return cases


# ------------------------------------------------------------------ runner

def mb(x):
    return f"{x / 1e6:.1f}" if isinstance(x, (int, float)) else "-"


def run_one(case, dname):
    hops = DIRS[dname]
    if len(hops) == 3:
        return run_round(case, hops)
    src, dst = hops
    row = {"case": case.name, "dir": f"{src.name} -> {dst.name}", "ok": False, "detail": "", "send": {}}
    ctx = None
    moved = False
    try:
        if V in (src, dst):   # the guest's virtiofs cache can hold stale sources; drop it first
            A.sh(f"{REPO}/tests/e2e/vm.sh sync", check=False)
        ctx = case.start(src)
        pre = case.before(src, ctx)
        res = send(src, dst, ctx["pick"], getattr(case, "send_env", ""))
        row["send"] = res
        if getattr(case, "expect_fail", False):
            if res.get("ok"):
                moved = True
                row["detail"] = "the faulted send reported success"
                return row
            if "SEETHIS_FAULT" not in (res.get("error") or ""):
                # it failed, but not because of the injected fault: that proves nothing about rollback
                row["detail"] = f"send failed for another reason than the injected fault: {res.get('error', '')[:300]}"
                return row
            ok, detail = case.after(src, ctx, pre)
            left = case.leftovers(dst, ctx)
            row["ok"] = ok and not left
            row["detail"] = (f"send failed as injected ({res.get('error', '')[:80]}); back on {src.name}: {detail}"
                             + (f"; LEFT ON {dst.name}: {left}" if left else f"; nothing left on {dst.name}"))
            return row
        if not res.get("ok"):
            row["detail"] = f"send failed: {res.get('error', '')}".strip()[:400]
            return row
        moved = True
        ok, detail = case.after(dst, ctx, pre)
        lo = res.get("left_on_a") or {}
        clean = not lo or all(lo.get(k) == 0 for k in ("helpers", "netns", "dirs"))
        gc_ours, gc_text = gc_findings(res, ctx["pick"].split(":", 1)[-1])
        clean = clean and not gc_ours
        row["ok"], row["detail"] = ok and clean, detail + leftovers_on_a(res) + gc_text + ("" if clean else " FAILED: leftovers")
    except CaseError as e:
        row["detail"] = f"harness error: {str(e)[:400]}"
    except Exception as e:  # a crashed case must not take the suite down
        row["detail"] = f"{type(e).__name__}: {str(e)[:400]}"
    finally:
        if ctx is not None and not ARGS.keep:
            for h in ((dst, src) if moved else (src, dst)):
                try:
                    case.stop(h, ctx)
                except Exception:
                    pass
            if str(ctx.get("pick", "")).startswith("session:"):
                # stopping must leave nothing either: batch 9's stop on B left helper/netns/dir behind because
                # meta.json named the pre-restore pid; gc lists such a session as stale_pid
                sid = ctx["pick"].split(":", 1)[1]
                time.sleep(2)
                for h in (src, dst):
                    g = h.sh(f"{h.repo}/bin/seethis gc --dry-run --json", check=False, timeout=120)
                    if sid in g.stdout:
                        row["ok"] = False
                        row["detail"] += f"; FAILED: after stop, gc on {h.name} still lists {sid}"
    return row


def run_round(case, hops):
    """A -> B -> A on one instance: checks after each hop; the second hop moves a tree that was itself restored."""
    a, b, _ = hops
    row = {"case": case.name, "dir": f"{a.name} -> {b.name} -> {a.name}", "ok": False, "detail": "", "send": {}}
    if getattr(case, "expect_fail", False):
        return None          # rollback cases are single-hop
    ctx, where = None, a
    try:
        if V in hops:
            A.sh(f"{REPO}/tests/e2e/vm.sh sync", check=False)
        ctx = case.start(a)
        pre = case.before(a, ctx)
        res1 = send(a, b, ctx["pick"])
        if not res1.get("ok"):
            row["detail"], row["send"] = f"hop 1 failed: {res1.get('error', '')}"[:400], res1
            return row
        where = b
        ok1, d1 = case.after(b, ctx, pre)
        pre2 = case.before(b, ctx)
        if hasattr(case, "repick"):
            case.repick(b, ctx)
        res2 = send(b, a, ctx["pick"])
        row["send"] = res2
        if not res2.get("ok"):
            row["detail"] = f"hop 1 {'ok' if ok1 else 'FAIL'} ({d1}); hop 2 failed: {res2.get('error', '')}"[:500]
            return row
        where = a
        ok2, d2 = case.after(a, ctx, pre2)
        row["ok"] = ok1 and ok2
        row["detail"] = f"hop 1 ({res1.get('freeze_to_running_s')} s): {d1} || hop 2: {d2}"
    except Exception as e:
        row["detail"] = f"{type(e).__name__}: {str(e)[:400]}"
    finally:
        if ctx is not None and not ARGS.keep:
            for h in (where, a, b):
                try:
                    case.stop(h, ctx)
                except Exception:
                    pass
    return row


def gc_findings(res: dict, sid: str) -> tuple[bool, str]:
    """(ours, text): ours is True when gc lists anything naming this session; other entries are shown as foreign"""
    gs = res.get("gc_sessions")
    if gs is None:
        return False, ""
    ours, parts = False, []
    for host, sess in gs.items():
        if not sess or (isinstance(sess, dict) and not any(sess.get(k) for k in sess if k != "ok")):
            parts.append(f"{host} clean")
            continue
        blob = json.dumps(sess)
        mine = sid in blob
        ours = ours or mine or "error" in (sess if isinstance(sess, dict) else {})
        parts.append(f"{host} {'OURS ' if mine else 'foreign '}{blob[:160]}")
    return ours, "; gc sessions: " + ", ".join(parts)


def leftovers_on_a(res: dict) -> str:
    lo = res.get("left_on_a")
    if not lo:
        return ""
    if "error" in lo:
        return f"; leftovers on A: unknown ({lo['error']})"
    return f"; left on A: helpers {lo['helpers']}, netns {lo['netns']}, dirs {lo['dirs']}"


def table(rows):
    hdr = ("| case | direction | result | freeze -> running (s) | dump (s) | transfer (s) | pre-staged (MB wire) "
           "| image (MB raw / wire) | send wall (s) | detail |")
    out = [hdr, "|" + "---|" * 10]
    for r in rows:
        s = r["send"]
        out.append(f"| {r['case']} | {r['dir']} | {'PASS' if r['ok'] else 'FAIL'} | {s.get('freeze_to_running_s', '-')} | "
                   f"{s.get('dump_s', '-')} | {s.get('transfer_s', '-')} | {mb(s.get('prestage_wire'))} | "
                   f"{mb(s.get('image_raw'))} / {mb(s.get('image_wire'))} | {s.get('wall_s', '-')} | "
                   f"{r['detail'].replace('|', '/').replace(chr(10), ' ')} |")
    return "\n".join(out)


def caveats() -> str:
    out = []
    if any(d in ("a2v", "v2a") for d in ARGS.dirs.split(",")):
        out.append("seethis-vm is a virtme-ng guest on archserver (tests/e2e/vm.sh): own kernel instance and PID space, "
                   "private /run and /dev/shm, but it sees the host's files, so every library is identical and the "
                   "pre-staging of differing files (\"pre-staged\" column) is NOT exercised. Its pids are NOT offset "
                   "(VM_PID_OFFSET unset): a fresh guest's low pids are taken on archserver, so the VM -> archserver "
                   "rows exercise restore into a fresh pid ns. Data goes through the ssh tunnel (slirp), not direct TCP.")
    return "".join(f"- {c}\n" for c in out) + ("\n" if out else "")


def sync_laptop():
    subprocess.run(["rsync", "-a", "--delete", "--exclude", ".venv", "--exclude", "spike/.venv", "--exclude", "spike/*/bin",
                    "--exclude", "spike/*/work*", "--exclude", "tests/e2e/RESULTS.*", REPO + "/", f"arch:seethis-dev/{BRANCH}/"], check=True)
    L.sh(f"cd {L.repo} && ( [ -x .venv/bin/python ] || uv venv -q -p /usr/bin/python3.14 .venv ) && "
         f"uv pip install -q -p .venv/bin/python -r requirements-beam.txt && bash tests/e2e/games/fetch.sh >/dev/null")
    A.sh(f"bash {A.repo}/tests/e2e/games/fetch.sh >/dev/null")


def main():
    global ARGS
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", default="")
    ap.add_argument("--dirs", default="a2l,l2a")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--keep", action="store_true", help="do not stop the moved things afterwards")
    ap.add_argument("--no-sync", action="store_true")
    ap.add_argument("--no-write", action="store_true")
    ap.add_argument("--rows-out", help="also save this run's rows as JSON (a long suite split over batch jobs)")
    ap.add_argument("--merge", nargs="+", metavar="ROWS.json", help="write RESULTS.md/.json from saved rows; run nothing")
    ARGS = ap.parse_args()
    if ARGS.merge:
        rows = [r for f in ARGS.merge for r in json.load(open(f))]
        write_results(rows, "merged from " + " ".join(os.path.basename(f) for f in ARGS.merge))
        print(table(rows))
        return 0 if all(r["ok"] for r in rows) else 1
    cases = load_cases()
    if ARGS.list:
        print("\n".join(c.name for c in cases))
        return 0
    if ARGS.cases:
        want = ARGS.cases.split(",")
        cases = [c for c in cases if c.name in want]
    if not ARGS.no_sync and any(d in ("a2l", "l2a") for d in ARGS.dirs.split(",")):
        sync_laptop()
    rows = []
    for c in cases:
        for d in ARGS.dirs.split(","):
            r = run_one(c, d)
            if r is None:
                continue
            rows.append(r)
            print(f"{'PASS' if r['ok'] else 'FAIL'} {r['case']} {r['dir']}: {r['detail']}", flush=True)
    print(table(rows))
    if ARGS.rows_out:
        with open(ARGS.rows_out, "w") as f:
            json.dump(rows, f, indent=1)
    if not ARGS.no_write:
        write_results(rows, f"`tests/e2e/run.py {' '.join(sys.argv[1:])}`")
    return 0 if all(r["ok"] for r in rows) else 1


def write_results(rows, how):
    stamp = datetime.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z")
    rev = subprocess.run(["git", "-C", REPO, "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
    with open(os.path.join(HERE, "RESULTS.md"), "w") as f:
        f.write(f"# seethis e2e results\n\nRun {stamp}, branch {BRANCH} at {rev}, {how}.\nEach row is a fresh instance "
                f"moved with the real `seethis send HOST --pick ID --yes`; checks are by program (see run.py).\n\n"
                f"{caveats()}{table(rows)}\n")
    with open(os.path.join(HERE, "RESULTS.json"), "w") as f:
        json.dump(rows, f, indent=1)


ARGS = None
if __name__ == "__main__":
    sys.exit(main())
