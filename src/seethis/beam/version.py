"""What A and B compare in the handshake before anything is frozen.

PROTO changes when an older peer would misbehave mid-move, not on every commit:
  1  (no "proto" in the hello) up to 5293e05: B restores running, no commit step
  2  two-phase handover (B restores stopped, A sends "commit"), receive --resolve
An older B answering a newer A would restore the program and then fail on "commit" after the freeze,
so a mismatch is refused in the handshake. A different commit with the same PROTO only gets a note.
"""
from __future__ import annotations

import functools
import os
import subprocess

PROTO = 2
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


@functools.cache
def commit() -> str:
    try:
        r = subprocess.run(["git", "-C", ROOT, "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=5)
        return r.stdout.strip() or "unknown"
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"


def mine() -> dict:
    return {"proto": PROTO, "commit": commit()}


def fix_for(host: str) -> str:
    return f"ssh {host} ownbox update seethis --yes"
