"""Hibernate a running process, GPU state included, and resume it later.

Two modes:
  park       GPU state moves to host RAM (cuda-checkpoint); the process stays
             alive and blocks on its next CUDA call. VRAM is freed in ~1.3 s.
  hibernate  the whole process tree is written to disk (CRIU + its cuda
             plugin) and killed; RAM and VRAM are both freed.

Every operation leaves a record in STATE_DIR/<id>.json, which `status` reads
and `resume` acts on. Numbers behind the design: spike/hib/NOTES.md.

Stdlib only: gpu-share and other callers run it with the system python.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import shutil
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
STATE_DIR = pathlib.Path(os.environ.get("XDG_STATE_HOME", pathlib.Path.home() / ".local/state")) / "seethis/hib"
RUNTIME_UNITS = pathlib.Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "systemd/user"
DROPIN = "50-seethis-hibernate.conf"
CRIU_OPTS = ["--tcp-established", "--file-locks", "--ext-unix-sk"]


class Fail(Exception):
    """An operation that could not be done; message goes to stderr, exit 1."""


# ---------------------------------------------------------------- helpers

def image_root() -> pathlib.Path:
    """Images are GBs (a 3.4 GB-VRAM llama-server dumps 3.9 GB), and root is
    tight on this box, so prefer /mnt/offload when it is mounted."""
    env = os.environ.get("SEETHIS_IMAGE_DIR")
    if env:
        return pathlib.Path(env)
    if os.path.ismount("/mnt/offload"):
        return pathlib.Path("/mnt/offload/seethis/images")
    return STATE_DIR.parent / "images"


def cuda_checkpoint() -> str | None:
    for cand in (ROOT / "bin/cuda-checkpoint", shutil.which("cuda-checkpoint")):
        if cand and os.access(cand, os.X_OK):
            return str(cand)
    return None


def tool_path() -> str:
    """PATH for criu under sudo: its cuda plugin finds cuda-checkpoint on PATH."""
    cc = cuda_checkpoint()
    extra = [str(pathlib.Path(cc).parent)] if cc else []
    return ":".join(extra + ["/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin"])


def run(cmd: list[str], *, check=True, timeout=None) -> subprocess.CompletedProcess:
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if check and p.returncode:
        name = cmd[4] if cmd[0] == "sudo" else cmd[0]
        raise Fail(f"{name} failed ({p.returncode}): {(p.stderr or p.stdout).strip()[-600:]}")
    return p


def sudo(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return run(["sudo", "-n", "env", f"PATH={tool_path()}", *cmd], **kw)


def alive(pid: int) -> bool:
    return pathlib.Path(f"/proc/{pid}").exists()


def children(pid: int) -> list[int]:
    out = []
    for task in pathlib.Path(f"/proc/{pid}/task").glob("*"):
        try:
            out += [int(c) for c in (task / "children").read_text().split()]
        except OSError:
            pass
    return out


def tree(pid: int) -> list[int]:
    seen, todo = [], [pid]
    while todo:
        p = todo.pop()
        if p not in seen:
            seen.append(p)
            todo += children(p)
    return seen


def uses_cuda(pid: int) -> bool:
    try:
        return "libcuda.so" in pathlib.Path(f"/proc/{pid}/maps").read_text()
    except PermissionError:
        return "libcuda.so" in sudo(["cat", f"/proc/{pid}/maps"], check=False).stdout
    except OSError:
        return False


def vram_by_pid() -> dict[int, int]:
    """MiB per PID from nvidia-smi; empty when there is no NVIDIA GPU."""
    try:
        out = run(["nvidia-smi", "--query-compute-apps=pid,used_memory",
                   "--format=csv,noheader,nounits"], check=False, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return {}
    res = {}
    for line in out.splitlines():
        try:
            p, m = (int(x) for x in line.split(","))
            res[p] = res.get(p, 0) + m
        except ValueError:
            pass
    return res


def comm(pid: int) -> str:
    try:
        return pathlib.Path(f"/proc/{pid}/cmdline").read_text().replace("\0", " ").strip()[:120]
    except OSError:
        return "?"


def journal_socks(pids: list[int]) -> list[int]:
    """Inodes of stream sockets in the tree whose other end is journald.

    A service's stdout/stderr is such a socket. CRIU cannot dump half of a
    stream connection, so these are declared external at dump and replaced at
    restore by the restorer's own stdout, which systemd (or systemd-cat) has
    connected to a fresh journal stream (spike E, 2026-12-20)."""
    mine = set()
    for p in pids:
        for fd in pathlib.Path(f"/proc/{p}/fd").glob("*"):
            try:
                link = os.readlink(fd)
            except OSError:
                continue
            if link.startswith("socket:["):
                mine.add(int(link[8:-1]))
    out = set()
    for line in sudo(["ss", "-xn"], check=False).stdout.splitlines():
        f = line.split()
        # Netid State Recv-Q Send-Q Local LocalIno Peer PeerIno
        if len(f) >= 8 and f[4] == "/run/systemd/journal/stdout" and f[7].isdigit() and int(f[7]) in mine:
            out.add(int(f[7]))
    return sorted(out)


def unit_main_pid(unit: str) -> int:
    pid = int(run(["systemctl", "--user", "show", "-p", "MainPID", "--value", unit]).stdout.strip() or 0)
    if not pid:
        raise Fail(f"unit {unit} has no running main process")
    return pid


def unit_dropin(unit: str, body: str | None) -> None:
    d = RUNTIME_UNITS / f"{unit}.d"
    f = d / DROPIN
    if body is None:
        f.unlink(missing_ok=True)
    else:
        d.mkdir(parents=True, exist_ok=True)
        f.write_text(body)
    run(["systemctl", "--user", "daemon-reload"])


def new_id(pid: int) -> str:
    return f"{time.strftime('%Y%m%d-%H%M%S')}-{pid}"


def save(rec: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_DIR / f".{rec['id']}.tmp"
    tmp.write_text(json.dumps(rec, indent=1))
    tmp.replace(STATE_DIR / f"{rec['id']}.json")


def load(rid: str) -> dict:
    """By full id, or by a prefix/suffix such as the PID. A PID matches old
    resumed records too, so a match that is still parked or hibernated wins."""
    f = STATE_DIR / f"{rid}.json"
    if f.exists():
        return json.loads(f.read_text())
    unit = rid if "." in rid else f"{rid}.service"
    hits = [r for r in records() if r["id"].endswith(f"-{rid}") or r["id"].startswith(rid)
            or r.get("unit") == unit]
    live = [r for r in hits if r["state"] in ("parked", "hibernated")]
    if len(live) == 1:
        return live[0]
    if len(hits) == 1:
        return hits[0]
    raise Fail(f"no single record matches {rid!r} (see `seethis status --all`)")


def records() -> list[dict]:
    return [json.loads(p.read_text()) for p in sorted(STATE_DIR.glob("*.json"))]


def active_for(pid: int) -> dict | None:
    for r in records():
        if r["pid"] == pid and r["state"] in ("parked", "hibernated"):
            return r
    return None


def ms_since(t0: float) -> int:
    return int((time.monotonic() - t0) * 1000)


# ---------------------------------------------------------------- operations

def target(args) -> tuple[int, str | None]:
    if args.unit:
        unit = args.unit if "." in args.unit else f"{args.unit}.service"
        return unit_main_pid(unit), unit
    if not alive(args.pid):
        raise Fail(f"no process {args.pid}")
    if args.pid <= 1 or "systemd" in comm(args.pid).split(" ")[0]:
        raise Fail(f"refusing {args.pid}: it is init or a systemd manager, and would take every service with it")
    return args.pid, None


def plan(pid: int, unit: str | None, mode: str) -> dict:
    vram = vram_by_pid()
    procs = [{"pid": p, "cuda": uses_cuda(p), "vram_mib": vram.get(p, 0), "cmd": comm(p)} for p in tree(pid)]
    return {"mode": mode, "pid": pid, "unit": unit, "procs": procs,
            "vram_mib": sum(p["vram_mib"] for p in procs),
            "image_dir": str(image_root()) if mode == "disk" else None}


def park(args) -> dict:
    pid, unit = target(args)
    if active_for(pid):
        raise Fail(f"{pid} is already {active_for(pid)['state']}")
    p = plan(pid, unit, "ram")
    cuda = [x["pid"] for x in p["procs"] if x["cuda"]]
    if not cuda:
        raise Fail(f"no process in the tree of {pid} uses CUDA; parking would free nothing")
    if args.dry_run:
        return {**p, "dry_run": True, "would_park": cuda}
    cc = cuda_checkpoint()
    if not cc:
        raise Fail("cuda-checkpoint not found (ownbox update seethis fetches it)")
    t0 = time.monotonic()
    done = []
    try:
        for c in cuda:
            # lock waits for in-flight CUDA work; the timeout bounds that wait.
            run([cc, "--action", "lock", "--pid", str(c), "--timeout", str(args.timeout * 1000)])
            run([cc, "--action", "checkpoint", "--pid", str(c)])
            done.append(c)
    except Fail:
        for c in done:
            run([cc, "--action", "restore", "--pid", str(c)], check=False)
            run([cc, "--action", "unlock", "--pid", str(c)], check=False)
        raise
    rec = {**p, "id": new_id(pid), "state": "parked", "parked_pids": done,
           "at": time.time(), "out_ms": ms_since(t0)}
    save(rec)
    return rec


ROOTOPS = pathlib.Path(__file__).resolve().parent / "beam" / "rootops.py"


def rootops(verb: str, spec: dict) -> dict:
    """beam/rootops.py as root (stdlib only, so the system python is enough)."""
    import tempfile
    with tempfile.NamedTemporaryFile("w", suffix=".json", prefix="seethis-hib-") as f:
        json.dump(spec, f)
        f.flush()
        r = sudo(["/usr/bin/python3", "-I", str(ROOTOPS), verb, f.name], check=False)
    try:
        return json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"ok": False, "error": (r.stderr or r.stdout).strip()[-300:]}


def hibernate(args) -> dict:
    pid, unit = target(args)
    if active_for(pid):
        raise Fail(f"{pid} is already {active_for(pid)['state']}")
    p = plan(pid, unit, "disk")
    if args.dry_run:
        return {**p, "dry_run": True,
                "would": ([f"runtime drop-in Restart=no on {unit}"] if unit else [])
                + [f"criu dump -t {pid} (kills the tree) into {image_root()}/<id>"]}
    rid = new_id(pid)
    img = image_root() / rid
    sudo(["mkdir", "-p", str(img)])
    if unit:
        # A dumped main process looks like a crash to systemd; without this
        # Restart= starts a fresh copy (spike D, 2026-12-20).
        unit_dropin(unit, "[Service]\nRestart=no\n")
    jsocks = journal_socks([x["pid"] for x in p["procs"]])
    # CRIU does not restore the memory protection keys a process allocated (V8: Node, Electron, Chrome
    # die at their next pkey_mprotect after a restore). Record them now, while the tree still runs:
    # this dump kills it. resume gives them back before the tree continues.
    pk = rootops("pkeys_record", {"img": str(img), "tree": [x["pid"] for x in p["procs"]]})
    t0 = time.monotonic()
    try:
        sudo(["criu", "dump", "-t", str(pid), "-D", str(img), *CRIU_OPTS,
              *[f"--external=unix[{i}]" for i in jsocks], "-v4", "-o", "dump.log"])
    except Fail as exc:
        if unit:
            unit_dropin(unit, None)
        raise Fail(f"{exc}\n  log: {img}/dump.log (root-owned)") from None
    out_ms = ms_since(t0)
    size = int(sudo(["du", "-sb", str(img)]).stdout.split()[0])
    rec = {**p, "id": rid, "state": "hibernated", "image": str(img), "image_bytes": size,
           "journal_socks": jsocks, "pkeys": pk.get("processes_with_pkeys", 0),
           "at": time.time(), "out_ms": out_ms}
    save(rec)
    return rec


def resume(args) -> dict:
    rec = load(args.id)
    if rec["state"] not in ("parked", "hibernated"):
        raise Fail(f"{rec['id']} is {rec['state']}, nothing to resume")
    t0 = time.monotonic()
    if rec["state"] == "parked":
        cc = cuda_checkpoint()
        if not cc:
            raise Fail("cuda-checkpoint not found")
        for c in rec["parked_pids"]:
            if not alive(c):
                raise Fail(f"parked process {c} is gone; its GPU state is lost")
            run([cc, "--action", "restore", "--pid", str(c)])
            run([cc, "--action", "unlock", "--pid", str(c)])
    else:
        busy = [p["pid"] for p in rec["procs"] if alive(p["pid"])]
        if busy:
            # CRIU restores every task with its original PID.
            raise Fail(f"PIDs {busy} are taken by other processes; cannot restore yet")
        img = rec["image"]
        unit = rec.get("unit")
        inherit = [f"--inherit-fd=fd[1]:socket:[{i}]" for i in rec.get("journal_socks", [])]
        if rec.get("pkeys"):
            inherit.append("--leave-stopped")  # (not an fd, but rides with these) keys first, then it runs
        if unit:
            # Restore as the unit's own ExecStart, so the process lands back in
            # the unit's cgroup and systemd tracks it again (spike D).
            # Type=forking + PIDFile: criu restores detached and exits, and
            # systemd adopts the restored root as MainPID. Without -d, criu
            # stayed main for the workload's whole life and kept its cgroup
            # yard mounted inside the image dir (spike E).
            # The user manager only trusts a PID file the user owns; criu
            # writes it as root, hence the chown in the same ExecStart.
            pidfile = f"{RUNTIME_UNITS.parent.parent}/seethis-{rec['id']}.pid"
            ident = pathlib.Path(rec["procs"][0]["cmd"].split(" ")[0]).name
            unit_dropin(unit, "[Service]\nRestart=no\nType=forking\n"
                        f"PIDFile={pidfile}\nSyslogIdentifier={ident}\nExecStart=\n"
                        f"ExecStart=/bin/sh -c '/usr/bin/sudo -n /usr/bin/env PATH={tool_path()} /usr/bin/criu restore"
                        f" -D {img} -d --pidfile {pidfile} {' '.join(CRIU_OPTS + inherit)} -v4 -o restore.log"
                        f" && /usr/bin/sudo -n /usr/bin/chown {os.getuid()} {pidfile}'\n")
            try:
                run(["systemctl", "--user", "reset-failed", unit], check=False)
                run(["systemctl", "--user", "start", unit])
            finally:
                unit_dropin(unit, None)
                pathlib.Path(pidfile).unlink(missing_ok=True)
            if not alive(rec["pid"]):
                raise Fail(f"restore of {unit} did not bring back {rec['pid']}; see {img}/restore.log")
        else:
            # systemd-cat gives criu a fresh journal stream as stdout, which
            # stands in for the journal sockets declared external at dump.
            wrap = ["systemd-cat", "-t", f"seethis-{rec['id']}"] if inherit else []
            sudo([*wrap, "criu", "restore", "-D", img, "-d", *CRIU_OPTS, *inherit, "-v4", "-o", "restore.log"])
        if rec.get("pkeys"):
            r = rootops("pkeys_after", {"img": img, "pid": rec["pid"], "resume": True})
            if r.get("pkeys_missing") or r.get("pkeys_error") or not r.get("ok"):
                # it would crash at its next pkey_mprotect: take it down again, keep the image
                for x in reversed(rec["procs"]):
                    sudo(["kill", "-9", str(x["pid"])], check=False)
                raise Fail(f"restored {rec['id']} but could not give it its memory protection keys back "
                           f"({r.get('pkeys_missing') or r.get('pkeys_error') or r.get('error')}); stopped it again, "
                           f"image kept at {img}")
            rec["pkeys_restored"] = r.get("pkeys_restored")
        if not args.keep:
            gone = sudo(["rm", "-rf", "--", img], check=False)
            if gone.returncode:
                rec["warning"] = f"resumed, but the image could not be deleted: {gone.stderr.strip()[-200:]}"
            else:
                rec["image"] = None
    rec.update(state="resumed", resumed_at=time.time(), back_ms=ms_since(t0))
    save(rec)
    return rec


def status(args) -> list[dict]:
    recs = records()
    if not args.all:
        recs = [r for r in recs if r["state"] in ("parked", "hibernated")]
    for r in recs:
        if r["state"] == "parked" and not all(alive(p) for p in r["parked_pids"]):
            r["warning"] = "a parked process died; its GPU state is lost"
    return recs


def forget(args) -> dict:
    rec = load(args.id)
    if rec["state"] == "hibernated" and not args.force:
        raise Fail(f"{rec['id']} is still hibernated; forgetting it deletes the only copy (--force)")
    if rec.get("image"):
        img = pathlib.Path(rec["image"])
        if image_root() not in img.parents:
            raise Fail(f"refusing to delete {img}: not under {image_root()}")
        sudo(["rm", "-rf", "--", str(img)])
    (STATE_DIR / f"{rec['id']}.json").unlink()
    return {"forgot": rec["id"]}


# ---------------------------------------------------------------- CLI

def human(cmd: str, res) -> str:
    if cmd == "status":
        if not res:
            return "nothing parked or hibernated"
        return "\n".join(
            f"{r['id']}  {r['state']:<10} pid {r['pid']}{' unit ' + r['unit'] if r.get('unit') else ''}"
            f"  {r['vram_mib']} MiB VRAM"
            + (f"  image {r['image_bytes'] / 2**30:.1f} GiB" if r.get("image_bytes") and r.get("image") else "")
            + (f"  !! {r['warning']}" if r.get("warning") else "") for r in res)
    if isinstance(res, dict) and res.get("dry_run"):
        lines = [f"would {cmd} pid {res['pid']}" + (f" (unit {res['unit']})" if res["unit"] else "")
                 + f": {len(res['procs'])} process(es), {res['vram_mib']} MiB VRAM"]
        lines += [f"  {p['pid']:>8} {'cuda' if p['cuda'] else '    '} {p['vram_mib']:>6} MiB  {p['cmd']}" for p in res["procs"][:20]]
        if len(res["procs"]) > 20:
            lines.append(f"  ... {len(res['procs']) - 20} more")
        lines += [f"  then: {w}" for w in res.get("would", [])]
        return "\n".join(lines)
    if cmd in ("park", "hibernate"):
        extra = f", image {res['image_bytes'] / 2**30:.1f} GiB" if res.get("image_bytes") else ""
        return f"{res['state']} {res['id']}: pid {res['pid']}, {res['vram_mib']} MiB VRAM freed in {res['out_ms']} ms{extra}"
    if cmd == "resume":
        return f"resumed {res['id']}: pid {res['pid']} back in {res['back_ms']} ms"
    return json.dumps(res)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="seethis", description="Park or hibernate a running process (GPU included) and resume it.")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, hlp in (("park", "move GPU state to RAM; process stays alive, blocked (fast, ~1 s)"),
                      ("hibernate", "write the process tree to disk and stop it (frees RAM too; needs root via sudo -n)")):
        s = sub.add_parser(name, help=hlp)
        g = s.add_mutually_exclusive_group(required=True)
        g.add_argument("pid", nargs="?", type=int)
        g.add_argument("--unit", help="systemd --user unit; its main process is the target")
        s.add_argument("--dry-run", action="store_true", help="show what would happen, change nothing")
        s.add_argument("--timeout", type=int, default=30, help="seconds to wait for in-flight GPU work (park)")
    s = sub.add_parser("resume", help="bring a parked or hibernated process back")
    s.add_argument("id", help="record id from park/hibernate/status (a unique prefix or suffix works)")
    s.add_argument("--keep", action="store_true", help="keep the disk image after a successful resume")
    s.add_argument("--timeout", type=int, default=120)
    s = sub.add_parser("status", help="what is parked or hibernated now")
    s.add_argument("--all", action="store_true", help="include resumed records")
    s = sub.add_parser("forget", help="delete a record and its image")
    s.add_argument("id")
    s.add_argument("--force", action="store_true")
    try:
        args = ap.parse_args(argv)
    except SystemExit as e:
        return 2 if e.code else 0
    try:
        res = {"park": park, "hibernate": hibernate, "resume": resume, "status": status, "forget": forget}[args.cmd](args)
    except Fail as e:
        if args.json:
            print(json.dumps({"error": str(e)}))
        print(f"seethis: {e}", file=sys.stderr)
        return 1
    print(json.dumps(res, indent=1) if args.json else human(args.cmd, res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
