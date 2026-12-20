# seethis

seethis moves a running application, with its live state, from one of your devices to another. That includes open network connections. Once the move is done, the source device can be switched off.

Status: **early spike.** There is no beam command yet. The `seethis` launcher checks prerequisites and runs the experiments that test whether the core mechanisms work.

## How it is meant to work

- **Processes** (terminals, shells, CLI programs): [CRIU](https://criu.org) freezes the process, including established TCP connections (`--tcp-established`), and restores it on the target device. There is no runtime overhead: nothing wraps your apps until the moment you move one.
- **Connections to your own servers** (on your tailnet / WireGuard): the target device takes over the source's WireGuard identity. WireGuard follows the new address by itself, so the TCP session continues. Nothing sits in the middle.
- **Same LAN**: the target takes over the source's address.
- **Browsers**: carry the logged-in profile (cookies, storage, and the keyring key that encrypts Chrome's cookies). Freezing a whole Chrome is an open question.

## Measured so far

`spike/run.sh` (needs root, `criu`, and Python with `pyroute2` and `cryptography` in `spike/.venv`): network namespaces simulate a server, device A and device B, each on its own subnet. An SSH client streams 300 lines from the server over WireGuard. Partway through, the client is frozen in A, A is deleted, and the client is restored in B.

| | |
|---|---|
| Runs | 4/4 passed |
| Lines received | 300/300, contiguous, no reconnect |
| Freeze to resume | 0.134 s |

`spike/run2.sh` repeats the test, but device B is a separate QEMU VM: its own kernel instance (different boot id), its own 1 GiB of RAM, reached over a virtual NIC. It boots the host kernel and sees the host filesystem through [virtme-ng](https://github.com/arighi/virtme-ng), so binaries match. The CRIU image is held in tmpfs on both sides and sent over TCP encrypted with ChaCha20-Poly1305, never touching disk. For now the key comes from a shared file.

| | |
|---|---|
| Runs | 4/4 passed |
| Lines received | 300/300, contiguous, no reconnect |
| Image size | 1.7 MB (ssh client) |
| CRIU dump | 0.019 s |
| Freeze to first new line on B | 0.69–0.70 s (host clock; the VM clock is offset, so guest timestamps are not used) |

`spike/run3.sh` (`seethis spike device HOST`) moves the session to a **real second machine**. In the measured runs, A was archserver on a home network and B was a laptop on a phone hotspot (172.20.10.3, behind carrier NAT), reached over Tailscale. The server and A run in network namespaces on archserver. The server's WireGuard socket listens on the host's Tailscale IP. A runs Arch glibc 2.44 build r78 and the laptop build r95, so the machines do **not** have matching packages.

How the package mismatch is handled: before the freeze, A hashes the executable and every file it has mapped (19 files for the ssh client) against B. The ones that differ (7: the glibc family, libcrypto, libzstd, locale-archive, 14 MB) are sent to B ahead of the freeze. After the freeze, only the CRIU image and the open regular files are sent (1.7 MB). B restores inside a private mount namespace with A's copies bind-mounted over its own, so the restored process sees exactly what it had on A and B's system stays untouched.

| run | dump on A | transfer during freeze | restore on B | freeze → first new line on B |
|---|---|---|---|---|
| 1 | 0.028 s | 2.30 s | 0.152 s | 3.34 s |
| 2 | 0.025 s | 0.96 s | 0.165 s | 1.59 s |
| 3 | 0.019 s | 1.01 s | 0.161 s | 1.54 s |
| 4 | 0.019 s | 1.60 s | 0.168 s | 3.25 s |

All 4 runs: 300/300 lines contiguous, no reconnect. In every run the server's WireGuard peer endpoint moved from A (`127.0.0.1:<port>`) to the laptop (`100.103.46.118:<port>`) by itself. The last column compares two NTP-synced clocks. The transfer goes over a Tailscale DERP relay at about 1–2 MB/s, and that relay accounts for most of the time. Earlier versions of the run, measured on the way:

| version | payload during freeze | freeze → resume |
|---|---|---|
| ship every mapped file | 19 MB | 20.4 s (TCP retransmit backoff on the server) |
| ship only files that differ | 15.7 MB | 4.8–6.4 s, and 2 of 3 runs hit a 10 s send timeout |
| pre-stage differing files (current) | 1.7 MB | 1.5–3.3 s |

### A direct path through two carrier NATs (`spike/punch/`)

The Tailscale path between the machines was relayed (DERP) because both sit behind carrier-grade NAT. The home router's WAN address, read over UPnP, is 10.8.209.123, which is private, so port forwarding on the router cannot help. Tailscale's netcheck shows the home NAT keeps one mapping for all destinations ("easy"), while the phone hotspot's NAT changes it per destination ("hard"). Tailscale relays in that combination.

`punch.py` handles it with a birthday-paradox punch. STUN (stun.l.google.com) tells each side its public address and is not used for anything else. Over ssh, the laptop learns home's public endpoint and opens 256 UDP sockets sending to it, while home sprays probes at random ports on the laptop's public IP until one reaches an open mapping. `link.sh HOST` then puts a host-to-host WireGuard link (`wgL`, 10.77.0.1 ↔ 10.77.0.2) on exactly the punched ports.

| | |
|---|---|
| Punch attempts | 4/4 direct, after 0.04 / 0.13 / 0.64 / 1.81 s (64–2112 probes) |
| RTT over the direct link vs the relay | 31 ms vs 53 ms average (5 pings each) |
| Spike 3 over the direct link | 300/300 lines; transfer during freeze 0.63 s; freeze → first new line 1.55 s; server peer endpoint moved to 10.77.0.2 |

The link needs MTU 1280. At the default 1420, big packets vanished on the mobile carrier and an ssh transfer stalled at 0.03 MB/s.

### Chrome (`spike/chrome/`, details and dead ends in `spike/chrome/NOTES.md`)

Two approaches, both tested from archserver to the laptop with a test profile logged into a local test site. Real profiles and keyrings were not touched.

**1. Carry the profile (graceful close).** Chrome on A closes cleanly (0.16–0.19 s), the profile (1.8 MB without caches) is beamed over, and B starts Chrome on it with `--restore-last-session`. 5/5 runs passed: same 4 tabs, still logged in (the server saw the cookie arrive from the laptop), localStorage and sessionStorage, the form draft, and the session-only cookie. A ran Chrome 157 and B Chrome 159, which upgraded the profile without trouble. Copying a profile while Chrome is still running does not work: cookies reach disk only about every 30 s, and B treats the copy as crashed. The test profile uses `--password-store=basic` (fixed key, `v10` cookies). A real keyring profile (`v11`) also needs the "Chrome Safe Storage" secret moved, which is not built yet.

**2. Freeze the whole running Chrome (CRIU).** 17–18 processes came back on the laptop with the same tabs, cookies, local and session storage, the form draft, and an in-memory JavaScript variable. A request from the restored page was accepted as logged in.

| run | dump | restore | pre-staged | during freeze (zstd) | freeze → running on B |
|---|---|---|---|---|---|
| headless #1 | 0.37 s | 0.45 s | 10.5 MB | 51.0 MB | 8.5 s |
| headless #2 | 0.38 s | 0.49 s | 10.5 MB | 51.2 MB | 8.7 s |
| headed, on Xvfb, X server frozen with it | 0.41 s | 0.63 s | 14.8 MB | 53.0 MB | 10.2 s |

Requirements found the hard way: `--no-sandbox` (CRIU cannot dump the sandbox's nested PID namespace, a real security cost), no GPU (Xvfb without GLX; `/dev/dri` cannot be dumped), Chrome in its own netns and IPC namespace (otherwise a QUIC socket bound to A's LAN address cannot be recreated on B), crashpad reparented into the tree, `--file-locks`, `--ghost-limit 64M`. TCP connections to the site are closed on restore and Chrome reconnects.

### Interactive terminal, mid-typing (`spike/term/`, details in `spike/term/NOTES.md`)

Setup: a local bash in a pty, ssh'd over our WireGuard into the server, with a command half typed. That session moves to the laptop. A new client attaches there and sees the old screen and the partial line, and pressing Enter runs the command on the same remote shell over the same TCP connection. Exiting the remote shell shows the local bash with its env and cwd intact, now running on the laptop. 16 laptop runs passed; the one failure was a port clash in the test, since fixed.

The pty master belongs to a holder process, either `term.py holder` (about 100 lines of stdlib Python, replays the last 256 KiB to a new client) or a tmux server. CRIU dumps holder + bash + ssh as one tree and re-binds the holder's unix socket at its path. No client may be attached at dump time. A real GUI terminal stays on its own machine and only reattaches: the emulator holds the display, D-Bus and GPU, which cannot move. Everything below the pty master moves.

| B and path | holder | freeze → usable on B |
|---|---|---|
| same box, fresh netns | pty / tmux | 0.35 / 0.33–0.35 s |
| laptop, direct link (`wgL`) | pty / tmux | 1.64 / 0.86 s |
| laptop, Tailscale relay | pty / tmux | 0.84–1.35 / 0.84–0.96 s |
| laptop, congested relay (40–130 KB/s) | pty / tmux | 43–51 / 14.5–17 s, and ssh still survived |

Dump (0.03 s) and restore (0.15–0.36 s) stay constant, so transfer accounts for all the variance. The tmux tree is 0.57 MB compressed and the pty tree 1.7 MB. B restores with a fresh `devpts` instance, because CRIU recreates the pty with A's number, and if B already uses that number the restore fails.

## Install

```
ownbox install seethis
seethis check
```

`ownbox install` installs the system dependencies (`criu`, `iproute2`, `util-linux`, `openssh`, `procps`, `sudo`; `qemu`, `tailscale` and `curl` are optional) and builds the Python venv. `seethis check` lists what is still missing, including whether the kernel supports CRIU and WireGuard.

## Usage

```
seethis check                 prerequisites on this machine
seethis spike lan             spike 1 (network namespaces on one box)
seethis spike vm              spike 2 (into a QEMU VM)
seethis spike device HOST     spike 3 (to another machine over Tailscale)
```

The spikes need passwordless `sudo`. For `spike device`, HOST must be reachable by `ssh HOST`, run seethis installed at the same path (same user, `ownbox install seethis`), and have passwordless sudo.

## Limitations

- Open files are copied to B at freeze time, which is fine for a small output file. Large or shared files (a database, a project tree) need real syncing, which does not exist yet.
- Library mismatch is handled by shipping A's copies (see spike 3). A first move of a big program costs its differing libraries once. Kernels must still be compatible: 7.3.4 to 7.3.8 worked.
- The direct path (`spike/punch/`) still needs signaling to exchange public endpoints (ssh over Tailscale here) and STUN to learn them. Neither carries data, but both are needed to set up the link. Hole punching is probabilistic: 4/4 so far on one pair of networks. A carrier that rate-limits or randomizes more aggressively could defeat it. The `wgL` link is not yet persistent or automatic; `link.sh` sets it up by hand and it lasts until reboot.
- Terminals: the shell must start under a holder (tmux or `term.py`). Adopting a shell started directly in gnome-terminal is untested. An ssh-agent connection outside the moved tree would block the dump (the spike runs ssh without an agent). Moving a second time, from B onward, is untested.
- Key exchange and device pairing do not exist yet: the spike uses a shared key file.
- CRIU needs both devices to run Linux on the same CPU architecture, with compatible kernels and libraries.
- A long-lived connection to a server you do not control cannot survive a move to a different network once the source is switched off, because no one is left to receive its packets. Such connections reconnect instead, with sessions and cookies carried over.
- Chrome, whole-process freeze: only without the sandbox and without a GPU, in a virtual X server that moves with it. Seeing it on B would need a VNC-style viewer, which does not exist yet. Each move sends about 51 MB, against 1.8 MB for a profile carry. Profile carry with a real keyring (`v11` cookies) is not built yet.

## License

MIT
