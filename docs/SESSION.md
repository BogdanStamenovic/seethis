# seethis sessions: movable process trees with their own display and network

A session is one process tree started with `seethis run`, built so that CRIU can dump it on one
machine and restore it on another with nothing left behind: its own network namespace (with
real internet), its own IPC namespace, and for GUI apps its own X server inside the tree.
`seethis send HOST` moves it (beam-core); this document covers the session runtime
(`src/seethis/session.py`, `src/seethis/viewer.py`).

## Commands

| command | what |
|---|---|
| `seethis run [--gui] [--audio] [--name N] [--geometry WxH] [--dbus] [--env K=V] [--view] -- CMD...` | start CMD in a new session; prints its id, address, VNC address |
| `seethis sessions [--json]` | live sessions on this machine |
| `seethis view [ID] [--print] [--shot PNG]` | open vncviewer on a GUI session; `--print` the VNC address; `--shot` a screenshot over VNC |
| `seethis exec ID -- CMD...` | start another process *inside* a running session (forked by its supervisor) |
| `seethis logs [ID]` | the last 256 KiB of stdout/stderr of the session's processes |
| `seethis stop [ID]` | stop the session (SIGTERM, then SIGKILL, to the whole tree) |

ID is the session id, its name, or its root pid; it may be omitted when exactly one session
runs. Python API for adapters: `seethis.session.start(cmd, gui=, audio=, name=, env=, geometry=, dbus=)`
returns the record (`id`, `ns_ip`, `display`, `pid`, `run_dir`, `vnc`), `exec_in(ref, argv)`,
`stop(ref)`, `logs(ref)`. `seethis.viewer.RFB` is a stdlib VNC client (screenshot, keys, clicks).

`--audio` needs a PulseAudio daemon: `scripts/fetch-pulseaudio.sh` puts one into `bin/pa/root`
(user space; as an Arch package it conflicts with pipewire-pulse). Needs passwordless `sudo -n` (netns, iptables, starting the tree), TigerVNC (`Xvnc`,
`vncviewer`) for `--gui`, and iproute2/iptables/util-linux.

## How it works

```
host netns                           | session netns  st-ID (10.97.x.y/30)
 veth stID 10.97.x.(y-1) <-----------+--> eth0 10.97.x.y, default route via the host side
 iptables: SEETHIS chain in FORWARD,  |   lo, 127.0.0.53:53 <- DNS helper socket (host process)
   MASQUERADE for 10.97/16           |
 DNS helper (root, not in the tree)  |   supervisor (python, child subreaper, user)
   forwards to /etc/resolv.conf      |    +- Xvnc :D  (abstract X socket, VNC on RUN_DIR/vnc, 0600)
                                     |    +- CMD (DISPLAY=:D, own IPC and mount ns, software GL)
                                     |    +- anything `seethis exec` adds
```

| piece | why it is that way |
|---|---|
| child subreaper supervisor at the root | double-forking helpers (Chrome's crashpad) reparent into the tree instead of escaping it |
| own netns, per-session /30 kept on B | UDP/QUIC sockets bound to the session address restore on B; the address does not collide with either machine's LAN |
| NAT on the host, recreated on B | real internet from inside |
| restore with `--tcp-established`, then `ss -K` on connections that leave the session | TCP over the session's `lo` and its own address (a local server and client, DevTools, a game's client/server) comes back intact, since the address is the same on B. Connections to the outside cannot continue from B's public address; aborting them in `post_restore` makes apps reconnect at once instead of waiting on a far end that may drop unknown packets |
| own mount ns: `/tmp` = `RUN_DIR/tmp`, `/dev/dri` an empty tmpfs, `/dev/nvidia*` = `/dev/null` | a private /tmp, and no app can open a GPU even past the software-GL environment. CRIU never dumps this namespace (the mover runs criu inside it); `prepare_restore` hands the same mounts to B's restore namespace as `binds`/`hide`. Because a local CRIU restore on A would not recreate them, a failed move thaws the stopped tree (`meta["rollback"] = "thaw"`) |
| start at a random pid in the upper half of `pid_max` | CRIU restores the same pids, so B must have them free; a busy machine has its low pids taken. Interim: beam-core is moving every restore into a fresh pid namespace (proven in `tests/session/move_local_pidns.py`) |
| DNS helper bound *inside* the netns at 127.0.0.53 | `/etc/resolv.conf` says 127.0.0.53 (systemd-resolved), unreachable from a fresh netns. The helper is a host process whose socket lives in the netns, so it is not in the dump; B starts its own |
| own IPC ns (`unshare --ipc`) | MIT-SHM segments between Xvnc and its clients are dumpable only inside an IPC ns of the tree |
| Xvnc in the tree, `-nolisten unix`, abstract socket only | abstract unix sockets are per netns, so display numbers never collide, and there is no file in /tmp/.X11-unix to clash on B |
| `-rendernode /nonexistent` + Mesa env | Xvnc otherwise opens /dev/dri/renderD128 twice (DRI3, and GLX via libEGL_nvidia); a GPU fd cannot be dumped. Apps get llvmpipe: `LIBGL_ALWAYS_SOFTWARE=1`, `__GLX_VENDOR_LIBRARY_NAME=mesa`, `__EGL_VENDOR_LIBRARY_FILENAMES=50_mesa.json`, Vulkan pinned to lavapipe or nothing |
| no host D-Bus, private `XDG_RUNTIME_DIR` and `TMPDIR` | logind inhibitors, the session bus, PipeWire and Wayland sockets are all outside the tree; an app holding one cannot be dumped. `--dbus` runs a private dbus-daemon in the tree on an abstract address |
| `--audio`: PulseAudio inside the tree, tunnel sink over TCP to the host side of the veth | the apps' audio streams (their protocol state, SHM) live in the tree and move with it. The only link out is the tunnel's TCP, which the host helper proxies into the user's PipeWire socket; it is closed on restore and `module-tunnel-sink-new` reconnects (every 500 ms) to B's helper, `module-switch-on-connect` puts the streams back on it |
| output to the supervisor's memory ring, no log file | an open log file would have to exist on B with the same size; nothing is open on disk in the tree |
| control socket `RUN_DIR/ctl`, one request per connection | a client connected at dump time would be an external unix peer, which CRIU refuses |
| VNC only on a unix socket `RUN_DIR/vnc` (mode 0600, in the user's 0700 run dir), no TCP listener | nobody but the user can connect, so no password has to exist or move; the path is the same on B |
| VNC viewer outside the tree | the viewer is cut at the dump (A's viewer is closed by `pre_dump`), B opens its own on its desktop (`post_restore` finds gnome-shell's DISPLAY/XAUTHORITY) |
| `nsenter`, never `ip netns exec`, to start the tree | `ip netns exec` creates a mount namespace, and CRIU then fails on unrelated host mounts |

Records live in `/run/seethis/sessions/ID/meta.json` (tmpfs: sessions do not survive a reboot
anyway). The helper removes the netns, veth and record once no process has lived in the netns for
10 s, except while a move is in flight (`moving` marker, at most 10 min, so a failed move can
restore locally into the same plumbing).

### Provider contract (for `seethis send`)

`SessionProvider` in `session.py`: `discover()` lists live sessions (not movable if a GPU fd is
open in the tree, with the fd named). Target meta carries `pids` (the whole tree), `netns_path`
(the mover runs criu dump inside it, so the netns is not dumped, and restores into B's), and
`provider_dirs` (made by `prepare_restore` as root; the mover must not mkdir them).
`run_tree` (written by `pre_dump`: the run dir's directories, recreated on B), `rollback: thaw`.
Dump args: `--tcp-established --file-locks --ghost-limit 64M --skip-in-flight`; restore args:
`--tcp-established --file-locks`. `prepare_restore` on B recreates the same netns name, address,
NAT, DNS helper and run dir and returns `{"netns": ..., "binds": [[RUN_DIR/tmp, /tmp],
[/dev/null, /dev/nvidia*]...], "hide": ["/dev/dri"]}`; `post_restore`
records the pid and opens a viewer; `post_send` on A removes A's plumbing at once; `abort` and
`failed_restore` undo the in-flight state.

## Measured (2026-12-21, archserver <-> laptop `arch` over the LAN)

Test: `tests/session/send_roundtrip.py`. One GUI session runs `tkstate.py` (a tk window: a
random token, a random bar chart, a counter ticking every 100 ms, a text entry typed into over
VNC) and `netapp.py` added with `seethis exec` (a UDP socket bound at start, a *connected* UDP
socket sending DNS queries to 1.1.1.1 every 0.5 s, a keep-alive HTTP connection to example.com).
It goes A -> B -> A through `seethis send`; on each machine a program checks: the token, bar
values, pid and typed text are equal; the counter kept going; a screenshot taken over VNC is
byte-identical below the ticking label (1.76 MB compared); typing still works; the net app's
sockets have the same local addresses and the connected UDP socket keeps getting answers; TCP
reconnected (connect count +1) and HTTP works again.

| run | direction | checks | dump | image on the wire | transfer | freeze -> running |
|---|---|---|---|---|---|---|
| 1 | archserver -> laptop | 14/14 | 0.073 s | 6.5 MB (zstd) | 0.30 s | 1.10 s |
| 1 | laptop -> archserver | 16/16 + cleanup | 0.089 s | 6.5 MB | 0.98 s | 1.43 s |

Against `seethis-vm` (a QEMU/KVM guest on archserver with its own kernel, `tests/e2e/vm.sh`), on
main with every restore in a fresh pid namespace, in-session TCP kept, VNC on a unix socket and the
private mount namespace:

| run | direction | checks | dump | image on the wire | freeze -> running |
|---|---|---|---|---|---|
| 1 | archserver -> VM -> archserver | all PASS | 0.08 / 0.17 s | 6.5 / 6.6 MB | 0.95 / 0.80 s |
| 2 | archserver -> VM -> archserver | all PASS | 0.17 / 0.14 s | 6.5 / 6.6 MB | 1.79 / 0.75 s |
| 3 | VM -> archserver -> VM | all PASS | 0.36 / 0.09 s | 6.5 / 6.5 MB | 1.67 / 0.85 s |

The VM shares the host's files (virtiofs), so pre-staging moves almost nothing there; the laptop
runs above are the ones that exercise differing libraries. Its virtiofs mount served stale copies
of this checkout until the guest's page cache was dropped; the round-trip test now drops it first.
A first VM run failed only on the screenshot check: the counter label grew from "n=32" to
"n=360" and widened into compared rows. The label has a fixed width now.

Earlier runs on the way (same app, without the network part):

| what | dump | image | restore | freeze -> app answering |
|---|---|---|---|---|
| local rehearsal, netns deleted and recreated from meta (2 runs) | 0.08-0.14 s | 37-39 MB raw | 0.04 s | 0.68-0.70 s |
| archserver -> laptop, own stand-in mover (removed since; `seethis send` replaced it) | 0.55 s | 38.5 MB raw, 5.3 MB zstd | 0.13 s | 2.65 s (two clocks) |
| archserver -> laptop, `seethis send` | 0.31 s | 40.8 MB raw, 5.2 MB wire | 0.05 s criu | 1.34 s |
| laptop -> archserver, `seethis send` | 0.07 s | 5.3 MB wire | | 1.08 s |

Pre-staging (before the freeze): of 115 mapped files, 38 differ between the machines (glibc
family, Mesa, fonts, tk): 248 MB raw, 82.5 MB on the wire, 3.2 s the first time; B caches them by
hash, so later moves send none (`prestage_wire` 18 bytes).

### Audio (`tests/session/move_local_audio.py`, local CRIU cycle, netns deleted and recreated)

`tone.py` plays a 440 Hz sine through `pacat`; `hostlevel.py` reads the RMS of the host's
default sink monitor (amplitude 12000, so a clean pass-through is about 8500).

| run | stream after restore | host level before / frozen / after | sound back after restore |
|---|---|---|---|
| 1 | same pid and token, frames 95920 -> 335720 | 7328 / 0 / 7060 | 2.54 s |
| 2 | same pid and token, frames 191840 -> 383680 | ~7300 / 0 / 7602 | 4.17 s |

Not measured across machines yet (the laptop went offline before this was built).

## The viewer follows the session

A GUI session that arrives on a machine opens a window there by itself; nothing has to be typed.

1. A, `pre_dump`: viewers on the session's socket are closed (a client connected over the unix socket
   would block the dump), and `meta["view"]` records whether B should open one (`seethis send
   --no-view` or `SEETHIS_NO_VIEW=1` turns it off).
2. B, `post_restore`: `viewer.desktop_env(user)` finds where the user can see a window: an active
   logind session of type wayland/x11 (its gnome-shell or any process of it carrying a display), else
   a use-computer virtual desktop (headless gnome-shell). The viewer starts there, detached, as the
   user, with that session's `WAYLAND_DISPLAY`/`DISPLAY`/`XDG_RUNTIME_DIR`/`DBUS_SESSION_BUS_ADDRESS`.
   No graphical session: B prints the `ssh -L` way to view it instead.
3. The window is a 40-line gtk-vnc viewer (`viewer.GTK_VIEWER`, native Wayland), titled
   `NAME (seethis ID)`, sized to the session display; `allow-resize` makes resizing the window resize
   the session display (Xvnc's ExtendedDesktopSize). It quits when the session leaves. TigerVNC's
   vncviewer (`-RemoteResize`) is the fallback where gtk-vnc is missing and X is available.

`tests/session/view_follow.py seethis-vm archserver agent`, on archserver with the use-computer
virtual desktop as its graphical session (three runs, the last two clean):

| check | result |
|---|---|
| arrival (restore done) -> viewer window mapped | 0.98 s, 0.54 s, 0.63 s |
| `seethis send` started on A -> window mapped | 5.1 s, 11.5 s (VM loaded), 2.8 s |
| window size, title | 1024x700 = the session display; `follow (seethis ID)` |
| the desktop shows the app | the app's own token read by OCR from a desktop screenshot |
| maximize the window | session display 1024x700 -> 1920x1011, app unchanged |
| send it away | the viewer on archserver closed; the headless VM printed how to view it |
| `--no-view` | no window |

Not yet tested on a real login (the laptop's GNOME); the virtual desktop is a gnome-shell too, but
focus behaviour for a window from a background process may differ (mutter can open it behind the
focused window without an activation token).

## Limitations

- **No sandbox for Chrome, no GPU.** Rendering is llvmpipe (software GL). Games that need a real
  GPU run slowly or not at all. A session with a GPU fd open is listed as not movable.
- **TCP to the outside is aborted on every move** and apps must reconnect (measured: one HTTP
  keep-alive reset, reconnected). TCP inside the session survives (lo and own-address pairs: 1
  connection, 0 errors across the move). UDP sockets survive.
- **Audio is opt-in (`--audio`) and gaps for 2.5-4.2 s after a restore** (tunnel reconnect plus
  buffering); only PulseAudio-protocol clients are covered (PipeWire-native and raw ALSA clients
  get nothing). Without `--audio` apps get a null sink (`PULSE_SERVER=unix:/nonexistent`,
  `SDL_AUDIODRIVER=dummy`, `ALSOFT_DRIVERS=null`). Cross-machine audio is not measured yet.
- **VNC from another machine** needs ssh: `ssh -L 5900:RUN_DIR/vnc HOST`, then a client on
  localhost:5900. A VNC client connected at dump time blocks the dump (external unix peer);
  `pre_dump` closes the user's vncviewers on that socket, anything else must disconnect first.
- **Sessions can reach the host** on its veth address (10.97.x.(y-1)), so services listening on
  0.0.0.0 there are visible to the session. Sessions cannot reach each other.
- **Address clash:** the /30 is random among 16382; if B already uses the same one, the move is
  refused (no renumbering).
- **A file held open for writing under the literal path `/tmp`** is carried by the mover to B's
  real /tmp, not to the session's private one (TMPDIR points at RUN_DIR/tmp, which is carried
  right, so this needs an app that hardcodes /tmp and keeps the file open).
- **PID clashes** are only made unlikely (random high start pid) until beam-core restores into a
  fresh pid namespace. A session as its own pid-namespace init was tried and rejected: criu
  cannot run inside the session's mount ns (its /proc hides criu), and dumping the mount ns from
  outside fails on host mounts it cannot recreate (`~/.kinreply`, FUSE).
- `seethis run` without `--gui` gives the command no terminal (stdin is /dev/null, output goes to
  `seethis logs`). For an interactive terminal use `seethis term` (beam-core), or `--gui` with a
  terminal emulator.
- `nss-resolve` (glibc `getaddrinfo`) talks to systemd-resolved over a host unix socket for the
  short time of a lookup; a dump during that moment would fail. Retrying the move works.
- Needs root for the plumbing (`sudo -n`); the tree itself runs as the user.

## Log of what was tried, in order

1. TigerVNC first extracted from the Arch package into user space; dropped when Bogdan approved the
   system install.
2. Xvnc `-nolock` is ignored: it still writes `/tmp/.X0-lock`. Two sessions on `:0` would clash at
   start, so each gets display `100+k` from its address slot. `-nolisten unix` works: only the
   abstract socket `@/tmp/.X11-unix/XD` exists, and it is per netns.
3. Xvnc held `/dev/dri/renderD128` even with `-extension GLX`; `-rendernode /nonexistent` removes
   it and GLX still works (software). games-a7 found the second opener (GLX via libEGL_nvidia),
   closed by the Mesa EGL vendor variable.
4. First `seethis run` died at once: the command path was relative and the tree's cwd was `$HOME`.
   The caller's cwd is now kept (it must exist on B too).
5. Local rehearsal failed one check on 222 screenshot bytes: the blinking text cursor. The test app
   turns blinking off. Then a sed edit of mine commented out the entry's `pack()`, which showed up
   as "typing does nothing" until the screenshot was looked at.
6. Laptop restore failed on files that do not exist on B at all (a font, a differently versioned
   Mesa library): the stand-in mover laid A's copies over their directories with a read-only
   overlay. beam-core's mover does the same.
7. `seethis send` refused the session: beam-core's tree inspector treats an own netns, and a
   socket bound to an address only A has, as blockers. Patched to compare with the session root's
   netns and read its socket tables there (core-98 took it, and added unix sockets via nsenter).
8. Laptop -> archserver was refused "address in use": teardown on A had used the caller's netns
   prefix instead of the recorded one and leaked the netns. Names now come from the record.
9. B's plan step tried to mkdir the session dir as the user under root-owned `/run/seethis`:
   targets now declare `provider_dirs`, which the mover skips.
10. chrome-a0: a Chrome restore failed because prepare_restore wiped the session dir, removing the
    directory of Chrome's SingletonSocket under TMPDIR. pre_dump now records the run dir's
    directory skeleton in the target meta; B recreates it and never deletes run/. core-98 also
    moved B's carry and plan-dir creation after prepare_restore.
11. The laptop went offline (04:0x, LAN and Tailscale) during the laptop-origin round trip. Its
    first leg had landed: the session typed into on the laptop runs on archserver with its state,
    DNS and HTTP working. The way back was rolled back by the mover.
12. Audio: pulseaudio from the Arch package in user space failed first on its own module
    libraries (`libprotocol-native.so` lives in the modules dir: added to LD_LIBRARY_PATH).
    `set-default-sink` in the startup script fails because the tunnel sink appears only once
    connected; `module-switch-on-connect` handles that, so the line was dropped.
13. manager-27's follow-ups: (1) `--tcp-established` on restore plus `ss -K` for connections
    leaving the session: local cycle PASS (lo and own-address pairs kept, HTTP reconnected);
    GUI and audio cycles still PASS. (2) VNC moved to a unix socket; another user gets EACCES.
    (3) private /tmp via a mount ns: first try failed binding /dev/null over `/dev/nvidia-caps`
    (a directory); only character devices are masked now. Local cycles had to dump inside the
    tree's mount ns, as beam-core does (`tests/session/_cycle.py`).
14. PID collisions (games-a7, VM -> archserver). Session as pid-ns init: criu inside its mount
    ns fails ("Can't open self"), criu outside must dump the mount ns and fails on a FUSE mount.
    Restoring the unchanged image in a fresh pid ns on B works, including a second hop dumped
    from inside that pid ns, with the original pids deliberately occupied
    (`move_local_pidns.py`, PASS). manager-27 adopted it; beam-core implements it.
15. games-a7: Mesa's disk shader cache is mapped shared and writable and diverged during a move
    (hash mismatch on B). `MESA_SHADER_CACHE_DISABLE=true` in the session env.
16. Viewer follows the session (manager-27). gtk-vnc's python binding opens a window on Wayland
    directly and reads a unix socket fd, so B needs no X server; vncviewer needs X. Two test-harness
    failures on the way: the headless gnome-shell starts in the Activities overview, where windows
    are thumbnails (OCR missed the token, super+Up maximized nothing); the test presses Escape first.
    And tkstate.py's counter label had stopped being drawn (a sed edit put `lab.pack()` inside a
    comment); fixed and the round trip rerun (PASS).
17. A move whose B side was killed right after restoring (seethis-vm powered off by another test)
    showed a beam-core bug: `frozen` stays set after B's ok, so a failure to send the final "done"
    rolls back an image whose program is already running on B. Reported to core-98.
18. Launchers (`seethis launcher`, `tests/session/launcher_test.py`): PASS on the virtual desktop. Moving
    the launcher's Calculator session (GTK4, `--dbus`) was refused before the freeze: the stock session
    bus config activates services, and GTK pulled in xdg-document-portal (FUSE via fusermount3, owned by
    root) and the AT-SPI bus (dbus-broker-launch talking to systemd outside the tree). The in-session
    bus now runs with its own config (no service dirs, so it activates nothing), and sessions get
    NO_AT_BRIDGE=1, GTK_A11Y=none, GDK_DEBUG=no-portals, GTK_USE_PORTAL=0. Then the tree is
    dbus-daemon + Xvnc + gnome-calculator and it moved to seethis-vm with a byte-identical screenshot.
    The earlier dbus test passed only because it never activated anything (`dbus-send ListNames`).
19. Window manager (`src/seethis/wm.py`, `tests/session/wm_test.py`, local CRIU cycle): Tk, GNOME
    Calculator, Chrome and pygame aliens PASS at start, after a viewer resize (RFB SetDesktopSize, what
    gtk-vnc sends), after the move and after a resize on the moved session. The game (640x480, fixed
    in its size hints) is centered, not stretched: stretching would leave its pixels in a corner of a
    big black window. SDL marks its game window WM_TRANSIENT_FOR, which first made the test miss it.
    Chrome started as root (sudo) died within 8 s; started as the user, as `seethis chrome` is, it
    runs, so the test starts it that way.
20. beam-core restores stopped until A commits: the arrival viewer moved to `post_commit`; sessions
    whose adapter checks the live app (Chrome) set `verify_live`. The viewer count in `seethis
    sessions` first read only the session's netns and always said "no viewer": the accepted end of a
    unix connection is created in the connecting socket's netns (the host's, for a viewer there).
21. "Input does nothing after a cross-machine move" (games suite, aliens) was `seethis exec` returning
    the helper's pid as the supervisor sees it: after a restore that is a pid in the session's own pid
    namespace (e.g. 17), an unrelated process on the host. gctl waits for that pid to exit, so every
    key drive sat out its 10 s timeout (0.64 s before the move, 10.66 s after, local fresh-pid-ns
    restore). Input itself always worked (XTest and RFB keys reach the focused window on the session's
    own X server, `tests/session/input_probe.py`). exec_in maps the pid via NSpid; aliens passes 5/5
    cross-machine (batch 5). Sweep of every pid site in session.py/viewer.py: 18 sites, this the only
    one; `tests/session/pidns_pids.py` checks each handed-out pid by cmdline after a fresh-pid-ns restore.
22. A rollback that restores locally (kill + criu restore on A) gives the tree new pids and calls no
    post_restore, so meta kept the dead pid and stop/find/view said "no live session" while it ran
    (80c4a3 ran 2 h that way). Liveness is now judged by the session's netns (`live_root`: the
    outermost `_root` in it) everywhere, and the abort hook rewrites meta and clears the moving
    marker (`tests/session/rollback_relocate.py`, 15/15; batch 11 by-restore rollback: meta pid live).
23. `seethis stop` returned when it had only asked the supervisor to end; netns, record and helper went
    ~10 s after the netns emptied, so a `seethis gc` right after a stop saw half-alive sessions. stop
    now waits for the tree and netns to empty and removes the plumbing itself
    (`tests/session/stop_clean.py`: nothing left at return, 0.67-0.82 s; batch 11: 6/6 rows clean).
24. Files a session holds open in its private /tmp were carried to B's host /tmp, not into the
    session's run dir, so the restored program would miss them. beam-core b3c7326 places carried and
    late files through prepare_restore's binds. `tests/session/tmpfile_move.py` (a held file from the
    start plus a stream of new ones): batch 12 PASS A -> VM -> A, 6 held files readable on both sides,
    B's host /tmp unchanged; 1 late file on the way back.
25. Silent audio for the laptop round: `seethis run --audio-sink NAME` points the in-session tunnel at
    a named sink; `tests/session/audio_move.py` plays into a temporary null sink on both machines.
    Loading a null sink made it the default output on archserver (its only other sink is PipeWire's
    auto_null): the test stops if the default changes, except from auto_null. Not yet run cross-machine.

## State at 2026-12-21 06:15Z (archserver powers off at 08:02Z)

Done and confirmed on the VM rig (batches 5-12): items 21-24 above; `send_roundtrip`, `view_follow`,
`game_move`, `tmpfile_move` PASS. Test outputs from this session: `/mnt/offload/bs-logs/`.

Open, in order:
1. The laptop round: `tests/session/laptop_round.sh arch` from this checkout once `ssh arch` answers
   (it syncs the checkout, builds the venv, runs doctor, two round trips, the viewer on the laptop's
   real login without driving it, and the silent audio test). Then the README's "pending: laptop
   asleep" cells and the `_not measured yet_` laptop rows.
2. The README's first-five-minutes send output: `tests/session/first_five.sh seethis-vm
   /home/bodas/seethis-dev/beam-session` in a VM batch (games-a7's tests/e2e/vm-batch-14.txt; did not
   run before the poweroff, no VM memory), output to /mnt/offload/bs-logs/first-five.txt (not /tmp,
   which a poweroff clears), pasted over the note in "First five minutes".
3. Why the game moves took 2.6-5.1 s in batch 11 against 0.82-1.07 s at 04:16 (not looked into).
4. After main has core-98's `proc.ours`, switch `is_helper()` to it (one mechanism).
5. Audio across a real move has never run: `audio_move.py` is ready (null sink, nothing audible).
