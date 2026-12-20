import json, sys, time
for line in sys.stdin:
    if line.startswith("data: "):
        d = json.loads(line[6:])
        print(f"{time.time():.3f}\t{json.dumps(d.get('content', ''))}", flush=True)
