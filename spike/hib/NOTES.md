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

## Not tested yet
- ollama: the runner is a child of the ollama daemon (a root system service); dumping only the runner would break ollama's state. Needs whole-tree handling.
- Image directory on NVMe instead of the NTFS-backed loop (root has little free space).
- systemd-managed services: a dumped MainPID looks like an exit, so Restart= would start a fresh copy.
- Restore needs the original PID free; listening ports must be free.
- Multi-process GPU users, NCCL, CUDA IPC, Vulkan/OpenGL users (cuda-checkpoint is CUDA only).
