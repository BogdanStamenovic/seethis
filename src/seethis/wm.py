"""seethis-wm: the window manager inside a GUI session. It runs in the session tree (an ordinary X
client of the session's Xvnc), so CRIU moves it along with the app.

Rules, chosen so the app looks like a native window in the viewer:
- a main window (no WM_TRANSIENT_FOR, type normal) fills the display, and keeps filling it when the
  display is resized (the viewer's window resize reaches Xvnc as a RandR change)
- a window with a fixed size (min size == max size in WM_NORMAL_HINTS, as many games set) is not
  stretched: it is centered on the display at its own size
- dialogs, transients, utility and splash windows keep their size, centered over their parent
- the newest mapped window gets the focus; a click focuses and raises the window clicked
- override-redirect windows (menus, tooltips, popups) are never touched
Main windows are marked _NET_WM_STATE_MAXIMIZED_{VERT,HORZ}, so client-side decorations (GTK, Chrome)
drop their rounded corners and resize borders.

Usage (by the session supervisor): DISPLAY=:N python -I wm.py
"""
import os, sys

try:
    from Xlib import X, Xatom, display, error
    from Xlib.protocol import event
except ImportError as e:  # the session still runs, apps sit at their own size
    print(f"seethis-wm: not started: {e} (python-xlib missing from seethis's venv)", flush=True)
    sys.exit(3)

DIALOG_TYPES = ("DIALOG", "UTILITY", "SPLASH", "TOOLBAR", "MENU", "NOTIFICATION")


class WM:
    def __init__(self):
        self.d = display.Display()
        self.errors: list = []
        self.d.set_error_handler(self.on_error)
        self.root = self.d.screen().root
        self.atom = lambda n: self.d.intern_atom(n)
        self.stack: list[int] = []  # managed window ids, newest last
        self.kind: dict[int, str] = {}  # wid -> "main" | "fixed" | "dialog"
        self.root.change_attributes(event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask
                                    | X.StructureNotifyMask)
        self.d.sync()
        if any(isinstance(e, error.BadAccess) for e in self.errors):
            print("seethis-wm: another window manager is running", flush=True)
            sys.exit(3)
        self.errors = None  # from here on, errors are windows that vanished between events
        self.advertise()
        for w in self.root.query_tree().children:  # windows mapped before we started (or restored)
            try:
                a = w.get_attributes()
            except error.XError:
                continue
            if not a.override_redirect and a.map_state == X.IsViewable:
                self.manage(w)
        print("seethis-wm: ready", flush=True)

    def on_error(self, err, req):
        if self.errors is not None:
            self.errors.append(err)

    def advertise(self):
        check = self.root.create_window(-1, -1, 1, 1, 0, X.CopyFromParent)
        win = self.atom("WINDOW")
        for w in (self.root, check):
            w.change_property(self.atom("_NET_SUPPORTING_WM_CHECK"), win, 32, [check.id])
        check.change_property(self.atom("_NET_WM_NAME"), self.atom("UTF8_STRING"), 8, b"seethis-wm")
        names = ["_NET_ACTIVE_WINDOW", "_NET_WM_STATE", "_NET_WM_STATE_MAXIMIZED_VERT",
                 "_NET_WM_STATE_MAXIMIZED_HORZ", "_NET_WM_WINDOW_TYPE", "_NET_SUPPORTING_WM_CHECK"]
        self.root.change_property(self.atom("_NET_SUPPORTED"), Xatom.ATOM, 32, [self.atom(n) for n in names])

    def size(self):
        g = self.root.get_geometry()
        return g.width, g.height

    def classify(self, w) -> str:
        try:
            if w.get_wm_transient_for():
                return "dialog"
            t = w.get_full_property(self.atom("_NET_WM_WINDOW_TYPE"), Xatom.ATOM)
            if t:
                names = [self.d.get_atom_name(a) for a in t.value]
                if any(n.endswith(s) for n in names for s in DIALOG_TYPES):
                    return "dialog"
            h = w.get_wm_normal_hints()
            if h and h.flags & 0x10 and h.flags & 0x20 and h.min_width and \
                    (h.min_width, h.min_height) == (h.max_width, h.max_height):
                return "fixed"
        except error.XError:
            pass
        return "main"

    def place(self, w, kind=None):
        kind = kind or self.kind.get(w.id, "main")
        W, H = self.size()
        try:
            if kind == "main":
                w.configure(x=0, y=0, width=W, height=H, border_width=0)
                st = self.atom("_NET_WM_STATE")
                w.change_property(st, Xatom.ATOM, 32, [self.atom("_NET_WM_STATE_MAXIMIZED_VERT"),
                                                       self.atom("_NET_WM_STATE_MAXIMIZED_HORZ")])
                self.notify(w, 0, 0, W, H)
                return
            g = w.get_geometry()
            px, py, pw, ph = 0, 0, W, H
            parent = w.get_wm_transient_for() if kind == "dialog" else None
            if parent:
                try:
                    pg = parent.get_geometry()
                    px, py, pw, ph = pg.x, pg.y, pg.width, pg.height
                except error.XError:
                    pass
            x = max(0, min(px + (pw - g.width) // 2, W - g.width))
            y = max(0, min(py + (ph - g.height) // 2, H - g.height))
            w.configure(x=x, y=y, border_width=0)
            self.notify(w, x, y, g.width, g.height)
        except error.XError:
            pass

    def notify(self, w, x, y, wd, ht):
        """ICCCM: a client whose request was changed by the WM is told where it really is."""
        w.send_event(event.ConfigureNotify(window=w, event=w, x=x, y=y, width=wd, height=ht, border_width=0,
                                           above_sibling=X.NONE, override=False), X.StructureNotifyMask)

    def manage(self, w):
        if w.id in self.kind:
            return
        self.kind[w.id] = self.classify(w)
        try:
            w.change_attributes(event_mask=X.StructureNotifyMask)
            w.grab_button(X.AnyButton, X.AnyModifier, True, X.ButtonPressMask, X.GrabModeSync,
                          X.GrabModeAsync, X.NONE, X.NONE)
        except error.XError:
            pass
        self.place(w)
        try:
            w.map()
        except error.XError:
            pass
        self.focus(w)

    def focus(self, w):
        if w.id in self.stack:
            self.stack.remove(w.id)
        self.stack.append(w.id)
        try:
            w.configure(stack_mode=X.Above)
            w.set_input_focus(X.RevertToPointerRoot, X.CurrentTime)
            self.root.change_property(self.atom("_NET_ACTIVE_WINDOW"), self.atom("WINDOW"), 32, [w.id])
        except error.XError:
            pass

    def forget(self, wid):
        self.kind.pop(wid, None)
        if wid in self.stack:
            self.stack.remove(wid)
            if self.stack:
                self.focus(self.d.create_resource_object("window", self.stack[-1]))

    def run(self):
        while True:
            e = self.d.next_event()
            t = e.type
            if t == X.MapRequest:
                self.manage(e.window)
            elif t == X.ConfigureRequest:
                w = e.window
                if self.kind.get(w.id) == "main":
                    self.place(w)  # main windows stay full size whatever they ask for
                else:
                    kw = {}
                    for bit, k in ((X.CWX, "x"), (X.CWY, "y"), (X.CWWidth, "width"), (X.CWHeight, "height"),
                                   (X.CWBorderWidth, "border_width"), (X.CWStackMode, "stack_mode")):
                        if e.value_mask & bit:
                            kw[k] = getattr(e, k)
                    try:
                        w.configure(**kw)
                    except error.XError:
                        pass
                    if w.id in self.kind and e.value_mask & (X.CWWidth | X.CWHeight):
                        self.place(w)  # keep a resized dialog / fixed window centered
            elif t in (X.UnmapNotify, X.DestroyNotify):
                if e.window.id in self.kind and (t == X.DestroyNotify or e.event.id == self.root.id):
                    self.forget(e.window.id)
            elif t == X.ConfigureNotify and e.window.id == self.root.id:
                for wid in list(self.stack):  # the display was resized: refit
                    self.place(self.d.create_resource_object("window", wid))
            elif t == X.ButtonPress:
                if e.window.id in self.kind:
                    self.focus(e.window)
                self.d.allow_events(X.ReplayPointer, e.time)


if __name__ == "__main__":
    WM().run()
