# Hibernate a GPU process to disk

Goal: freeze a running process, GPU state included, write it to disk, free its
VRAM, and resume it later with nothing lost. Consumer: gpu-share, which wants
to push GPU users out of the way for a phone call and bring them back after.

Tools: NVIDIA `cuda-checkpoint` 620.70.06 (matches the driver; downloaded to
/mnt/offload/seethis-gpu, not yet installed by ownbox) and CRIU 4.3.1, whose
`cuda_plugin.so` calls cuda-checkpoint during dump/restore. RTX 4060, driver 620.70.06.

Workload: `train.py`, a deterministic torch 2.14 / CUDA 13 training loop with
a 1 GB VRAM ballast (1258 MiB per nvidia-smi). Two clean runs are
byte-identical (`reference.sh`), so any state lost in a resume shows as a diff.

## Results (2026-12-20)

| Test | What happens | VRAM during | Time | Output vs reference |
|---|---|---|---|---|
| A: park in RAM (`cuda-checkpoint --toggle`) | process stays alive, blocks on its next CUDA call | 0 (process gone from nvidia-smi) | not measured | identical, 300/300 |
| B: hibernate to disk (`criu dump`, process killed) then `criu restore -d` | process gone, restored with the same PID 5 s later | 0 | dump 3.6 s, restore 3.1 s | identical, 300/300 |

| C: llama-server (turbo3 build, qwen3 4B q4_K_M, 3366 MiB VRAM) hibernated to disk mid-stream, `--tcp-established` | streaming client on the same host sees a 20 s pause, then the rest | 0 | dump 7.8 s, restore 4.5 s | 2000/2000 tokens identical to an uninterrupted temperature-0 run; /health ok after |

Repeated timings on that llama-server (3.4 GB VRAM):

| Mode | Out | Back | Costs while away |
|---|---|---|---|
| park in RAM (`cuda-checkpoint --toggle`), 3 runs | 1.30-1.32 s | 0.54-0.55 s | 3.9 GB RSS (VRAM copied to host) |
| hibernate to disk (`criu dump` / `restore -d`), 3 runs | 7.8-8.1 s | 4.5-10.9 s | 3.9 GB of image on /mnt/offload (loop file on NTFS) |

Image for B: 2.1 GB on disk for a 1.26 GB VRAM process (VRAM contents + host memory of torch).

## systemd units (spikes D, E) and the CLI

- D: a dump of a unit's MainPID looks like a crash, and `Restart=on-failure` starts a fresh copy. A runtime drop-in with `Restart=no` before the dump prevents that (the unit goes `failed`, nothing restarts).
- D: resuming with a one-shot runtime `ExecStart=criu restore` (no `-d`) put the process back inside the unit's cgroup. But criu then stayed as main for the workload's whole life, and its cgroup yard stayed mounted inside the image dir, so the image could not be deleted.
- Final: `Type=forking` + `PIDFile` + `criu restore -d --pidfile`. systemd adopts the restored root as MainPID (same PID as before). The user manager timed out on a root-owned 0600 PID file, so it now lives in $XDG_RUNTIME_DIR and is chowned in the same ExecStart.
- E: a unit logging to the journal fails to dump: "Can't dump half of stream unix connection ... peer name: /run/systemd/journal/stdout". Fix: find those sockets (`ss -xn`, local `/run/systemd/journal/stdout`, peer inode in our fds), dump with `--external unix[INO]`, restore with `--inherit-fd fd[1]:socket:[INO]`. The restorer's stdout is a fresh journal stream (systemd's for a unit, `systemd-cat` for a bare PID). `SyslogIdentifier` is set to the original program name, or lines would show as `sudo`.
- `selftest.sh` (bare PID park + hibernate, journal-logging unit with a pipe tree, hibernate) passes, ~90 s. 1000-step unit run: identical.

## Not tested yet
- ollama: the runner is a child of the ollama daemon (a root system service); dumping only the runner would break ollama's state. Needs whole-tree handling.
- Image directory on NVMe instead of the NTFS-backed loop (root has little free space).
- Restore needs the original PID free; listening ports must be free.
- Multi-process GPU users, NCCL, CUDA IPC, Vulkan/OpenGL users (cuda-checkpoint is CUDA only).
