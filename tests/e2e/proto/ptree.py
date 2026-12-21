import os, sys
k = {}
for p in os.listdir('/proc'):
    if p.isdigit():
        try: k.setdefault(int(open(f'/proc/{p}/stat').read().rsplit(')', 1)[1].split()[1]), []).append(int(p))
        except OSError: pass
o, t = [], [int(sys.argv[1])]
while t: x = t.pop(); o.append(x); t += k.get(x, [])
print(' '.join(map(str, o)))
