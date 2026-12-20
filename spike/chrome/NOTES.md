# Chrome spike: results

Moves a logged-in Chrome from archserver (A) to the laptop `arch` (B), two ways: carrying the profile
(phase 1), and CRIU-freezing the whole running browser (phase 2). Measured 2026-12-20. Every check is done
over the DevTools protocol (`cdp.py`, stdlib only), never by eye; screenshots were looked at as a cross-check.

Test site (`site.py`): a login form that issues a random server-side session id (`sid`, persistent,
HttpOnly) plus a browser-session cookie `sess`; app pages show `LOGGED IN AS alice` only if the server knows
the `sid`. Each run stores a fresh random token in localStorage, sessionStorage, a textarea draft and (phase 2)
a JS heap variable. Chrome builds: A 157.0.8103.78, B 159.0.8154.58 (system packages).

## Phase 1: profile carry (`p1.sh` on A, `b1.sh` on B)

Headless Chrome, test profile with `--password-store=basic`, isolated `HOME`. Login, 4 tabs on the site.
Profile shipped with `../beam.py` (ChaCha20-Poly1305, tmpfs only) over Tailscale (DERP relay); B starts its
own Chrome 159 on it with `--restore-last-session`.

| mode | runs | tabs | logged in (server-verified from B's IP) | localStorage | sessionStorage, draft | session cookie |
|---|---|---|---|---|---|---|
| graceful (`Browser.close`, then copy) | 5/5 pass (after 3 harness-bug runs) | 4/4 | yes | same | same | carried |
| hot copy, immediately, SIGKILL A | 0/3 | none | no | - | - | no cookies at all |
| hot copy after 40 s idle | 0/1 | none (crash recovery) | - | - | - | carried |
| hot copy after 40 s + `fixexit.py` | 1/1 | 4/4 | yes | same | same | carried |

Numbers (graceful, caches pruned): close 0.16-0.19 s, package 0.05 s, payload 1.8 MB encrypted (profile 4 MB;
4.1 MB unpruned), transfer 0.5-2.6 s normally but 44 s and 124 s in two runs (DERP relay variance), B: DevTools
up 0.13 s after receipt, all tabs loaded and verified 3.4-3.6 s after receipt (background tabs restore lazily).
A 157 profile opened in B 159 without complaint (forward upgrade; a downgrade would be refused).

Findings, in the order hit:
1. `google-chrome-stable` is a wrapper that injects `~/.config/chrome-flags.conf` (here
   `--force-renderer-accessibility`), which broke an argv-anchored pkill and let a stale Chrome answer on the
   DevTools port. Scripts call `/opt/google/chrome/google-chrome` directly.
2. Restored background tabs first expose an empty, already "complete" initial document; `cdp.py` waits for
   the tab's real URL before reading it.
3. Hot copy: Chrome writes cookies to SQLite lazily (~30 s) and `Preferences` did not exist yet seconds after
   start, so an immediate copy carries nothing. After the flush, cookies carry but B treats the profile as
   crashed (`exit_type: Crashed`) and does not restore tabs. `fixexit.py` marks the copy as cleanly exited
   and then everything restores. Graceful close costs 0.16 s and is the right primitive.

Cookie encryption, honestly: with `--password-store=basic` Chrome encrypts cookie values with a fixed key
(prefix `v10`, checked in the Cookies DB), so the profile is portable as is. A real profile with
gnome-keyring/KWallet uses `v11`: the AES key is derived from the "Chrome Safe Storage" secret in the
keyring. Real carry needs that secret moved into B's keyring under the same item (or B's profile re-encrypted
with B's secret: decrypt on A, re-encrypt on B). Not done here; no real keyring was touched.

## Phase 2: whole-Chrome CRIU freeze

**Answer: yes, with conditions.** A running Chrome 159 (17-18 processes, ~165 threads) with 4 tabs, a live
session, JS heap state and a form draft was frozen on archserver and resumed on the laptop: same tabs, same
cookies, localStorage, sessionStorage, textarea contents, the in-memory JS variable, and a new `fetch` from the
resumed page was authenticated by the server (logged from the laptop's address). It renders afterwards
(screenshots via CDP; with Xvfb, an X root-window grab from the restored X server).

| run | where | dump | restore | pre-staged (before freeze) | in-freeze payload | freeze -> restored on B |
|---|---|---|---|---|---|---|
| headless | local, fresh netns | 0.45 s | 0.12 s | - | 280 MB raw image | - |
| headless | laptop #1 | 0.37 s | 0.45 s | 10.5 MB | 51.0 MB (361 MB raw) | 8.5 s |
| headless | laptop #2 | 0.38 s | 0.49 s | 10.5 MB | 51.2 MB | 8.7 s |
| Xvfb + headed Chrome, X server in the tree | local | 0.51 s | 0.13 s | - | 374 MB raw | - |
| Xvfb + headed Chrome | laptop | 0.41 s | 0.63 s | 14.8 MB | 53.0 MB (390 MB raw) | 10.2 s |

Last column compares the two NTP-synced clocks; it is dominated by the ~51 MB transfer over the direct
WireGuard link (wgL, ~7 MB/s). A local restored Chrome still opened a new authenticated tab 60 s later
(new renderer forked from the restored zygote).

How (`p2dev.sh` on A, `b2.sh` on B, both root):
- Chrome 159 from the official .deb extracted to `bin/x159` (archserver has 157). The laptop's installed 159
  is byte-identical (all 245 files hash-equal), so `bmatch.py` maps those 11 mapped files onto B's
  `/opt/google/chrome` instead of shipping them. Of 108 mapped files, 42-54 differ (glibc family, NSS, glib,
  fonts, fontconfig caches, locale-archive) and are pre-staged before the freeze (run3 trick).
- Image zstd -3 before encryption (`beamz.py`): 280-390 MB raw -> 51-53 MB.
- B restores in a private mount ns with A's differing files bound over its own (as in run3/b3).

Blockers hit, in order, and what got past each:

| # | blocker (CRIU error) | cause | resolution |
|---|---|---|---|
| 1 | `Can't lookup mount ... /run/systemd/inhibit/350.ref` | Chrome takes a logind inhibitor over the system D-Bus | `DBUS_SYSTEM_BUS_ADDRESS` pointed at nothing, session bus disabled |
| 2 | `Some file locks are hold` | profile locks | `--file-locks` |
| 3 | `External socket is used` (seqpacket) | crashpad handler double-forks out of the tree but keeps a socket to Chrome | `reaper.py`: Chrome runs as child subreaper, so crashpad reparents into the tree |
| 4 | `Can't dump nested pid namespace` | Chrome's sandbox (zygote in user+pid ns). `--disable-namespace-sandbox` did not change it | **`--no-sandbox` is required.** CRIU does not dump nested pid namespaces. This is a real security cost |
| 5 | `Can't bind inet socket ... Cannot assign requested address` (laptop only) | a QUIC/UDP socket from Chrome's own Google traffic, bound to A's LAN address 192.168.1.139 | Chrome runs in netns `cA` holding only `lo` + the site's address; `nsbridge.py` carries the one site port to the root netns. Same netns on B. No Google sockets exist to move |
| 6 | `Can't bind ... /tmp/com.google.Chrome.XXXX/SingletonSocket` (laptop only) | singleton socket dir in A's /tmp | `TMPDIR` inside the shipped work dir |
| 7 | established TCP to the site | B has a different address | `--tcp-close` on restore; Chrome reconnects (keep-alive only). Keeping them needs run3's WireGuard identity move |
| 8 | Xvfb: amdgpu plugin `fstat /dev/kfd` | Xvfb's GLX (Mesa) opens `/dev/dri/renderD128`; GPU device fds are not dumpable | `Xvfb -extension GLX` |
| 9 | Xvfb: `SysVIPC shmem map doesn't live in IPC ns` | MIT-SHM segments shared by Xvfb and Chrome | tree started in its own IPC ns (`unshare --ipc`), CRIU dumps it |
| 10 | `Can't dump ghost file ... BrowserMetrics-*.pma of 4194304 size` | unlinked 4 MB metrics file still mapped | `--ghost-limit 64M` |

Conditions that remain (not solved, by design of this spike):
- No sandbox. Not a flag problem: CRIU cannot dump nested pid namespaces.
- No hardware GPU anywhere in the tree (headless SwiftShader, Xvfb without GLX). Freezing a Chrome on a real
  GPU / real display is not possible this way: a DRM fd and a Wayland/X connection to a compositor that stays
  on A cannot move. Xvfb works because the X server moves with its client; viewing it on B needs a VNC-like
  layer, which does not exist here.
- Connections to the outside are closed on restore (#7) and Chrome's own background traffic had to be cut
  off (#5). With a real network, every UDP/QUIC socket bound to A's address would block restore unless B
  owns that address (netns with A's address, or `--tcp-close`-like handling for UDP, which CRIU lacks).
- Restored PIDs must be free on B (laptop pid_max 4194304, no clash seen). Chrome also holds
  `/proc/<own pid>/statm` open, which only works because PIDs are restored identically.
- Payload ~51-53 MB per move after compression vs 1.8 MB for a profile carry.

## Data used on the laptop link (mobile)

Phase 1: ~45 MB over 17 runs. Phase 2: 74 + 62 + 62 + 68 MB (one failed, three passing runs) = 266 MB. Plus
hash lists, script rsyncs and screenshots, well under 1 MB. Total about 312 MB (payload bytes; add a few %
for WireGuard/Tailscale overhead). The Chrome binary was never shipped: the laptop's identical build was used.

## Files

| file | what |
|---|---|
| `site.py` | test site (login, server-side sessions, request log with client IP) |
| `cdp.py` | DevTools client: wait, open, eval, state (tabs, storage, cookies), shot, close |
| `p1.sh`, `b1.sh` | phase 1 A and B sides (`MODE=graceful|hot`, `HOT_WAIT`, `PRUNE`, `FIXEXIT`) |
| `fixexit.py` | marks a hot-copied profile as cleanly exited |
| `launch2.sh` | phase 2 launcher: site + Chrome (netns, subreaper, no D-Bus, isolated HOME/TMPDIR, `IPCNS=1`) |
| `reaper.py` | exec as child subreaper |
| `xchrome.sh` | Xvfb + headed Chrome in one tree |
| `net2.sh`, `dump2.sh`, `restore2.sh`, `kill2.sh` | local phase-2 experiments (netns cS/cA/cB on 10.88.0.0/24) |
| `p2dev.sh`, `b2.sh` | phase 2 to another device (`B_HOST=local` rehearses on one box, `XMODE=1` for Xvfb) |
| `beamz.py` | beam.py + zstd + receiver ack |
| `bmatch.py` | B-side hash check with prefix maps (ok / map / need) |
| `nsbridge.py` | one-port TCP bridge from a netns to the root netns, no routes or NAT |

`bin/` (gitignored) holds the Chrome 159 .deb and Xvfb 26.1 package, extracted in user space; nothing was
installed system-wide.
