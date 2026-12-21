# seethis e2e results

Run 2026-12-21 06:05 CET, branch beam-games at 4c432a6, `tests/e2e/run.py --cases cli-tree,term,game-aliens,game-bsu,game-nethack,rollback-restore-cli-tree,rollback-restore-game-aliens,rollback-transfer-game-aliens --dirs a2v,v2a,a2v2a`.
Each row is a fresh instance moved once with the real `seethis send HOST --pick ID --yes`; checks are by program (see run.py).

- seethis-vm is a virtme-ng guest on archserver (tests/e2e/vm.sh): own kernel instance and PID space, private /run and /dev/shm, but it sees the host's files, so every library is identical and the pre-staging of differing files ("pre-staged" column) is NOT exercised. Its pids are NOT offset (VM_PID_OFFSET unset): a fresh guest's low pids are taken on archserver, so the VM -> archserver rows exercise restore into a fresh pid ns. Data goes through the ssh tunnel (slirp), not direct TCP.

**Smoke on final main 7b92305 (2026-12-21 10:45-11:05Z, laptop lock): 5/5 PASS.** game-aliens l2a 1.88 s,
game-bsu l2a 2.23 s, rollback-restore-game-aliens l2a PASS (back on the laptop, meta pid live), cli-tree a2l2a
0.55 s, chrome-carry a2l2a PASS (7.10 s). chrome-carry first failed twice in setup, before any move:
`SyntaxError: Identifier 'n' has already been declared`. The cause was the environment, not seethis: the shared
test site at 192.168.1.139:47301 was down, so Chrome showed its own error page and the form script's
top-level `const n` clashed with that page's globals. It passed against a site started for the run on port 47410
(E2E_CHROME_SITE). The misleading message is worth a probe of the site before the case starts.

**Laptop round (2026-12-21 10:07-10:36Z, main ac4df86; archserver <-> laptop `arch`, real network, different
Mesa (26.2.7 vs 26.3.1) and kernels, so pre-staging IS exercised): first pass 25 PASS / 6 FAIL, all 6 PASS on
a rerun with two fixes that are not on beam-games but committed by their owners.**
Rows marked "(rerun)" are from the rerun (`--cases` the six failures plus their other directions, 15/15 PASS).

- **5 FAIL, one cause, a real bug: every GUI game sent FROM the laptop failed at dump**:
  `criu/files-ext.c:98: Can't dump file 7 of that type [20660] (chr 10:258)`. chr 10:258 is `/dev/udmabuf`.
  On the laptop logind gives the seat user an ACL on it (local login); on archserver there is none. Mesa 26
  llvmpipe opens `/dev/udmabuf` whenever it may and keeps the fd, which CRIU cannot dump. Terminal and
  Chrome sessions from the laptop passed (no llvmpipe fd). Fix: bind /dev/null over /dev/udmabuf in the
  session's mount namespace and in mount_spec for B's restore, as for /dev/nvidia*. session.py is
  beam-session's, so session-9d commits it; the rerun used my uncommitted copy of that patch.
  Limit: B needs a /dev/udmabuf node to bind over (both machines here have one).
- **1 FAIL, a test bug:** chrome-carry archserver -> laptop -> archserver: hop 2 picked `chrome-carry:PID`
  again, but on B the carried Chrome runs in a session, so the guard refused. Fix: ChromeCarry.repick
  (chrome_carry_ctl.py find, then `session:SID`), committed by chrome-a0 on beam-chrome.
- **The aliens fps dip after arrival is mostly a transient**, answering batch 15's open observation: the new
  +5 s sample is back at 36-40 fps in most rows where the first sample after arrival was 12-23
  (for example laptop -> archserver 40 -> 12, +5 s: 40). Rows that also come back on the source after a
  rollback show the same pattern. Not all of it fits a transient: four rows are still low at +5 s (15, 21, 22,
  23) at load 0.9-1.4, and archserver -> laptop dropped only at +5 s (36 -> 15). Detail only, not a check.
- Laptop gc lists a foreign netns `bs-2d8577` (session-9d's tag), left untouched.

| case | direction | result | freeze -> running (s) | dump (s) | transfer (s) | pre-staged (MB wire) | image (MB raw / wire) | send wall (s) | detail |
|---|---|---|---|---|---|---|---|---|---|
| cli-tree | archserver -> laptop | PASS | 0.413 | 0.015 | 0.132 | 0.0 | 7.2 / 1.5 | 2.07 | n 21->84->99 on bogdan, monotonic +3.2 s / wall 4.3 s, timens time:[4026531834]->time:[4026533004] |
| cli-tree | laptop -> archserver | PASS | 0.457 | 0.021 | 0.179 | 0.0 | 7.2 / 1.5 | 1.45 | n 24->61->72 on archserver, monotonic +1.9 s / wall 1.5 s, timens time:[4026531834]->time:[4026532934] |
| cli-tree | archserver -> laptop -> archserver | PASS | 0.444 | 0.027 | 0.193 | 0.0 | 7.2 / 1.5 | 1.45 | hop 1 (0.4 s): n 21->85->99 on bogdan, monotonic +3.2 s / wall 4.2 s, timens time:[4026531834]->time:[4026533005] // hop 2: n 105->146->157 on archserver, monotonic +2.1 s / wall 1.6 s, timens time:[4026533005]->time:[4026532934] |
| term | archserver -> laptop | PASS | 0.377 | 0.018 | 0.11 | 0.0 | 6.7 / 1.3 | 2.12 | partial line replayed and finished: V, x, cwd kept, ran on bogdan |
| term | laptop -> archserver | PASS | 0.49 | 0.028 | 0.191 | 0.0 | 6.7 / 1.2 | 1.5 | partial line replayed and finished: V, x, cwd kept, ran on archserver |
| term | archserver -> laptop -> archserver | PASS | 0.45 | 0.028 | 0.194 | 0.0 | 6.7 / 1.3 | 1.49 | hop 1 (0.401 s): partial line replayed and finished: V, x, cwd kept, ran on bogdan // hop 2: partial line replayed and finished: V, x, cwd kept, ran on archserver |
| game-aliens | archserver -> laptop | PASS | 2.501 | 0.094 | 1.644 | 0.0 | 97.2 / 10.7 | 4.62 | (rerun) score 0->1, frames 300->445->567, Right/Left key: player_x 275->435, fps 40->36 (+5 s: 15, load 1.28), mono +5.0 s / ticks +7.3 s over wall 7.8 s, timens time:[4026531834]->time:[4026533422]; left on A: helpers 0, netns 0, dirs 0; gc sessions: archserver clean, laptop foreign {"removed": [], "unknown_netns": ["bs-2d8577"], "stale_pid": []} |
| game-aliens | laptop -> archserver | PASS | 1.663 | 0.139 | 0.855 | 0.0 | 104.7 / 12.7 | 3.7 | (rerun) score 1->1, frames 321->477->527, Right/Left key: player_x 275->435, fps 40->12 (+5 s: 40, load 0.87), mono +4.2 s / ticks +1.8 s over wall 4.7 s, timens time:[4026531834]->time:[4026533116]; left on A: helpers 0, netns 0, dirs 0; gc sessions: laptop foreign {"removed": [], "unknown_netns": ["bs-2d8577"], "stale_pid": []}, archserver clean |
| game-aliens | archserver -> laptop -> archserver | PASS | 2.653 | 0.181 | 1.881 | 0.0 | 167.5 / 12.7 | 4.65 | (rerun) hop 1 (4.08 s): score 1->2, frames 300->468->593, Right/Left key: player_x 275->435, fps 40->36 (+5 s: 40, load 1.07), mono +5.5 s / ticks +7.9 s over wall 9.9 s, timens time:[4026531834]->time:[4026533422] // hop 2: score 3->3, frames 920->1065->1149, Right/Left key: player_x 275->385, fps 21->40 (+5 s: 40, load 1.54), mono +4.2 s / ticks +1.8 s over wall 5.6 s, timens time:[4026533422]->time:[4026533116] |
| game-bsu | archserver -> laptop | PASS | 1.324 | 0.079 | 0.467 | 0.0 | 79.4 / 10.4 | 3.45 | (rerun) frame diff pre/post 0.0021 (noise 0.0025), after play 0.0245; left on A: helpers 0, netns 0, dirs 0; gc sessions: archserver clean, laptop foreign {"removed": [], "unknown_netns": ["bs-2d8577"], "stale_pid": []} |
| game-bsu | laptop -> archserver | PASS | 2.919 | 0.141 | 2.065 | 0.0 | 90.2 / 12.4 | 5.19 | (rerun) frame diff pre/post 0.0031 (noise 0.0029), after play 0.0214; left on A: helpers 0, netns 0, dirs 0; gc sessions: laptop foreign {"removed": [], "unknown_netns": ["bs-2d8577"], "stale_pid": []}, archserver clean |
| game-bsu | archserver -> laptop -> archserver | PASS | 2.497 | 0.136 | 1.827 | 0.0 | 152.8 / 10.9 | 4.69 | (rerun) hop 1 (2.958 s): frame diff pre/post 0.0031 (noise 0.0024), after play 0.0235 // hop 2: frame diff pre/post 0.0041 (noise 0.0030), after play 0.0221 |
| game-nethack | archserver -> laptop | PASS | 0.766 | 0.026 | 0.187 | 1.1 | 14.8 / 2.7 | 2.7 | turn 11->11->21; left on A: helpers 0, netns 0, dirs 0; gc sessions: archserver clean, laptop foreign {"removed": [], "unknown_netns": ["bs-2d8577"], "stale_pid": []} |
| game-nethack | laptop -> archserver | PASS | 0.892 | 0.037 | 0.366 | 0.7 | 14.8 / 2.7 | 2.33 | turn 12->12->22; left on A: helpers 0, netns 0, dirs 0; gc sessions: laptop foreign {"removed": [], "unknown_netns": ["bs-2d8577"], "stale_pid": []}, archserver clean |
| game-nethack | archserver -> laptop -> archserver | PASS | 0.835 | 0.04 | 0.353 | 0.0 | 15.1 / 2.7 | 2.25 | hop 1 (1.028 s): turn 12->12->22 // hop 2: turn 23->23->24 |
| rollback-restore-cli-tree | archserver -> laptop | PASS | - | 0.016 | 0.106 | 0.0 | 7.2 / 1.5 | 1.89 | send failed as injected (restore on B failed: RuntimeError: SEETHIS_FAULT=restore: failing the restore on); back on archserver: n 21->83->94 on archserver, monotonic +3.2 s / wall 3.2 s, timens time:[4026531834]->time:[4026531834]; nothing left on laptop |
| rollback-restore-cli-tree | laptop -> archserver | PASS | - | 0.018 | 0.257 | 0.0 | 7.2 / 1.5 | 1.33 | send failed as injected (restore on B failed: RuntimeError: SEETHIS_FAULT=restore: failing the restore on); back on laptop: n 24->63->78 on bogdan, monotonic +2.2 s / wall 2.2 s, timens time:[4026531834]->time:[4026531834]; nothing left on archserver |
| rollback-restore-game-aliens | archserver -> laptop | PASS | - | 0.11 | 2.137 | 0.0 | 97.1 / 10.9 | 4.62 | (rerun) send failed as injected (restore on B failed: RuntimeError: SEETHIS_FAULT=restore: failing the restore on); back on archserver: score 1->1, frames 310->447->550, Right/Left key: player_x 435->275, fps 38->20 (+5 s: 40, load 5.43), mono +5.8 s / ticks +5.8 s over wall 5.8 s, timens time:[4026531834]->time:[4026531834]; meta pid 2176849 live; nothing left on laptop |
| rollback-restore-game-aliens | laptop -> archserver | PASS | - | 0.126 | 2.117 | 0.0 | 105.4 / 12.8 | 4.01 | (rerun) send failed as injected (restore on B failed: RuntimeError: SEETHIS_FAULT=restore: failing the restore on); back on laptop: score 1->1, frames 324->427->513, Right/Left key: player_x 275->435, fps 40->15 (+5 s: 21, load 0.91), mono +4.9 s / ticks +4.9 s over wall 4.9 s, timens time:[4026531834]->time:[4026531834]; meta pid 3355539 live; nothing left on archserver |
| rollback-transfer-game-aliens | archserver -> laptop | PASS | - | 0.094 | - | 0.0 | - / - | 1.92 | (rerun) send failed as injected (SEETHIS_FAULT=transfer: dropped the link mid-image on purpose (test)); back on archserver: score 0->0, frames 299->406->456, Right/Left key: player_x 275->435, fps 40->13 (+5 s: 40, load 3.51), mono +2.8 s / ticks +2.8 s over wall 2.8 s, timens time:[4026531834]->time:[4026531834]; meta pid 3209518 live; nothing left on laptop |
| rollback-transfer-game-aliens | laptop -> archserver | PASS | - | 0.147 | - | 0.0 | - / - | 1.96 | (rerun) send failed as injected (SEETHIS_FAULT=transfer: dropped the link mid-image on purpose (test)); back on laptop: score 1->1, frames 322->428->538, Right/Left key: player_x 275->435, fps 40->23 (+5 s: 23, load 1.09), mono +2.9 s / ticks +2.9 s over wall 2.9 s, timens time:[4026531834]->time:[4026531834]; meta pid 2730657 live; nothing left on archserver |
| rollback-restore-game-aliens-by-restore | archserver -> laptop | PASS | - | 0.096 | 0.922 | 0.0 | 99.5 / 10.8 | 3.08 | (rerun) send failed as injected (restore on B failed: RuntimeError: SEETHIS_FAULT=restore: failing the restore on); back on archserver: score 1->1, frames 301->415->503, Right/Left key: player_x 435->275, fps 40->18 (+5 s: 38, load 2.36), mono +3.0 s / ticks +3.0 s over wall 4.1 s, timens time:[4026531834]->time:[4026533116]; meta pid 2370743 live; nothing left on laptop |
| rollback-restore-game-aliens-by-restore | laptop -> archserver | PASS | - | 0.141 | 1.023 | 0.0 | 110.2 / 13.3 | 3.16 | (rerun) send failed as injected (restore on B failed: RuntimeError: SEETHIS_FAULT=restore: failing the restore on); back on laptop: score 0->0, frames 280->386->489, Right/Left key: player_x 275->435, fps 40->22 (+5 s: 40, load 0.96), mono +2.9 s / ticks +2.9 s over wall 4.1 s, timens time:[4026531834]->time:[4026533501]; meta pid 2760780 live; nothing left on archserver |
| chrome-session | archserver -> laptop | PASS | 11.828 | 0.832 | 8.282 | 0.0 | 1024.4 / 236.0 | 15.23 | video:ok 3.08->10.74->13.2 / watch?v=aqz-KE-bpKQ:ok 4.56->12.2->14.67 / form:ok / page/2:ok / cookies:ok / late check: 4 ok, repaired []; left on A: helpers 0, netns 0, dirs 0; gc sessions: archserver clean, laptop foreign {"removed": [], "unknown_netns": ["bs-2d8577"], "stale_pid": []} |
| chrome-session | laptop -> archserver | PASS | 12.283 | 1.104 | 9.136 | 0.2 | 1000.2 / 190.1 | 15.33 | video:ok 3.33->9.69->11.85 / watch?v=aqz-KE-bpKQ:ok 5.21->11.6->13.76 / form:ok / page/2:ok / cookies:ok / late check: 4 ok, repaired []; left on A: helpers 0, netns 0, dirs 0; gc sessions: laptop foreign {"removed": [], "unknown_netns": ["bs-2d8577"], "stale_pid": []}, archserver clean |
| chrome-session | archserver -> laptop -> archserver | PASS | 11.403 | 1.007 | 8.962 | 0.0 | 1023.5 / 177.3 | 15.04 | hop 1 (10.377 s): video:ok 2.95->10.41->12.91 / watch?v=aqz-KE-bpKQ:ok 4.28->11.76->14.26 / form:ok / page/2:ok / cookies:ok / late check: 4 ok, repaired [] // hop 2: video:ok 13.42->20.21->22.36 / watch?v=aqz-KE-bpKQ:ok 14.77->21.56->23.7 / form:ok / page/2:ok / cookies:ok / late check: 4 ok, repaired [] |
| chrome-session-local | archserver -> laptop | PASS | 5.625 | 0.553 | 2.757 | 0.0 | 512.4 / 74.1 | 8.68 | video:ok 3.04->10.32->12.88 / form:ok / page/2:ok / cookies:ok / late check: 3 ok, repaired []; left on A: helpers 0, netns 0, dirs 0; gc sessions: archserver clean, laptop foreign {"removed": [], "unknown_netns": ["bs-2d8577"], "stale_pid": []} |
| chrome-session-local | laptop -> archserver | PASS | 13.841 | 0.796 | 11.344 | 0.0 | 573.7 / 78.1 | 17.14 | video:ok 3.05->9.62->11.76 / form:ok / page/2:ok / cookies:ok / late check: 3 ok, repaired []; left on A: helpers 0, netns 0, dirs 0; gc sessions: laptop foreign {"removed": [], "unknown_netns": ["bs-2d8577"], "stale_pid": []}, archserver clean |
| chrome-session-local | archserver -> laptop -> archserver | PASS | 6.006 | 0.764 | 4.132 | 0.0 | 537.5 / 78.7 | 9.64 | hop 1 (5.678 s): video:ok 2.97->9.83->12.29 / form:ok / page/2:ok / cookies:ok / late check: 3 ok, repaired [] // hop 2: video:ok 12.69->19.43->21.56 / form:ok / page/2:ok / cookies:ok / late check: 3 ok, repaired [] |
| chrome-carry | archserver -> laptop | PASS | - | - | - | - | - / - | 3.35 | (rerun) login:alice / on B: session / video:ok 5.91->9.04->11.76 / form:ok / page/2:ok |
| chrome-carry | laptop -> archserver | PASS | - | - | - | - | - / - | 2.43 | (rerun) login:alice / on B: session / video:ok 5.67->7.56->9.77 / form:ok / page/2:ok |
| chrome-carry | archserver -> laptop -> archserver | PASS | 6.894 | 0.776 | 4.553 | 0.0 | 518.9 / 70.9 | 9.84 | (rerun) hop 1 (None s): login:alice / on B: session / video:ok 5.91->9.15->11.73 / form:ok / page/2:ok // hop 2: login:alice / on B: session / video:ok 5.91->17.32->19.53 / form:ok / page/2:ok |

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
