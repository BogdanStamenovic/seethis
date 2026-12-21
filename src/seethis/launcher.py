"""Opt-in desktop launchers: "APP (movable)" entries that start APP inside a movable seethis session.

  seethis launcher add APP [--no-dbus] [--geometry WxH]   APP: a desktop file id (google-chrome,
                                                         org.gnome.Calculator) or a command on PATH
  seethis launcher list
  seethis launcher remove APP
  seethis launcher start SLUG [ARGS...]                  what the entry runs (internal)

A new file ~/.local/share/applications/seethis-SLUG.desktop is written; no existing launcher is
changed. The entry copies only Name, Icon and Categories from the original: not MimeType (it must
not become a handler for anything), not DBusActivatable (GNOME would start the original over D-Bus
instead of running Exec), not Actions. Files are marked X-Seethis-Launcher=true, and only marked
files are listed or removed.
"""
import argparse, configparser, json, os, re, shlex, shutil, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
APPS = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "applications")
MARK = "X-Seethis-Launcher"
CHROME = re.compile(r"^(google-chrome(-stable|-beta|-unstable)?|chromium(-browser)?|chrome)$")


def seethis_exe() -> str:
    """The seethis the entry should call: the one on PATH (ownbox's launcher), else this checkout's."""
    return shutil.which("seethis") or os.path.join(os.path.dirname(os.path.dirname(HERE)), "bin", "seethis")


def data_dirs() -> list[str]:
    home = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return [home] + (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")


def find_desktop(app: str) -> str | None:
    want = app if app.endswith(".desktop") else app + ".desktop"
    for d in data_dirs():
        p = os.path.join(d, "applications", want)
        if os.path.isfile(p):
            return p
    return None


def read_entry(path: str) -> dict:
    cp = configparser.RawConfigParser(interpolation=None, strict=False)
    cp.optionxform = str  # keys are case-sensitive in desktop files
    cp.read(path, encoding="utf-8")
    return dict(cp["Desktop Entry"]) if cp.has_section("Desktop Entry") else {}


def exec_argv(exec_line: str) -> list[str]:
    """The Exec key as argv, field codes dropped (%f %F %u %U are re-added by our own Exec)."""
    out = []
    for w in shlex.split(exec_line):
        if re.fullmatch(r"%[fFuUdDnNickvm]", w):
            continue
        out.append(w.replace("%%", "%"))
    return out


def slug_of(app: str) -> str:
    base = os.path.basename(app)
    base = base[:-8] if base.endswith(".desktop") else base
    return re.sub(r"[^A-Za-z0-9._-]+", "-", base).strip("-").lower() or "app"


def path_for(slug: str) -> str:
    return os.path.join(APPS, f"seethis-{slug}.desktop")


def esc(v: str) -> str:
    return v.replace("\\", "\\\\").replace("\n", "\\n")


def add(app: str, dbus: bool = True, geometry: str = "1280x800") -> dict:
    src = find_desktop(app)
    if src:
        e = read_entry(src)
        if not e.get("Exec"):
            raise SystemExit(f"seethis: {src} has no Exec line")
        argv, name, icon, cats = exec_argv(e["Exec"]), e.get("Name", app), e.get("Icon", ""), e.get("Categories", "")
    else:
        exe = shutil.which(app)
        if not exe:
            raise SystemExit(f"seethis: no desktop entry {app}.desktop and no command {app!r} on PATH")
        argv, name, icon, cats, src = [exe], os.path.basename(app), "", "", ""
    slug = slug_of(app)
    kind = "chrome" if CHROME.match(os.path.basename(argv[0])) else "gui"
    spec = {"kind": kind, "argv": argv, "dbus": dbus, "geometry": geometry, "source": src}
    os.makedirs(APPS, exist_ok=True)
    out = path_for(slug)
    if os.path.exists(out) and read_entry(out).get(MARK) != "true":
        raise SystemExit(f"seethis: {out} exists and is not ours; not touching it")
    lines = ["[Desktop Entry]", "Type=Application", f"Name={esc(name)} (movable)",
             f"Comment={esc(name)} in a seethis session: `seethis send HOST` moves it to another machine",
             f"Exec={shlex.quote(seethis_exe())} launcher start {slug} %U", "Terminal=false"]
    if icon:
        lines.append(f"Icon={esc(icon)}")
    if cats:
        lines.append(f"Categories={esc(cats)}")
    lines += [f"{MARK}=true", f"X-Seethis-Spec={json.dumps(spec)}", ""]
    tmp = out + ".tmp"
    with open(tmp, "w") as f:
        f.write("\n".join(lines))
    os.replace(tmp, out)
    return {"slug": slug, "file": out, "name": f"{name} (movable)", **spec}


def ours() -> list[dict]:
    res = []
    if not os.path.isdir(APPS):
        return res
    for fn in sorted(os.listdir(APPS)):
        if fn.startswith("seethis-") and fn.endswith(".desktop"):
            p = os.path.join(APPS, fn)
            e = read_entry(p)
            if e.get(MARK) == "true":
                res.append({"slug": fn[8:-8], "file": p, "name": e.get("Name", ""),
                            **json.loads(e.get("X-Seethis-Spec", "{}"))})
    return res


def remove(app: str) -> str:
    slug = slug_of(app)
    p = path_for(slug)
    if not os.path.exists(p):
        raise SystemExit(f"seethis: no launcher {p}")
    if read_entry(p).get(MARK) != "true":
        raise SystemExit(f"seethis: {p} is not a seethis launcher; not touching it")
    os.unlink(p)
    return p


def start(slug: str, args: list[str]) -> int:
    """What the desktop entry runs: start the app in a new session, then show its window here."""
    sys.path.insert(0, os.path.dirname(HERE))
    from seethis import session as S, viewer as V
    e = read_entry(path_for(slug))
    if e.get(MARK) != "true":
        raise SystemExit(f"seethis: no launcher {slug}")
    spec = json.loads(e["X-Seethis-Spec"])
    if spec["kind"] == "chrome":
        from seethis.adapters import chrome
        m = chrome.start_session(args, slug, [])
    else:
        m = S.start(spec["argv"] + args, gui=True, name=slug, dbus=spec.get("dbus", True),
                    geometry=spec.get("geometry", "1280x800"))
    print(f"seethis: {slug} in session {m['id']}; move it with: seethis send HOST {m['id']}", file=sys.stderr)
    return V.view(S.find(m["id"]))


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="seethis launcher", description="desktop launchers that start apps in a movable session")
    sp = ap.add_subparsers(dest="op", required=True)
    a = sp.add_parser("add", help="add an 'APP (movable)' launcher")
    a.add_argument("app")
    a.add_argument("--no-dbus", action="store_true", help="no private D-Bus in the session (GTK apps usually want one)")
    a.add_argument("--geometry", default="1280x800")
    a.add_argument("--json", action="store_true")
    l = sp.add_parser("list", help="the launchers seethis made")
    l.add_argument("--json", action="store_true")
    r = sp.add_parser("remove", help="remove a launcher seethis made")
    r.add_argument("app")
    s = sp.add_parser("start", help=argparse.SUPPRESS)
    s.add_argument("slug")
    s.add_argument("args", nargs=argparse.REMAINDER)
    o = ap.parse_args(argv)
    if o.op == "add":
        r_ = add(o.app, dbus=not o.no_dbus, geometry=o.geometry)
        print(json.dumps(r_) if o.json else f"added {r_['name']}: {r_['file']}")
        return 0
    if o.op == "list":
        rows = ours()
        if o.json:
            print(json.dumps(rows))
        else:
            for x in rows:
                print(f"{x['slug']:24} {x['name']:32} {x.get('kind', '?'):6} {' '.join(x.get('argv', []))}")
        return 0
    if o.op == "remove":
        print(f"removed {remove(o.app)}")
        return 0
    if o.op == "start":
        return start(o.slug, o.args)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
