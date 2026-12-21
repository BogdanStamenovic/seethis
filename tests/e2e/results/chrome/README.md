Raw results of the Chrome send-style cycles on archserver, 2026-12-21: one JSON line per cycle, written by
`tests/e2e/chrome_cycles.sh` (one fresh session per cycle, `CYC_BISECT=loop` canaries) or, for the
15 hops, by `tests/e2e/chrome_send_cycle.py SID 15` on one session. Summarize with
`python3 tests/e2e/chrome_cycles_sum.py FILE`. Context and findings: docs/NOTES-chrome.md.

| file | Chrome | result |
|---|---|---|
| jitless-*.jsonl | `--js-flags=--jitless` | 10/10 local, 10/10 YouTube |
| nopku-*.jsonl | `--js-flags=--no-memory-protection-keys` | 10/10, 10/10 |
| pku-on-*.jsonl | stock; rootops re-allocates protection keys | 10/10, 10/10, 0 crash dumps |
| one-session-15-hops.jsonl | jitless, one session moved 15 times | 15/15 restored and ran |
