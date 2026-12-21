#!/usr/bin/env python3
"""Game control for the e2e suite, run on whichever machine currently has the game (stdlib only).

  gctl.py start GAME            start GAME in a seethis session, get it into play; prints {"sid": ...}
  gctl.py state GAME SID        prints the game's state as JSON (see below)
  gctl.py drive GAME SID ACTION send input (ACTION: play | pause | unpause | move)
  gctl.py stop SID

GAME is aliens (2D, pygame-ce), bsu (OpenGL, Chromium B.S.U. on llvmpipe) or nethack (terminal, tmux).

State, per game:
  aliens   the in-process probe (aliens_host.py, SIGUSR1): token, pid, frames, score, rounds, player_x
  bsu      a 160x100 grayscale thumbnail of the X frame (hex) and the sha256 of the full frame
  nethack  the tmux screen (capture-pane) and the turn counter T: parsed from it

Helpers that need the X display run INSIDE the session through `seethis exec` (the display is an
abstract socket in the session's netns, so no root is needed); they exit before any dump.
"""
import glob
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
SEETHIS = os.environ.get("SEETHIS_BIN", os.path.join(REPO, "bin", "seethis"))
G = os.environ.get("SEETHIS_GAMES", os.path.expanduser("~/.cache/seethis-games"))
PY = os.path.join(G, "venv", "bin", "python")
STATE_DIR = os.environ.get("SEETHIS_SESSION_DIR", "/run/seethis/sessions")
ENV = dict(os.environ, SEETHIS_NS_PREFIX=os.environ.get("SEETHIS_NS_PREFIX", "bg"))


def seethis(*args, check=True):
    r = subprocess.run([SEETHIS, *args], capture_output=True, text=True, env=ENV)
    if check and r.returncode != 0:
        raise SystemExit(f"seethis {' '.join(args)}: rc={r.returncode}\n{r.stdout}{r.stderr}")
    return r.stdout


def meta(sid):
    with open(os.path.join(STATE_DIR, sid, "meta.json")) as f:
        return json.load(f)


def run_dir(sid):
    return os.path.join(STATE_DIR, sid, "run")


def tree(pid):
    kids = {}
    for p in os.listdir("/proc"):
        if p.isdigit():
            try:
                pp = int(open(f"/proc/{p}/stat").read().rsplit(")", 1)[1].split()[1])
            except OSError:
                continue
            kids.setdefault(pp, []).append(int(p))
    out, todo = [], [pid]
    while todo:
        x = todo.pop()
        out.append(x)
        todo += kids.get(x, [])
    return out


def find_pid(sid, needle):
    for p in tree(meta(sid)["pid"]):
        try:
            if needle in open(f"/proc/{p}/cmdline", "rb").read().decode(errors="replace"):
                return p
        except OSError:
            pass
    return None


def in_session(sid, argv, timeout=20):
    """Run argv inside the session; return its stdout (written to a file in the run dir)."""
    tag = secrets.token_hex(4)
    out = os.path.join(run_dir(sid), f"gx-{tag}.out")
    # the wrapper renames when done, so a half-written file is never read
    cmd = ["/bin/sh", "-c", '"$@" >"$0.tmp" 2>&1; echo "rc=$?" >>"$0.tmp"; mv "$0.tmp" "$0"', out] + argv
    hpid = int(seethis("exec", sid, "--", *cmd).split()[-1])
    t0 = time.time()
    while not os.path.exists(out):
        if time.time() - t0 > timeout:
            raise SystemExit(f"in-session helper timed out: {argv}")
        time.sleep(0.05)
    data = open(out).read()
    os.unlink(out)
    # wait until the helper is reaped, not just exited: a zombie still in the tree at inspect time makes
    # the mover refuse the move ("pid N () belongs to another user")
    # only while that pid is still OUR helper (its argv carries the out path): `seethis exec` once printed a
    # pid from the session's own pid ns, /proc/N on the host was an unrelated process, and every drive
    # silently sat out the timeout (2026-12-21). A wait that runs out is now an error, not a shrug.
    def ours():
        try:
            return out.encode() in open(f"/proc/{hpid}/cmdline", "rb").read()
        except OSError:
            return False
    t0 = time.time()
    while ours():
        if time.time() - t0 > 10:
            raise SystemExit(f"in-session helper {hpid} still running after 10 s: {argv}")
        time.sleep(0.05)
    if not data.rstrip().endswith("rc=0"):
        raise SystemExit(f"in-session helper failed: {argv}\n{data}")
    return data.rsplit("rc=", 1)[0]


def gx(sid, *args):
    return in_session(sid, [PY, "-I", os.path.join(G, "bin", "gx.py"), *args])


def disp(sid):
    return f":{meta(sid)['display']}"


def tmux(sid, *args):
    return subprocess.run(["tmux", "-S", os.path.join(run_dir(sid), "nh.sock"), *args],
                          capture_output=True, text=True, check=True).stdout


# ------------------------------------------------------------------ per game

# llvmpipe maps its per-user disk shader cache writable and keeps writing it; the mover stages mapped files
# as immutable content, so a changing cache index fails the move. Until the session env does this itself:
NO_SHADER_CACHE = ["--env", "MESA_SHADER_CACHE_DISABLE=true"]


def start(game):
    if game == "aliens":
        argv = ["--gui", "--geometry", "800x600", "--name", "bg-aliens", *NO_SHADER_CACHE, "--", PY, "-I", os.path.join(G, "bin", "aliens_host.py")]
    elif game == "bsu":
        argv = ["--gui", "--geometry", "1024x768", "--name", "bg-bsu", *NO_SHADER_CACHE,
                "--env", f"LD_LIBRARY_PATH={G}/root/usr/lib", "--env", f"CHROMIUM_BSU_DATA={G}/root/usr/share/chromium-bsu/",
                "--", os.path.join(G, "root", "usr", "bin", "chromium-bsu")]
    elif game == "nethack":
        argv = ["--name", "bg-nethack", "--", "/bin/bash", os.path.join(G, "bin", "nethack.sh")]
    else:
        raise SystemExit(f"unknown game {game}")
    m = json.loads(seethis("run", "--json", *argv))
    sid = m["id"]
    time.sleep(3)
    if game == "bsu":
        gx(sid, "keys", disp(sid), "Return", "sleep:2")       # menu -> new game
    elif game == "nethack":
        for _ in range(50):
            if os.path.exists(os.path.join(run_dir(sid), "nh.sock")):
                break
            time.sleep(0.1)
        time.sleep(1)
        tmux(sid, "send-keys", "-t", "game", "Enter")           # past the welcome --More--
        time.sleep(0.3)
    return {"sid": sid}


def state(game, sid):
    if game == "aliens":
        pid = find_pid(sid, "aliens_host.py")
        if not pid:
            raise SystemExit("aliens process not found")
        f = os.path.join(run_dir(sid), "game-state.json")
        old = os.stat(f).st_mtime_ns if os.path.exists(f) else 0
        os.kill(pid, signal.SIGUSR1)
        for _ in range(100):
            if os.path.exists(f) and os.stat(f).st_mtime_ns != old:
                break
            time.sleep(0.02)
        return json.load(open(f))
    if game == "bsu":
        return json.loads(gx(sid, "thumb", disp(sid)))
    if game == "nethack":
        scr = tmux(sid, "capture-pane", "-p", "-t", "game")
        m = re.search(r"\bT:(\d+)", scr)
        return {"screen": scr, "turn": int(m.group(1)) if m else None}
    raise SystemExit(f"unknown game {game}")


def drive(game, sid, action):
    if game == "aliens":
        d = disp(sid)
        if action == "play":     # sweep and shoot for a few seconds so the score moves
            gx(sid, "keys", d, *(["Left:down", "space", "sleep:0.3", "space", "sleep:0.3", "Left:up",
                                   "Right:down", "space", "sleep:0.3", "space", "sleep:0.3", "Right:up"] * 3))
        elif action == "move":
            gx(sid, "keys", d, "Right:down", "sleep:0.5", "Right:up", "Left:down", "sleep:0.2", "Left:up")
        elif action == "right":   # toward the middle, so a player at the right edge still moves
            x = state(game, sid).get("player_x") or 0
            k = "Left" if x > 320 else "Right"
            gx(sid, "keys", d, f"{k}:down", "sleep:0.4", f"{k}:up")
    elif game == "bsu":
        d = disp(sid)
        if action in ("pause", "unpause"):
            gx(sid, "keys", d, "p", "sleep:0.5")
        elif action == "play":
            gx(sid, "keys", d, "space:down", "sleep:2", "space:up")
        elif action == "move":
            gx(sid, "keys", d, "Left:down", "sleep:0.4", "Left:up")
    elif game == "nethack":
        if action in ("play", "move"):
            tmux(sid, "send-keys", "-t", "game", "1", "0", "s")   # search 10 turns
            time.sleep(0.5)
            tmux(sid, "send-keys", "-t", "game", "Escape")        # dismiss an interrupting message, if any
            time.sleep(0.2)


def main(a):
    if a[0] == "start":
        print(json.dumps(start(a[1])))
    elif a[0] == "state":
        print(json.dumps(state(a[1], a[2])))
    elif a[0] == "drive":
        drive(a[1], a[2], a[3])
    elif a[0] == "stop":
        seethis("stop", a[1], check=False)
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
