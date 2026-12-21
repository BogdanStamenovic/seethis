# beam-core: working notes (2026-12-21)

What beam-core is: `seethis send / receive / list / term`, the transport, the staging of differing files,
the generic CRIU mover with rollback, and the `tree` and `term` providers. Design: `docs/BEAM.md`.
Code: `src/seethis/beam/`, `src/seethis/term.py`. Test: `tests/beam/e2e.py`.

## How a move works

1. A: `ssh HOST sh -c '<find seethis> receive --stdio'` (seethis on PATH, then the ownbox dir, or
   `SEETHIS_REMOTE`). First line: JSON hello with a fresh 32-byte key. B answers with a TCP port and
   the address A reached it at (`SSH_CONNECTION`). A connects; if it cannot within 4 s, both sides run
   the same encrypted link over the ssh pipes instead (`SEETHIS_FORCE_TUNNEL=1` forces it, for tests).
2. Link: frames of ChaCha20-Poly1305(type + payload), nonce = direction tag + counter (never sent).
   Directories stream as tar -> zstd (stdlib `compression.zstd`, Python 3.14) -> 256 KiB frames; the
   receiver acks with byte counts after extracting. Loopback: 25 MB in 0.07 s.
3. A: provider `pre_dump` -> `proc.inspect` (blockers) -> sha256 of exe + mapped files + read-only open
   files (cached by size/mtime/inode/dev) -> plan to B. B answers which differ and which of those are
   already in its store `/dev/shm/seethis-cas/<sha256>`; checks pids/tids free, uid equal, sudo, and
   creates missing dirs (cwds, unix socket dirs, carried files' dirs, minus `provider_dirs`).
4. Pre-stage the missing ones (before the freeze).
5. Freeze: `criu dump --leave-stopped --skip-in-flight` (+ provider args). Stream image + files open
   for writing + `carry_dirs`. B: carried files go to their real paths (B's differing copy kept as
   `NAME.seethis-bak-ID`), `prepare_restore`, then `rootops restore`: private mount ns, A's differing
   files bind-mounted from the store (overlay on the nearest existing dir where B has no such file),
   tmpfs over `hide` paths, private devpts if the tree has ptys, optional netns, `criu restore -d` in a
   `systemd-run --scope` unit `seethis-KIND-ID`. Then `post_restore`, `verify_restore`.
6. B ok -> A kills its stopped copy, drops CRIU's nft lock table, `post_send`. B not ok -> A thaws its
   intact stopped tree (unlocking the network first if it had TCP), and retries with a fresh dump, up
   to 3 freezes (`SEETHIS_ATTEMPTS`). If the stopped tree is gone, it restores locally from the image.

## Log, in order (dead ends included)

1. Contract first (target.py, providers.py), pushed 1691f07 within the first ~20 min.
2. Python 3.14 venv at repo root (`.venv`): stdlib zstd, `cryptography`. The spike venv is 3.13.
3. First move, counter archserver -> laptop: worked first try. freeze -> running 0.385 s.
4. **Reverse move failed**: `Can't dump ghost file /usr/lib/locale/locale-archive`. The restored
   process lived in a mount ns with A's libraries bind-mounted from the stage dir, and the stage dir had
   been deleted after restore, so the bind sources were unlinked = ghost files. Fix: B keeps staged
   files in a content-addressed store and binds from there. Side effect: repeat moves send nothing.
   This failure also exercised the rollback for real: dump failed on the laptop, counter thawed there.
5. Re-dumping a restored tree: read its files through `/proc/ROOT/root` and dump with
   `nsenter --mount=/proc/ROOT/ns/mnt` when its mount ns differs from ours. Counter and term both
   went A -> B -> A after that.
6. `SEETHIS_REMOTE='$HOME/...'` was shell-quoted and never expanded on B, so B ran the old ownbox
   seethis (exit 2 = usage). Now double-quoted.
7. Picker listed other agents' postgres, vite and adb as movable trees. Default list now shows trees
   only when near the caller (cwd under the caller's cwd, or same tty). A QUERY or `--all` searches all.
8. Session targets were refused ("own net namespace") - took session-9d's inspect patch (own netns is
   expected when meta has netns_path) and added unix sockets listed inside that netns.
9. e2e first run: every laptop -> archserver send failed, a harness bug (`VAR=x cd dir && cmd` sets
   VAR only for cd). The mover itself was fine.
10. Retry + verify hook + carry_dirs + `--skip-in-flight` from chrome-a0's Chrome findings (an fd in
    flight in a unix socket queue makes a given image unrestorable; a fresh dump fixes it).

## Measured

See the table at the end (filled from `tests/beam/e2e.py` runs).
11. Laptop went offline at ~04:24 mid e2e (term laptop -> archserver in flight). Cause unknown from
    archserver; manager-27 suspects GNOME idle suspend. Tests continued against games-a7's QEMU VM
    `seethis-vm` (own kernel and PIDs, host fs read-only via virtiofs, so staging never ships files there).
12. Terminal programs: a shell job restored with criu as session leader got SIGHUP when criu exited
    (restore "successful", program gone). The holder now leads the session and runs criu as its child.
    Then the holder's exec dropped the pty master: os.openpty fds are close-on-exec and the master landed
    on fd 3, skipping the dup2. Fixed with set_inheritable.
13. Rollback of a tree with TCP: thaw + nft unlock broke the connection (3 reconnects in 3 attempts);
    kill + local restore kept it (0). I first made restore the default for TCP trees; manager-27 pushed
    back and was right: restore bets the program on an image that just failed elsewhere, and if it fails
    locally too the program is lost, which breaks the "a failed move never loses anything" rule. A
    reconnect is recoverable. Default is thaw; meta["rollback"]="restore" is the opt-in. A trial restore
    into a throwaway namespace is not cheap (CRIU restores the original pids and can target a new pid ns
    only if the dump came from one), so it was not built.
14. A self-made pkill -f pattern matched my own shell's command line and killed it. Anchor on ^/usr/bin/...
15. PID collisions (games-a7: seethis-vm -> archserver refused on pids 638-1068, taken by daemons on a
    5-day-old box). Tried by hand first: a counter restored inside `unshare -p -f --mount-proc` while its
    original still held the pid ran on. session-9d measured the same for sessions and a second hop from
    inside. manager-27: always, not only on collision, so the path runs on every move. Now every restore
    (B, and A's local rollback restore) goes into a fresh pid ns whose init is a fork of rootops that
    reaps; the next dump is `nsenter --mount --pid [--net]` + `criu dump -t NS_PID`.
    Dead end on the way: chained nsenters (`nsenter --mount=X nsenter --pid=/proc/HOST/ns/pid`) fail,
    because inside the tree's mount ns /proc is the pid ns's own and has no HOST pid. One nsenter opens
    all ns files first. Also the ttyjob socket name used the host pid, which changes each hop; it now
    uses the pid the program sees itself as.
16. Subreaper shape (manager-27, from chrome-a0's crashpad finding): tests/beam/subreaper.py, a
    PR_SET_CHILD_SUBREAPER root with a double-forked grandchild. A->B, B->A, then a forced local-restore
    rollback, then A->B->A of that restored tree: grandchild's ppid stayed the root every time, no
    duplicate ticks. (Its out file is reopened each tick, so it is not carried; the gap in A's copy is
    the ticks written on B.) The crashpad ppid=593 case predates the pid ns restore; in the pid ns an
    orphan cannot reparent outside the tree's ns init.
17. VM caveat (games-a7): seethis-vm served stale files from the host checkouts ~03:55-04:12. Since
    then I rsync my worktree into the guest (~/seethis-dev/beam-core) and point SEETHIS_REMOTE there.
18. Retry carry_in bug (chrome-a0): attempts share the move id, so attempt 2 met attempt 1's
    .seethis-bak-ID. An existing backup now means B's original is safe; the copy at the path is ours.
19. Harness race: 1 full run in 3 failed with two counters matching; pkill -9 is async. Now waits.
20. A false pass: tcp-rollback (restore opt-in) "passed" while its dump had failed for another reason:
    criu's cuda plugin aborted when a child exited mid-dump, and rollback, seeing one pid gone, killed
    the rest before learning there was no image. The program survived only because criu had already
    resumed it. Fixes: rollback thaws whatever is left unless restore was asked AND the dump finished;
    criu runs with an empty plugin dir; the test requires the planned fault's error and an ok rollback.
    This was the rollback.how=null manager-27 asked me to chase.
21. Local restore + retry: the retry dumped the dead original (the restored tree has new host pids);
    and a locally restored tree was refused as "own pid ns" because the user cannot read the ns links
    of root-owned/non-dumpable processes. Walk NSpid in /proc/PID/status instead.
22. Split brain (session-9d): after B said ok, a dead link on "done" still sent A into rollback.
    Replaced by a two-phase handover (beam/handover.py): B keeps the restored copy stopped, A writes
    "commit" to disk before sending it, a link lost in between is settled by asking B over a new ssh,
    an unreachable B leaves A's copy frozen for `seethis resolve`. tests/beam/handover.py breaks the
    link at each step and counts copies: 11/11 with exactly one running copy and nothing left stopped
    (12th case, bounded wait, added after; runs in the next VM batch).
23. Clocks: games-a7 saw a game race after a move and inferred a monotonic jump (not measured, as they
    said themselves). CRIU 4.3.1 already restores into a fresh time ns with offsets: locally, offsets
    -4.93 s, max MONOTONIC/RAW/BOOTTIME step 0.101 s across a 3 s freeze. Cross-machine, measured
    by games-a7 (batch 1, seethis-vm -> archserver): restored trees land in a new time ns, cli-tree
    monotonic +6.0 s over wall 6.6 s, aliens session monotonic +3.5 s / SDL ticks +2.1 s over wall
    4.2 s. Settled: no time-ns code needed. The 40 -> 245 fps race is unexplained, not a clock jump.
24. The shared VM was rebooted under running tests three times; results from a run that died with
    ssh exit 255 are not mover results. VM runs are now batched by games-a7.

## Measured (tests/beam/e2e.py)

Laptop (LAN, direct TCP), before it went offline: counter A->B 0.30-0.72 s freeze->running, B->A
0.34-0.63 s; term 0.31-0.39 s / 0.69 s; ssh-tunnel counter 0.29 s; image 0.7 MB (counter), 1.25 MB
(term) on the wire; first-move pre-stage 5 libs, 2.5 MB wire, 0.5 s; later moves 0 (store hit).

seethis-vm (QEMU on archserver, data through ssh because the guest's TCP port is not reachable),
restores in a fresh pid ns, 2026-12-21 ~04:25, B code rsynced: 6/6 (+ tcp-rollback restore opt-in pass):

| scenario | A->B freeze->running | B->A | checks |
|---|---|---|---|
| ttyjob (shell job in a tmux pane) | 0.33 s | 0.22 s | input typed on B and back on A both reached it; lines contiguous; one token; B's holder gone |
| counter | 0.21 s | 0.29 s | lines contiguous, sum ok, one token, hosts A,B,A |
| term (half-typed line) | 0.19 s | 0.22 s | line finished on B and on A with env/cwd |
| rollback (fault on B) | - | - | thaw, same pid, running, no gap, nothing left on B |
| tcp-rollback, default thaw | - | - | thaw + nft unlock, program kept, 3 reconnects in 3 attempts |
| tcp-rollback, opt-in restore | - | - | kill + local restore in a pid ns, same pid as the program sees it, 0 reconnects |
| tunnel | 0.20 s | 0.26 s | as counter |

Dump 0.02-0.05 s, restore 0.02-0.06 s; image 0.7 MB (tree) / 1.26 MB (term) on the wire.
Earlier VM run (7/7, before the pid ns change) had the same shape: 0.18-0.48 s.
25. A restored Chrome session could not move a second time (chrome-a0): its crashpad handlers came
    back as children of the pid ns init, outside the session's tree, and the next inspect refused
    their unix socket. Reproduced without Chrome: a subreaper root whose child calls setsid, forks,
    and exits. My subreaper test (16) missed it because its middle process never called setsid.
    Cause: the task's session leader is dead, so CRIU restores it under a temporary helper that plays
    the leader and then exits. The task is orphaned before CRIU re-arms the root's
    PR_SET_CHILD_SUBREAPER, so the init adopts it. Without a pid ns, systemd did: the old crashpad
    ppid=593.
    Fix (rootops adopt_orphan_sessions, before every restore): crit rewrites pstree.img so that the
    topmost task of such a session leads it (sid = pgid = its pid, as if it had called setsid
    itself; manager-27's shape, instead of my first try of joining the root's session, which would
    have let a terminal's ^C reach the daemon). CRIU then calls setsid in the task itself. There is
    no helper and no orphan.
    Checked locally:
    - session shape: daemon ppid = root after the restore, and again after a second dump + restore;
      inspect shows no blockers;
    - terminal-job shape (the job is a subreaper with a setsid daemon, restored onto the holder's
      pty): ^C through the holder ended the job, and the daemon kept running.
26. Pid sweep (manager-27, after the same bug class hit twice): every remembered pid is now
    signalled through proc.signal_pids / proc.ours, which check the start time (pid reuse: `seethis
    resolve` may run hours later) and, on B, that the pid is under the move's own pid ns init.
    Sites: A's frozen copy (finish_on_a, a_apply kill/thaw), rollback (thaw, kill before a local
    restore), B's copy (_signal stop/continue, kill_copy: the init only if it is still a ns init
    with the recorded start). gc "in use", list/status output, tree.py, rootops's dump/restore use
    host /proc or NSpid already: no change.
    The sweep found the bigger bug: **rollback by thaw never released TCP**. CRIU 4.3 locks
    connections with per-connection iptables DROP rules (its default; not an nftables table
    CRIU-<pid>, the only thing unlock looked for). With --leave-stopped it also leaves every socket
    in TCP_REPAIR mode. A thawed program therefore could not send or receive, and that was the "3
    reconnects in 3 attempts" of item 13, which I wrongly read as a property of thaw. unlock now:
    - deletes the DROP rules of the tree's own connections (iptables and ip6tables, in its netns);
    - takes each of the tree's sockets out of repair mode through pidfd_getfd + TCP_REPAIR off,
      which is what criu does on restore.
    Measured locally (tests/beam/pidns_ids.py unlock): 0 echoes / 12 timeouts after a thaw before
    the fix, 13 echoes / 0 timeouts after. 84 stale CRIU rules from tonight's test dumps were
    deleted from archserver's iptables: only rules whose connection no longer existed in the host
    netns; backup in /tmp/claude-1000/bc-iptables-backup-0554.txt.
    tests/beam/pidns_ids.py (local, no VM): ttyjob, daemon (two hops), refuse, unlock: 4/4.
27. Memory protection keys (root cause found by chrome-a0 with gdb + strace: restored Chrome renderers
    died with SIGTRAP). CRIU restores each thread's PKRU register but not the per-mm pkey
    allocation. Checked 2026-12-21: 4.3.1 and upstream master both lack pkey_alloc; there is no
    issue or PR. So after a restore, pkey_mprotect(..., key) returns EINVAL, and V8 CHECKs it. This
    hits anything with V8 (Chrome, Node, Electron, VS Code) on a CPU with PKU (this Ryzen 5600, most
    recent laptops).
    Fix in rootops:
    - after the dump, with the tree still stopped, ptrace injects pkey_alloc until ENOSPC into
      each process's main thread, then pkey_free of what it got. Whatever was never handed out is
      the allocated set, recorded in img/pkeys.json;
    - restore always leaves the tree stopped when keys are recorded, injects pkey_alloc until
      exactly that set is owned (freeing extra keys), and only then resumes a live restore;
    - if a key cannot be given back, B fails the restore and A thaws its original.
    The injection saves and restores the registers exactly, runs the `syscall` instruction found
    in the vdso, and leaves a stopped task stopped.
    Measured with a V8-shaped test program (alloc 1 key, pkey_mprotect every 0.2-0.3 s): plain criu
    dump+restore = EINVAL on every call; the fixed path = 0 EINVAL over two moves via the ssh shim.
    tests/beam/pidns_ids.py pkeys: 1 key recorded, 1 restored, 0 EINVAL.
    inspect warns when smaps shows a key in use. That is informational only: V8 allocates its key
    without using it at first, and the dump finds that key anyway.

## 28. After the commit, and what a failed rollback leaves (2026-12-21, batches 5-9)

- Batch 5 "send failed" on Chrome sessions: the moves had worked. Two real gaps were behind it:
  - an exception on A after B's commit ack sent B an abort and reported failure;
  - cmd_send caught only three exception types, so any other one printed no JSON.
  Now nothing after the commit can fail a move: it becomes a warning, and A's copy is still retired. --json stdout is one object (fd 1 is pointed at stderr during the move). (477c26e, bf296a8)
- KeyError 'unlock' after every committed TCP move (batch 7). send_criu hand-built its own record, which lacked keys rec_for() had gained, so A's cleanup stopped half-way and left session plumbing behind. The record now comes from rec_for(). Kill, unlock and post_send each run independently. Lesson: no test committed a TCP move; all the TCP cases rolled back. (38e074d; handover tcp* cases, 19/19 cross-machine in batch 9)
- gc sweeps session plumbing. Liveness means a process in the netns, never meta.pid: after a local rollback the pid is stale, and 80c4a3 was a live Chrome. (0b778d9)
- A session's rollback-by-restore lost the program. A killed the tree, then ran criu in the host mount ns, without the /tmp bind ("bad mode 041777"). Fix: providers answer restore_mounts. (825e73f)
- A failed rollback deleted the image, the only copy left. Now the image is kept, plus seethis restore-kept. (fb2afea)
- "Unable to detach from PID": two handover.py runs at once (a VM batch and my unshimmed run) shared one work dir and kill pattern. A harness collision, not a seethis bug; the work dir is now per run.
- Mistake of mine: I ran handover.py without the shim and hit seethis-vm during games-a7's batch. Rule: the VM only through games-a7's runner; shim runs set E2E_B=fakehost.
- Batches 11-12, run on two machines (2026-12-21, main 736a105 / a1789fb): everything passed.
  - handover: 20/20.
  - Session rollback by restore, both directions: the game came back with a live meta pid.
  - latefiles moving out of the VM: 7 late files carried, the program kept counting.
  - Chrome session moving out of the VM: 3/3 with protection keys on; batch 10's model.tflite failure did not recur.
  - session-9d's tmpfile_move A->B->A: the /tmp files were inside the session on B, and nothing landed in B's host /tmp (b3c7326).

## 29. Speed: game session moves 0.8-1.1 s (04:16) -> 2.6-5.1 s (batches 9-12)

- Logs (existing fields) put the game gap on B between receiving the image and replying "restored", outside criu: ~3.2 s with the VM as B, ~1.1 s with archserver.
  - Chrome also pays 2.1-2.2 s in the commit round trip: B runs post_commit (the app's tab check) before replying "committed".
- 8b13c7b:
  - added per-phase timers (phases_a, remote.phases_b);
  - replaced `crit decode` of pstree.img on every restore (0.235 s on archserver) with a 40-line reader (0.08 ms, matches crit);
  - shim counter: freeze->running 0.418 -> 0.342 s.
- Measured and not the cause:
  - pkey probe (6 ms / 4 procs, 24 ms / 22 procs);
  - session prepare_restore (0.10 s);
  - one sudo session.py call (0.06 s).
- OPEN:
  - one VM batch with the timers (aliens a2v/v2a x3), to place the rest of the game gap;
  - for Chrome: split post_commit into a fast part before the ack and the app check after it (session-9d, chrome-a0; waiting on manager-27's go).

## State at the 08:02Z poweroff, 2026-12-21

- Everything is pushed on beam-core.
- Open items, mine:
  - the speed work above;
  - the laptop round (laptop unreachable all night);
  - CLOCK_MONOTONIC_RAW jumps across machines (+1.5/-1.3 s), waiting on manager-27's decision whether RAW becomes informational.

## 30. Laptop round, both directions (2026-12-21 11:20-11:50 CET, main ac4df86 on all three)

- How it ran: tests/beam/laptop-round.sh on archserver (B=arch), then the same script on the laptop
  (B=archserver), under the shared /tmp/seethis-laptop-round.lock. No VM.
- Results, both directions: ttyjob, counter, term, rollback, tunnel and tcp-rollback PASS;
  handover.py 20/20. Every case added 0 CRIU lock rules.
- Stopped times:

  | Direction | A->B | B->A | picker |
  |---|---|---|---|
  | archserver -> laptop | 0.32-0.36 s | 0.30-0.44 s | 0.31-0.33 s |
  | laptop -> archserver | 0.30-0.50 s | 0.31-0.36 s | 0.41 s |

- Dead end: picker_pty failed from archserver only. With a single candidate, `seethis send` asks
  [Y/n] instead of opening fzf. The test typed its filter there and the move was cancelled. On the
  laptop other targets existed, so fzf opened. Fixed in the test (268befb): a decoy sleep in the
  test's dir keeps the picker open. 2/2 PASS to the laptop after the fix.
- clock: MONOTONIC and BOOTTIME have no step. MONOTONIC_RAW steps by about the uptime difference:
  +2.47/-2.27 s from archserver, -2.13/+2.49 s from the laptop. My first explanation ("time
  namespaces do not cover RAW") was wrong. session-9d measured that `unshare --time --monotonic 1000`
  shifts both clocks. The real cause is that CRIU computes the one offset from MONOTONIC, which NTP
  slews, while RAW is not slewed. MONOTONIC-RAW is +1.592 s on archserver and -0.803 s on the laptop,
  2.395 s apart, which matches the step. The step grows with NTP correction. Making RAW continuous
  would make MONOTONIC step instead.
- Decision (manager-27, option 2): e2e.py clock now reports RAW as a KNOWN LIMITATION line with
  the measured step. It still fails if MONOTONIC or BOOTTIME step. Re-run to the laptop: PASS,
  with RAW +2.494/-2.287 s reported.
- Logs: /mnt/offload/bc-logs/laptop/
