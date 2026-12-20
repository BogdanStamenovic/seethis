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
- The spike-3 path between the machines was a Tailscale DERP relay, a third-party server (end-to-end encrypted). A direct path, with no middleman, needs a reachable port on one side (router port forward, IPv6, or NAT hole punching). None is set up yet.
- Only a non-interactive ssh client has been moved. A process with a terminal window attached has not been tried.
- Key exchange and device pairing do not exist yet: the spike uses a shared key file.
- CRIU needs both devices to run Linux on the same CPU architecture, with compatible kernels and libraries.
- A long-lived connection to a server you do not control cannot survive a move to a different network once the source is switched off, because no one is left to receive its packets. Such connections reconnect instead, with sessions and cookies carried over.
- Chrome has not been tried. A frozen browser also holds a live connection to the display, which cannot move to another machine's screen.

## License

MIT
