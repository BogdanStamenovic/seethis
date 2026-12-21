# seethis e2e results

Run 2026-12-21 06:05 CET, branch beam-games at 4c432a6, `tests/e2e/run.py --cases cli-tree,term,game-aliens,game-bsu,game-nethack,rollback-restore-cli-tree,rollback-restore-game-aliens,rollback-transfer-game-aliens --dirs a2v,v2a,a2v2a`.
Each row is a fresh instance moved once with the real `seethis send HOST --pick ID --yes`; checks are by program (see run.py).

- seethis-vm is a virtme-ng guest on archserver (tests/e2e/vm.sh): own kernel instance and PID space, private /run and /dev/shm, but it sees the host's files, so every library is identical and the pre-staging of differing files ("pre-staged" column) is NOT exercised. Its pids are NOT offset (VM_PID_OFFSET unset): a fresh guest's low pids are taken on archserver, so the VM -> archserver rows exercise restore into a fresh pid ns. Data goes through the ssh tunnel (slirp), not direct TCP.

**Update, batches 15-16 (06:50-07:00Z, main 60d3fec; batch 16 from chrome-a0's and session-9d's worktrees):**
- chrome-session-local a2v, v2a PASS, with the post-commit hook split and the late check ("3 ok, repaired []").
- game-aliens a2v, v2a, x2 each: 4/4 PASS; freeze -> running 0.93-1.09 s (manager-27's read of the send logs).
- session-9d first_five.sh (the README walkthrough: doctor, run, sessions, list, send to the VM, send back,
  stop): PASS in batch 16, back move freeze -> running 0.949 s. Output /mnt/offload/bg-e2e-logs/first-five-0800.txt.
- core handover 20/20.
- chrome-carry v2a: FAILED in batch 16 because the carry TEST's own Xvnc segfaulted in the guest (a test-rig
  problem, not seethis); PASS in batch 17 (07:02Z) with chrome-a0 c53d433, which starts it like session.py's.

**Open observation, batch 15 (07:51, main 60d3fec):** aliens moved VM -> archserver showed fps 40 -> 23 and
16 -> 13 in the 1.5 s right after arrival, while archserver -> VM held 40 (cap). Not the new post-commit late
hook: for these moves its log says it ran 0.0 s. Not a speed-up, so not the clock bug the check guards
against. Load average on archserver was ~3 on 12 threads with the VM running. Not yet told apart: an arrival
transient vs a busy box. run.py now also samples fps ~5 s after arrival with the load average (detail only).

**Update, batches 9-13 (06:42-07:12, main up to a1789fb), all on the VM rig, 0 RIG failures.** The table below
is still batch 3's; a full rerun on current main (batch 14, `tests/e2e/vm-batch-14.txt`) is written but not run
(no VM memory before the 08:02Z poweroff). Rows since, all PASS unless said:
- game-aliens, game-bsu, chrome-session-local: a2v and v2a (batch 11), each also checking that after `seethis
  stop` gc lists nothing on either side (session-9d 6d5c19a; batch 9 had left a stopped session half-alive).
- rollback-restore-game-aliens and rollback-restore-game-aliens-by-restore (SEETHIS_ROLLBACK=restore): a2v and
  v2a; the game runs again on A with score and input, meta.json names a live pid, nothing on B.
- chrome-session-local v2a three times with stock Chrome (PKU on): 3/3 (batch 12; batch 10 had one restore
  failure on a lazily downloaded model.tflite, fixed by core 75d77f5 carrying files opened after the plan).
- core latefiles v2a: 7 late files carried, program counting on archserver; session-9d tmpfile_move A->B->A:
  6 held /tmp files readable on both sides (core b3c7326); core handover 20/20.
- OPEN: chrome-carry v2a FAILS (batches 10, 13): the carry test's Chrome A in the guest had no X server.
  chrome-a0 2bce45d starts its own Xvnc for it; not yet run on the rig.
Logs: /mnt/offload/bg-e2e-logs/batch-1221-0642 ... batch-1221-0710.

**Update, batch 5 (06:20, main with beam-core b729fc0 and beam-session 0ad8bad):** the three game-aliens rows
below that FAILED on input now PASS in all three directions (archserver -> seethis-vm, back, and the round
trip), plus both rollback-restore-game-aliens rows; the cause was `seethis exec` reporting a pid from the
session's pid namespace (fixed in 0ad8bad). That run's table: /mnt/offload/bg-e2e-logs/RESULTS-batch5-aliens.md.

| case | direction | result | freeze -> running (s) | dump (s) | transfer (s) | pre-staged (MB wire) | image (MB raw / wire) | send wall (s) | detail |
|---|---|---|---|---|---|---|---|---|---|
| cli-tree | archserver -> seethis-vm | PASS | 0.6 | 0.017 | 0.037 | 0.0 | 7.2 / 1.5 | 6.03 | n 21->158->174 on seethis-vm, monotonic +6.9 s / wall 7.0 s, timens time:[4026531834]->time:[4026532296] |
| cli-tree | seethis-vm -> archserver | PASS | 0.487 | 0.048 | 0.04 | 0.0 | 7.2 / 1.5 | 1.17 | n 25->50->61 on archserver, monotonic +1.3 s / wall 2.0 s, timens time:[4026531834]->time:[4026535104] |
| cli-tree | archserver -> seethis-vm -> archserver | PASS | 0.48 | 0.051 | 0.041 | 0.0 | 7.3 / 1.5 | 1.11 | hop 1 (0.589 s): n 21->152->167 on seethis-vm, monotonic +6.6 s / wall 6.7 s, timens time:[4026531834]->time:[4026532296] // hop 2: n 173->201->212 on archserver, monotonic +1.4 s / wall 2.2 s, timens time:[4026532296]->time:[4026535104] |
| term | archserver -> seethis-vm | PASS | 0.606 | 0.017 | 0.036 | 0.0 | 6.7 / 1.2 | 5.91 | partial line replayed and finished: V, x, cwd kept, ran on seethis-vm |
| term | seethis-vm -> archserver | PASS | 0.473 | 0.044 | 0.038 | 0.0 | 6.7 / 1.2 | 1.11 | partial line replayed and finished: V, x, cwd kept, ran on archserver |
| term | archserver -> seethis-vm -> archserver | PASS | 0.487 | 0.049 | 0.038 | 0.0 | 7.2 / 1.3 | 1.13 | hop 1 (0.616 s): partial line replayed and finished: V, x, cwd kept, ran on seethis-vm // hop 2: partial line replayed and finished: V, x, cwd kept, ran on archserver |
| game-aliens | archserver -> seethis-vm | FAIL | 1.408 | 0.109 | 0.274 | 0.0 | 103.6 / 11.2 | 7.23 | score 1->1, frames 317->554->2153, Right/Left key: player_x 275->275, fps 40->40, mono +7.4 s / ticks +8.8 s over wall 8.0 s, timens time:[4026531834]->time:[4026532352]; FAILED: input works after move (Right moves the player right) |
| game-aliens | seethis-vm -> archserver | FAIL | 1.33 | 0.2 | 0.378 | 0.0 | 112.9 / 13.5 | 2.49 | score 1->1, frames 339->412->1975, Right/Left key: player_x None->275, fps 40->24, mono +2.1 s / ticks +0.7 s over wall 3.3 s, timens time:[4026531834]->time:[4026535395]; FAILED: input works after move (Right moves the player right) |
| game-aliens | archserver -> seethis-vm -> archserver | FAIL | 1.458 | 0.236 | 0.501 | 0.0 | 170.4 / 13.6 | 2.63 | hop 1 (1.551 s): score 1->2, frames 318->552->2120, Right/Left key: player_x 275->275, fps 40->40, mono +7.3 s / ticks +8.7 s over wall 8.0 s, timens time:[4026531834]->time:[4026532352]; FAILED: input works after move (Right moves the player right) // hop 2: score 8->9, frames 2653->2696->4261, Right/Left key: player_x None->275, fps 40->38, mono +2.4 s / ticks +1.0 s over wall 3.7 s, timens time:[4026532352]->time:[4026535327]; FAILED: input works after move (Right moves the player right) |
| game-bsu | archserver -> seethis-vm | PASS | 1.5 | 0.085 | 0.229 | 0.0 | 79.5 / 10.4 | 7.69 | frame diff pre/post 0.0036 (noise 0.0035), after play 0.0358 |
| game-bsu | seethis-vm -> archserver | PASS | 1.337 | 0.225 | 0.326 | 0.0 | 94.5 / 12.5 | 3.03 | frame diff pre/post 0.0036 (noise 0.0032), after play 0.0295 |
| game-bsu | archserver -> seethis-vm -> archserver | PASS | 1.449 | 0.217 | 0.434 | 0.0 | 151.1 / 10.5 | 3.09 | hop 1 (1.351 s): frame diff pre/post 0.0028 (noise 0.0036), after play 0.0378 // hop 2: frame diff pre/post 0.0049 (noise 0.0029), after play 0.0333 |
| game-nethack | archserver -> seethis-vm | PASS | 1.557 | 0.033 | 0.093 | 0.5 | 14.3 / 2.6 | 7.3 | turn 6->6->16 |
| game-nethack | seethis-vm -> archserver | PASS | 0.77 | 0.074 | 0.066 | 0.0 | 14.3 / 2.6 | 1.76 | turn 14->14->24 |
| game-nethack | archserver -> seethis-vm -> archserver | PASS | 0.691 | 0.072 | 0.075 | 0.0 | 14.5 / 2.6 | 1.72 | hop 1 (1.156 s): turn 3->3->13 // hop 2: turn 23->23->33 |
| rollback-restore-cli-tree | archserver -> seethis-vm | PASS | - | 0.015 | 0.039 | 0.0 | 7.2 / 1.5 | 5.63 | send failed as injected (restore on B failed: RuntimeError: SEETHIS_FAULT=restore: failing the restore on); back on archserver: n 21->164->175 on archserver, monotonic +7.2 s / wall 7.2 s, timens time:[4026531834]->time:[4026531834]; nothing left on seethis-vm |
| rollback-restore-cli-tree | seethis-vm -> archserver | PASS | - | 0.072 | 0.049 | 0.0 | 7.2 / 1.5 | 1.23 | send failed as injected (restore on B failed: RuntimeError: SEETHIS_FAULT=restore: failing the restore on); back on seethis-vm: n 25->62->78 on seethis-vm, monotonic +1.9 s / wall 1.9 s, timens time:[4026531834]->time:[4026531834]; nothing left on archserver |
| rollback-restore-game-aliens | archserver -> seethis-vm | PASS | - | 0.163 | 0.818 | 0.0 | 104.3 / 11.8 | 8.17 | send failed as injected (restore on B failed: RuntimeError: SEETHIS_FAULT=restore: failing the restore on); back on archserver: score 0->1, frames 311->601->728, Right/Left key: player_x 275->435, fps 24->38, mono +9.5 s / ticks +9.5 s over wall 9.5 s, timens time:[4026531834]->time:[4026531834]; nothing left on seethis-vm |
| rollback-restore-game-aliens | seethis-vm -> archserver | PASS | - | 0.244 | 0.428 | 0.0 | 111.6 / 13.1 | 2.09 | send failed as injected (restore on B failed: RuntimeError: SEETHIS_FAULT=restore: failing the restore on); back on seethis-vm: score 1->1, frames 396->481->587, Right/Left key: player_x 275->435, fps 39->15, mono +2.8 s / ticks +2.8 s over wall 2.8 s, timens time:[4026531834]->time:[4026531834]; nothing left on archserver |
| rollback-transfer-game-aliens | archserver -> seethis-vm | PASS | - | 0.102 | - | 0.0 | - / - | 6.39 | send failed as injected (SEETHIS_FAULT=transfer: dropped the link mid-image on purpose (test)); back on archserver: score 1->2, frames 297->548->643, Right/Left key: player_x 275->435, fps 21->40, mono +7.6 s / ticks +7.6 s over wall 7.6 s, timens time:[4026531834]->time:[4026531834]; nothing left on seethis-vm |
| rollback-transfer-game-aliens | seethis-vm -> archserver | PASS | - | 0.239 | - | 0.0 | - / - | 1.52 | send failed as injected (SEETHIS_FAULT=transfer: dropped the link mid-image on purpose (test)); back on seethis-vm: score 1->1, frames 338->386->543, Right/Left key: player_x 275->435, fps 40->36, mono +2.4 s / ticks +2.4 s over wall 2.4 s, timens time:[4026531834]->time:[4026531834]; nothing left on archserver |
