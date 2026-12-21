#!/usr/bin/env python3
"""A plain CLI program for the cli-tree case: counts in memory, reports through SIGUSR1.

  cli_counter.py start        start a detached counter (setsid, output to /dev/null); prints {"pid", "token"}
  cli_counter.py state TOKEN  find the counter by its token, signal it and print its state: {"token", "n", "host"}
  cli_counter.py pid TOKEN    print the counter's pid on this machine (it changes when the tree moves)
  cli_counter.py run TOKEN    (internal) the counter itself

The counter keeps nothing open: on SIGUSR1 it writes /dev/shm/bg-e2e/cli-TOKEN.json and closes it, so the
state file never has to travel with it. Its cwd is this checkout, so it is "near" the caller for the picker.
"""
import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import time

DIR = "/dev/shm/bg-e2e"


def run(token):
    n = 0

    def report(*_):
        os.makedirs(DIR, exist_ok=True)
        p = f"{DIR}/cli-{token}.json"
        with open(p + ".tmp", "w") as f:
            json.dump({"token": token, "n": n, "host": socket.gethostname(),
                       "mono": time.monotonic(), "wall": time.time(),
                       "timens": os.readlink("/proc/self/ns/time")}, f)
        os.replace(p + ".tmp", p)

    signal.signal(signal.SIGUSR1, report)
    while True:
        n += 1
        time.sleep(0.05)


def find(token):
    for p in os.listdir("/proc"):
        if p.isdigit():
            try:
                argv = open(f"/proc/{p}/cmdline", "rb").read().rstrip(b"\0").split(b"\0")
            except OSError:
                continue
            if len(argv) >= 4 and argv[-3].endswith(b"cli_counter.py") and argv[-2] == b"run" and argv[-1] == token.encode():
                return int(p)
    raise SystemExit(f"no counter with token {token} here")


def main(a):
    if a[0] == "start":
        token = secrets.token_hex(6)
        p = subprocess.Popen([sys.executable, "-I", os.path.abspath(__file__), "run", token], cwd=os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        print(json.dumps({"pid": p.pid, "token": token}))
    elif a[0] == "state":
        # by token: a tree restored into a fresh pid ns has another host pid than on the source
        pid = find(a[1])
        p = f"{DIR}/cli-{a[1]}.json"
        old = os.stat(p).st_mtime_ns if os.path.exists(p) else 0
        os.kill(pid, signal.SIGUSR1)
        for _ in range(200):
            if os.path.exists(p) and os.stat(p).st_mtime_ns != old:
                break
            time.sleep(0.01)
        print(open(p).read())
    elif a[0] == "pid":
        print(find(a[1]))
    elif a[0] == "run":
        run(a[1])


if __name__ == "__main__":
    main(sys.argv[1:])
