"""Run pygame-ce's "aliens" game unmodified, with a state probe the tests can read from outside.

The probe is a SIGUSR1 handler: it writes the game's live state as JSON to $GAME_STATE (atomic rename).
Signals need no socket or connection, so nothing external is attached when CRIU dumps the tree.
State: a random per-process token (proves the restored process is the same one, not a restart), rounds
played, frames drawn, SCORE, the player's x, sprite counts. A round ends when the player dies; the host
then starts the next round (SCORE is a module global and carries over), so the game runs forever.
"""
import json
import os
import secrets
import signal
import sys
import time

import pygame
import pygame.examples.aliens as aliens

TOKEN = secrets.token_hex(8)
STATE = os.environ.get("GAME_STATE") or os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "game-state.json")
info = {"rounds": 0, "frames": 0, "started": time.time()}

_update = pygame.display.update
_flip = pygame.display.flip


def counted_update(*a, **k):
    info["frames"] += 1
    return _update(*a, **k)


def counted_flip(*a, **k):
    info["frames"] += 1
    return _flip(*a, **k)


pygame.display.update = counted_update
pygame.display.flip = counted_flip


def find_main_locals(frame):
    while frame is not None:
        if frame.f_code is aliens.main.__code__:
            return frame.f_locals
        frame = frame.f_back
    return {}


def dump(signum, frame):
    loc = find_main_locals(frame)
    player = loc.get("player")
    st = {
        "token": TOKEN, "pid": os.getpid(), "rounds": info["rounds"], "frames": info["frames"],
        "score": aliens.SCORE, "wall": time.time(),
        # clocks as the game sees them: python's monotonic, SDL's ticks (what Clock.tick uses), and which
        # time namespace the process is in (a restore into a new timens shows up as a different inode)
        "mono": time.monotonic(), "ticks": pygame.time.get_ticks(), "timens": os.readlink("/proc/self/ns/time"),
        "player_x": player.rect.x if player is not None else None,
        "player_alive": bool(player.alive()) if player is not None else None,
        "aliens": len(loc["aliens"]) if "aliens" in loc else None,
        "shots": len(loc["shots"]) if "shots" in loc else None,
        "bombs": len(loc["bombs"]) if "bombs" in loc else None,
    }
    # never let the probe kill the game (e.g. the directory is missing right after a move)
    try:
        os.makedirs(os.path.dirname(STATE), exist_ok=True)
        tmp = STATE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(st, f)
        os.replace(tmp, STATE)
    except OSError as e:
        print("state probe:", e, file=sys.stderr)


signal.signal(signal.SIGUSR1, dump)
# aliens.main() ends with pygame.time.wait(1000) after quit; rounds restart forever
while True:
    info["rounds"] += 1
    aliens.main()
    if os.environ.get("ALIENS_ONE_ROUND"):
        sys.exit(0)
