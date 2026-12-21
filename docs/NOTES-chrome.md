# Chrome in seethis beam: notes (chrome worker, 2026-12-21)

Two ways to move a Chrome, both behind `seethis send`:

| kind | what moves | how |
|---|---|---|
| `session` (started with `seethis chrome [URL]`) | the whole running browser: every process, JS heap, form contents, playing media, sockets | CRIU of the seethis session; Chrome hooks in `src/seethis/adapters/chrome.py` |
| `chrome-carry` | a normal desktop Chrome (GPU, sandbox, Wayland: cannot be frozen) | DevTools capture, graceful close, pruned profile + cookie key carried, `--restore-last-session` on B, page state re-applied over DevTools |

## Where it stands (07:20 CET, before archserver's 09:02 CET power-off)

Done and verified:
- Session Chrome runs stock (JIT, wasm, V8's protection-key hardening) on core's key re-allocation: 20/20
  send-style cycles on archserver, 10 of them with YouTube, 0 crash dumps (tests/e2e/results/chrome/).
  Fallbacks: `SEETHIS_CHROME_JIT=nopku` (20/20 too) and `=jitless`.
- Session move across machines (VM rig): archserver->VM PASS in every batch; VM->archserver 3/3 after
  core's late-file fix (batch 12).
- chrome-carry both ways on the VM rig: archserver->VM PASS (batches 3, 10); VM->archserver PASS in batch 17
  (login, video 5.62->6.82->9.04 s, form, page/2) once the test's own Xvnc started as a session's does
  (c53d433). Before that, it segfaulted in the guest (signal 11, batches 10-16), a test-rig bug, not seethis.
- Post-move check and watchdog: verify, then a YouTube player repair (reload + seek) if needed; the
  watchdog no longer enters a session that has ended.

- Laptop round (2026-12-21 ~10:05-11:00 UTC, main ac4df86 + c142557, laptop on Wi-Fi): every row PASS, see
  "Laptop round" below for the numbers and where the frozen seconds go.
- Hook split: the tab check after the commit ran in every laptop move: 3 or 4 tabs ok, none repaired.

Open:
- Hook split (main d0b7854): Chrome's tab check now runs on B after the commit, logging to
  ~/.local/state/seethis/late/<move>.log; it should cut ~2.1 s of frozen time per Chrome move. The e2e rows wait
  for that log (`chrome_ctl.py settle`, ce7dd3a). Neither has run through a real move yet.
- `seethis chrome --audio`: wired, never tested across a move.
- s-f92a9d in ~/.local/state/seethis/chrome: an unlisted profile from 06:43, probably mine, left alone.
- Raw logs of the night: /mnt/offload/bch-logs-1221 (copies of /dev/shm/bch-*).

Everything below was checked by program (DevTools snapshots before/after, `tests/e2e/chrome_check.py`,
`tests/e2e/chrome_carry_check.py`), not by eye.

## How it works

### Chrome in a session

`seethis chrome [URL...] [-- FLAGS]` starts Chrome inside a seethis session (session runtime: own netns
with NAT, IPC ns, mount ns, Xvnc, subreaper supervisor). The session env carries `SEETHIS_APP=chrome`, and
the session provider calls this module's hooks (`session.py` `_app`):

| hook | where | what |
|---|---|---|
| `session_target_meta` | A, discovery | `carry_dirs` = the session's Chrome dir (profile + crashpad dir), `carry_exclude` = caches, `rollback = thaw` |
| `session_pre_dump` | A, before the freeze | per-tab state over DevTools (fields, scroll, focus+caret, media time, history) into `t.meta["chrome_state"]` (0.14-0.28 s) |
| `session_verify` (via `verify_restore`) | B, after restore | every captured tab must answer a real main-thread evaluate; a hung tab is replaced by a new tab on the same URL with its state re-applied; raises only if DevTools never comes back, which makes core roll back and retry with a fresh dump |

Flags, and why each is needed:

| flag / env | why |
|---|---|
| `--no-sandbox` | the sandbox's zygote lives in a nested pid namespace; CRIU cannot dump those. A real security cost, documented in the spike |
| `--disable-gpu`, `VK_ICD_FILENAMES=/nonexistent.json`, `--disable-features=OptimizationGuideOnDeviceModel,...,WebGPUService` | no GPU fd in the tree. In the prototype a Chrome utility process picked the RTX 4060 over Vulkan after a restore (Dawn, on-device model service) |
| `--ozone-platform=x11` | the session's display is Xvnc |
| `--password-store=basic` | v10 cookies (fixed key): the profile needs no keyring on B |
| `--remote-debugging-port=9222` | the hooks use it; it lives inside the session's own netns, so sessions never collide |
| `CHROME_CONFIG_HOME=<session chrome dir>/config` | crashpad otherwise writes to `~/.config/google-chrome/Crash Reports` (the user's real profile dir) even with `--user-data-dir` |
| `GSETTINGS_BACKEND=memory` | dconf maps `$XDG_RUNTIME_DIR/dconf/user` into the process |
| `GTK_IM_MODULE=gtk-im-context-simple`, `XMODIFIERS=@im=none`, `QT_IM_MODULE=compose` | the ibus client keeps an inotify watch on `~/.config/ibus/bus`; criu cannot restore a watch on a path missing on B (hit on the VM) |
| `--disable-session-crashed-bubble`, `--hide-crash-restore-bubble` | no "didn't shut down correctly" bubble |

### chrome-carry

`ChromeCarryProvider` (criu = False). Discovery lists browser processes of the user, skipping automation
browsers (`--headless`, `--remote-debugging-pipe`, `--enable-automation`, Playwright/puppeteer temp profiles,
a node/pytest ancestor) and Chromes inside sessions. The everyday profile (`~/.config/google-chrome` etc.)
is only carried when picked by exact id or interactively (`SEETHIS_PICKED`, set by the CLI); never via a
search query.

A (`send`): DevTools capture of every tab (only if the Chrome has a debugging port; without one, only what
Chrome's own session restore keeps: tabs, history, cookies, storage), the keyring secret ("Chrome Safe
Storage", `secret-tool lookup application chrome`) when the store is not basic, graceful close
(`Browser.close` over DevTools, else SIGTERM, which Chrome treats as a normal quit), profile copied to
/dev/shm without caches, sent over the mover's encrypted link. If anything fails, A relaunches its own Chrome
with `--restore-last-session`.

B (`receive` → `carry_in`): profile placed at A's path, or under `~/.local/state/seethis/chrome/carried-*`
if that path holds something already (never overwrites a profile). Then the cookie key:

| B is | key handling |
|---|---|
| a desktop (a compositor process of the user exists) and has no Chrome secret | A's secret stored in B's keyring (Chrome's own schema) |
| a desktop with a different secret | every v11 value (Cookies, Login Data, Web Data) decrypted with A's key and re-encrypted with B's |
| headless (no compositor): Chrome goes into a movable session | v11 → v10 (the fixed "peanuts" key) and `--password-store=basic`, since a session has no keyring |

Chrome starts with `--restore-last-session`, then restored tabs are matched by URL and the captured state is
re-applied (`cdp.APPLY_JS`: fields with input/change events, media time + play state, focus with
preventScroll, caret, then scroll last).

## Results

### Chrome in a session

| run | B | result | numbers |
|---|---|---|---|
| prototype, local webm, 4 runs | archserver (local dump/restore) | 4/4: currentTime advancing, not paused | |
| prototype, YouTube, 4 runs | archserver | 2/4 clean, 1/4 image unrestorable (criu: `skqueue: Failed to send packet: Bad file descriptor`, an fd in flight in a unix socket queue), 1/4 restored with a hung video tab | dump 1.3 s, 867 MB raw |
| provider-hook cycle (`tests/e2e/chrome_local_cycle.py`), video + form + history (+YouTube not loaded, background tab) | archserver | PASS: video 10.41 → 13.19 s playing, JS token, localStorage, sessionStorage equal | pre_dump 0.195 s, dump 1.03 s, 694 MB raw, restore 0.29 s, verify 0.07 s |
| `seethis send seethis-vm` (video, form, history) | VM (own kernel) | PASS (checked in the VM): video 21.7 s playing, 9 fields, focus+caret, scroll, JS token, storage, history | dump 0.73 s, 530 MB raw / 91 MB wire, transfer 2.4 s, freeze → running 5.2 s |

### chrome-carry

| run | B | result | numbers |
|---|---|---|---|
| in-process, B = session, ×3 | archserver | 3/3 PASS: v11 → v10, server-side login "alice" from B, fields/focus/scroll/history, video advancing | close 0.10-0.16 s, profile 8.5 MB → pruned 4.5 MB → 1.19-1.25 MB wire, B up 0.33-0.50 s, wall 1.25-2.3 s |
| in-process, B = "desktop" (Xvnc stand-in) with a test keyring holding a different secret | archserver | PASS: v11 re-encrypted for B's key (2 cookie rows), login "alice" | wall 1.53 s, 1.25 MB wire |
| `seethis send seethis-vm --pick chrome-carry:PID` | VM | PASS: login "alice", all tabs equal, video playing | |

### Send-style cycles on one host (first with `--jitless`; see 18 for the later, narrower flag)

| run | result | numbers |
|---|---|---|
| plain Chrome (V8 uses PKU) | 4/4 FAIL: form tab dead after the capture | |
| 10 cycles, fresh session each: video + login/history + form | 10/10 PASS, 0 crash dumps, 0 repairs | dump 0.52-1.21 s, image ~452 MB, restore 0.30-0.51 s, post-resume check 2.1 s |
| 10 cycles, fresh session each, + YouTube playing | 10/10 PASS, 0 repairs (1 cycle left one crash dump of unknown origin; every check passed) | dump 0.71-0.91 s, image 715-828 MB, restore 0.41-0.52 s |
| ONE session moved 15 times in a row, with YouTube (after core's crashpad fix) | 15/15 hops restored and ran; YouTube repaired by reload once; last 4 hops PASS on the corrected storage check | dump 0.51-0.76 s, restore 0.54-0.90 s |

"PASS" = chrome_check: every tab answers, fields, focus + caret, scroll, history, storage, in-memory JS token,
cookies equal, every playing video at >= its frozen time and advancing.

### PKU (send-style cycles, fresh session each, hot-loop + wasm canaries in every cycle)

| Chrome | 3 tabs | + YouTube | numbers |
|---|---|---|---|
| plain, criu without key re-allocation | 0/4 | | renderer SIGTRAP on first JIT |
| `--no-memory-protection-keys` | 10/10 | 10/10 | 0 crash dumps; dump 0.55-1.08 s, restore 0.75-2.56 s |
| plain (PKU on), rootops re-allocates keys | 10/10 | 10/10 | 0 crash dumps; 13-15 processes' keys restored per cycle; dump 0.56-0.95 s, restore 0.76-1.07 s |

## Dead ends and findings, in the order hit

1. `ip netns exec` creates a new mount namespace: a tree launched that way failed to dump on an unrelated
   host mount (`~/.kinreply ... unreachable sharing`). Launch with `nsenter --net`.
2. Xvnc opened `/dev/dri/renderD128` even with `-extension GLX`; `-rendernode /nonexistent` fixed it
   (games-a7 found the second open via libEGL_nvidia; the session runtime sets both).
3. `criu dump` failed on "In-flight connection" (a half-accepted DevTools connection): `--skip-in-flight`.
4. After a local restore, a utility process selected the NVIDIA GPU over Vulkan: Vulkan ICD env + feature flags.
5. Video tabs hung after restore in one prototype run with `--disable-audio-output` and
   `--disable-dev-shm-usage`; neither flag alone reproduced it, and without both 4/4 passed. Not understood;
   the verify/repair loop covers a hung tab whatever the cause.
6. YouTube: 1 in 4 images unrestorable (fd in flight in a unix socket queue). Restoring the same image again
   cannot help, so core retries with a fresh dump, and a failed Chrome move thaws the stopped original
   (`rollback = thaw`) instead of restoring that image on A.
7. Chrome defers media loading in background tabs: a video opened and then backgrounded before it loaded
   stays at readyState 0 forever. Not a seethis problem, but the test setup brings the video tab to the front.
8. The session's `prepare_restore` wiped the run dir, deleting Chrome's SingletonSocket dir in TMPDIR
   (`unix: Can't bind ...SingletonSocket: No such file or directory`); session-9d and core-98 fixed it
   (dirs recreated right before restore).
9. dconf's mapped file in the run dir: `GSETTINGS_BACKEND=memory`.
10. Mover: files under a carried dir were hash-staged and changed before B checked them (a cache file);
    `/proc/self/statm` (Chrome keeps it open) was staged as a regular file; a retry's `.seethis-bak` rename
    hit the previous attempt's copy. Fixed on beam-chrome, taken into beam-core.
11. After a rollback by local criu restore, Chrome's crashpad handler had systemd --user as parent, so the
    next dump refused it ("connected to a process outside the tree"). core-98 now restores into a fresh pid
    ns and Chrome sessions roll back by thaw.
12. ibus inotify watch on `~/.config/ibus/bus`, missing on the VM: simple input method in sessions.
13. `seethis list` showed ~20 "Chrome (your profile)" carry targets that were not the user's browser: Chrome's
    zygotes rewrite their cmdline into one space-joined string, so `--type=` and `--user-data-dir=` were not
    seen. Fixed in `_cmdline`.
15. 04:40, runner a2v to the VM: `criu dump` failed in criu's CUDA plugin
    (`cuCheckpointProcessGetRestoreThreadId ... CUDA_ERROR_OPERATING_SYSTEM`, then "Unable to detach ... No
    such process"): the plugin probes every process, and a Chrome renderer that exits during the dump aborts
    it. Reported to core-98 (suggestion: run criu without plugins for trees with no /dev/nvidia* fds).
16. Rerun a2v (after the VM was powered off under the first run by another worker's script): the session
    arrived on the VM, but the per-tab snapshot then hung: video tab answered (t = 250 s, still playing),
    the form tab's DevTools socket closed on connect (EOF), page/2 refused the connection. Not explained yet;
    the move was not judged. `cdp.snapshot` now bounds every tab (tries + 10 s socket timeout) and records an
    "error" instead of blocking the whole runner.
17. `tests/e2e/chrome_local_cycle.py` is now stale: it runs criu with `nsenter --net` only, but sessions have
    their own mount ns since session-9d's change, so the dump fails on a host mount (`~/.kinreply ...
    unsupported id`). The real path is `seethis send`, whose rootops enters the session's mount ns.
18. **The "dead form tab after arrival" (16) was V8's use of memory protection keys, not the form.**
    One-host send-style cycles (`tests/e2e/chrome_send_cycle.py`: rootops dump/restore with a move's specs,
    fresh pid ns, B's hooks, pause/resume/post_commit) reproduced it 4/4. Bisected: verify passes, the tab
    lives 30 s untouched, every single expression (storage, cookie, layout, selection) answers, but the
    capture script as a whole kills the tab, and so does a plain `for` loop of 1e5 iterations on any page
    (100 iterations: fine). The renderer dies with SIGTRAP (V8 CHECK; minidump code 0x5 in the session's
    Crash Reports) and the browser does not notice, so the tab looks hung. YouTube's player: the same.
    gdb on a restored renderer: the trap sits right after a call that set errno 22. `strace -Z`:
    `pkey_mprotect(0x283fc000c000, 16384, PROT_READ|PROT_WRITE, 1) = -1 EINVAL`, then SIGTRAP. V8 allocated
    PKU key 1 before the dump; criu 4.3.1 restores the memory but not the process's key allocation, so every
    pkey_mprotect with that key fails afterwards. This is generic: anything using pkey_alloc (V8 in Node,
    Electron) breaks the same way on a PKU CPU (the Ryzen 5 5600 here has it).
    Dead ends on the way: `ss -K` (keeps 127/8 and the session address), focus/IME, sync storage/cookie IPC,
    layout, CET shadow stacks (off), V8 code-space double mapping (one private 512 MB rwxp range),
    `--no-sparkplug`, `--no-short-builtin-calls`. My first PKU check was wrong: smaps showed no page with a
    key, because the key was allocated but not yet applied to the pages I looked at.
    First fix: `--js-flags=--no-memory-protection-keys` (JIT and WebAssembly stay on; a 1e8 loop 0.14 s;
    `--jitless` also works, 1.25 s and no wasm). **Final fix, generic, by core-98 in rootops:** record each
    process's keys after the dump (ptrace-injected pkey_alloc until ENOSPC), re-allocate them in every
    restored process before it runs. With that, Chrome runs unmodified (PKU on) by default; the flags stay
    as `SEETHIS_CHROME_JIT=nopku` / `=jitless`.
19. Crashpad was adopted by the pid-ns init after a restore, so a moved session could not move again
    ("connected to a process outside the tree"). core-98 fixed it in rootops (crit rewrites pstree.img).
20. YouTube's player sometimes gives up after the restore resets its media connections ("Something went
    wrong", empty src; 1 hop in 5 on one session). The post-resume check now also looks at media that was
    playing: player error, unloaded media or time fallen back -> reload + seek + play, reported as repaired.
21. A test-only failure: YouTube rewrites `yt-player-bandwidth` in localStorage after the reset. The check
    now requires exact storage only on the test site; on third-party pages only a lost key fails.
14. The laptop went offline at ~03:58 (idle suspend, probably), so the cross-machine runs used seethis-vm
    (QEMU/KVM, own kernel, same files). The VM showed stale host files ~03:55-04:12; my VM runs use a copy
    rsynced into the guest (`E2E_VM_REPO`).

## Laptop round (run 2026-12-21, all PASS)

Laptop: PKU present (`grep -c pku` = 12), on Wi-Fi (wlp0s20f3, -67 dBm, tx MCS 3-4); archserver on wired LAN.

| case | direction | result | freeze -> running (s) | dump | transfer | B restore | image wire (MB) | detail |
|---|---|---|---|---|---|---|---|---|
| chrome-session-local | a2l | PASS | 14.57 | 0.41 | 11.71 | 2.15 | 67.4 | video 3.0->47.44->50.01, form, page/2, cookies, late check 3 ok |
| chrome-session-local | l2a | PASS | 14.06 | 0.68 | 11.64 | 1.04 | 73.7 | video 3.31->57.49->59.63, form, page/2, cookies, late check 3 ok |
| chrome-session-local (instrumented rerun) | a2l | PASS | 16.32 | 0.56 | 13.37 | 1.99 | 74.9 | late check 3 ok |
| chrome-session-local (instrumented rerun) | l2a | PASS | 8.72 | 0.80 | 6.08 | 1.26 | 78.9 | late check 3 ok |
| chrome-session (YouTube) | a2l2a | PASS | hop 1 10.70, hop 2 26.15 | 1.23 | 23.41 | 0.84 | 166.1 (hop 2) | both hops: video, YouTube, form, page/2, cookies, late check 4 ok |
| chrome-carry | a2l | PASS | - (wall 3.62) | | | | | login alice, on B: session, video 5.91->9.26->11.98, form, page/2 |
| chrome-carry | l2a | PASS | - (wall 2.46) | | | | | login alice, on B: session, video 5.67->7.73->9.95, form, page/2 |
| chrome-carry (games-a7's run) | a2l2a | PASS | | | | | | needed c142557 (repick on B before hop 2) |

**Where the frozen seconds go: the Wi-Fi link.** The instrumented rerun (row field `transfer_parts`, timers in
wire.py send_dir/recv_dir) split a2l's 13.37 s transfer into A: write blocked on the socket 11.54, compress 1.21,
tar 0.30, encrypt 0.03, ack 0.29; B: waiting on reads 10.84, decompress 1.26, extract 0.99, decrypt 0.27. l2a: A
write 2.57, compress 2.65 (laptop CPU), B read 5.10. Our CPU stages sum to <= 3 s; the rest is waiting on the link.
The link is bimodal: 9 back-to-back 60-80 MB transfers archserver->laptop (ssh, plain TCP, and wire.send_dir
alone) ran at 20-24 MB/s six times and 6.8-7.7 MB/s three times; wire.send_dir alone did 23.2, 6.8, 23.9 MB/s, so
the pipeline keeps up with the fast mode. Both instrumented-era a2l moves (and r1's 36 s pre-stage) hit the slow
mode, ~6 MB/s; laptop->archserver measured 7.1 MB/s by ssh, 13 MB/s in one move. Freeze time is then about
image_wire / link rate + ~2-3 s, so 67-79 MB moves land at 6-16 s depending on the mode, and the 166 MB YouTube
hop at 26 s. Possible gain in code (core-98's call): compress in a thread overlapping the socket write, up to
~2.6 s on the laptop's side when the link is fast.

Commands used, from /home/bodas/data/seethis-wt/chrome on archserver, each inside
`flock /tmp/seethis-laptop-round.lock`; run.py rsyncs to arch:~/seethis-dev/beam-chrome, builds its .venv from
requirements-beam.txt, and never touches the ownbox install. One Chrome at a time (RAM).

From /home/bodas/data/seethis-wt/chrome on archserver; run.py rsyncs to arch:~/seethis-dev/beam-chrome, builds
its .venv from requirements-beam.txt, and never touches the ownbox install. One Chrome at a time (RAM).

| # | command | what it shows |
|---|---|---|
| 1 | `python3 tests/e2e/run.py --cases chrome-session-local,chrome-carry --dirs a2l,l2a --no-write` | session move and carry, both ways, stock Chrome (PKU on) |
| 2 | `E2E_CHROME_JIT=nopku python3 tests/e2e/run.py --cases chrome-session-local --dirs a2l,l2a --no-sync --no-write` | fallback flag, only if 1 fails on the laptop (Intel CPU: PKU present?) |
| 3 | `python3 tests/e2e/run.py --cases chrome-session --dirs a2l2a --no-sync --no-write` | there and back with YouTube |

First check on the laptop: `grep -c pku /proc/cpuinfo` (0 means no PKU, and V8 never allocates a key there;
moving a key holder from archserver to a box without PKU must then fail at restore and leave A running).

## Limitations

- **Audio**: a session Chrome plays to a null sink unless started with `seethis chrome --audio` (session-9d's
  in-session PulseAudio). `--audio` is wired but NOT exercised yet: no run has checked sound before or after a move. The carry restarts Chrome on B, so sound follows B's own setup.
- **No sandbox** for Chrome in a session (CRIU cannot dump nested pid namespaces). Chrome shows the
  "--no-sandbox" warning bar.
- **No GPU** for Chrome in a session: software compositing and video decode. Fine for video at 640x360; heavy
  WebGL pages will be slow.
- **Established connections** to the outside are closed on restore (`--tcp-close` / `ss -K`); pages reconnect.
  YouTube's player re-fetches; a WebSocket app sees a reconnect.
- **Protection keys need root ptrace on both machines** (rootops re-allocates them). Where that fails the
  restore fails and A keeps its copy; `SEETHIS_CHROME_JIT=nopku` avoids PKU altogether.
- **YouTube** images are sometimes unrestorable (see 6). The mover retries with a fresh dump; each attempt
  freezes the browser again for ~1-3 s.
- **chrome-carry is not a freeze**: JS heap state (in-memory variables, unsaved app state that is not in a form
  field) is lost; the page reloads. Form fields, scroll, focus+caret, media time and play state are re-applied,
  but only for a Chrome that has a DevTools port. Without one, only what Chrome's session restore keeps.
  Tab history is restored by Chrome's session restore; sessionStorage too.
- **chrome-carry into a session** converts cookies to v10 (fixed key). Anyone who can read the profile can
  read those cookies, which is also true of `--password-store=basic` in general.
- **Cross-machine, tested on the VM rig only** (games-a7's batches 3-12): session move archserver->VM PASS
  in every batch; VM->archserver 3/3 after core's late-file fix (batch 12; batch 10 failed on a model file
  Chrome opened after the move was planned). chrome-carry archserver->VM PASS; VM->archserver not yet (the
  test's own Xvnc segfaulted in the guest; fixed in c53d433, PASS in batch 17). Not run against the laptop: it was
  offline all night. A carry from a headed Chrome on a real GNOME/Wayland display with a GPU is untested.
