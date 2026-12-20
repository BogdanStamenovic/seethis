# Spike 4: an interactive terminal, moved mid-typing

A user's terminal session is moved from archserver (A) to the laptop (B) while a command is half typed. The session is a local bash that ssh'd into the server over our WireGuard and set some state.

`sudo ./run4.sh` runs it on one box, with B as a fresh netns. `sudo B_HOST=arch ./run4.sh` runs it to the laptop. `HOLDER=tmux` swaps the pty holder. `batch4.sh "arch pty" "arch tmux" ...` runs it several times and prints one line per run. `clean4.sh all` resets both ends after a failed run.

## What the test does

1. On A, in netns tA, a **pty holder** owns the pty master. The holder is either `term.py holder` (about 100 lines of stdlib Python, unix socket, last 256 KiB of output replayed to each new client) or a `tmux` server. `bash` runs on the pty slave.
2. A scripted client attaches. In the local bash it runs `export LV=local-TAG; cd /usr/lib`, then `ssh -tt` to the server (10.9.0.1 over WireGuard twA -> twS). In the remote bash it runs `export RV=remote-TAG; cd /tmp; echo seen-54`. Then it types `echo "RV=$RV PWD=$PWD HOST=$(una` **without Enter** and detaches.
3. A hashes the files mapped by all 3 processes against B and pre-stages the ones that differ, as in spike 3. Then it runs `criu dump -t HOLDER --tcp-established` on the tree (holder + bash + ssh), kills the tree, deletes tA and beams the image.
4. B restores in a private mount ns with A's files bound over its own, plus a **fresh devpts instance** (see dead end 4), in netns tB with A's WireGuard key.
5. A **new client**, run as the user in B's normal namespaces, attaches to the restored holder's socket. It checks four things:
   - the replay shows `seen-54` and the partial line (with tmux, the pane's cursor line is exactly `R> echo "RV=$RV PWD=$PWD HOST=$(una`);
   - after typing the rest, `me -n)"` + Enter, the output is `RV=remote-TAG PWD=/tmp HOST=archserver`, so the command ran on the server in the old remote shell;
   - after `exit`, the ssh session ends and the local bash prompt comes back;
   - the local bash prints `LV=local-TAG PWD=/usr/lib HOST=bogdan`, so the local shell kept its environment and cwd and now runs on the laptop.

No `--shell-job` is needed. The holder is a session leader (`setsid -f`), and the pty is internal to the dumped tree.

## Results

Times are measured from the start of the freeze on A. On the laptop the two clocks are NTP-synced, as in spike 3. "replayed" means the new client shows the old screen with the partial line: the terminal is usable. "remote" means the finished command's output has come back from the server.

All runs below are the final scripts (private devpts on). Every listed run PASSED all checks. The whole spike had one failed laptop run: the WireGuard port collision, before the partial line was typed.

| B | holder | path | dump | transfer in freeze | restore on B | freeze -> replayed (usable) | freeze -> remote cmd output | freeze -> local-ok |
|---|---|---|---|---|---|---|---|---|
| local netns | pty | - | 0.027 | 0.080 | 0.153 | 0.347 | 0.358 | 0.379 |
| local netns | pty | - | 0.027 | 0.080 | 0.151 | 0.349 | 0.359 | 0.380 |
| local netns | tmux | - | 0.026 | 0.053 | 0.162 | 0.326 | 0.355 | 0.389 |
| local netns | tmux | - | 0.047 | 0.051 | 0.165 | 0.348 | 0.376 | 0.409 |
| laptop | pty | direct WG (wgL, 10.77.0.2) | 0.028 | 1.021 | 0.307 | 1.636 | 1.688 | 1.737 |
| laptop | tmux | direct WG (wgL, 10.77.0.2) | 0.025 | 0.299 | 0.307 | 0.858 | 0.919 | 0.995 |
| laptop | pty | Tailscale, congested (~40 KB/s) | 0.027 | 49.3 | 0.328 | 51.09 | 51.87 | 51.95 |
| laptop | pty | Tailscale, congested | 0.027 | 43.3 | 0.375 | 44.74 | 44.81 | 44.91 |
| laptop | pty | Tailscale, congested | 0.028 | 40.5 | 0.387 | 43.17 | 43.24 | 43.36 |
| laptop | tmux | Tailscale, congested | 0.025 | 13.4 | 0.326 | 15.10 | 15.13 | 15.21 |
| laptop | tmux | Tailscale, congested | 0.025 | 13.1 | 0.315 | 14.49 | 14.55 | 14.85 |
| laptop | tmux | Tailscale, congested | 0.025 | 14.3 | 0.319 | 17.17 | 17.23 | 17.31 |

Earlier laptop runs over Tailscale, at the normal 1–2 MB/s, with identical scripts apart from the devpts fix:

| holder | runs | transfer | freeze -> replayed | freeze -> local-ok |
|---|---|---|---|---|
| pty | 4 | 0.39–0.96 s | 0.84–1.35 s | 0.99–1.53 s |
| tmux | 3 | 0.27–0.35 s | 0.84–0.96 s | 0.95–1.13 s |
| pty, uncompressed beam.py | 1 | 1.56 s | 2.02 s | 2.13 s |

During the batch above, the Tailscale path dropped to about 40–130 KB/s, possibly because other spikes were using the hotspot at the same time. **The interactive ssh session still survived freezes of 43–52 s** and continued without a reconnect. That is TCP retransmission riding out the gap. The time is entirely transfer. Dump (0.03 s) and restore (0.15 s local, 0.31–0.39 s on the laptop) are constant. Restore on the laptop is slower than local because of the bind mounts of the pre-staged files and the devpts setup.

Image sizes: the pty holder's tree is 7.7 MB raw. The Python holder alone is 5.3 MB of heap, bash 0.7 MB, ssh 1.6 MB. With zlib level 1 it is 1.7 MB on the wire. The tmux tree is 3.6 MB raw, 0.57 MB on the wire. The pre-staged libraries (glibc family, libcrypto, libzstd, locale-archive; tmux also ships its own binary because 3.8 and 3.8a differ) are 14–15 MB raw and 5.6–6.3 MB compressed. They are sent before the freeze.

## Dead ends and findings, in order

1. **Raw beam over DERP** (`BEAM=../beam.py`): a 7.9 MB image took a 1.56 s transfer, and freeze -> local-ok was 2.13 s. CRIU page images are mostly heap and compress about 5x. `beamz.py` is a copy of `../beam.py` that applies zlib -1 before encryption (the spike venv is Python 3.13, so there is no `compression.zstd`). Transfer dropped to 0.39–0.96 s. It is a separate file so that parallel spikes using `beam.py` were not disturbed. It should be merged into `beam.py`.
2. **Prompt matched inside the echoed ssh command** (`PS1='R> '` appears in the command line itself). Expects now anchor on `\nR> `. This was a cosmetic bug in the driver, not a CRIU issue.
3. **WireGuard listen port reuse:** `RTNETLINK answers: Address already in use`. A deleted netns frees its wg socket lazily, so `run4.sh` now picks a port in 51950–51999 that `ss` shows as free.
4. **pty index collision. This is a real blocker without the fix.** CRIU recreates the pty with A's index: it opens `/dev/ptmx` until it gets the same number. archserver hands out `/dev/pts/14` or higher, because about 13 agents' terminals are open. With `COLLIDE=1`, another process holds that number on B, and the restore fails with `tty: Unable to open dev/ptmx with specified index 14`. The fix in `b4.sh`: inside the private restore mount ns, mount `devpts -o newinstance` on `/dev/pts` and bind its `ptmx` over `/dev/ptmx`. The index is then always free. Re-tested with `COLLIDE=1`: PASS. The cost is that the restored session's ptys live in that private devpts. A second move (B -> C) must run criu dump via `nsenter --mount` into that ns; this is not tried yet.
5. **The unix socket the client attaches to needs no special handling.** CRIU re-binds the listening socket at its path, and B's client connects to it. This holds whether a stale socket file exists at that path (tested with `KEEP_SOCK=1` locally) or not (laptop). Precondition: **no client may be attached at dump time**, because a connected client is an external unix peer that CRIU cannot dump. The driver detaches first. A real tool would make the holder drop its clients on a "freeze" message.
6. **The B client is a different tmux build than the server.** The laptop's tmux 3.8a client talks to the restored archserver 3.8 server, which runs with A's binary bound in. The protocol version matched; with a protocol bump it would not.
7. **ssh-agent.** The session is started with `env -i`, so ssh has no `SSH_AUTH_SOCK`. An ssh that holds an agent connection would hold a unix socket to a process outside the tree, and the dump would fail. This was not tested, only avoided. A real user's ssh usually has this connection. It needs `--ext-unix-sk` or agent forwarding through the holder.

## A real GUI terminal (gnome-terminal, kitty, ...)

**The emulator stays local and only reattaches. This is the right architecture.** gnome-terminal-server owns the pty master and also holds a Wayland/X connection, D-Bus and GPU state. None of these can move to another machine's screen, and the README already says the same about Chrome. What moves is everything below the pty master: holder + shell + children. On B, a fresh local window runs the attach client (`term.py attach SOCK` or `tmux attach`). The client sends its window size on attach, and the holder sets it with TIOCSWINSZ, so the shell and the remote side get SIGWINCH.

What that requires:
- **Shells start under a holder from the beginning.** A terminal profile's command is `holder + attach`, or simply tmux. A shell started directly on gnome-terminal's pty has its pty master outside the tree. CRIU can dump it with `--shell-job` / `--external tty`, and on restore hand it a new pty via `--inherit-fd`, which would "adopt" an unwrapped shell. Untested. It is the next thing to try if wrapping every shell is unacceptable.
- **Screen fidelity:** `term.py` replays raw bytes, which is fine for a shell. For full-screen apps (vim, htop), the replay may not contain a full redraw. tmux keeps a real screen model and redraws on attach, so it is the better holder. Its tree is also smaller (3.6 vs 7.7 MB). Recommendation: use tmux as the holder when the user already runs it. Otherwise use our holder with a VT model (pyte, or a small C holder; the Python heap is most of the image).

## Files

| file | what |
|---|---|
| term.py | pty holder, interactive `attach`, scripted `drive` (own holder) and `tdrive` (tmux) |
| run4.sh | A side and orchestration. Env: B_HOST=local\|arch, HOLDER=pty\|tmux, B_IP/S_IP, BEAM, KEEP_SOCK, COLLIDE |
| b4.sh | B side: receive, restore (private mount ns + devpts), attach a new client and verify |
| beamz.py | beam.py with zlib |
| batch4.sh | several runs, one summary line each |
| clean4.sh | reset after a failed run (`all` also kills run4.sh itself; patterns anchored at argv[0]) |
