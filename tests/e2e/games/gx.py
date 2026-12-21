"""X helper for the game tests: screenshots, XTest input, frame comparison. Runs under the games venv
(python-xlib, pillow). Talks to a display as an ordinary X client, so it is NOT part of the moved tree:
connect, act, disconnect (a client still connected at dump time would be an external socket).

  gx.py shot DISPLAY OUT.png                     root-window grab
  gx.py keys DISPLAY SPEC...                     SPEC: name | name:down | name:up | sleep:SECONDS | type:TEXT
  gx.py diff A.png B.png                         prints fraction of differing pixels and mean abs diff
  gx.py hash DISPLAY                             sha256 of the current frame (raw pixels)
  gx.py thumb DISPLAY                            JSON: sha256 + 160x100 grayscale thumbnail (hex), for diffs elsewhere
"""
import hashlib
import sys
import time

from Xlib import X, XK, display
from Xlib.ext import xtest


def grab(d):
    root = d.screen().root
    g = root.get_geometry()
    raw = root.get_image(0, 0, g.width, g.height, X.ZPixmap, 0xFFFFFFFF).data
    return g.width, g.height, raw


def to_png(w, h, raw, out):
    from PIL import Image
    Image.frombytes("RGB", (w, h), raw, "raw", "BGRX").save(out)


def keycode(d, name):
    if len(name) == 1:
        sym = XK.string_to_keysym(name) or ord(name)
    else:
        sym = XK.string_to_keysym(name)
    if not sym:
        raise SystemExit(f"unknown key {name}")
    return d.keysym_to_keycode(sym)


SHIFTED = {"<": "less", ">": "greater", "?": "question", "!": "exclam", "@": "at", "#": "numbersign",
           "$": "dollar", "%": "percent", "^": "asciicircum", "&": "ampersand", "*": "asterisk",
           "(": "parenleft", ")": "parenright", "_": "underscore", "+": "plus", ":": "colon", "\"": "quotedbl",
           "{": "braceleft", "}": "braceright", "|": "bar", "~": "asciitilde"}
PLAIN = {" ": "space", ".": "period", ",": "comma", "/": "slash", "-": "minus", "=": "equal", ";": "semicolon",
         "'": "apostrophe", "\n": "Return", "[": "bracketleft", "]": "bracketright", "\\": "backslash", "`": "grave"}


def press(d, kc, shift=False):
    sh = d.keysym_to_keycode(XK.XK_Shift_L)
    if shift:
        xtest.fake_input(d, X.KeyPress, sh)
    xtest.fake_input(d, X.KeyPress, kc)
    xtest.fake_input(d, X.KeyRelease, kc)
    if shift:
        xtest.fake_input(d, X.KeyRelease, sh)
    d.sync()


def keys(d, specs):
    for s in specs:
        if s.startswith("sleep:"):
            time.sleep(float(s[6:]))
        elif s.startswith("type:"):
            for ch in s[5:]:
                if ch in SHIFTED:
                    press(d, keycode(d, SHIFTED[ch]), True)
                elif ch.isupper():
                    press(d, keycode(d, ch.lower()), True)
                else:
                    press(d, keycode(d, PLAIN.get(ch, ch)))
                time.sleep(0.02)
        elif s.endswith(":down"):
            xtest.fake_input(d, X.KeyPress, keycode(d, s[:-5])); d.sync()
        elif s.endswith(":up"):
            xtest.fake_input(d, X.KeyRelease, keycode(d, s[:-3])); d.sync()
        else:
            press(d, keycode(d, s))
            time.sleep(0.03)


def diff(a, b):
    from PIL import Image, ImageChops
    ia, ib = Image.open(a).convert("RGB"), Image.open(b).convert("RGB")
    if ia.size != ib.size:
        return 1.0, 255.0
    dd = ImageChops.difference(ia, ib).convert("L")
    hist = dd.histogram()
    n = ia.size[0] * ia.size[1]
    changed = n - hist[0]
    mean = sum(i * c for i, c in enumerate(hist)) / n
    return changed / n, mean


def main(argv):
    cmd = argv[0]
    if cmd == "diff":
        frac, mean = diff(argv[1], argv[2])
        print(f"{frac:.6f} {mean:.3f}")
        return 0
    d = display.Display(argv[1])
    try:
        if cmd == "shot":
            to_png(*grab(d), argv[2])
        elif cmd == "hash":
            print(hashlib.sha256(grab(d)[2]).hexdigest())
        elif cmd == "thumb":
            import json
            from PIL import Image
            w, h, raw = grab(d)
            im = Image.frombytes("RGB", (w, h), raw, "raw", "BGRX").convert("L").resize((160, 100), Image.BILINEAR)
            print(json.dumps({"sha256": hashlib.sha256(raw).hexdigest(), "w": w, "h": h, "thumb": im.tobytes().hex()}))
        elif cmd == "keys":
            keys(d, argv[2:])
        else:
            raise SystemExit(__doc__)
    finally:
        d.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
