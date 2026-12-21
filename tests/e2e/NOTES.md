# e2e suite and test games: narrative log (games-a7, 2026-12-21)

What this area is: `tests/e2e/run.py`, one runner that starts real software on one machine, moves it with the
real `seethis send HOST --pick ID --yes`, and checks by program on the other machine that the state came
along and that it keeps running. Results go to `RESULTS.md` / `RESULTS.json`. The games and their helpers
are in `tests/e2e/games/`, the second test machine in `tests/e2e/vm.sh`.

## The games (none is installed system-wide; `games/fetch.sh` puts them in ~/.cache/seethis-games)

| case | game | why it | state read how |
|---|---|---|---|
| game-aliens | pygame-ce 2.5.8 `aliens` (shipped with pygame-ce), SDL2 | 2D, Python, pip only | in-process probe `aliens_host.py`: SIGUSR1 writes token, frames, score, rounds, player x |
| game-bsu | Chromium B.S.U. 0.9.16 (Arch package, extracted) | OpenGL 1.x game, renders on Mesa llvmpipe | paused frame thumbnail before vs after, compared to the pause noise on A; frames change after unpause |
| game-nethack | NetHack 5.0 (Arch package, extracted) | terminal game | tmux holder in the tree: screen text identical, turn counter T: advances on input after |

Input goes through XTest (`gx.py`, python-xlib, no xdotool) or `tmux send-keys`. Helpers that need the X
display run inside the session (`seethis exec`), because the X socket is abstract and lives in the session's
netns; they exit (and are reaped) before any dump.

## Log, in order (dead ends included)

1. **No games anywhere** (archserver and laptop: none installed). Chose small packages extracted in user
   space plus a pip game. SuperTux/Pioneer AppImages are 300-780 MB: too big.
2. `chromium-bsu` linked `libjxl.so.0.13` through sdl2_image 2.8.12-3; archserver has libjxl 0.12. `fetch.sh`
   pulls libjxl 0.13 beside the games when the system lacks it.
3. **Xvnc opens /dev/dri/renderD128 twice even with no GL client** (strace -k): `vncDRI3Init`, and GLX init
   through libEGL_nvidia / nvidia-drm_gbm. A GPU fd in the tree cannot be dumped. Fix without a mount ns:
   `-rendernode /nonexistent` + `__EGL_VENDOR_LIBRARY_FILENAMES=.../50_mesa.json LIBGL_ALWAYS_SOFTWARE=1`
   -> 0 /dev fds in Xvnc. GL clients with `__GLX_VENDOR_LIBRARY_NAME=mesa` render on llvmpipe (libgallium
   mapped, 0 dri fds). Passed to session-9d; the session runtime carries it (SOFT_GL_ENV).
4. NetHack has `/etc/nethack/sysconf` compiled in and refuses to start without it. No system install allowed,
   so `fetch.sh` writes a copy of the binary with that string replaced by the same-length
   `/tmp/bg-nethack/sysc` (read once at startup; the moved process does not need it again).
5. Local CRIU prototype (`lmove.sh`, before `seethis send` existed): all three games froze, were killed and
   restored on archserver in a fresh netns; aliens kept its token and frame counter (208 -> 234), B.S.U. kept
   rendering, NetHack's screen was byte-identical. Dump 0.11-0.55 s, restore 0.08-0.11 s, images 3-76 MB raw.
6. **Second move of a restored tree failed**: `mnt: FS mnt ./home/bodas/.kinreply ... unsupported`. A restored
   tree lives in the private restore mount ns; dumping it from outside makes CRIU dump that mount ns. Running
   criu in the tree's mount ns (`nsenter --mount=/proc/ROOT/ns/mnt`) fixes it. core already did this.
7. **Size**: Mesa differs between archserver (26.2.7) and the laptop (26.3.1), so any tree that maps GL
   (even pygame, through SDL) has 237-251 MB of differing mapped files: libLLVM.so.23.1 165 MB + libgallium
   53 MB. B's content-addressed store keeps them across moves, so only the first move pays.
8. First real `seethis send`: refused every session ("own net namespace" blocker in proc.inspect); then B
   refused to create the session run dir as the user. Both fixed by core/session within the hour.
9. CLI tree passed both ways to the laptop (freeze -> running 0.56 s / 0.49 s).
10. A transient helper still in the tree as a zombie made the mover refuse ("pid N () belongs to another
   user"). gctl now waits until the helper's pid is reaped.
11. **The laptop went offline at ~03:48** (LAN and tailscale both; likely GNOME idle suspend). Built the VM.
12. VM, first boot with 4 GB: OOM-killed at 03:58 (swap full on archserver). Now 2.5 GB, booted only for runs.
13. **Incident**: booting the VM with `--systemd` started the host's enabled units inside it (hotlined,
   watchers, cron) with the host's tokens, ~3 min. Powered off, reported; operator checked: no double posts.
   The VM never boots systemd now; a guest-only `systemd-run` shim covers core's scope (core added a
   non-systemd fallback afterwards). Operator's rule: the guest must not see secrets; `vm.sh` covers them
   with tmpfs / /dev/null before anything runs and checks from inside.
14. **PID collisions**: VM -> archserver failed with pids 638..1068 in use on archserver (CRIU restores
   identical pids). Rig workaround: guest pids start at 3,000,000. Real fix (decided by manager-27):
   sessions in their own pid ns (session-9d), pid-ns fallback for plain trees (core-98).
15. **Mesa shader cache**: llvmpipe mmaps `~/.cache/mesa_shader_cache/index` shared and writable and keeps
   writing it; the mover hashed and staged it like a library -> "arrived with the wrong hash", A rolled back
   correctly. core now carries rw-shared mappings at the freeze; games also run with
   `MESA_SHADER_CACHE_DISABLE=true`.

## The test VM (tests/e2e/vm.sh), and what it does not prove

virtme-ng guest on the host kernel: own kernel instance, own PID space, private /run and /dev/shm, own netns
stack, reachable as `ssh seethis-vm`. Its root is the host fs (read-only, overlays on /home /etc /var /tmp),
so every file is identical: **staging of differing libraries is never exercised against it** — only the
laptop does that. pids are offset (see 14). Data goes over the ssh tunnel when direct TCP fails (slirp).
16. **The VM served stale sources**: through the /home overlay the guest kept an old proc.py/session.py
   (md5 differed from the host; ~03:55-04:12), so VM-side code was old in those runs. vm.sh now mounts the
   checkouts and the games dir read-only and direct (--rodir). Also matched the guest's /home/bodas owner and
   mode to the host (CRIU: "File home/bodas has bad mode 040700 (expect 040755)").
17. 04:16: full suite vs seethis-vm on current code: 16/16 PASS both directions (RESULTS.md).
18. core 76018d8 restores every tree into a fresh pid ns, so the restored counter has a different host pid:
   cli_counter.py now finds it by token. The aliens "input works" check could pass on a round change alone
   (player_x 275 -> 275 after a death); it now needs Right to move the player right within one round.
19. My mistakes, for the record: a suite script ended with `vm.sh down` and powered the shared VM off under
   chrome-a0's run (vm.sh down now needs --force); and an unanchored `pkill -f "cli_counter.py run"` killed
   two of my own zsh wrappers and a leftover counter (no other agent's processes match that string).
20. **Games run at the wrong speed after a cross-machine move** (found 04:5x). aliens ~40 fps before, ~245 fps
   after archserver -> seethis-vm: CLOCK_MONOTONIC differs by uptime (445,538 s vs 472 s) and CRIU restores
   without a time namespace, so pygame's Clock.tick frame cap breaks; the player then dies right after every
   spawn, which is why "Right moves the player" failed. Natively on the VM the game is normal. Earlier passes
   hid it: the old input check also accepted a round change. Fix asked of session-9d/core-98: a time
   namespace per session (CRIU restores its offsets). The suite now checks fps before vs after (within 30%).
21. Memory (operator, 05:xx): qemu 2.5 GB + virtiofsd 1.1 GB on a box that OOMed twice, and virtiofsd with
   `--cache always` kept deleted host files open (21 deleted fds incl. a /mnt/offload kinreply tree). vm.sh now:
   refuses `up` unless MemAvailable >= VM + 2 GiB and SwapFree >= 1 GiB; forces virtiofsd `--cache never`
   through a PATH shim (verified: 4/4 daemons); `down` waits for qemu and virtiofsd to be gone and prints
   both counts; `batch FILE` runs all pending jobs in one boot (tests/e2e/vm-batch.txt) and always ends down.
   My slip: testing the gate booted the VM for <1 min while "no VM" was in force; downed at once.
22. Round trip A -> VM -> A (`--dirs a2v2a`): term passed both hops. cli-tree needed the new pick on B (the
   restored tree has another pid there): cases may define repick(). cli-tree now also checks the program's
   monotonic clock (never backwards, ahead by at most wall time + 1 s); a2v showed +11.2 s over 10.4 s wall,
   i.e. no visible jump for a tree, unlike the session game (item 20): to be re-checked after core's timens fix.
23. Correction to 20: the aliens "clock jump" was an INFERENCE from the fps change (40 -> 245); the aliens
   probe never read a clock. The plain tree measured directly showed none (+11.2 s mono over 10.4 s wall), and
   core-98 measured that CRIU 4.3.1 already restores a root-timens tree into a new time ns with offsets. Both
   probes now record monotonic, SDL ticks (aliens) and /proc/self/ns/time, so the next run says whether the
   session restore got a timens, and whether the speed-up is a clock problem at all.
24. Batch 1 (04:44, main 27d74d6) ran only job 1: the job's ssh read the rest of the job list from stdin. And
   every restore INTO the VM failed: mmap ENODEV, because my `--cache never` shim makes virtiofs direct-I/O
   (no file mmap). Shim now `--cache auto`; jobs get stdin from /dev/null. What it did measure (VM -> archserver,
   all restores there fine): cli-tree, term, bsu, nethack PASS; trees restored into a NEW time ns
   (time:[4026531834] -> [4026535157]) with continuous clocks (mono +6.0 s / wall 6.6 s; aliens mono +3.5,
   SDL ticks +2.1 over wall 4.2), so CRIU 4.3.1 does keep monotonic time, as core-98 measured. The aliens
   fps check was noise: 13-40 fps before a move even in rollbacks that never left archserver; it now fails
   only on a speed-up above the 40 fps cap. aliens VM -> archserver still failed "input": unexplained yet.
25. Batch 2 rerun (05:03-05:46, main af1a535; jobs 2-7). session-9d 3/3 PASS. My suite (job 7) hit the 40 min
   cap inside the Chrome cases, so no RESULTS.md; every non-Chrome row finished:
   - PASS: cli-tree, term, bsu, nethack in a2v, v2a and the A -> VM -> A round trip; all six rollback rows.
   - aliens FAILS input after every cross-machine hop (player_x 275 -> 275; fps 40, no speed-up). Rollbacks on
     the same machine move the player fine. session-9d owns it (game_move.py leads batch 3).
   - Clocks: every restore lands in a new time ns, monotonic and SDL ticks continue (e.g. a2v aliens: mono
     +8.6 s, ticks +10.0 s over wall 9.8 s). The 40 -> 245 fps race of 04:5x did not reproduce.
   Rig prelude added to `vm.sh batch` (manager-27): working tree copied to the guest, guest .venv, protocol
   check, RIG failures reported apart. Chrome cases leave my suite line; chrome-a0 runs them.
26. Batch 3 (05:47-06:05, rig prelude, beam-games 4c432a6): 0 RIG failures. session-9d 3/3 + game_move PASS,
   core-98 PASS, chrome-a0 3/4 (carry VM -> archserver harness error), my suite 21/24 (RESULTS.md). The 3 FAILs
   are the aliens input rows. Cause found by session-9d: `seethis exec` printed the helper's pid from the
   session's pid ns, so gctl waited 10 s on an unrelated host /proc/N before each read and the player was
   reset meanwhile (fixed in 0ad8bad). gctl now waits only while the pid is its own helper and fails loudly
   on timeout, so this kind of harness stall cannot hide as a game bug again.
27. Batch 5 (06:20-06:30, main + beam-core b729fc0): aliens 5/5 PASS (input moves the player after every
   cross-machine hop; fps 40; clocks continue). core-98 handover 13/13 + e2e 3/3. chrome-a0: session-local
   fails with "send failed: on SID: from a machine with a display, `ssh -L 5900:...`" (the no-display viewer
   hint treated as a failure?), in both PKU modes; carry a2v PASS, v2a harness error again.
   A run with --cases (no --no-write) overwrites RESULTS.md with only those rows: kept the batch 3 table plus
   an update note instead.
28. My slip (06:34): to chain batch 8 after batch 7 I waited with `pgrep -f "a\|b"`; pgrep is ERE, `\|` is a
   literal bar, so the wait ended at once and batch 8 started on the VM batch 7 was using. Killed it with
   SIGKILL (so its exit trap could not power the VM off under batch 7) within ~1 min; it left one session
   (a4c41b, running, not frozen) on archserver, stopped. Batch 7's core job kept running. vm.sh batch will
   refuse to start while another batch holds the VM.
29. Batch 9 (06:42): all PASS, but a Chrome session stopped on B stayed half-alive (helper, netns, run dir;
   gc: stale_pid). My first guess (stale meta pid after the pid-ns restore) was wrong: session-9d showed the
   record was right and `seethis stop` returned before the teardown finished. Fixed in 6d5c19a (stop waits).
   The suite now fails a session row if gc on either side still lists the session after its stop.
30. Batches 10-13 (06:49-07:12): see RESULTS.md's update block. Rig limit worth knowing: a2v cannot show a
   missing-file bug (the guest sees all of archserver's files); only v2a and the laptop can. That is how the
   model.tflite restore failure (batch 10) surfaced, and why the late-files check runs v2a only.
   chrome-carry v2a fails because the guest has no X server for the test's Chrome A (batch 13 kept the
   guest's chromeA.log by copying it out in a second job before the VM went down).
31. Batch 14 (full suite on current main, split into jobs merged with `run.py --merge`) is written, not run:
   the operator held the memory until ~07:45Z and the box powers off at 08:02Z. The VM loopback key was
   removed from ~/.ssh/authorized_keys at 06:2xZ (3 -> 2 lines); the next `vm.sh up` puts it back by itself (host_key), with a fresh backup.
   Laptop round not done: `ssh arch` never answered tonight.
   Slip: a check `pgrep -f "qemu-system-x86_64 -name seethis-vm"` matched my own shell and reported the VM
   up; use `pgrep -x qemu-system-x86` (comm is cut at 15 chars).
32. Batches 15-16 ran after all (operator released memory early), short, in manager-27's order, with the new
   STOP_AT cutoff in `vm.sh batch`. Results in RESULTS.md. The run script took the VM key out again after each
   batch (vm.sh up re-adds it with a fresh backup; restored only when the backup differs by that one line).
   first_five.sh's first run broke on `hostname` missing on archserver; the full output, kept in
   /mnt/offload, showed it at line 1, so no rerun was needed to find it. Lesson: a job that writes a long
   transcript keeps the whole thing in /mnt/offload, and the job log only its tail.
   chrome-carry v2a: three runs to get from "no X server" to "the test's Xvnc segfaults in the guest", each
   time by making the error carry the next layer's log rather than guessing.

