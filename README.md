# seethis

seethis moves a running Linux program, with its in-memory state, to another machine (`seethis send HOST`), or freezes it to RAM or disk and brings it back later (`seethis hibernate`, GPU state included).

It is built on [CRIU](https://criu.org): the program is frozen, its image travels over an encrypted link, and the other machine restores it. Nothing wraps your programs until the moment you move one, except GUI programs, which have to be started inside a seethis session to be movable.

## What works today, and what does not exist yet

| works (measured below) | does not exist yet |
|---|---|
| terminals, shell jobs and CLI process trees, between two Linux machines | moving a program that is already on your real desktop (GPU, Wayland, D-Bus): start it in a session instead |
| GUI programs started in a session (`seethis run --gui`), with a window that opens by itself on the machine it lands on | key exchange beyond ssh: ssh is the pairing |
| Chrome, two ways: a whole running Chrome in a session, or carrying a desktop Chrome's profile, tabs and page state | syncing files a program does not hold open (a project tree, a database it reopens) |
| games in a session (SDL/pygame, OpenGL on software rendering, terminal games) | GPU rendering in moved programs: sessions render in software |
| hibernate: CUDA state to RAM (`park`) or a whole process tree to disk (`hibernate`) | hibernating Vulkan/OpenGL GPU state |
| a failed move leaves the program running where it was | measured laptop numbers for the session, Chrome and games kinds after 03:50 on 2026-12-21: see Limitations |

## First five minutes

Every command below was run on archserver on 2026-12-21 and its output is pasted as it came: steps 1, 2 and 5 by `tests/session/first_five.sh` at 08:00 CET (log `/mnt/offload/bg-e2e-logs/first-five-0800.txt`), steps 3 and 4 by hand earlier that morning (hence the other session id, 5cc63e). The second machine was seethis-vm, because the laptop was asleep; for your laptop, put its ssh name (`arch`) where it says `seethis-vm`. Every move needs passwordless sudo on both machines (CRIU runs as root) and ssh key login to the other one. `--yes` answers the `[Y/n]` that `send` asks interactively.

**1. Check the other machine** (nothing is frozen; each problem prints the command that fixes it):

```
$ seethis doctor seethis-vm
seethis: new host seethis-vm: key accepted and remembered (fingerprint unavailable)
seethis: note: seethis-vm runs seethis unknown, this machine 48dee1a (same protocol)
seethis: direct TCP to 10.0.2.15:44971 failed (timed out); tunneling the data through ssh
seethis doctor: archserver -> seethis-vm
  ok   archserver: passwordless sudo
  ok   archserver: criu check - criu 4.3.1
  ok   archserver: crit (CRIU image tool) - works
  ok   archserver: stale CRIU lock rules - 0 iptables DROP rules left by old dumps (each drops a future connection that reuses its address/port pair)
  ok   archserver: kernel - 7.3.4-arch1-2
  ok   archserver: free memory - 6.7 GiB available
  ok   archserver: room for images (/dev/shm) - 7.7 GiB free
  ok   archserver: seethis version - protocol 2, commit 48dee1a
  ok   ssh: ssh key login - ssh seethis-vm works without a password
  ok   seethis-vm: passwordless sudo
  ok   seethis-vm: criu check - criu 4.3.1
  ok   seethis-vm: crit (CRIU image tool) - works
  ok   seethis-vm: stale CRIU lock rules - 0 iptables DROP rules left by old dumps (each drops a future connection that reuses its address/port pair)
  ok   seethis-vm: kernel - 7.3.4-arch1-2
  ok   seethis-vm: free memory - 2.1 GiB available
  ok   seethis-vm: room for images (/dev/shm) - 1.2 GiB free
  ok   seethis-vm: Xvnc (GUI sessions) - /usr/bin/Xvnc
  ok   seethis-vm: gtk-vnc viewer (GUI sessions) - ok
  ok   seethis-vm: seethis version - protocol 2, commit unknown
  warn seethis-vm: data link - direct TCP blocked; data goes through ssh (works, slower)
       run: allow TCP ephemeral ports into seethis-vm
ready: seethis send seethis-vm should work
```

The `warn` is the VM's firewall; data then goes through ssh. "seethis unknown" is the VM's test copy, which has no git metadata.

**2. Start something movable.** A program already open on your desktop cannot be moved: start it inside a session. Any GUI program works the same way (`seethis chrome URL` for Chrome, a game, a Tk app):

```
$ seethis run --gui --name tk -- python3 tests/session/tkstate.py
session d01b9e (tk) pid 3049686, address 10.97.235.102, VNC /run/seethis/sessions/d01b9e/run/vnc (seethis view d01b9e)

$ seethis sessions
d01b9e  tk               pid 3049686  10.97.235.102   no viewer    up 0m03s  python3 tests/session/tkstate.py

$ seethis list
  session:d01b9e         tk (seethis session)
      GUI session d01b9e: python3 tests/session/tkstate.py (4 procs, 119 MB)
x tree:2010398           /opt/claude-code/bin/claude --model opus --permission-mode bypassPermi
      pid 2010398, 4 process(es), 349 MB RSS, cwd /home/bodas/data/seethis-wt/session; 2 TCP connection(s) will be closed and must reconnect on B (e.g. 192.168.1.139:40734 -> 160.79.104.10:443)
      cannot move: it writes to a terminal on this machine that it does not control (start it under `seethis term`, or with output to a file)
(51 other process trees of yours not shown: `seethis list --all`, or name one in `seethis send HOST QUERY`)
```

The `x` line is a program that cannot move, with the reason.

**3. See it.** `seethis view tk` opens its window on your desktop. archserver has no desktop login, so there it says so:

```
$ seethis view tk
seethis: no graphical session here. To see session 5cc63e: from a machine with a display, `ssh -L 5900:/run/seethis/sessions/5cc63e/run/vnc archserver` and a VNC client on localhost:5900, or `seethis send` it to that machine.
```

**4. Send it.** `seethis send seethis-vm` with no name opens a picker (type to filter, Enter to pick) and asks `[Y/n]`; a name picks directly. `--dry-run` shows what would happen without freezing anything:

```
$ seethis send seethis-vm tk --dry-run
seethis: new host seethis-vm: key accepted and remembered (fingerprint unavailable)
seethis: note: seethis-vm runs seethis a1789fb, this machine ce3ebf2 (same protocol)
seethis: direct TCP to 10.0.2.15:35309 failed (timed out); tunneling the data through ssh
seethis: preflight: 4 processes, about 49 MB to move
dry run: session:5cc63e -> seethis-vm (ssh link)
  116 mapped files, 6 differ on B and would be pre-staged
```

**5. Send it there and back.** `seethis send HOST` with no name opens a picker (type to filter, Enter to pick):

```
$ seethis send seethis-vm tk --yes
seethis: moving session:d01b9e (tk (seethis session)) to seethis-vm
seethis: new host seethis-vm: key accepted and remembered (fingerprint unavailable)
seethis: note: seethis-vm runs seethis unknown, this machine 48dee1a (same protocol)
seethis: direct TCP to 10.0.2.15:39973 failed (timed out); tunneling the data through ssh
seethis: preflight: 4 processes, about 49 MB to move
seethis: copying 6 files seethis-vm lacks (1.7 MB) before the freeze
seethis: freezing
seethis: frozen in 0.05 s; sent 7.7 MB in 0.19 s (40 MB/s); restoring there
seethis: restored on seethis-vm in 0.10 s; handing over
seethis: no graphical session here. To see session d01b9e: from a machine with a display, `ssh -L 5900:/run/seethis/sessions/d01b9e/run/vnc seethis-vm` and a VNC client on localhost:5900, or `seethis send` it to that machine.
running on seethis-vm (pid 966); stopped for 1.334 s
  session:d01b9e: (freeze -> running 1.334 s; dump 0.051 s, image 7.7 MB on the wire in 0.194 s, restore 0.1 s; pre-staged 6 files, 0.1 MB)
  seethis: no graphical session here. To see session d01b9e: from a machine with a display, `ssh -L 5900:/run/seethis/sessions/d01b9e/run/vnc seethis-vm` and a VNC client on localhost:5900, or `seethis send` it to that machine.

$ seethis sessions    # on seethis-vm
d01b9e  tk               pid 966      10.97.235.102   no viewer    up 0m13s  python3 tests/session/tkstate.py

$ seethis send archserver tk --yes    # on seethis-vm
seethis: moving session:d01b9e (tk (seethis session)) to archserver
seethis: new host archserver: key accepted and remembered (fingerprint unavailable)
seethis: note: archserver runs seethis 48dee1a, this machine unknown (same protocol)
seethis: direct TCP to 127.0.0.1:45947 failed ([Errno 111] Connection refused); tunneling the data through ssh
seethis: preflight: 4 processes, about 53 MB to move
seethis: freezing
seethis: frozen in 0.15 s; sent 7.7 MB in 0.18 s (43 MB/s); restoring there
seethis: restored on archserver in 0.03 s; handing over
seethis: no graphical session here. To see session d01b9e: from a machine with a display, `ssh -L 5900:/run/seethis/sessions/d01b9e/run/vnc archserver` and a VNC client on localhost:5900, or `seethis send` it to that machine.
running on archserver (pid 3050828); stopped for 0.949 s
  session:d01b9e: (freeze -> running 0.949 s; dump 0.152 s, image 7.7 MB on the wire in 0.18 s, restore 0.027 s; pre-staged 0 files, 0.0 MB)
  seethis: no graphical session here. To see session d01b9e: from a machine with a display, `ssh -L 5900:/run/seethis/sessions/d01b9e/run/vnc archserver` and a VNC client on localhost:5900, or `seethis send` it to that machine.

$ seethis sessions
d01b9e  tk               pid 3050828  10.97.235.102   no viewer    up 0m18s  python3 tests/session/tkstate.py

$ seethis stop tk

$ seethis sessions
no sessions
```

The VM and archserver have no desktop login, hence the hint after each move.

On a machine with a desktop login (your laptop), the session's window opens there by itself when it arrives (0.36 s from restore to window on screen, measured on a virtual desktop). Closing that window does not stop the program: `seethis view tk` reopens it, `seethis stop tk` ends it.

If a move goes wrong, nothing runs twice and the program is not lost: a failed move leaves it running where it was. If the connection died in the middle of the handover, the failed send prints `seethis resolve HOST ID`; if putting it back failed too, the image is kept and it prints `seethis restore-kept ID`. `seethis gc` lists both and cleans up leftovers.

## Send a running program to another machine

```
seethis send HOST [QUERY]     pick what to send (fzf with a preview; typing filters), move it; it keeps running on HOST
seethis list [--all]          what can move from here, and for what cannot, why
seethis term [NAME]           start a shell that can be moved; `seethis term attach NAME` on either machine
seethis run [--gui] -- CMD    start CMD in a movable session (`seethis sessions`, `view`, `exec`, `stop`, `logs`)
seethis chrome [URL...]       start Chrome in a movable session
seethis gc [--status]         trim the RAM store of pre-staged libraries (also runs after every move)
seethis doctor HOST           check that a move to HOST can work, before freezing anything
seethis resolve HOST ID       after a connection died mid-handover: ask HOST which copy won
```

First time between two machines: `seethis doctor HOST` checks ssh key login, that both run the same seethis protocol, sudo, criu, memory, and Xvnc/gtk-vnc on HOST; each problem prints the command that fixes it. An older install on HOST is refused before anything is frozen, with the fix (`ssh HOST ownbox update seethis --yes`). Both machines need the same version: after updating one, update the other.

HOST is an IP, hostname, ssh alias or `ssh://host:port`. Scripts and tests: `--pick ID`, `--yes`, `--dry-run`, `--json`; `--no-view` keeps a GUI session from opening a window on HOST.

### Movable launchers (opt-in)

```
seethis launcher add org.gnome.Calculator   # adds "Calculator (movable)" to the app grid
seethis launcher add google-chrome          # "Google Chrome (movable)": Chrome in a session
seethis launcher list
seethis launcher remove org.gnome.Calculator
```

APP is a desktop file id or a command on PATH. `add` writes a new `~/.local/share/applications/seethis-APP.desktop` whose Exec starts the app in a session (with a private D-Bus) and opens its window; no existing launcher is changed. It copies only Name, Icon and Categories: not MimeType (it never becomes a file handler) and not DBusActivatable. `remove` deletes only files seethis wrote. Measured (`tests/session/launcher_test.py`, use-computer virtual desktop): `gio launch` of the Calculator entry -> session up 0.71 s, window on screen 1.48-1.98 s; the session is movable, and the same Calculator session moved to seethis-vm with a byte-identical screenshot there (freeze -> running 1.48 s).

### What can move

| kind | what it is | started how | on the other machine |
|---|---|---|---|
| `term` | a shell and whatever runs in it | `seethis term NAME` | `seethis term attach NAME`: old screen, half-typed line, env, cwd |
| `tree` | a program started from any terminal (a shell job, "ttyjob"), or a detached process tree | nothing special | keeps running; a terminal program gets a terminal there (`seethis term attach NAME`, printed after the move) |
| `session` | a sandbox for GUI and networked programs: own network namespace with NAT (same address on every machine), own IPC and mount namespaces, private /tmp, no GPU, its own X server (Xvnc) | `seethis run --gui -- CMD`, `seethis chrome`, a game | the session's window opens on your desktop there by itself; TCP inside the session survives, TCP to the outside reconnects |
| `chrome-carry` | your normal desktop Chrome (GPU, sandbox, Wayland: cannot be frozen) | nothing special | Chrome closes on A and starts on B with the same profile, cookies, tabs, history, and per-tab form fields, scroll, focus and media position |

Games are sessions: a game started with `seethis run --gui` moves like any other session. `tests/e2e/games/` has the three tested ones.

### How a move goes

1. Control runs over `ssh HOST seethis receive` (key auth; seethis and passwordless sudo needed there; an unknown host key is accepted, remembered, and reported). The data goes over a direct TCP connection encrypted with a fresh per-move ChaCha20-Poly1305 key and compressed with zstd, or through the ssh connection when a direct one cannot be made.
2. Before the freeze, the files the program maps (executable, libraries) are hashed on both machines, and only the ones that differ are sent. B keeps them in a RAM store by hash, so later moves send none.
3. CRIU freezes the program. The image and the files it has open for writing travel.
4. B restores it in a private mount namespace (A's copies of differing libraries bound over its own, so the two machines' packages need not match) and in a fresh PID namespace (so A's PIDs need not be free on B). Kind-specific hooks run: a session's network and X server, Chrome's page state.
5. B restores the program stopped and reports back (a Chrome session runs briefly first, while B checks every tab answers, then is paused). A records its decision and sends commit; B resumes its copy (and opens the window, for a GUI session), then A kills its frozen original, so at most one copy runs at any moment. If the image never arrived or B's restore fails, the original is thawed and the move retried with a fresh freeze, up to 3 times. If the connection dies after the image was sent, nothing runs twice: A asks B over a new ssh which copy won; if B cannot be reached, the program stays frozen on A until `seethis resolve HOST ID` (the failed send prints that line).

Design and the provider contract: `docs/BEAM.md`. Working notes, dead ends included: `docs/NOTES-beam-core.md`, `docs/SESSION.md`, `docs/NOTES-chrome.md`, `tests/e2e/NOTES.md`.

### Examples

```
seethis term work                        # a movable shell; work in it, detach
seethis send laptop work                 # it is on the laptop now
ssh laptop seethis term attach work      # same screen, same half-typed line

python3 train.py &                       # any shell job
seethis send laptop train                # moved; the shell here prints "Killed" for the job

seethis run --gui --name tk -- python3 tests/session/tkstate.py   # a GUI app in a session
seethis view tk                          # its window here
seethis send laptop tk                   # the window closes here and opens on the laptop's desktop

seethis chrome https://example.com       # Chrome in a session
seethis send laptop                      # pick it (or your desktop Chrome, as chrome-carry) in the picker
```

## Measured

Two second machines were used. **The laptop** (Arch, kernel 7.3.8, LAN) is the real case: different package builds, so pre-staging of differing libraries is exercised. It was offline 03:50-11:00 on 2026-12-21 (probably idle suspend); runs in that window used **seethis-vm**, a QEMU/KVM guest on archserver (`tests/e2e/vm.sh`): its own kernel instance, PIDs and network stack, but the host's files (so nothing is ever pre-staged) and data through the ssh tunnel. A VM result proves the restore, not the library handling. Every check below is by program, not by eye.

### Latest: the VM rig, batches 9-12 (2026-12-21 06:42-07:10, main 349933e to a1789fb)

Every row both directions unless marked, each check by program. Logs: `/mnt/offload/bg-e2e-logs/batch-1221-{0642,0649,0656,0707}/`. Laptop column: the laptop round of 2026-12-21 10:07-11:36 UTC on main ac4df86 plus the fixes merged after it (logs `/mnt/offload/bg-e2e-logs/laptop/`, `/mnt/offload/bs-logs/`, `/mnt/offload/bc-logs/laptop/`).

| what | freeze -> running, A->VM / VM->A | image raw / on the wire | checked | laptop |
|---|---|---|---|---|
| GUI session round trip (Tk app + network app, `send_roundtrip.py`) | 1.27 s / 0.98 s | 8.9 MB wire | app state, typed text, screenshot bytes, UDP sockets kept, TCP reconnected, stdout one JSON object, where the window went | PASS, 2 runs each way (10:18 and 10:36 UTC): from archserver 1.53-1.68 s / 1.44-2.35 s, from the laptop 1.35-2.72 s / 1.28-1.47 s, 8.9-9.4 MB wire |
| session holding files open in its /tmp (`tmpfile_move.py`) | 1.01 s / 0.75 s | | same program, all 6 held files readable after each move, nothing in B's host /tmp | not run on the laptop yet |
| pygame `aliens` | 5.09 s / 2.61 s | 106 / 12.0 MB, 120 / 14.2 MB | score, frames, input moves the player, clocks continue | PASS a2l / l2a / a2l2a after the udmabuf fix: 2.50 / 1.66 / 2.65 s, 97-105 / 10.7-12.7 MB (first pass: l2a FAILED at dump on /dev/udmabuf, fixed) |
| Chromium B.S.U. (OpenGL, software) | 5.11 s / 2.98 s | 83 / 10.4 MB, 102 / 12.6 MB | frame identical within noise, changes after play | PASS after the udmabuf fix: 1.32 / 2.92 / 2.50 s, 79-90 / 10.4-12.4 MB |
| Chrome in a session (video, form, page 2, cookies) | 6.7-8.3 s (one 13.1 s) / 8.0-12.0 s (one 20.3 s), 12 runs | 501-592 / 77-93 MB | all four, every run after the late-file fix (batch 12: 3/3 VM->A) | PASS all three: 11.8 / 12.3 / 11.4 s, 1000 / 177-236 MB; local variant 5.6-16.3 s. About 2-3 s plus wire size / Wi-Fi speed (the laptop's Wi-Fi alternates 7 and 22 MB/s) |
| chrome-carry (desktop Chrome, test profile) | A->VM only, wall 10.7 s | | login, tabs, video position, form; VM->A not run (its test Chrome does not start in the guest) | PASS a2l / l2a / a2l2a: wall 3.35 / 2.43 s, round trip 6.89 s |
| failed move, rolled back by thaw and by local restore (aliens, injected) | - | - | game back on A with score and input, record names the live pid, nothing on the VM | PASS 8/8 (thaw, local restore, link dropped mid-image; CLI tree and aliens), both directions |
| `seethis stop` after each of 6 moves | - | - | `seethis gc` finds nothing left on either machine | `seethis gc` clean on both machines after every row (no helpers, netns or dirs left on A) |
| handover cases (`tests/beam/handover.py`) | - | - | 19/19 (batch 9), 20/20 (batch 11), incl. connections kept and link cut after the commit | 20/20 each direction (core-98, 11:20-11:28) |

The game rows are slower than the 04:16 run below (0.82-1.07 s then, 2.6-5.1 s now) and the Chrome rows include the tab check after the restore; why the games slowed has not been looked into. The VM shares archserver's files, so A->VM can never show a missing-file bug; only VM->A and the laptop can.

### Terminals and CLI trees (`tests/beam/e2e.py`, `tests/e2e/run.py`)

| what | B | freeze -> running (A->B / B->A) | on the wire | checks |
|---|---|---|---|---|
| python counter (in-memory state, writing a file) | laptop | 0.30-0.72 s / 0.34-0.63 s | 0.7 MB | lines contiguous, running sum and token unchanged |
| bash under `seethis term`, line half typed | laptop | 0.31-0.39 s / 0.69 s | 1.2 MB | line finished on B, env and cwd kept |
| counter, data through ssh instead of TCP | laptop | 0.29 s | 0.7 MB | as counter |
| counter / term / shell job in tmux | VM, restore in a fresh PID namespace | 0.19-0.33 s / 0.22-0.29 s | 0.7-1.3 MB | as above; input typed on B and back on A reached the job |
| failed restore on B (injected) | laptop and VM | - | - | program thawed on A, same PID, no gap in output, nothing left on B |

The first move of a program to the laptop also pre-staged its differing libraries (glibc family, 2.5 MB on the wire, 0.5 s, before the freeze).

### GUI sessions (`tests/session/send_roundtrip.py`, details in `docs/SESSION.md`)

A Tk app with in-memory state plus a network app in the same session, sent A -> B -> A. Checked: app token, counter, typed text, PID, screenshot bytes, both UDP sockets kept, TCP reconnected, HTTP working, B cleaned up.

| B | freeze -> running (A->B / B->A) | image on the wire | notes |
|---|---|---|---|
| laptop | 1.10 s / 1.43 s | 6.5 MB (40 MB raw) | 31/31 checks; first move pre-staged 38 of 115 files, 82.5 MB on the wire, 3.2 s, then cached. Earlier code: TCP inside the session was closed on a move then |
| VM, 3 runs (2 from archserver, 1 from the VM) | 0.95-1.79 s / 0.75-0.85 s | 6.5 MB | all checks; TCP inside the session kept |
| laptop, current code (main ac4df86, 2026-12-21 10:18 and 10:36 UTC) | from archserver 1.53 s, 1.68 s / 2.35 s, 1.44 s; from the laptop 2.72 s, 1.35 s / 1.28 s, 1.47 s | 8.9-9.4 MB | all checks, both directions, 4/4 runs; nothing pre-staged (18 bytes: the libraries were cached from earlier moves) |

Window following the session (`tests/session/view_follow.py`, VM -> archserver, archserver's use-computer virtual desktop standing in for a login): restore done -> viewer window mapped 0.54-0.98 s (3 runs); the app's own text read by OCR from a desktop screenshot; maximizing the window resized the session display 1024x700 -> 1920x1011; sending it away closed the window; `--no-view` opened none.
On the laptop's real GNOME login (archserver -> laptop, 10:36 UTC): restore done -> window mapped 0.70 s, send start -> mapped 5.34 s, the window active with the session's title. Nothing drives the laptop's screen in that run, so the maximize step did not resize anything (1024x700 -> 1024x700) and no OCR was done there. The first laptop run failed to find the login at all: that GNOME runs gnome-shell under the systemd user manager, whose processes carry no `XDG_SESSION_ID`; fixed in `viewer.desktop_env`.

Audio (`--audio`): the same stream continues. Local freeze/restore: sound back 2.5-4.2 s after the restore. Across a real move to the laptop and back (`tests/session/audio_move.py`, tone into a temporary null sink on each machine, 2 runs): freeze -> running 0.90-1.52 s / 1.24-1.43 s, sound back 2.22-2.27 s / 2.03 s after the send.

### Chrome (`docs/NOTES-chrome.md`)

| kind | B | result | numbers |
|---|---|---|---|
| Chrome in a session (video, form, history) | VM | video still playing at 21.7 s, 9 form fields, focus and caret, scroll, JS variable, storage, history | dump 0.73 s, 530 MB raw / 91 MB on the wire, freeze -> running 5.2 s |
| chrome-carry, test profile logged into a test site | VM | logged in on B, all tabs, video playing | |
| chrome-carry, 3 runs, B = a session on archserver | archserver | logged in on B, fields, focus, scroll, history, video | 1.2 MB on the wire, wall 1.25-2.3 s |
| either kind | laptop | _not measured yet_ | |

### Games (`tests/e2e/RESULTS.md`, 2026-12-21 04:16, VM both directions, 16/16 PASS)

| game | freeze -> running (A->VM / VM->A) | image raw / wire | state checked |
|---|---|---|---|
| pygame-ce `aliens` (SDL2) | 0.99 s / 0.96 s | 97-99 / 10.7 MB | token, frames, score, player position; keeps playing |
| Chromium B.S.U. (OpenGL on llvmpipe) | 0.82 s / 1.07 s | 80-83 / 10.2-10.7 MB | paused frame identical within pause noise, changes after unpause |
| NetHack 5.0 (terminal) | 0.57 s / 0.48 s | 14 / 2.6 MB | screen identical, turn counter advances on input |
| failed restore / link cut mid-image (injected) | - | - | game running on A again, nothing left on B |
| any game | laptop | _not measured yet_ | Mesa differs there: 237-251 MB of GL libraries pre-staged on the first move |

## Hibernate: get a process off the GPU and back, losing nothing

Built so gpu-share can clear the GPU for a phone call and give it back afterwards, without killing anyone's training run or model server.

| Command | What happens | Measured |
|---|---|---|
| `seethis park PID` | GPU state moves to host RAM (NVIDIA `cuda-checkpoint`). The process stays alive and blocks on its next CUDA call. | 1.26 GB VRAM: out 0.54-0.58 s, back 0.28-0.30 s. 3.4 GB llama-server: out 1.3 s, back 0.55 s |
| `seethis hibernate PID` | The whole process tree, GPU memory included, is written to disk (CRIU + its cuda plugin) and the processes exit. Frees RAM too. | 1.26 GB VRAM: out 2.1-3.7 s, back 1.8-2.5 s, 2.1 GB image. 3.4 GB llama-server: out 7.8-8.1 s, back 4.5-10.9 s, 3.9 GB image |
| `seethis hibernate --unit NAME` | Same, for a systemd --user service. Restart= is held off while it is away, and resume puts the process back inside the unit with its original PID as MainPID. | as above |
| `seethis resume ID` | Brings it back. ID is the record id, the PID, or the unit name. The disk image is deleted after a successful resume (`--keep` keeps it). | |
| `seethis status` | What is parked or hibernated now (`--all` adds finished ones). `seethis --json VERB` gives machine output. | |
| `--dry-run` | On park/hibernate: shows the process tree, which processes use CUDA, VRAM per process, and what would be done. | |

How we know nothing is lost: `spike/hib/train.py` is a deterministic torch training loop. Every test compares its (step, loss, weight checksum) lines against an uninterrupted run, byte for byte. Park, hibernate, and hibernate of a journal-logging systemd unit all matched (300-1000 steps). A llama-server hibernated while a client was streaming a 2000-token answer: the client saw a 20 s pause, and all 2000 tokens matched a temperature-0 reference. `spike/hib/selftest.sh` reruns the PID and unit cases (about 90 s). Details and dead ends: `spike/hib/NOTES.md`.

Which mode when: park when speed matters (a call is ringing). Hibernate when RAM is short or the pause is long. Parked memory is ordinary process memory, so under pressure the kernel can swap it out anyway.

Hibernate needs root (`sudo -n criu`). Park needs only to own the process (root for other users' processes). Images go to `/mnt/offload/seethis/images` when that is mounted, else `~/.local/state/seethis/images`; `SEETHIS_IMAGE_DIR` overrides. Records: `~/.local/state/seethis/hib/`.

## Install

```
ownbox install seethis
seethis check
```

`ownbox install` installs the system dependencies (`criu`, `iproute2`, `util-linux`, `openssh`, `procps`, `sudo`, `nftables`, `iptables`, `fzf`, `tigervnc` for sessions; `gtk-vnc`, `qemu`, `tailscale` and `curl` are optional), builds the Python venvs, and fetches a user-space PulseAudio for `--audio` sessions when it can. `seethis check` lists what is still missing, including whether the kernel supports CRIU. Both machines of a move need seethis, criu and passwordless sudo, and the same user id.

## Earlier spikes

Before `seethis send` existed, spikes measured the pieces one at a time; they still run (`seethis spike lan|vm|device HOST`):

- An ssh session over WireGuard moved between network namespaces, into a QEMU VM, and to the laptop behind carrier NAT over Tailscale: 300/300 lines, no reconnect, freeze -> first new line 0.13 s (netns), 0.70 s (VM), 1.5-3.3 s (laptop over a DERP relay at 1-2 MB/s).
- A direct UDP path between two carrier NATs by a birthday-paradox punch (`spike/punch/`): 4/4 direct, 31 ms vs 53 ms relayed RTT; needs MTU 1280.
- Chrome profile carry and whole-Chrome freeze (`spike/chrome/NOTES.md`), and terminals mid-typing (`spike/term/NOTES.md`): the ideas the `chrome-carry`, session and `term` kinds are built on.

The direction the network part is meant to go: connections to your own servers keep working because the target takes over the source's WireGuard identity; connections to servers you do not control reconnect, with cookies and sessions carried.

## Limitations

Moving (`send`):

What cannot move at all:

- **Anything already open on your real desktop with a GPU** (X/Wayland, D-Bus, PulseAudio, `/dev/dri` or `/dev/nvidia*`, or a unix socket to a process outside its tree). It is refused before anything is frozen; `seethis list --all` says why. Close it and start it again under `seethis run --gui` (or `seethis chrome`), then it moves.
- **CUDA and other GPU programs** do not move to another machine. A tree with a GPU device open or GPU memory mapped is refused. `seethis hibernate` handles CUDA on the same machine only, through NVIDIA's `cuda-checkpoint`.
- Refused outright as well: other users' processes, a nested PID namespace (sandboxes: that is why session Chrome runs `--no-sandbox`), and a process listening on an address only this machine has.

What changes in a move:

- **Sessions render in software** (Mesa llvmpipe, no `/dev/dri`). 640x360 video and 2D games are fine; heavy WebGL and 3D games are slow.
- **`seethis chrome` starts a new, empty profile** (`~/.local/state/seethis/chrome/s-*`), not your everyday Chrome: no logins, extensions or bookmarks until you add them there. It has no GPU (software rendering and video decode) and no sandbox, and Chrome shows the `--no-sandbox` warning bar.
- **Carrying your normal desktop Chrome (chrome-carry) is not a freeze.** Chrome is closed on A and reopened on B with its profile: tabs, history, cookies and logins come back; in-memory page state (unsaved app state, JS variables) is lost. Form fields, scroll and video position are re-applied only if that Chrome was started with `--remote-debugging-port`, which an ordinary desktop Chrome is not. Your everyday profile is carried only when picked in the picker or by exact id, never by a search.
- **The program is stopped for the whole move**: about 1 s for a GUI session, 2.6-5 s for a game, 7-12 s for Chrome in a session (dump, transfer, restore and the tab check), measured against the VM. Chrome images are 450-850 MB raw, 60-90 MB on the wire.
- **Connections to other machines are closed and reconnect**: B has a different address. TCP inside a session (loopback, the session's own address) and UDP sockets survive. After a move a YouTube player sometimes errors; seethis reloads that tab and seeks back (1 repair in about 45 YouTube moves).
- **Clocks**: monotonic time continues across a move (time namespace), but CLOCK_MONOTONIC_RAW jumped +1.5 s / -1.3 s between archserver and the VM. Wall time is the destination's.
- **Files**: files the program has open travel in the freeze to the same path (a session's private /tmp included); a different existing file there is kept as `NAME.seethis-bak-ID`. Files it opened after the move was planned travel too, capped at 512 MiB per move (`SEETHIS_LATE_MAX_MB`); over that the move is refused and the program resumes on A. Files it does not hold open (a project tree, a database it reopens) are not synced.
- **Payload sizes**: a terminal 0.7-1.3 MB, a GUI session 6.5-8.9 MB, a game 10-14 MB, Chrome 77-93 MB per move. The first move to a machine with different packages also sends the differing libraries once: 2.5 MB for a CLI program, 82.5 MB for the Tk session, 237-251 MB for anything that maps Mesa when Mesa versions differ. They stay in a RAM store on B (`/dev/shm/seethis-cas`, capped at 1 GiB, `seethis gc`).

Sessions:

- A session's window manager (`seethis-wm`) is deliberately minimal: the main window fills the display, dialogs are centered, a fixed-size window (most games) stays at its size, centered. No window switching. Closing the viewer detaches; the app keeps running (`seethis view ID` reopens, `seethis stop ID` ends it).
- Apps in a session get no portals, no accessibility bus and no D-Bus activation: a file chooser falls back to GTK's own, and screen readers do not see session apps.
- The window that opens on B was tested on a use-computer virtual desktop, not on a real GNOME login; there it may open behind the focused window.
- Audio is opt-in (`--audio`) and comes back 2-4.2 s after a move (2.0-2.3 s archserver <-> laptop, 2 runs; only into a null sink, never a real speaker).
- A program reading `CLOCK_MONOTONIC_RAW` sees it step after a move to another machine (2.39 s archserver <-> laptop, 2026-12-21). The time namespace does offset RAW (checked: `unshare --time --monotonic 1000` moves both MONOTONIC and RAW by 1000 s), but the offset is computed from MONOTONIC, which NTP slews and RAW does not, so RAW lands off by the difference in how far the two clocks have drifted apart on each machine (MONOTONIC - RAW: +1.59 s on archserver after 5 days up, -0.80 s on the laptop after 1.9 days). That difference grows with uptime. MONOTONIC and BOOTTIME continue without a step.
- A GUI session started on a machine that has `/dev/udmabuf` (a laptop with a local login gives the user access to it) restores only on a machine that has that node too: it is masked with /dev/null in the session, and the restore binds over it again. Chrome plays to a null sink unless started with `seethis chrome --audio`, untested across a move.

Machines and setup:

- Both machines need passwordless sudo, criu (4.3.1 tested), ssh key login, the same user id, the same CPU architecture and the same seethis protocol (2). `seethis doctor HOST` checks these and prints the fix; an older seethis on B is refused before anything freezes (`ssh B ownbox update seethis --yes`).
- No CPU-feature check beyond CRIU's FPU check: a program that chose AVX-512 (or similar) on A may crash after moving to a CPU without it.
- `crit` is optional, but without it a double-forked daemon (Chrome's crashpad) comes back outside the tree, and that program cannot move a second time.
- **Tested against a VM, not yet against a second real machine with tonight's code.** The laptop has been asleep since about 03:50 on 2026-12-21. seethis-vm runs its own kernel and network stack but shares archserver's files, so it never exercises library pre-staging and A->VM cannot catch a missing file.
- A move whose destination is switched off right after the commit loses the program: it was already running only there. A connection lost before the commit leaves it frozen on A until `seethis resolve HOST ID` decides.
- The picker shows only process trees started near where you run it (under your cwd or on your terminal); others need a QUERY or `--all`.

Hibernate:

- **CUDA only.** `cuda-checkpoint` handles CUDA contexts. A process using the GPU through Vulkan, OpenGL or a display server is not covered. NCCL, CUDA IPC between processes, and multi-GPU have not been tried.
- **Restore needs the same PIDs free.** If something else took one meanwhile, `resume` refuses and the image stays. A listening port must also be free again.
- **ollama is not handled**: its model runner is a child of a root system service. gpu-share already unloads ollama models cleanly.
- **System (root) units** are not supported by `--unit`, only `systemctl --user` units. A bare PID of a root process works.
- **Connections to other machines** pause like anything else; a peer with a shorter timeout than the hibernation drops the connection.
- **Disk images are big**: about VRAM in use plus the process's RAM (a 3.4 GB model server wrote 3.9 GB).
- Journal lines buffered in the old journal socket at dump time could be lost (not observed).
- `cuda-checkpoint` is NVIDIA's closed binary, fetched from github.com/NVIDIA/cuda-checkpoint at install.

## License

MIT
