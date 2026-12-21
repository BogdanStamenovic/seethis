#!/usr/bin/env python3
"""Delete the Chrome session profiles this worker's tests created, and nothing else.
chrome_session_new.sh appends each profile dir it creates to /dev/shm/bch-profiles.list; only those are
deleted, and never one a running Chrome still uses. Replaces a blanket `rm -rf ~/.local/state/seethis/chrome/s-*`,
which matched every `seethis chrome` session's profile and deleted another agent's live one (games-a7's
session 80c4a3, 2026-12-21). usage: bch_clean_profiles.py [--dry-run]"""
import os, subprocess, sys

LIST = "/dev/shm/bch-profiles.list"
ROOT = os.path.expanduser("~/.local/state/seethis/chrome") + "/s-"
try:
    mine = [l.strip() for l in open(LIST) if l.strip()]
except OSError:
    mine = []
in_use = set()
for p in os.listdir("/proc"):
    if p.isdigit():
        try:
            for a in open(f"/proc/{p}/cmdline", "rb").read().decode(errors="replace").split("\0"):
                if a.startswith("--user-data-dir="):
                    in_use.add(a.split("=", 1)[1].rsplit("/profile", 1)[0])
        except OSError:
            pass
keep = []
for d in dict.fromkeys(mine):
    if not d.startswith(ROOT):  # only session profiles, whatever the list says
        print("refuse", d); continue
    if d in in_use:
        print("keep (in use)", d); keep.append(d); continue
    if os.path.exists(d):
        print("delete", d)
        if "--dry-run" not in sys.argv:
            subprocess.run(["sudo", "-n", "rm", "-rf", "--", d])  # restored profiles hold root-owned files
            if os.path.exists(d):
                keep.append(d)
if "--dry-run" not in sys.argv:
    open(LIST, "w").write("".join(k + "\n" for k in keep))
