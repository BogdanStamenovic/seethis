#!/bin/bash
# Start a standalone llama-server (not gpu-share's) for hibernation tests.
# Port 18080 so it never collides with gpu-share (:11434-11437).
exec setsid /home/bodas/data/llama-turbo3/build/bin/llama-server \
  -m "$(cat /mnt/offload/seethis-gpu/model.path)" -ngl 99 -c 4096 \
  --host 127.0.0.1 --port 18080 -np 1 --no-webui \
  > /mnt/offload/seethis-gpu/llm.log 2>&1 < /dev/null
