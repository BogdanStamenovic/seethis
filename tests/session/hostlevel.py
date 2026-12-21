# RMS of what a sink of this machine plays (default: the default sink), read from its monitor for SECONDS.
# Usage: hostlevel.py [SECONDS] [SINK]
import array, math, subprocess, sys
sec = float(sys.argv[1]) if len(sys.argv) > 1 else 1.0
sink = sys.argv[2] if len(sys.argv) > 2 else subprocess.run(["pactl", "get-default-sink"], capture_output=True, text=True).stdout.strip()
mon = sink + ".monitor"
p = subprocess.Popen(["parec", "-d", mon, "--raw", "--format=s16le", "--rate=48000", "--channels=1"], stdout=subprocess.PIPE)
data = p.stdout.read(int(96000 * sec)); p.kill()
a = array.array("h", data[: len(data) // 2 * 2])
print(round(math.sqrt(sum(x * x for x in a) / max(1, len(a))), 1))
