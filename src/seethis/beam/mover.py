"""The generic CRIU mover: both ends of one move.

A (send_criu): pre_dump -> inspect -> plan with B (hashes, pids, dirs) ->
pre-stage differing files -> FREEZE: criu dump --leave-stopped -> stream the
image and the files the tree has open for writing -> B restores -> B says ok
-> A kills its stopped copy. Any failure after the freeze puts A's copy back
(SIGCONT, or kill + local criu restore when TCP sockets were locked).

B (serve): answers the plan, receives, restores via rootops in a private mount
namespace, runs the provider's hooks, reports.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid

from . import handover, proc, providers, staging
from .target import Target
from .wire import Link, LinkError

PKG_SRC = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STATE = os.path.join(os.environ.get("XDG_STATE_HOME", os.path.expanduser("~/.local/state")), "seethis", "beam")
# criu options that mean the same on restore as on dump (for the local rollback restore)
ROLLBACK_OK = {"--tcp-established", "--shell-job", "--file-locks", "--ext-unix-sk", "--link-remap"}


class MoveError(Exception):
    pass


def log(msg: str) -> None:
    print(f"seethis: {msg}", file=sys.stderr, flush=True)


def say(msg: str) -> None:
    """Progress for a person at A's terminal (stderr; SEETHIS_QUIET=1 silences it)."""
    if os.environ.get("SEETHIS_QUIET") != "1":
        print(f"seethis: {msg}", file=sys.stderr, flush=True)


def fault(name: str) -> bool:
    """Test fault injection: SEETHIS_FAULT is a comma list (e.g. a-drop-after-commit,resolve-unreachable)."""
    return name in os.environ.get("SEETHIS_FAULT", "").split(",")


def workdir(prefix: str, mid: str) -> str:
    d = f"/dev/shm/seethis-{prefix}-{mid}"
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d


def rootop(verb: str, spec: dict, wd: str, scope: str | None = None) -> dict:
    path = os.path.join(wd, f"{verb}.json")
    with open(path, "w") as f:
        json.dump(spec, f)
    cmd = [sys.executable, "-I", os.path.join(PKG_SRC, "seethis/beam/rootops.py"), verb, path]
    if scope and shutil.which("systemd-run") and os.path.isdir("/run/systemd/system"):
        # the restored tree (and its pid ns init, a fork of rootops) lives in this scope, not in the ssh session
        cmd = ["systemd-run", "--scope", "--quiet", "--collect", "-u", scope, *cmd]
    r = subprocess.run(["sudo", "-n", *cmd], capture_output=True, text=True)
    try:
        return json.loads(r.stdout.strip().splitlines()[-1])
    except Exception:
        return {"ok": False, "error": f"rootops {verb} failed ({r.returncode}): {(r.stderr or r.stdout).strip()[-500:]}"}


def tids(pids: list[int]) -> list[int]:
    """Every thread id CRIU will recreate, as the tree itself sees them (its innermost pid ns)."""
    out = []
    for p in pids:
        try:
            out += [proc.ns_pid(int(t)) for t in os.listdir(f"/proc/{p}/task")]
        except OSError:
            pass
    return sorted(set(out))


# ====================================================================== A side

def send_criu(link: Link, t: Target, prov, dry_run: bool = False, host: str = "") -> dict:
    mid = uuid.uuid4().hex[:8]
    st: dict = {"id": mid, "kind": t.kind}
    if t.root_pid is None:
        raise MoveError(f"{t.id}: no root pid")
    prov.pre_dump(t)
    frozen = False
    phase = "pre"
    wd = workdir("out", mid)
    info = None
    try:
        t0 = time.time()
        info = proc.inspect(t.root_pid, t.meta.get("pids"), own_netns=bool(t.meta.get("netns_path")))
        if info.blockers:
            raise MoveError("cannot move: " + "; ".join(info.blockers))
        cdirs = [d.rstrip("/") for d in t.meta.get("carry_dirs", [])]
        def in_cdir(p: str) -> bool:
            return any(p.startswith(d + "/") for d in cdirs)
        # files under a carried dir change while the app runs (a browser's caches): never hash-stage them,
        # ship them in the freeze, even when carry_exclude leaves their directory out (open files must exist)
        carry = carry_set(info, in_cdir)
        ro = {p for p in info.mapped | {p for p, o in info.open_files.items() if not o["write"]} if not in_cdir(p)}
        planned = set(ro)  # staged by hash; anything open at the dump beyond these and carry is carried late
        hashes = staging.hash_files(ro, info.fsroot)
        dirs = info.cwds | {os.path.dirname(p) for p in info.unix_binds} | {os.path.dirname(p) for p in carry}
        dirs |= {os.path.dirname(d.rstrip("/")) for d in t.meta.get("carry_dirs", [])}
        pd = [x.rstrip("/") for x in t.meta.get("provider_dirs", [])]
        # dirs the provider makes itself in prepare_restore (root-owned session dirs): not ours to create
        all_dirs = sorted(dirs)
        dirs = sorted(d for d in dirs if not any(d == x or d.startswith(x + "/") for x in pd))
        st["hash_s"] = round(time.time() - t0, 3)
        st["pids"] = len(info.pids)
        est = sum(proc.anon_bytes(p) for p in info.pids) + sum(
            os.path.getsize(info.fs(p)) for p in carry if os.path.isfile(info.fs(p)))
        st["est_image"] = est
        say(f"preflight: {len(info.pids)} process{'es' if len(info.pids) != 1 else ''}, about {est / 1e6:.0f} MB to move")
        link.send_json({"op": "plan", "id": mid, "target": t.to_json(), "hashes": hashes, "dirs": dirs, "est_bytes": est,
                        "tids": tids(info.pids), "uid": os.getuid(), "all_dirs": all_dirs, "has_pty": info.has_pty, "dry_run": dry_run})
        plan = link.recv_json()
        st["files_mapped"], st["files_differ"], st["files_cached_on_b"] = len(hashes), len(plan["need"]) + plan.get("cached", 0), plan.get("cached", 0)
        if plan.get("problems"):
            raise MoveError("B refused: " + "; ".join(plan["problems"]))
        if dry_run:
            st["dry_run"] = {"would_stage": plan["need"], "would_carry": carry, "warnings": info.warnings}
            link.send_json({"op": "bye"})
            return st
        t1 = time.time()
        if plan["need"]:
            nb = sum(os.path.getsize(info.fs(p)) for p in plan["need"] if os.path.exists(info.fs(p)))
            say(f"copying {len(plan['need'])} files {host} lacks ({nb / 1e6:.1f} MB) before the freeze")
        link.send_json({"op": "stage"})
        s = link.send_dir([(info.fs(p), "root" + p) for p in plan["need"] if os.path.exists(info.fs(p))])
        st["prestage_raw"], st["prestage_wire"], st["prestage_s"] = s["raw"], s["wire"], round(time.time() - t1, 3)
        # ------------------------------------------------------------ freeze
        # Up to ATTEMPTS freezes: a restore can fail on something transient in the image itself (an fd in
        # flight in a unix socket queue at the instant of the dump, seen with Chrome), so the retry thaws
        # A's still-intact tree and dumps afresh; restoring the same image again would fail the same way.
        # Ownership follows handover.py: phase "pre" (B cannot have it) -> "ambiguous" (the image's end
        # frame left A) -> "restored" (B runs it, A undecided) -> "decided" (commit on disk) -> "b-owns".
        attempts = int(os.environ.get("SEETHIS_ATTEMPTS", "3"))
        st["attempts"] = []
        for attempt in range(1, attempts + 1):
            if attempt > 1:
                time.sleep(1.0)
                prov.pre_dump(t)  # re-capture app state; meta goes to B with the image
                info = proc.inspect(t.root_pid, t.meta.get("pids"), own_netns=bool(t.meta.get("netns_path")))
                if info.blockers:
                    raise MoveError("cannot move: " + "; ".join(info.blockers))
                carry = carry_set(info, in_cdir)  # (was: write-opened only, dropping a profile's open files)
            img = os.path.join(wd, "img")
            shutil.rmtree(img, ignore_errors=True)
            frozen = True
            phase = "pre"
            link.end_attempted = False
            try:
                res = freeze_and_ship(link, t, info, carry, img, wd, st, planned)
                st["attempts"].append({"ok": True})
                break
            except MoveError as e:
                # B answered: its restore failed and it holds no copy (definite), or the dump failed here
                st["attempts"].append({"ok": False, "error": str(e)[:500]})
                retryable = getattr(e, "retryable", False) and attempt < attempts
                log(f"attempt {attempt} failed after the freeze: {str(e)[:300]}")
                rb = rollback(t, info, img, wd, prov)
                st["rollback"] = rb
                frozen = False
                if rb.get("ok") and rb.get("pid") and rb["pid"] != t.root_pid:
                    # restored locally (in a fresh pid ns): same program, new host pids. The retry must
                    # follow it, or it dumps the dead original (seen: tcp-rollback with rollback=restore)
                    t.root_pid = rb["pid"]
                    t.meta.pop("pids", None)
                log(f"rollback: {'ok, running again here (' + rb.get('how', '') + ')' if rb.get('ok') else 'FAILED: ' + str(rb.get('error'))}")
                if not (retryable and rb.get("ok")):
                    raise
                log(f"retrying with a fresh dump ({attempt + 1}/{attempts})")
        st["remote"] = res
        phase = "restored"
        # one builder for every record: a hand-built copy here once lacked "unlock" and "starts", and
        # every committed move of a program with TCP failed A's cleanup with KeyError (batch 7)
        rec = rec_for(mid, host, t, info)
        if fault("a-drop-after-restored"):
            link.close()
            raise LinkError("SEETHIS_FAULT=a-drop-after-restored: dropped the link before deciding (test)")
        if fault("a-stall-after-restored"):
            time.sleep(8)  # longer than B's shortened wait: B must stop/keep its copy, then take the commit
        if fault("a-raise-before-commit"):
            raise RuntimeError("SEETHIS_FAULT=a-raise-before-commit: an unexpected error before deciding (test)")
        say(f"restored on {host} in {(res.get('criu_s') or 0):.2f} s; handing over")
        tp = time.time()
        handover.a_decide(mid, rec)
        st.setdefault("phases_a", {})["decide"] = round(time.time() - tp, 3); tp = time.time()
        phase = "decided"
        link.send_json({"op": "commit"})
        if fault("a-drop-after-commit"):
            link.close()
            raise LinkError("SEETHIS_FAULT=a-drop-after-commit: dropped the link after sending commit (test)")
        ack = link.recv_json()
        st["phases_a"]["commit_round_trip"] = round(time.time() - tp, 3)
        if ack.get("state") != "committed":
            raise LinkError(f"B did not confirm the commit: {ack}")
        st["freeze_to_running_s"] = round(time.time() - st.pop("freeze_t0"), 3)
        phase, frozen, retired = "b-owns", False, False
        if ack.get("after_commit"):
            st["after_commit"] = ack["after_commit"]  # e.g. view_hint from the provider's post_commit on B
        if fault("a-raise-after-commit"):
            raise RuntimeError("SEETHIS_FAULT=a-raise-after-commit: failing after B confirmed (test)")
        st.setdefault("warnings", []).extend(finish_on_a(t, prov, rec, wd))
        retired = True
        try:
            if fault("a-drop-before-done"):
                link.close()
                raise LinkError("SEETHIS_FAULT=a-drop-before-done (test)")
            link.send_json({"op": "done"})
        except (LinkError, OSError) as e:
            log(f"B runs it; only the closing 'done' did not arrive ({e}), harmless")
        return st
    except BaseException as e:
        if phase == "b-owns":
            # B confirmed the commit: the program runs there and A's copy is retired. Whatever fails now
            # (post_send, unlock, the closing "done") is a warning; an abort or a "failed" here would be a
            # lie, and the abort hook could even harm B's copy.
            log(f"after the commit: {type(e).__name__}: {e} (the move succeeded; this is only a warning)")
            st.setdefault("warnings", []).append(f"after commit: {type(e).__name__}: {e}")
            if not retired:
                # A's frozen copy must still go, or a stopped second copy stays behind here
                try:
                    st["warnings"].extend(finish_on_a(t, prov, rec, wd))
                except Exception as fe:
                    st["warnings"].append(f"retiring A's copy: {type(fe).__name__}: {fe}")
            return st
        if frozen and phase in ("ambiguous", "restored", "decided") or (frozen and getattr(link, "end_attempted", False)):
            # B may hold a copy, running or (once it sees the dead link) stopped. Never guess: ask it.
            decision = "commit" if phase == "decided" else "abort"
            if decision == "abort":
                handover.a_record(mid, rec_for(mid, host, t, info), "abort")
            log(f"link lost {'after deciding commit' if decision == 'commit' else 'before a decision'} "
                f"({str(e)[:200]}); asking {host} over a new ssh to {decision}")
            b = handover.ask_b(host, mid, decision)
            r = handover.a_apply(handover.read(f"out-{mid}") or rec_for(mid, host, t, info) | {"decision": decision}, b)
            st["handover"] = {"phase": phase, "decision": decision, "b": b, **r}
            log(f"handover: {r['how']}")
            frozen = False
            if r["owner"] == "B":
                st.setdefault("warnings", []).extend(finish_on_a(t, prov, None, wd, kill=False))
                st["remote"] = st.get("remote") or {"host": host, "resolved": True}
                st["note"] = "link lost after the commit; resolved over a new ssh"
                return st
            if r["owner"] == "A":
                st["rollback"] = {"ok": True, "how": r["how"] + " (after asking B)"}
            else:
                st["rollback"] = {"ok": False, "how": "none", "error": r["how"]}
                e = MoveError(f"UNRESOLVED: {e}; {r['how']}")
        elif frozen:
            log(f"move failed after the freeze ({str(e)[:300]}); putting it back here")
            rb = rollback(t, info, os.path.join(wd, "img"), wd, prov)
            st["rollback"] = rb
            log(f"rollback: {'ok, running again here (' + rb.get('how', '') + ')' if rb.get('ok') else 'FAILED: ' + str(rb.get('error'))}")
        try:
            link.send_error(f"A aborted: {e}")
        except Exception:
            pass
        try:
            prov.abort(t)
        except Exception as ae:
            log(f"{t.kind} abort hook failed: {ae}")
        if not isinstance(e, MoveError):
            e = MoveError(str(e)) if isinstance(e, (LinkError, OSError)) else e
        if isinstance(e, MoveError):
            e.stats = st  # type: ignore[attr-defined]
        raise e
    finally:
        shutil.rmtree(wd, ignore_errors=True)


KEPT = "/dev/shm/seethis-kept-"


def keep_image(t: Target, img: str, args: list, why: str) -> dict:
    kid = uuid.uuid4().hex[:8]
    dst = KEPT + kid
    try:
        os.rename(img, dst)
        with open(os.path.join(dst, "kept.json"), "w") as f:
            json.dump({"id": kid, "target": t.to_json(), "args": args, "at": time.time(), "why": why[:2000]}, f)
    except OSError as e:
        return {"kept": None, "keep_error": f"could not keep the image: {e}"}
    say(f"THE PROGRAM IS NOT RUNNING: putting it back failed. Its image is kept in {dst}; "
        f"retry with: seethis restore-kept {kid}")
    return {"kept": dst, "retry": f"seethis restore-kept {kid}"}


def kept_list() -> list[dict]:
    out = []
    for d in sorted(os.listdir("/dev/shm")):
        if d.startswith(os.path.basename(KEPT)):
            try:
                k = json.load(open(f"/dev/shm/{d}/kept.json"))
            except (OSError, ValueError):
                k = {"id": d[len(os.path.basename(KEPT)):], "broken": True}
            k["path"] = f"/dev/shm/{d}"
            out.append(k)
    return out


def restore_kept(kid: str) -> dict:
    """Restore a kept image here: the provider rebuilds what the program lives in (a session's netns
    and run dir, as on B), then a local restore with the same mounts. The image goes only on success."""
    d = KEPT + kid
    k = json.load(open(os.path.join(d, "kept.json")))
    t = Target.from_json(k["target"])
    prov = providers.get(t.kind)
    netns, mounts = t.meta.get("netns_path"), {}
    if hasattr(prov, "prepare_restore"):
        extra = prov.prepare_restore(t.meta) or {}
        netns = extra.get("netns") or netns
        mounts = extra
    elif hasattr(prov, "restore_mounts"):
        mounts = prov.restore_mounts(t.meta) or {}
    wd = workdir("kept", kid)
    try:
        r = rootop("local_restore", {"img": d, "args": k.get("args", []), "netns": netns,
                                     "binds": mounts.get("binds", []), "hide": mounts.get("hide", [])}, wd)
    finally:
        shutil.rmtree(wd, ignore_errors=True)
    if not r.get("ok"):
        hook = getattr(prov, "failed_restore", None)
        if hook:
            try:
                hook(t.meta)
            except Exception:
                pass
        return {"ok": False, "error": r.get("error"), "kept": d}
    hook = getattr(prov, "post_restore", None)
    if hook:
        try:
            hook(t.meta, r["pid"])
        except Exception as e:
            r["warning"] = f"post_restore: {e}"
    subprocess.run(["sudo", "-n", "rm", "-rf", "--one-file-system", d])
    return {"ok": True, "pid": r["pid"], **({"warning": r["warning"]} if r.get("warning") else {})}


def rec_for(mid: str, host: str, t: Target, info) -> dict:
    return {"id": mid, "host": host, "pids": list(info.pids) if info else [], "root": t.root_pid,
            "starts": proc.starts(info.pids) if info else {},
            "tcp": bool(info and info.tcp), "unlock": unlock_spec(info, t.root_pid, t.meta.get("netns_path")),
            "target": t.to_json()}


def finish_on_a(t: Target, prov, rec: dict | None, wd: str, kill: bool = True) -> list[str]:
    """B owns the program: retire A's stopped copy (unless a_apply already did), run post_send.
    Each step runs even when an earlier one failed (a session's teardown must not be skipped because an
    unlock failed); failures come back as warnings, since the move itself has succeeded."""
    warn = []

    def step(what, fn):
        try:
            fn()
        except Exception as e:
            msg = f"{what}: {type(e).__name__}: {e}"
            log(f"after the move, {msg}")
            warn.append(msg)

    if kill and rec:
        step("killing A's copy", lambda: proc.signal_pids(list(reversed(rec["pids"])), signal.SIGKILL, rec.get("starts")))
        if rec.get("tcp"):
            # A's copy is gone, but its connections' DROP rules are not
            if rec.get("unlock"):
                step("removing CRIU's lock rules", lambda: rootop_unlock(rec["unlock"]))
            else:
                warn.append("no unlock spec in the move record (older record?): run `seethis gc` for CRIU's lock rules")
    hook = getattr(prov, "post_send", None)
    if hook:
        step(f"{t.kind} post_send", lambda: hook(t))
    return warn


def unlock_spec(info, root: int, netns: str | None) -> dict:
    """What rootops.unlock needs to find CRIU's lock: the connections (iptables method) and the root pid
    as the host and as criu saw it inside a pid ns (nftables method's table name)."""
    return {"conns": [[c["local"], c["remote"]] for c in (info.tcp if info else [])], "netns": netns,
            "pids": [root, proc.ns_pid(root)], "tree": list(info.pids) if info else []}


def lock_sweep(dry_run: bool = False) -> dict:
    """Stale CRIU lock rules on this machine (rootops.sweep); hibernated images keep theirs."""
    try:
        from .. import hib
        imgs = [r["image"] for r in hib.records() if r.get("state") == "hibernated" and r.get("image")]
    except Exception:
        imgs = None
    if imgs is None:
        return {"ok": False, "error": "cannot read the hibernate records; nothing removed"}
    d = workdir("sweep", uuid.uuid4().hex[:8])
    try:
        return rootop("sweep", {"keep_images": imgs, "dry_run": dry_run}, d)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def session_sweep(dry_run: bool) -> dict:
    """Session plumbing (helper, netns, run dir) whose program is gone: session.sweep_orphans as root."""
    from seethis import session
    r = subprocess.run(session.priv_cmd("_sweep", "dry" if dry_run else "run"), capture_output=True, text=True, timeout=120)
    try:
        return json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"error": (r.stderr or r.stdout).strip()[-300:]}


def scope_sweep(dry_run: bool = False) -> dict:
    """Restored copies left in seethis-KIND-MID[-x].scope units after their move was aborted.

    Only scopes whose move record here says "aborted" are stopped: that copy must not exist. A scope with
    no record is listed, never touched: copies moved before the handover existed (before ~05:00
    2026-12-21) have none and are legitimate running programs."""
    import re
    r = subprocess.run(["systemctl", "list-units", "--type=scope", "--all", "--plain", "--no-legend", "seethis-*"],
                       capture_output=True, text=True)
    out = {"ok": True, "stopped": [], "unknown": [], "kept": 0}
    for line in r.stdout.splitlines():
        name = line.split()[0] if line.split() else ""
        m = re.match(r"seethis-[a-z]+-([0-9a-f]{8})(?:-[0-9a-f]{6})?\.scope$", name)
        if not m:
            continue
        rec = handover.read(m.group(1))
        if rec and rec.get("state") == "aborted":
            if not dry_run:
                stop_unit(name, None)
            out["stopped"].append(name)
        elif not rec:
            out["unknown"].append(name)
        else:
            out["kept"] += 1
    return out


def rootop_unlock(spec: dict) -> None:
    d = workdir("unlock", uuid.uuid4().hex[:8])
    try:
        rootop("unlock", spec, d)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def carry_entries(t: Target, info, carry: list[str]) -> list[tuple[str, str]]:
    ent = [(info.fs(p), "carry" + p) for p in carry if os.path.exists(info.fs(p))]
    for d in t.meta.get("carry_dirs", []):
        if os.path.isdir(info.fs(d)):
            ent.append((info.fs(d), "carrydir" + d))
    return ent


def carry_set(info, in_cdir) -> list[str]:
    # files under a carried dir change while the app runs (a browser's caches): never hash-stage them,
    # ship them in the freeze, even when carry_exclude leaves their directory out (open files must exist)
    return sorted({p for p, o in info.open_files.items() if o["write"] or in_cdir(p)}
                  | {p for p in info.mapped if in_cdir(p)})


def late_files(t: Target, info, known: set[str]) -> tuple[list[str], list[str]]:
    """After the dump, with the tree stopped: regular files it has open or mapped that the plan neither
    staged nor carries. They were opened after the plan (batch 10: Chrome's lazily downloaded
    model.tflite, created in the VM, missing on B: "Can't open file ... on restore"). Carried in the
    freeze when they are the user's; anything else is reported, and criu on B says if it was needed."""
    try:
        now = proc.inspect(t.root_pid, list(info.pids), own_netns=bool(t.meta.get("netns_path")))
    except Exception as e:
        log(f"re-inspect after the dump failed: {e}")
        return [], []
    uid = os.getuid()
    take, other = [], []
    for p in sorted((set(now.open_files) | now.mapped) - known):
        f = info.fs(p)
        try:
            st_ = os.stat(f)
        except OSError:
            continue  # deleted while open: criu keeps those in the image (ghost files)
        if not os.path.isfile(f):
            continue
        (take if st_.st_uid == uid else other).append(p)
    return take, other


def freeze_and_ship(link: Link, t: Target, info, carry: list[str], img: str, wd: str, st: dict,
                    planned: set[str] | None = None) -> dict:
    """One freeze: dump (A's tree stays stopped), stream, wait for B. Raises MoveError
    (with .retryable when B got the image but could not run it)."""
    tf = time.time()
    say("freezing")
    d = rootop("dump", {"pid": t.root_pid, "img": img, "uid": os.getuid(), "args": list(t.criu_dump_args),
                        "netns": t.meta.get("netns_path"),
                        "mntns": f"/proc/{t.root_pid}/ns/mnt" if info.fsroot else None,
                        # restored earlier into a pid ns of its own: dump from inside it, by its ns pid,
                        # so the ns is criu's own and not part of the image
                        "pidns": f"/proc/{t.root_pid}/ns/pid" if info.pidns else None,
                        "ns_root": proc.ns_pid(t.root_pid) if info.pidns else None,
                        "tree": list(info.pids)}, wd)
    st["dump_s"] = d.get("dump_s")
    if not d["ok"]:
        e = MoveError(d["error"])
        e.retryable = True  # type: ignore[attr-defined]  # e.g. a connection in flight; the tree was resumed
        raise e
    open(os.path.join(img, ".seethis-dump-ok"), "w").close()  # rollback restores only from a finished dump
    tl = time.time()
    if planned is not None:
        late, other = late_files(t, info, planned | set(carry))
        if late:
            sizes = {p: os.path.getsize(info.fs(p)) for p in late}
            total = sum(sizes.values())
            cap = int(float(os.environ.get("SEETHIS_LATE_MAX_MB", "512")) * 2**20)
            if total > cap:
                # found only now (opened after the plan), so the earliest refusal is here: before streaming,
                # and the caller thaws the frozen tree. Not retryable: the next attempt would find them again.
                big = sorted(sizes.items(), key=lambda x: -x[1])[:5]
                raise MoveError(f"the program opened {len(late)} file(s) after the plan, {total / 2**20:.0f} MiB in all, "
                                f"over the {cap / 2**20:.0f} MiB limit for files sent during the freeze: "
                                + ", ".join(f"{p} ({n / 2**20:.0f} MiB)" for p, n in big)
                                + ". Close them, put them on B first, or raise SEETHIS_LATE_MAX_MB.")
            carry = sorted(set(carry) | set(late))
            st["late_files"] = {"count": len(late), "bytes": total, "paths": late[:20]}
            log(f"{len(late)} file(s) opened after the plan; carrying them: {', '.join(late[:5])}")
        if other:
            st.setdefault("warnings", []).append(f"opened after the plan and not the user's, not carried: {', '.join(other[:5])}")
    st.setdefault("phases_a", {})["late_files"] = round(time.time() - tl, 3)
    t2 = time.time()
    link.send_json({"op": "image", "target": t.to_json()})
    if fault("transfer"):
        link.send(b"D", b"\x00" * 1000)
        link.flush()
        link.close()
        raise MoveError("SEETHIS_FAULT=transfer: dropped the link mid-image on purpose (test)")
    excl = set(t.meta.get("carry_exclude", []))
    s = link.send_dir([(img, "img")] + carry_entries(t, info, carry), exclude=excl)
    st["image_raw"], st["image_wire"], st["transfer_s"] = s["raw"], s["wire"], round(time.time() - t2, 3)
    st["transfer_parts"] = {"a": s.get("parts"), "b": (s.get("ack") or {}).get("parts")}
    say(f"frozen in {st.get('dump_s') or 0:.2f} s; sent {s['wire'] / 1e6:.1f} MB in {st['transfer_s']:.2f} s"
        f" ({s['wire'] / 1e6 / max(st['transfer_s'], 0.001):.0f} MB/s); restoring there")
    if fault("a-drop-after-image"):
        link.close()
        raise LinkError("SEETHIS_FAULT=a-drop-after-image: dropped the link after the image, before B's answer (test)")
    tw = time.time()
    res = link.recv_json()
    st["phases_a"]["wait_b_restored"] = round(time.time() - tw, 3)
    if res.get("copy_left"):
        # B's restore failed but its copy could not be removed: thawing here could make two. Go the
        # lost-link way: ask B over a new ssh to discard it; A stays frozen until that is confirmed.
        raise LinkError(f"restore on B failed and B could not remove its copy: {res.get('error')}")
    if not res.get("ok"):
        e = MoveError(f"restore on B failed: {res.get('error')}")
        e.retryable = True  # type: ignore[attr-defined]
        raise e
    st["restored_s"] = round(time.time() - tf, 3)  # B has it, stopped; running once A commits
    st["freeze_t0"] = tf
    return res


def rollback(t: Target, info, img: str, wd: str, prov=None) -> dict:
    alive = [p for p in info.pids if os.path.exists(f"/proc/{p}")] if info else []
    # A failed move must never lose the program. Default: thaw the stopped original; it always survives,
    # its TCP connections keep working once rootops.unlock drops CRIU's DROP rules and takes the sockets
    # out of repair mode (before 2026-12-21 it did neither, hence "3 reconnects in 3 attempts").
    # meta["rollback"] = "restore" kills it and restores the image locally instead (0 reconnects), but only
    # when there is a complete image: a failed dump leaves none, and criu has already resumed the tree.
    # Thaw does not need every pid alive: a short-lived child may exit during the freeze (seen: criu's
    # dump failed on such a child; the old all-pids test then fell through to kill + "no image").
    mode = os.environ.get("SEETHIS_ROLLBACK") or t.meta.get("rollback") or "thaw"
    complete = os.path.exists(os.path.join(img, ".seethis-dump-ok"))
    if alive and not (mode == "restore" and complete):
        if info.tcp:
            rootop("unlock", unlock_spec(info, t.root_pid, t.meta.get("netns_path")), wd)
        proc.signal_pids(info.pids, signal.SIGCONT, info.starts)
        how = "thaw" + (" + network unlock" if info.tcp else "")
        if len(alive) < len(info.pids):
            how += f" ({len(info.pids) - len(alive)} of {len(info.pids)} processes had exited)"
        return {"ok": True, "how": how}
    if not complete:
        return {"ok": False, "how": "none", "error": "the tree is gone here and there is no complete image to restore from"}
    proc.signal_pids(alive, signal.SIGKILL, info.starts)
    for _ in range(100):
        if not any(os.path.exists(f"/proc/{p}") for p in alive):
            break
        time.sleep(0.02)
    args = [a for a in t.criu_dump_args if a in ROLLBACK_OK]
    mounts = {}
    if hasattr(prov, "restore_mounts"):
        try:
            mounts = prov.restore_mounts(t.meta) or {}
        except Exception as e:
            log(f"{t.kind} restore_mounts: {e}")
    if fault("a-rollback-fails"):
        r = {"ok": False, "error": "SEETHIS_FAULT=a-rollback-fails: the local restore failed (test)"}
    else:
        r = rootop("local_restore", {"img": img, "args": args, "netns": t.meta.get("netns_path"),
                                     "binds": mounts.get("binds", []), "hide": mounts.get("hide", [])}, wd)
    r["how"] = "kill + local criu restore"
    if not r.get("ok"):
        # A's tree is already killed: the image is now the only copy of the program. Never let the
        # work dir cleanup delete it (before 2026-12-21 it did).
        r.update(keep_image(t, img, args, r.get("error", "")))
    # new host pids now: the provider's abort hook, which runs after every rollback, re-reads them
    # (session: _relocate, beam-session d315d0f)
    # no unlock here: criu restore removes the dump's DROP rules itself (measured: 2 after the dump, 0
    # after a restore on the same machine). The rules leak only where nothing is restored: A after a
    # successful move, or after a thaw; finish_on_a / a_apply / the thaw path unlock those.
    return r


# ====================================================================== B side

def serve(link: Link) -> int:
    """Handle one move. Returns an exit code."""
    stage = None
    plan = None
    prov = None
    meta: dict = {}
    awaiting = None  # move id whose restored copy waits here (stopped) for A's decision
    committed = False
    watchdog = None
    try:
        while True:
            msg = link.recv_json()
            op = msg.get("op")
            if op == "plan":
                plan = msg
                t = Target.from_json(msg["target"])
                meta = t.meta
                stage = workdir("in", msg["id"])
                problems = []
                try:
                    prov = providers.get(t.kind)
                except Exception as e:
                    problems.append(f"no {t.kind} provider on {os.uname().nodename}: {e}")
                if msg["uid"] != os.getuid():
                    problems.append(f"uid differs (A {msg['uid']}, B {os.getuid()})")
                # restores always go into a fresh pid ns, where A's pids are free; only with that turned off
                # (SEETHIS_NO_PIDNS, or a provider's meta pidns_ok=False) must they be free here
                plan["pidns"] = not (t.meta.get("pidns_ok") is False or os.environ.get("SEETHIS_NO_PIDNS"))
                busy = [p for p in msg["tids"] if os.path.exists(f"/proc/{p}")]
                if busy and not plan["pidns"]:
                    problems.append(f"pid(s) {busy[:5]} are in use on {os.uname().nodename}; CRIU restores the same pids")
                est = int(msg.get("est_bytes") or 0)
                if est:
                    from .doctor import meminfo
                    avail = meminfo().get("MemAvailable", 0)
                    sv = os.statvfs("/dev/shm")
                    shm = sv.f_bavail * sv.f_frsize
                    here = os.uname().nodename
                    if avail < est + (256 << 20):
                        problems.append(f"{here} has {avail / 2**30:.1f} GiB of memory available, the program needs "
                                        f"about {est / 2**30:.1f} GiB (+0.25 spare); free some memory on {here}")
                    if shm < est + (64 << 20):
                        problems.append(f"{here} has {shm / 2**30:.1f} GiB free in /dev/shm, the image needs about "
                                        f"{est / 2**30:.1f} GiB; free space there (seethis gc frees the pre-stage store)")
                if not (shutil.which("criu") or os.path.exists("/usr/sbin/criu")):
                    problems.append(f"criu is not installed on {os.uname().nodename}; run there: ownbox update seethis --yes")
                if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode:
                    problems.append(f"passwordless sudo is not set up on {os.uname().nodename}")
                for d in msg["dirs"]:
                    try:
                        if not msg.get("dry_run"):
                            os.makedirs(d, exist_ok=True)
                        elif not os.path.isdir(d):
                            pass
                    except OSError:
                        pass  # created as root (owned by the user) right before criu restore
                differ = staging.compare(msg["hashes"])
                need = [p for p in differ if not staging.cas_has(msg["hashes"][p])]
                for p in differ:
                    staging.touch(msg["hashes"][p])
                plan["differ"] = differ
                link.send_json({"need": need, "cached": len(differ) - len(need), "problems": problems,
                                "pidns": plan["pidns"]})
            elif op == "stage":
                link.recv_dir(stage)
                staging.cas_put(os.path.join(stage, "root"), plan["hashes"])
            elif op == "image":
                if msg.get("target"):
                    plan["target"] = msg["target"]  # meta as of this freeze (pre_dump may add state)
                    meta = msg["target"].get("meta", meta)
                for sub in ("img", "carry", "carrydir"):
                    shutil.rmtree(os.path.join(stage, sub), ignore_errors=True)
                link.recv_dir(stage)
                r = restore_here(plan, prov, meta, stage)
                if r.get("ok"):
                    awaiting = plan["id"]
                    # bounded wait for A's decision: then the copy stays stopped ("pending") until a
                    # resolve; a late commit on this link still completes the move
                    wait = float(os.environ.get("SEETHIS_COMMIT_WAIT", "5" if fault("b-short-commit-wait") else "120"))
                    watchdog = threading.Timer(wait, handover.b_link_lost, (plan["id"], f"no decision from A within {wait:.0f} s"))
                    watchdog.daemon = True
                    watchdog.start()
                    if fault("b-drop-after-restore"):
                        raise LinkError("SEETHIS_FAULT=b-drop-after-restore: restored, dropping the link before replying (test)")
                link.send_json(r)
            elif op == "commit":
                if watchdog:
                    watchdog.cancel()
                b = b_commit(plan["id"], "commit", prov)
                awaiting = None
                committed = True
                if fault("b-drop-before-committed"):
                    raise LinkError("SEETHIS_FAULT=b-drop-before-committed: committed, dropping the link before replying (test)")
                link.send_json(b)
            elif op == "carry":
                t = Target.from_json(msg["target"])
                prov = providers.get(t.kind)
                prov.receive(t.meta, link)
            elif op == "done":
                try:
                    staging.gc()
                except Exception as e:
                    log(f"store gc: {e}")
                return 0
            elif op == "doctor":
                from .doctor import local_checks
                link.send_json({"checks": local_checks("B"), "host": os.uname().nodename})
            elif op == "bye":
                return 0
            else:
                raise LinkError(f"unknown op {op!r}")
    except LinkError as e:
        if committed:
            return 0  # A finished and closed before (or instead of) "done": the move is complete
        log(f"receive: {e}")
        return 1
    except Exception as e:
        # tell A why, instead of leaving it a broken pipe (A then rolls back)
        msg = f"B ({os.uname().nodename}) failed: {type(e).__name__}: {e}"
        log(msg)
        link.send_error(msg)
        return 1
    finally:
        if watchdog:
            watchdog.cancel()
        if awaiting:
            handover.b_link_lost(awaiting, "the link to A ended before its decision")
        if stage:
            shutil.rmtree(stage, ignore_errors=True)


def pidns_init(pid: int) -> int | None:
    """Host pid of the init of pid's pid ns (its parent is not it for a shell job: init -> holder -> job)."""
    p = pid
    for _ in range(64):
        if proc.ns_pid(p) == 1:
            return p
        p = proc.ppid(p)
        if p <= 1:
            return None
    return None


def b_commit(mid: str, decision: str, prov=None) -> dict:
    """Apply A's decision here; after a commit the provider's post_commit runs on the live program."""
    b = handover.b_resolve(mid, decision)
    if decision == "commit" and b.get("was") in ("awaiting", "pending"):
        rec = handover.read(mid) or {}
        meta = (rec.get("target") or {}).get("meta", {})
        if prov is None and rec.get("target"):
            prov = providers.get(rec["target"].get("kind"))
        hook = getattr(prov, "post_commit", None)
        if hook or fault("b-raise-in-post-commit"):
            try:
                if fault("b-raise-in-post-commit"):
                    raise RuntimeError("SEETHIS_FAULT=b-raise-in-post-commit (test)")
                # a provider with a late hook takes app=False here: only the fast part before the ack
                # (session-9d 3d3a4df); the app's own check runs in post_commit_late, after it
                ret = hook(meta, rec["pid"], app=False) if hasattr(prov, "post_commit_late") else hook(meta, rec["pid"])
                if isinstance(ret, dict) and ret:
                    b["after_commit"] = ret  # goes back to A in the commit reply (view_hint, app checks)
            except Exception as e:
                log(f"post_commit hook failed (the program runs): {e}")
                b["after_commit"] = {"warning": f"post_commit failed: {e}"}
        late = getattr(prov, "post_commit_late", None)
        if late or fault("late-hook-probe"):
            b["late_log"] = run_late(mid, late, meta, rec["pid"])
    return b


LATE_DIR = os.path.expanduser("~/.local/state/seethis/late")


def run_late(mid: str, hook, meta: dict, pid: int) -> str:
    """The provider's post_commit_late, after B has committed: slow checks (Chrome's tab check and
    repair, 2.1-2.2 s per move) that used to run before the "committed" reply, while A still counted
    the program as frozen. Runs in a detached child: A closes the link within seconds, and a check in
    the ssh session itself would die with it. Output goes to a log, never to the link (an inherited
    stderr would keep ssh open). It cannot change the move: B already owns the program."""
    os.makedirs(LATE_DIR, exist_ok=True)
    path = os.path.join(LATE_DIR, f"{mid}.log")
    if os.fork():
        return path
    try:
        os.setsid()
        if os.fork():
            os._exit(0)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        dn = os.open(os.devnull, os.O_RDONLY)
        os.dup2(dn, 0), os.dup2(fd, 1), os.dup2(fd, 2)
        t0 = time.time()
        try:
            if fault("late-hook-probe"):
                time.sleep(3)
                out = {"probe": "late hook ran"}
            else:
                out = hook(meta, pid)
            print(json.dumps({"ok": True, "s": round(time.time() - t0, 3), "result": out}), flush=True)
        except BaseException as e:
            print(json.dumps({"ok": False, "s": round(time.time() - t0, 3), "error": f"{type(e).__name__}: {e}"}), flush=True)
    finally:
        os._exit(0)


def b_resolve_cli(mid: str, decision: str) -> int:
    print(json.dumps(b_commit(mid, decision)))
    return 0


def restore_here(plan: dict, prov, meta: dict, stage: str) -> dict:
    t0 = time.time()
    mid = plan["id"]
    t = Target.from_json(plan["target"])
    started, r, spec = False, None, {}
    try:
        if fault("restore"):  # (pidns: see the plan step)
            raise RuntimeError("SEETHIS_FAULT=restore: failing the restore on purpose (test)")
        # A provider whose post_restore/verify needs the program live (session viewer, Chrome tab check)
        # restores running and is paused again right after: a brief window where an aborted move did run.
        live = bool(meta.get("verify_live") or getattr(prov, "restore_live", False))
        ph: dict = {}
        tp = time.time()
        # provider first: it may create (root-owned) dirs that carried files land in
        extra = prov.prepare_restore(meta) or {}
        ph["prepare"] = round(time.time() - tp, 3); tp = time.time()
        carried = carry_in(stage, mid, meta.get("carry_dirs", []), extra.get("binds", []))
        ph["carry_in"] = round(time.time() - tp, 3)
        spec = {"img": os.path.join(stage, "img"), "stage": stage,
                "files": [[staging.cas_path(plan["hashes"][p]), p] for p in plan.get("differ", [])],
                # stopped until A commits: an aborted move then never ran here (no double side effects)
                "args": list(t.criu_restore_args) + list(extra.get("restore_args", [])) + ([] if live else ["--leave-stopped"]),
                "env": extra.get("env", {}), "netns": extra.get("netns"), "binds": extra.get("binds", []),
                "hide": extra.get("hide", []), "ovl": f"/dev/shm/seethis-ovl-{mid}-{uuid.uuid4().hex[:6]}",  # per attempt: a retry must not meet the last one's dirs
                # again right before criu restore, as root: prepare_restore may have wiped and rebuilt its own
                # dirs (session: run/tmp, where Chrome's SingletonSocket is bound)
                "adopt_tty": meta.get("adopt_tty"), "pidns": plan.get("pidns", True),
                # through the provider's binds: a session's /tmp/sub is made in its run dir, not B's /tmp
                "mkdirs": [host_path(d, extra.get("binds", [])) for d in plan.get("all_dirs", plan.get("dirs", []))], "uid": os.getuid(), "gid": os.getgid(), "devpts": plan.get("has_pty", False),
                # unique per attempt: the scope of a failed attempt must never block the next one
                "unit": f"seethis-{t.kind}-{mid}-{uuid.uuid4().hex[:6]}"}
        started = True
        tp = time.time()
        r = rootop("restore", spec, stage, scope=spec["unit"] if spec.get("pidns") else None)
        ph["rootops_restore"] = round(time.time() - tp, 3)
        if not r.get("ok"):
            # criu cleans up after itself, but rootops may have failed after it (pid lookup, keys):
            # whatever runs in the scope goes
            left = discard(mid, spec, r.get("pid"), plan, r.get("error", ""))
            if left:
                return left
            hook = getattr(prov, "failed_restore", None)
            if hook:
                try:
                    hook(meta)
                except Exception as e:
                    r["error"] += f"; failed_restore hook: {e}"
            return r
        try:
            if r.get("pkeys_missing") or r.get("pkeys_error"):
                # it would crash at its next pkey_mprotect (V8: SIGTRAP); A's original is the safe copy
                raise RuntimeError(f"could not give the restored processes their memory protection keys back: "
                                   f"{r.get('pkeys_missing') or r.get('pkeys_error')}")
            if fault("restore-after-criu"):
                raise RuntimeError("SEETHIS_FAULT=restore-after-criu: failing after criu restored the tree (test)")
            tp = time.time()
            prov.post_restore(meta, r["pid"])
            ph["post_restore"] = round(time.time() - tp, 3); tp = time.time()
            verify = getattr(prov, "verify_restore", None)
            if verify:
                verify(meta, r["pid"])
                ph["verify"] = round(time.time() - tp, 3)
        except Exception as e:
            # the restored copy is not healthy: remove it, so that A's thaw/retry is the only copy
            left = discard(mid, spec, r["pid"], plan, str(e))
            if left:
                return left
            hook = getattr(prov, "failed_restore", None)
            if hook:
                try:
                    hook(meta)
                except Exception as he:
                    e = RuntimeError(f"{e}; failed_restore hook: {he}")
            return {"ok": False, "error": f"after restore: {type(e).__name__}: {e}"}
        r["carried"] = carried
        r["phases_b"] = ph
        r["restore_total_s"] = round(time.time() - t0, 3)
        r["host"] = os.uname().nodename
        init = pidns_init(r["pid"]) if r.get("pidns") else None
        if live:
            handover.pause(r["pid"], init)
        r["live_window_s"] = round(time.time() - t0, 3) if live else 0
        if not handover.b_restored(mid, {"id": mid, "target": plan["target"], "pid": r["pid"], "init": init, "start": proc.start(r["pid"]), "init_start": proc.start(init) if init else None,
                                         "unit": spec["unit"]}):
            return {"ok": False, "error": "A gave this move up while the restore ran; the copy here was removed"}
        return r
    except Exception as e:
        if started:
            left = discard(mid, spec, (r or {}).get("pid") if isinstance(r, dict) else None, plan, str(e))
            if left:
                return left
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def discard(mid: str, spec: dict, pid: int | None, plan: dict, why: str) -> dict | None:
    """A restore failed after criu may have started the tree: remove every trace before saying so.
    Returns None when nothing is left; else a reply that keeps A frozen (copy_left), with the copy
    recorded as pending so that `resolve MID abort` can retry the removal."""
    if stop_unit(spec.get("unit"), pid):
        return None
    handover.write(mid, {"id": mid, "target": plan["target"], "pid": pid, "init": pidns_init(pid) if pid else None,
                         "unit": spec.get("unit"), "state": "pending", "at": time.time(), "why": why[:300]})
    return {"ok": False, "copy_left": True,
            "error": f"{why[:300]}; and the restored copy could not be removed (scope {spec.get('unit')})"}


def stop_unit(unit: str | None, pid: int | None) -> bool:
    """Remove a restored copy on B completely: its pid ns (killing the init ends every process in it),
    its root, and its systemd scope. Returns True when nothing of it is left.

    Before 2026-12-21 this ran `systemctl kill NAME` without ".scope": systemctl then means NAME.service,
    which does not exist, so a failed restore left the whole restored tree running in its scope while A
    thawed its original: two live copies (games-a7, batch 4)."""
    init = pidns_init(pid) if pid else None
    scope = (unit if unit.endswith(".scope") else f"{unit}.scope") if unit else None
    if scope:
        subprocess.run(["sudo", "-n", "systemctl", "kill", "-s", "KILL", scope], capture_output=True)
    for p in (init, pid):
        if p:
            subprocess.run(["sudo", "-n", "kill", "-9", str(p)], capture_output=True)
    for _ in range(50):
        alive = bool(pid and os.path.exists(f"/proc/{pid}")) or bool(init and os.path.exists(f"/proc/{init}"))
        active = scope and subprocess.run(["systemctl", "is-active", "--quiet", scope]).returncode == 0
        if not alive and not active:
            break
        time.sleep(0.1)
    else:
        if scope:
            subprocess.run(["sudo", "-n", "systemctl", "stop", scope], capture_output=True)
        return False
    if scope:
        subprocess.run(["sudo", "-n", "systemctl", "reset-failed", scope], capture_output=True)
    return True


def host_path(p: str, binds: list) -> str:
    """Where a path the tree sees lives on this host. The restore mount ns binds src over dst (a session's
    /tmp is its run dir's tmp), so a carried /tmp/x belongs in that run dir, not in the host's /tmp
    (session-9d, 2026-12-21). Longest dst first: a bind inside another bind wins."""
    for src, dst in sorted(binds, key=lambda b: -len(b[1])):
        dst = dst.rstrip("/")
        if p == dst or p.startswith(dst + "/"):
            return src.rstrip("/") + p[len(dst):]
    return p


def carry_in(stage: str, mid: str, carry_dirs: list[str] = (), binds: list = ()) -> list[str]:
    """Files the tree had open for writing go to their real paths on B (B's
    differing copy is kept next to it as NAME.seethis-bak-ID)."""
    base = os.path.join(stage, "carry")
    out = []
    # whole directories first (meta["carry_dirs"], e.g. a browser profile): B's old copy is set aside, not
    # merged. Then single files, so an open file inside an excluded subdir (a cache index) lands in the dir.
    for d0 in carry_dirs:
        d0 = d0.rstrip("/")
        src = os.path.join(stage, "carrydir") + d0
        d = host_path(d0, binds)
        if not os.path.isdir(src):
            continue
        bak = f"{d}.seethis-bak-{mid}"
        if os.path.lexists(bak) and os.path.lexists(d):
            # an earlier attempt of this move already set B's copy aside as bak; what is at d now is our own
            # carried copy from that failed attempt (chrome-a0: retries died with Directory not empty)
            shutil.rmtree(d) if os.path.isdir(d) and not os.path.islink(d) else os.unlink(d)
        elif os.path.lexists(d):
            os.replace(d, bak)
        os.makedirs(os.path.dirname(d), exist_ok=True)
        shutil.move(src, d)
        out.append(d + "/")
    for d, _, files in os.walk(base):
        for f in files:
            src = os.path.join(d, f)
            dst = host_path(src[len(base):], binds)
            # (never over an existing bak: that is B's original, set aside by an earlier attempt of this move)
            if os.path.exists(dst) and staging.sha256(dst) == staging.sha256(src):
                # same content: leave B's file alone. copy2 would truncate it in place first, under any B
                # process that has it mapped (SIGBUS)
                out.append(dst)
                continue
            if os.path.exists(dst) and not os.path.lexists(f"{dst}.seethis-bak-{mid}"):
                os.replace(dst, f"{dst}.seethis-bak-{mid}")  # B's differing copy is set aside, never overwritten
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
            out.append(dst)
    return out
