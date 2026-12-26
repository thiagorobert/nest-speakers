"""The real speakers, silently (a song of zeros), about a minute: `music play ... in house`, who plays where, a silent reply in one room, and the end.
  .venv/bin/python -I tests/real_house.py <room>
It refuses while a reply is spoken, a dictation runs or anything plays, and stops at once when one of the first two begins. Volumes are only read."""
import importlib.machinery, importlib.util, os, subprocess, sys, tempfile, threading, time
ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
sys.dont_write_bytecode = True
sys.path.insert(0, ROOT)
box = tempfile.TemporaryDirectory(prefix="silence-")
os.makedirs(box.name + "/Silence")
subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-t", "180", "-b:a", "64k", box.name + "/Silence/quiet.mp3"], stdin=subprocess.DEVNULL, check=True)
os.environ.update(MUSIC_FOLDER=box.name, MUSIC_INDEX=box.name + "/.index.json", SPEAKER_FAR=box.name + "/far")
import cast, house, jukebox, rooms                                                                                 # noqa: E402
loader = importlib.machinery.SourceFileLoader("speaker_command", ROOT + "/speaker")
command = importlib.util.module_from_spec(importlib.util.spec_from_loader("speaker_command", loader))
loader.exec_module(command)
T0, desk = time.monotonic(), sys.argv[1] if len(sys.argv) == 2 else sys.exit(__doc__)


def tell(*a):
    print(f"{time.monotonic() - T0:5.1f}", *a, flush=True)


def busy():
    try:
        dictation = open(os.path.join(jukebox.everything.DICTATE, "status")).read().split()[:1] not in ([], ["idle"])
    except OSError:
        dictation = False
    return dictation or os.path.exists(command.SAY) and not subprocess.run([command.SAY, "--speaking"], stdin=subprocess.DEVNULL).returncode


def run(*words, **more):
    r = subprocess.run([os.path.join(ROOT, words[0]), *words[1:]], capture_output=True, **more)
    return (r.stdout + r.stderr).decode().strip() + (f" (exit {r.returncode})" if r.returncode else "")


if busy():
    sys.exit("Somebody speaks or dictates: not now.")
seen = house.Seen(True)
at = {r["id"]: (r["name"] + " ." + r["host"].split(".")[-1], r, c) for r, c in seen.here}
for name, r, c in at.values():
    try:
        command.free_or_refuse(r, c)
    except (command.Refused, cast.CastError) as e:
        sys.exit(f"{e}: not touching anything.")
    if not os.path.exists(jukebox.path(r["id"], "level")) and c.volume()[0] > jukebox.FIRST_LEVEL:
        sys.exit(f"{name} is louder than half, and its first music would turn it down: not touching it.")
with open(box.name + "/far", "w") as f:
    f.write("\n".join(at))                              # a dictation mutes nothing in these minutes: the test ends anyway
volumes = {i: c.volume() for i, (_, _, c) in at.items()}
tell(seen.sentence())
last = None


def look():
    """Who plays, by what they say themselves; and how far apart the players are."""
    global last
    what = {name: {"705D30C6": "team", "531A4F84": "team, leads", cast.PLAYER: "by itself"}.get((c.app() or {}).get("appId"), "SILENT") for name, _, c in at.values()}
    steps = [a for p in jukebox.places() for a in [jukebox.ask(p, 2, do="step")] if a]
    zero = [a["zero"] for a in steps if "zero" in a]
    if what != last:
        tell(what)
    last = what
    return "SILENT" not in what.values(), max(zero) - min(zero) if len(zero) > 1 and len(zero) == len(steps) else None


def wait(seconds):
    """Look for so long. False: somebody wants to speak."""
    end, silent, apart = time.monotonic() + seconds, 0.0, []
    while time.monotonic() < end:
        if busy():
            tell("somebody speaks or dictates: stopped")
            return False
        t = time.monotonic()
        all_play, off = look()
        apart += [off] if off is not None else []
        time.sleep(0.5)
        silent += 0 if all_play else time.monotonic() - t
    tell(f"in these {seconds} s somebody was silent for {silent:.1f} s; the players were", f"{max(apart) * 1000:.0f} ms apart at most, {apart[-1] * 1000:.0f} at the end" if apart else "not measured")
    return True


def reply():
    r, log, over = rooms.find(desk), [], threading.Event()
    c = cast.Cast(r["host"], r["port"], timeout=4)
    c.status()

    def watch():
        before = None
        while not over.is_set():
            a = c.app() or {}
            if a.get("appId") == cast.PLAYER and a.get("transportId") and not c.media:
                try:
                    c.media_status(a)
                except cast.CastError:
                    pass
            now = a.get("appId"), c.media.get("playerState") if a.get("appId") == cast.PLAYER else None
            log.extend([(round(time.monotonic() - T0, 2), *now)] if now != before else [])
            before = now
            time.sleep(0.02)
    t = threading.Thread(target=watch)
    t.start()
    begun = time.monotonic()
    said = run("speaker", "pcm", desk, input=bytes(24000 * 2 * 5))
    tell(f"a silent reply of 5 s on {desk}: took {time.monotonic() - begun:.1f} s", said)
    time.sleep(3)
    over.set()
    t.join()
    tell("  what the speaker said meanwhile (time, app, state):", log)
    c.close()


try:
    tell(run("music", "play", "quiet", "in", "house"))
    if wait(20):
        reply()
        wait(12)
        tell(run("music", "what"))
finally:
    tell(run("music", "stop", "in", "house"))
    time.sleep(2)
    for i, (name, _, c) in at.items():
        try:
            c.status()
            if c.volume() != volumes[i] or (c.app() or {}).get("appId") not in (None, cast.PLAYER):
                tell(name, "before", volumes[i], "now", c.volume(), c.app())
        except cast.CastError as e:
            tell(name, e)
    tell("over; still there:", jukebox.places() or "nothing")
