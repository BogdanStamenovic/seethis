#!/usr/bin/env python3
"""Drive `seethis send HOST` the way a person does: in a terminal, the fzf picker, type, Enter.

Starts a counter in a scratch dir (the bare picker shows trees under the caller's cwd), runs
`bin/seethis send HOST` under a pty with that cwd, waits for the picker's header, types a filter, presses
Enter, and reads the terminal until the move's closing line. Checks: the picker shows the counter with a
size, the progress lines appear in order, the closing line names the host and the pid, no traceback.

HOST defaults to "fakehost" through tests/beam/ssh-shim (B = this checkout on this machine), so it runs
without a second machine. E2E_B=seethis-vm (or the laptop) does a real move instead.
"""
import os
import pty
import re
import select
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
HOST = os.environ.get("E2E_B", "fakehost")
WD = "/dev/shm/bc-pick"


def strip(b: bytes) -> str:
    return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b[()][A-Z0-9]|\r", "", b.decode(errors="replace"))


def main() -> int:
    shutil.rmtree(WD, ignore_errors=True)
    os.makedirs(WD)
    shutil.copy(os.path.join(HERE, "counter.py"), WD)
    subprocess.run(f"cd {WD} && setsid -f /usr/bin/python3 {WD}/counter.py {WD}/out.txt </dev/null >/dev/null 2>&1",
                   shell=True, check=True)
    # A decoy near the cwd: with a single candidate `seethis send` skips fzf and asks [Y/n] (cli.choose),
    # so whether the picker opened depended on what else ran on the machine (a session, a browser).
    subprocess.run(f"cd {WD} && setsid -f /usr/bin/sleep 600 </dev/null >/dev/null 2>&1", shell=True, check=True)
    time.sleep(1.2)
    env = dict(os.environ, TERM="xterm-256color", COLUMNS="140", LINES="40")
    if HOST == "fakehost":
        env["PATH"] = os.path.join(HERE, "ssh-shim") + ":" + env["PATH"]
        env["SEETHIS_REMOTE"] = os.path.join(REPO, "bin/seethis")
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(WD)
        os.execve(os.path.join(REPO, "bin/seethis"), ["seethis", "send", HOST], env)
    import fcntl, struct, termios
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 140, 0, 0))
    buf = b""

    def read_until(pat: str, timeout: float) -> bool:
        nonlocal buf
        end = time.time() + timeout
        while time.time() < end:
            if re.search(pat, strip(buf)):
                return True
            r, _, _ = select.select([fd], [], [], 0.2)
            if r:
                try:
                    d = os.read(fd, 65536)
                except OSError:
                    break
                if not d:
                    break
                buf += d
        return bool(re.search(pat, strip(buf)))

    res = {"picker": read_until(r"type to filter", 20)}
    res["listed_with_size"] = bool(re.search(r"tree\s+/usr/bin/python3 /dev/shm/bc-pick/counter\.py.*\d+ MB|"
                                             r"tree\s+.*counter\.py.*-", strip(buf)))
    for ch in "counter.py":  # matches the counter, not the decoy
        os.write(fd, ch.encode())
        time.sleep(0.05)
    time.sleep(0.5)
    os.write(fd, b"\r")
    res["done"] = read_until(r"running on \S+ \(pid \d+\)|move failed", 90)
    time.sleep(0.5)
    try:
        while select.select([fd], [], [], 0.3)[0]:
            d = os.read(fd, 65536)
            if not d:
                break
            buf += d
    except OSError:
        pass
    out = strip(buf)
    order = ["preflight:", "freezing", "frozen in", "restored on", "running on"]
    pos = [out.find(x) for x in order]
    res["progress_in_order"] = all(p >= 0 for p in pos) and pos == sorted(pos)
    res["closing"] = (re.search(r"running on \S+ \(pid \d+\).*", out) or [None])[0] if res["done"] else None
    res["no_traceback"] = "Traceback" not in out
    res["ok"] = all(res[k] for k in ("picker", "listed_with_size", "done", "progress_in_order", "no_traceback"))
    try:
        os.waitpid(pid, 0)
    except ChildProcessError:
        pass
    subprocess.run(f"pkill -9 -f '^/usr/bin/python3 {WD}/counter.py'", shell=True)
    for p in subprocess.run(["pgrep", "-x", "sleep"], capture_output=True, text=True).stdout.split():
        try:
            if os.readlink(f"/proc/{p}/cwd") == WD:
                os.kill(int(p), 9)
        except OSError:
            pass
    if HOST != "fakehost":
        subprocess.run(["ssh", HOST, f"pkill -9 -f '^/usr/bin/python3 {WD}/counter.py'; rm -rf {WD}"])
    time.sleep(0.3)
    shutil.rmtree(WD, ignore_errors=True)
    import json
    print(json.dumps(res))
    if not res["ok"]:
        print("---- terminal ----\n" + out[-3000:])
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
