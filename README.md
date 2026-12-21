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

Two second machines were used. **The laptop** (Arch, kernel 7.3.8, LAN) is the real case: different package builds, so pre-staging of differing libraries is exercised. It went offline around 03:50 on 2026-12-21 (probably idle suspend), so later runs used **seethis-vm**, a QEMU/KVM guest on archserver (`tests/e2e/vm.sh`): its own kernel instance, PIDs and network stack, but the host's files (so nothing is ever pre-staged) and data through the ssh tunnel. A VM result proves the restore, not the library handling. Every check below is by program, not by eye.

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
| laptop, current code | _not measured yet_ | | |

Window following the session (`tests/session/view_follow.py`, VM -> archserver, archserver's use-computer virtual desktop standing in for a login): restore done -> viewer window mapped 0.54-0.98 s (3 runs); the app's own text read by OCR from a desktop screenshot; maximizing the window resized the session display 1024x700 -> 1920x1011; sending it away closed the window; `--no-view` opened none.

Audio (`--audio`, local freeze/restore only): the same stream continues, sound back 2.5-4.2 s after the restore.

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

- **GPU programs on your real display do not move.** A program holding X/Wayland, D-Bus, PulseAudio, `/dev/dri` or `/dev/nvidia*`, or a unix socket to a process outside its tree, cannot be frozen; `seethis list --all` says which applies. GUI programs move only when started in a session.
- **Sessions render in software** (Mesa llvmpipe, no `/dev/dri`). Video at 640x360 and 2D games are fine; heavy WebGL or 3D games will be slow. CUDA programs are not moved to another machine at all (the laptop has no NVIDIA GPU; `hibernate` is for CUDA on the same box).
- **Chrome in a session runs with `--no-sandbox`** (CRIU cannot dump the sandbox's nested PID namespace), a real security cost, and Chrome shows a warning bar. YouTube images are sometimes unrestorable (an fd in flight in a socket queue); the mover retries with a fresh freeze, each attempt freezing the browser again for 1-3 s.
- **chrome-carry is not a freeze**: JavaScript heap state is lost and pages reload. Form fields, scroll, focus, caret and media position are re-applied only for a Chrome that has a DevTools port. Carrying into a session converts cookies to Chrome's fixed key (`v10`).
- **TCP connections to other machines reconnect** after a move: B has a different public address. TCP inside a session (loopback, the session's own address) and UDP sockets survive.
- **Payload sizes**: a terminal 0.7-1.3 MB, a Tk session 6.5 MB, a game 2.6-10.7 MB, Chrome in a session 91 MB per move. The first move to a machine with different packages also sends the differing libraries once: 2.5 MB for a CLI program, 82.5 MB for the Tk session, 237-251 MB for anything that maps Mesa when Mesa versions differ.
- Files the program has open for writing are copied at the freeze to the same path (a different existing file there is kept as `NAME.seethis-bak-ID`). Files it does not hold open are not synced.
- A GUI session's audio is opt-in (`--audio`), gaps 2.5-4.2 s after a move, and has only been measured on one machine.
- A session's window manager (`seethis-wm`, in the session) is deliberately minimal: the main window fills the display, dialogs are centered, a window with a fixed size (most games) stays at its size, centered, with black around it. No window switching, no tiling of several main windows (the newest is on top). It needs python-xlib in seethis's venv; without it apps sit at their own size in the corner. Closing the viewer window detaches, the app keeps running: `seethis sessions` shows "no viewer", `seethis view ID` reopens it, `seethis stop ID` ends it.
- Apps in a session get no portals, no accessibility bus and no D-Bus activation (each would put a host service into the tree); a file chooser falls back to GTK's own, and screen readers do not see session apps.
- The window that opens on B was tested on a use-computer virtual desktop, not on a real GNOME login; there it may open behind the focused window.
- Same user id, same CPU architecture, compatible kernels (7.3.4 <-> 7.3.8 worked).
- **Most of the newest code is untested against a real second machine.** The laptop has been offline since about 03:50 on 2026-12-21; the PID-namespace restore, in-session TCP, the unix-socket VNC, Chrome, games and the following window were measured against seethis-vm only, which shares the host's files and so never exercises library pre-staging. The VM's file share also served stale copies of the code for a while (03:55-04:12); runs drop its page cache first now.
- A move whose destination is switched off right after the commit loses the program: it was already running only there. A connection lost before the commit leaves it frozen on A until `seethis resolve` (or a thaw by hand) decides.
- The picker shows only process trees started near where you run it (under your cwd or on your terminal); others need a QUERY or `--all`. Your everyday Chrome profile is only carried when picked by exact id or interactively, never by a search.
- Restored programs keep the other machine's differing libraries pinned in a RAM store (`/dev/shm/seethis-cas`, capped at 1 GiB, least recently used evicted, `seethis gc`).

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
