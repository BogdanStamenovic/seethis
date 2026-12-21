# Plays an endless 440 Hz tone through pacat (PulseAudio client) and answers "state" on UDP 47203
# with the number of frames written, so a test can see the stream kept running across a move.
import json, math, os, socket, struct, subprocess, threading
p = subprocess.Popen(["pacat", "--raw", "--format=s16le", "--rate=48000", "--channels=1", "--latency-msec=100",
                      "--client-name=seethis-tone"], stdin=subprocess.PIPE)
st = {"frames": 0, "tok": os.urandom(4).hex(), "pid": os.getpid()}
def play():
    period = [int(12000 * math.sin(2 * math.pi * 440 * i / 48000)) for i in range(48000 // 440 * 440)]
    buf = struct.pack(f"<{len(period)}h", *period)
    while True:
        p.stdin.write(buf); p.stdin.flush(); st["frames"] += len(period)
threading.Thread(target=play, daemon=True).start()
u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); u.bind(("0.0.0.0", 47203))
while True:
    d, peer = u.recvfrom(64); u.sendto(json.dumps(st).encode(), peer)
