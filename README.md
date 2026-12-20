# seethis

seethis moves a running application, with its live state, from one of your devices to another. That includes open network connections. Once the move is done, the source device can be switched off.

Status: **early spike.** There is no tool yet, only experiments that check whether the core mechanisms work.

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

## Limitations

- Device B so far is a VM on the same host that shares its filesystem, so open files (the output file here) are already present on B. Moving or syncing open files between real machines is untested, and so is a physical second machine.
- CRIU checks that the binaries and libraries a process has mapped are the same files on B. Both devices need matching package versions for whatever is moved.
- Key exchange and device pairing do not exist yet: the spike uses a shared key file.
- CRIU needs both devices to run Linux on the same CPU architecture, with compatible kernels and libraries.
- A long-lived connection to a server you do not control cannot survive a move to a different network once the source is switched off, because no one is left to receive its packets. Such connections reconnect instead, with sessions and cookies carried over.
- Interactive terminals (with a terminal window attached) and Chrome have not been tried yet.

## License

MIT
