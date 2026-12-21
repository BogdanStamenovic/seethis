"""Audio across a move, silently: a session with in-tree PulseAudio plays a 440 Hz tone (tone.py) into a
temporary null sink, goes A -> B -> A through `seethis send`, and the level is read from that sink's
monitor on whichever machine has it. Nothing reaches a speaker; the null sinks are unloaded at the end.

Run on A as the user.  Usage: python3 tests/session/audio_move.py B_HOST B_DIR A_NAME
  e.g. on archserver: audio_move.py arch /home/bodas/seethis-dev/beam-session archserver
"""
import json, os, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))
from seethis import session as S  # noqa: E402

B, BDIR, ANAME = sys.argv[1:4]
SINK = "seethis-test"
LOUD = 3000  # tone amplitude 12000: a clean pass-through reads about 8500 RMS
fails, numbers, modules = [], {}, {}


def check(cond, what):
    print(("  ok   " if cond else "  FAIL ") + what)
    if not cond:
        fails.append(what)


def on(host, cmd):
    r = subprocess.run(["ssh", host, cmd] if host else ["bash", "-c", cmd], capture_output=True, text=True)
    return r.stdout.strip()


def level(host, d, secs=0.5):
    out = on(host, f"python3 {d}/tests/session/hostlevel.py {secs} {SINK}")
    try:
        return float(out)
    except ValueError:
        return -1.0


def tone(host, d, ip):
    out = on(host, f"python3 {d}/tests/session/probe.py {ip} 47203")
    try:
        return json.loads(out)["state"]
    except (ValueError, KeyError):
        return {}


def sink_inputs(host):
    """How many streams play into the test sink, and into anything else from our tunnel."""
    out = on(host, "pactl -f json list sinks; echo; pactl -f json list sink-inputs")
    try:
        sinks, inputs = [json.loads(x) for x in out.split("\n", 1)]
    except ValueError:
        return None
    idx = [s["index"] for s in sinks if s["name"] == SINK]
    return sum(1 for i in inputs if idx and i["sink"] == idx[0])


def wait_sound(host, d, timeout=20):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if level(host, d, 0.3) > LOUD:
            return round(time.time() - t0, 2)
    return None


def send(src_host, src_dir, dst, dst_dir, sid):
    cmd = (f"cd {src_dir} && SEETHIS_REMOTE={dst_dir}/bin/seethis bin/seethis send {dst} --pick session:{sid} "
           f"--yes --json --no-view")
    out = on(src_host, cmd)
    return json.loads(out) if out.startswith("{") else {"ok": False, "error": out}


try:
    for host in ("", B):
        before = on(host, "pactl get-default-sink")
        modules[host] = on(host, f"pactl load-module module-null-sink sink_name={SINK} "
                                 f"sink_properties=device.description={SINK}")
        after = on(host, "pactl get-default-sink")
        if after != before and before != "auto_null":  # auto_null: no real output there to silence
            # the new sink took over the default output (it does where the only other sink is
            # PipeWire's auto_null): everything else playing there would go silent. Not set back with
            # set-default-sink, which would store a configured default the user may not have had.
            check(False, f"{host or 'here'}: loading a null sink made it the default output ({before} -> {after}); stopped")
            raise SystemExit(1)
    check(all(m.isdigit() for m in modules.values()), f"temporary null sink on both machines ({modules})")
    os.chdir(os.path.expanduser("~"))
    m = S.start(["python3", os.path.join(HERE, "tone.py")], audio=True, audio_sink=SINK, name="bs-audio")
    sid, ip = m["id"], m["ns_ip"]
    print(f"session {sid} at {ip}")
    t = wait_sound("", ROOT)
    check(t is not None, f"A: tone audible on {SINK} ({t} s after start)")
    check((sink_inputs("") or 0) >= 1, f"A: the session's stream plays into {SINK}")
    lv, st0 = level("", ROOT, 1.0), tone("", ROOT, ip)
    print(f"  A level {lv}, tone {st0}")

    o = send("", ROOT, B, BDIR, sid)
    check(o.get("ok"), f"send A -> {B} ({o.get('error') or ''})")
    if o.get("ok"):
        numbers["a2b_freeze_to_running_s"] = o.get("freeze_to_running_s")
        t = wait_sound(B, BDIR)
        numbers["a2b_sound_back_after_send_s"] = t
        check(t is not None, f"{B}: tone audible on its {SINK} ({t} s after the send returned)")
        check((sink_inputs(B) or 0) >= 1, f"{B}: the stream plays into {SINK}, not a speaker")
        st1 = tone(B, BDIR, ip)
        check(st1.get("tok") == st0.get("tok") and st1.get("pid") == st0.get("pid")
              and st1.get("frames", 0) > st0.get("frames", 0), f"{B}: same tone app, stream kept writing ({st1})")
        print(f"  {B} level {level(B, BDIR, 1.0)}")

        o2 = send(B, BDIR, ANAME, ROOT, sid)
        check(o2.get("ok"), f"send {B} -> A ({o2.get('error') or ''})")
        if o2.get("ok"):
            numbers["b2a_freeze_to_running_s"] = o2.get("freeze_to_running_s")
            t = wait_sound("", ROOT)
            numbers["b2a_sound_back_after_send_s"] = t
            check(t is not None, f"A again: tone audible ({t} s after the send returned)")
            st2 = tone("", ROOT, ip)
            check(st2.get("tok") == st0.get("tok") and st2.get("frames", 0) > st1.get("frames", 0), "A again: same stream")
finally:
    for host, d in (("", ROOT), (B, BDIR)):
        if on(host, f"python3 {d}/src/seethis/session.py sessions").find("bs-audio") >= 0:
            on(host, f"python3 {d}/src/seethis/session.py stop bs-audio")
    for host, mod in modules.items():
        if mod.isdigit():
            on(host, f"pactl unload-module {mod}")
    left = [h or "here" for h in ("", B) if SINK in on(h, "pactl list short sinks")]
    check(not left, f"test sinks removed ({left or 'none left'})")
print("numbers:", json.dumps(numbers))
print("PASS" if not fails else f"FAIL ({len(fails)})")
sys.exit(0 if not fails else 1)
