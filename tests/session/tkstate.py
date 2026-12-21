# A tiny X app with in-memory state for session tests. It shows a counter that ticks every
# 100 ms, a random token drawn at start, and whatever was typed into the entry. State is also
# printed on stdout when asked through a UDP socket bound to the session address (port 47201):
# "state" -> json. The socket is bound once at start and kept, so it must survive the move.
import json, os, random, socket, sys, tkinter as tk
tok = os.urandom(4).hex()
port = int(os.environ.get("TK_PORT", "47201"))
u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); u.bind(("0.0.0.0", port)); u.setblocking(False)
root = tk.Tk(); root.geometry("+0+0"); root.title("tkstate")
n = tk.IntVar(value=0); lab = tk.Label(root, font=("Monospace", 28), bg="white", width=22); lab.pack()  # fixed width: the ticking text never resizes it
ent = tk.Entry(root, font=("Monospace", 20), width=30, insertofftime=0); ent.pack(); ent.focus_force()  # no blink: stable screenshots
cv = tk.Canvas(root, width=600, height=200, bg="#203040"); cv.pack()
seq = [random.random() for _ in range(5)]
def tick():
    n.set(n.get() + 1); lab.config(text=f"{tok} n={n.get()}")
    try:
        data, peer = u.recvfrom(100)
        u.sendto(json.dumps({"token": tok, "n": n.get(), "text": ent.get(), "seq": seq, "pid": os.getpid()}).encode(), peer)
    except BlockingIOError: pass
    root.after(100, tick)
for i, v in enumerate(seq): cv.create_rectangle(20 + i * 110, 190 - v * 170, 110 + i * 110, 190, fill="#e0a020")
tick(); root.mainloop()
