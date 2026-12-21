# seethis e2e results

Run 2026-12-21 04:16 CET, branch beam-games at 36588a8, `tests/e2e/run.py --dirs a2v,v2a`.
Each row is a fresh instance moved once with the real `seethis send HOST --pick ID --yes`; checks are by program (see run.py).

- seethis-vm is a virtme-ng guest on archserver (tests/e2e/vm.sh): own kernel instance and PID space, private /run and /dev/shm, but it sees the host's files, so every library is identical and the pre-staging of differing files ("pre-staged" column) is NOT exercised; its pids start at 3,000,000 so they do not collide with archserver's (a rig workaround; sessions get their own pid ns as the real fix). Data goes through the ssh tunnel (slirp), not direct TCP.
- The laptop (`ssh arch`) has been offline since ~03:48 CET; the a2l/l2a rows are missing until it is back. Before it went down: cli-tree PASS archserver -> laptop (freeze -> running 0.56 s) and laptop -> archserver (0.49 s).

| case | direction | result | freeze -> running (s) | dump (s) | transfer (s) | pre-staged (MB wire) | image (MB raw / wire) | send wall (s) | detail |
|---|---|---|---|---|---|---|---|---|---|
| cli-tree | archserver -> seethis-vm | PASS | 0.274 | 0.023 | 0.043 | 0.0 | 7.1 / 1.5 | 6.53 | n 20->150->165 on seethis-vm |
| cli-tree | seethis-vm -> archserver | PASS | 0.385 | 0.083 | 0.054 | 0.0 | 7.1 / 1.5 | 1.1 | n 22->42->54 on archserver |
| term | archserver -> seethis-vm | PASS | 0.221 | 0.026 | 0.039 | 0.0 | 6.7 / 1.3 | 6.39 | partial line replayed and finished: V, x, cwd kept, ran on seethis-vm |
| term | seethis-vm -> archserver | PASS | 0.206 | 0.027 | 0.038 | 0.0 | 6.7 / 1.2 | 0.8 | partial line replayed and finished: V, x, cwd kept, ran on archserver |
| game-aliens | archserver -> seethis-vm | PASS | 0.988 | 0.128 | 0.316 | 0.0 | 96.6 / 10.7 | 7.04 | score 1->2, frames 251->488->547, player_x 275->395 |
| game-aliens | seethis-vm -> archserver | PASS | 0.963 | 0.161 | 0.397 | 0.0 | 99.1 / 10.7 | 2.67 | score 1->1, frames 265->342->385, player_x 275->405 |
| game-bsu | archserver -> seethis-vm | PASS | 0.824 | 0.092 | 0.256 | 0.0 | 79.9 / 10.7 | 6.96 | frame diff pre/post 0.0019 (noise 0.0023), after play 0.0246 |
| game-bsu | seethis-vm -> archserver | PASS | 1.073 | 0.149 | 0.359 | 0.0 | 83.0 / 10.2 | 2.9 | frame diff pre/post 0.0033 (noise 0.0040), after play 0.0255 |
| game-nethack | archserver -> seethis-vm | PASS | 0.574 | 0.043 | 0.104 | 0.5 | 14.0 / 2.6 | 7.13 | turn 11->11->21 |
| game-nethack | seethis-vm -> archserver | PASS | 0.482 | 0.073 | 0.069 | 0.0 | 14.0 / 2.6 | 1.31 | turn 11->11->21 |
| rollback-restore-cli-tree | archserver -> seethis-vm | PASS | - | 0.021 | 0.035 | 0.0 | 7.1 / 1.5 | 5.87 | send failed as injected (restore on B failed: RuntimeError: SEETHIS_FAULT=restore: failing the restore on); back on archserver: n 21->138->148 on archserver; nothing left on seethis-vm |
| rollback-restore-cli-tree | seethis-vm -> archserver | PASS | - | 0.113 | 0.11 | 0.0 | 7.1 / 1.5 | 1.86 | send failed as injected (restore on B failed: RuntimeError: SEETHIS_FAULT=restore: failing the restore on); back on seethis-vm: n 29->67->82 on seethis-vm; nothing left on archserver |
| rollback-restore-game-aliens | archserver -> seethis-vm | PASS | - | 0.115 | 0.296 | 0.0 | 96.0 / 10.6 | 6.73 | send failed as injected (restore on B failed: RuntimeError: SEETHIS_FAULT=restore: failing the restore on); back on archserver: score 1->2, frames 249->486->530, player_x 275->405; nothing left on seethis-vm |
| rollback-restore-game-aliens | seethis-vm -> archserver | PASS | - | 0.235 | 0.335 | 0.0 | 98.4 / 10.6 | 2.29 | send failed as injected (restore on B failed: RuntimeError: SEETHIS_FAULT=restore: failing the restore on); back on seethis-vm: score 1->1, frames 256->334->394, player_x 275->395; nothing left on archserver |
| rollback-transfer-game-aliens | archserver -> seethis-vm | PASS | - | 0.106 | - | 0.0 | - / - | 6.09 | send failed as injected (SEETHIS_FAULT=transfer: dropped the link mid-image on purpose (test)); back on archserver: score 1->2, frames 254->491->535, player_x 275->395; nothing left on seethis-vm |
| rollback-transfer-game-aliens | seethis-vm -> archserver | PASS | - | 0.172 | - | 0.0 | - / - | 1.29 | send failed as injected (SEETHIS_FAULT=transfer: dropped the link mid-image on purpose (test)); back on seethis-vm: score 0->0, frames 268->327->375, player_x 545->275; nothing left on archserver |
