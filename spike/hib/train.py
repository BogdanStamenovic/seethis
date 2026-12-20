"""Deterministic GPU training loop used to test hibernation.

Logs one line per step: step, loss, wall time, and a checksum of the weights.
A clean run and a hibernated-then-resumed run must print identical
(step, loss, checksum) sequences; only the wall time may jump.
"""
import sys, time, torch

torch.manual_seed(0)
dev = "cuda"
ballast_gb = float(sys.argv[1]) if len(sys.argv) > 1 else 1.0
steps = int(sys.argv[2]) if len(sys.argv) > 2 else 10**9
# Ballast stands in for model weights / KV cache, so VRAM use is visible.
ballast = torch.randn(int(ballast_gb * 2**30 / 4), device=dev)
model = torch.nn.Sequential(torch.nn.Linear(512, 1024), torch.nn.ReLU(),
                            torch.nn.Linear(1024, 1)).to(dev)
opt = torch.optim.Adam(model.parameters(), lr=1e-3)
x = torch.randn(4096, 512, device=dev)
y = x[:, :8].sum(1, keepdim=True).sin()
for step in range(steps):
    opt.zero_grad()
    loss = torch.nn.functional.mse_loss(model(x), y)
    loss.backward()
    opt.step()
    ck = sum(p.double().sum().item() for p in model.parameters()) + ballast[:1000].double().sum().item()
    print(f"{step} {loss.item():.9f} {ck:.9f} {time.time():.3f}", flush=True)
    time.sleep(0.05)
