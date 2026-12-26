"""All the sound of this computer on one speaker, live (`speaker everything`).

This process owns two outputs ("sinks") of the computer; both are gone the moment it is, so nothing can keep playing into a void:
  music   the default output while this runs: whatever plays, plays there
  voice   the voice (`speaker replies`), when it belongs on the speaker; the music goes down while something is said there
Every 20 ms the two are mixed and sent off (mirror.py). It runs as a systemd user service of its own, made by start(): systemd ends it when
it hangs, and runs `--tidy` after it however it ended: the output the sound came from is set again and the speaker is not left muted.
When anything goes wrong it ends, and the sound is back where it came from; it never tries for long."""
import ctypes, json, os, re, signal, socket, subprocess, sys, threading, time, warnings
import cast, mirror, rooms
with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    import audioop                                      # until Python 3.13; install.sh pins 3.12

RUNTIME = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
RUN = os.path.join(RUNTIME, "speaker")
NAME = os.environ.get("SPEAKER_SINK") or "speaker_everything"               # the output; with "_voice" behind it, the voice's
UNIT = os.environ.get("SPEAKER_UNIT") or "speaker-everything"
PROPERTIES = os.environ.get("SPEAKER_PROPERTIES", "").split()                # more for each service that is started here: the tests want theirs to stand back
STATE, WHY = os.path.join(RUN, "everything.json"), os.path.join(RUN, "everything.why")
DICTATE, GLASS = os.path.join(RUNTIME, "dictate"), os.path.join(RUNTIME, "glass-live", "session.json")
SAY_PID, REPLIES = os.path.join(RUNTIME, "say.pid"), os.environ.get("SPEAKER_REPLIES") or os.path.expanduser("~/.cache/speak-replies.player")
CONFIGURED = "default.configured.audio.sink"
FRAME = 2 * mirror.FRAME                                # bytes of 20 ms, mono
MARGIN = FRAME // 2                                     # kept in hand, because pieces come in when they come in
DELAYS = (150, 250, 400, 600)                           # ms: the first; the next one when packets come too late for it
GONE_S = float(os.environ.get("SPEAKER_GONE") or 3)     # this long without a word from the speaker is not a hiccup any more
QUIET_S = float(os.environ.get("SPEAKER_QUIET") or 600) # after this long without any sound the speaker is let go, until there is some
DUCK, HOLD_S = 0.15, 0.8                                # the music while something is said (-16 dB), and how long after it
LIFT = 1.4                                              # the voice over music (+3 dB): it is 9 dB quieter than most music
LOOKS = 5                                               # at the streams after some news: at once, then after 0.1, 0.2, 0.4 ... s
STARTING_S = 10                                         # a dictation "recording" for longer than this has a recorder (as in `say`)


def run(*command, timeout=4):
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=timeout, env={**os.environ, "LC_ALL": "C.UTF-8"}).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except (OSError, ValueError):
        return ""


def write(path, value):
    os.makedirs(RUN, mode=0o700, exist_ok=True)
    with open(path + ".new", "w") as f:
        f.write(value)
    os.replace(path + ".new", path)


def noted(path):
    """What a file of JSON says, or None."""
    try:
        return json.loads(read(path) or "null")
    except ValueError:
        return None


def forget(path):
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def alive(pid):
    """Is this one of our services, and does it live?"""
    try:
        with open(f"/proc/{int(pid)}/cmdline", "rb") as f:
            return b"--serve" in f.read().split(b"\0")
    except (OSError, ValueError, TypeError):
        return False


def state():
    """{"room", "pid", "was"} while everything goes to a speaker, else None."""
    try:
        s = json.loads(read(STATE))
        with open(f"/proc/{int(s['pid'])}/cmdline", "rb") as f:
            return s if b"everything" in f.read() else None
    except (ValueError, KeyError, TypeError, OSError):
        return None


# ---- the outputs of this computer --------------------------------------------------------------------------------------
class Sink:
    """An output that lives as long as its pw-record: what is played there comes in here, as mono."""
    def __init__(self, name, description):
        about = {"media.class": "Audio/Sink", "node.name": name, "node.description": description, "media.role": name, "node.virtual": True,
                 "priority.session": 1, "priority.driver": 1}                    # never chosen by itself
        self.p = subprocess.Popen(["pw-record", "-P", json.dumps(about), "--target", "0", "--rate", str(mirror.RATE), "--channels", "2",
                                   "--format", "s16", "--latency", "10ms", "-"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  stdin=subprocess.DEVNULL, preexec_fn=lambda: ctypes.CDLL(None).prctl(1, signal.SIGKILL))
        self.name, self.data, self.lock, self.flows, self.came = name, bytearray(), threading.Lock(), False, 0.0
        threading.Thread(target=self.collect, daemon=True).start()

    def collect(self):
        fd, rest = self.p.stdout.fileno(), b""
        while b := os.read(fd, 1 << 16):
            b = rest + b
            whole = len(b) // 4 * 4
            rest = b[whole:]
            with self.lock:
                self.data += audioop.tomono(b[:whole], 2, 0.5, 0.5)
                self.came = time.monotonic()
                del self.data[:-10 * mirror.RATE * 2]

    def take(self):
        """The next 20 ms, or None when nothing plays."""
        with self.lock:
            if not self.flows and len(self.data) < FRAME + MARGIN and not (self.data and time.monotonic() - self.came > 0.03):
                return None
            for _ in range(5):                          # late, because the speaker had to be reached first: silence is left out
                if len(self.data) < 4 * FRAME or audioop.max(self.data[:FRAME], 2) > 30:
                    break
                del self.data[:FRAME]
            out = bytes(self.data[:FRAME])
            del self.data[:FRAME]
            self.flows = len(out) == FRAME
        return out.ljust(FRAME, b"\0") if out else None

    def waiting(self):
        return len(self.data) > 0

    def dead(self):
        return self.p.poll() is not None

    def close(self):
        self.p.kill()
        self.p.wait()


def configured():
    """The output chosen in the settings, or None: the system chooses."""
    m = re.search(CONFIGURED.replace(".", r"\.") + r"' value:'(\{.*?\})'", run("pw-metadata", "0", CONFIGURED))
    try:
        return json.loads(m[1]).get("name") if m else None
    except ValueError:
        return None


def configure(name):
    if name:
        run("pw-metadata", "0", CONFIGURED, json.dumps({"name": name}), "Spa:String:JSON")
    else:
        run("pw-metadata", "-d", "0", CONFIGURED)


def default():
    return run("pactl", "get-default-sink").strip()


def sinks():
    return {f[0]: f[1] for f in (line.split("\t") for line in run("pactl", "list", "short", "sinks").splitlines()) if len(f) > 1}


def playing():
    """Every stream that plays on this computer: (number, name of its output, group of its process)."""
    try:
        have, out = sinks(), []
        for i in json.loads(run("pactl", "-f", "json", "list", "sink-inputs") or "[]"):
            try:
                group = os.getpgid(int(i["properties"]["application.process.id"]))
            except (KeyError, ValueError, TypeError, OSError):
                group = None
            out.append((i["index"], have.get(str(i["sink"])), group))
        return out
    except (ValueError, KeyError):
        return []


# ---- other people's news -----------------------------------------------------------------------------------------------
def voice_here():
    """Does the voice belong on this computer (not on a speaker)?"""
    return not read(REPLIES)


def recorder():
    """The recorder of a dictation is alive (the test that `say` makes)."""
    pid = read(os.path.join(DICTATE, "rec.pid"))
    try:
        with open(f"/proc/{int(pid)}/cmdline", "rb") as f:
            return os.fsencode(os.path.join(DICTATE, "rec.wav")) in f.read().split(b"\0")
    except (OSError, ValueError):
        return False


class Dictation:
    """Is one recording? Asked every 20 ms: it looks at the time of one file, and reads it when that has changed."""
    def __init__(self):
        self.path, self.seen, self.word, self.on = os.path.join(DICTATE, "status"), None, "", False

    def __call__(self):
        try:
            s = os.stat(self.path)
        except OSError:
            self.on = False
            return False
        if (s.st_mtime_ns, s.st_ino) != self.seen:
            self.seen, self.word = (s.st_mtime_ns, s.st_ino), read(self.path)
        if self.word == "recording":
            self.on = time.time() - s.st_mtime < STARTING_S or recorder()
        elif self.on:
            self.on = recorder()                        # the last quarter of a second of it
        return self.on


def asleep():
    """Seconds this computer has slept since it was started."""
    return time.clock_gettime(time.CLOCK_BOOTTIME) - time.monotonic()


def tell_systemd(word):
    path = os.environ.get("NOTIFY_SOCKET")
    if path:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            try:
                s.sendto(word.encode(), "\0" + path[1:] if path[0] == "@" else path)
            except OSError:
                pass


class Ears:
    """Nothing out of a speaker while a dictation records: muted there, because what is on its way would still be heard. The note (a file)
    says that we did it, so that somebody undoes it if we are killed. Where the microphone can't hear it (far), nothing is muted, and what
    somebody has muted by hand is left alone. Never waits: whoever has it calls it every few ms."""
    AGAIN_S = 0.5                                       # not a word that it did what it was told: once more

    def __init__(self, note, debug, far=False):
        self.note, self.debug, self.far, self.recording = note, debug, far, Dictation()
        self.muted, self.unmuted, self.sure = False, 0.0, False         # by us; since when no more, until it says so; it said that it is muted
        self.told = self.owes = 0.0                     # when it was last told something, and since when it owes an answer

    def __call__(self, c, also=False):
        """also: there is another reason to be silent now."""
        on = not self.far and self.recording() or also
        muted, now = c.volume()[1], time.monotonic()
        try:
            if on and not self.muted:
                if self.unmuted or not muted:           # just undone, and it may not have said so yet: then it was not muted by hand
                    write(self.note, json.dumps({"muted": True, "pid": os.getpid()}))
                    self.tell(c, True)
                    self.muted, self.unmuted, self.sure = True, 0.0, False
                    self.debug("a voice elsewhere: muted" if also else "a dictation records: muted")
            elif on:
                if muted:
                    self.sure = True
                elif not self.sure and now - self.told > self.AGAIN_S:
                    self.tell(c, True)
            elif self.muted:
                self.tell(c, False)
                self.muted, self.unmuted = False, now
                self.debug("it is over: not muted")
            elif self.unmuted and now - self.unmuted > self.AGAIN_S:
                if muted or c.heard < self.told:
                    self.tell(c, False)                 # said again until it says so itself
                    self.unmuted = now
                else:
                    self.done()
        except cast.CastError:
            pass                                        # whoever has the connection sees it, and what tidies up after the service does this

    def tell(self, c, muted):
        now, answered = time.monotonic(), c.heard >= self.owes
        c.set_volume(muted=muted, timeout=0)
        self.told, self.owes = now, now if answered else self.owes

    def done(self):
        self.muted, self.unmuted = False, 0.0
        pid = (noted(self.note) or {}).get("pid")
        if pid == os.getpid() or not alive(pid):        # else another player has muted it by now
            forget(self.note)

    def close(self, c):
        if self.muted or self.unmuted:
            try:
                c.set_volume(muted=False, timeout=1)
                self.done()
            except cast.CastError:
                pass


# ---- the service -------------------------------------------------------------------------------------------------------
class Over(Exception):
    """It ends, and why. An empty reason: it was asked to."""


class Everything:
    def __init__(self, asked, reach, may_use, hush_note, remember, debug):
        """The rest of `speaker` lends a hand: reach(name) -> (room, connection), may_use(room, connection) refuses when somebody
        else's sound is there, hush_note(room) is the file that says we muted it, remember(room, session) that the session is ours."""
        self.asked, self.reach, self.may_use, self.hush_note, self.remember, self.debug = asked, reach, may_use, hush_note, remember, debug
        self.c = self.app = self.stream = self.room = self.was = self.was_set = None
        self.sinks, self.ours, self.moved, self.tries = [], False, {}, {}
        self.over, self.news, self.kick = None, threading.Event(), None
        self.gain, self.spoke, self.ears, self.delay = 1.0, -9.0, None, DELAYS[0]
        self.glass, self.looked, self.missed = False, 0.0, None
        self.shut, self.asked_at, self.settling = False, 0.0, None
        for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(s, lambda *_: setattr(self, "over", ""))

    # -- the speaker
    def connect(self):
        """Take the speaker. The first sound can leave 0.5 s after this begins."""
        if self.c is None:
            self.room, self.c = self.reach(self.asked)
            self.ears = Ears(self.hush_note(self.room), self.debug, rooms.far(self.room))
        elif self.gone():
            self.again()
        self.may_use(self.room, self.c)
        tell_systemd("WATCHDOG=1")
        self.app = self.c.launch(4, mirror.APP)
        tell_systemd("WATCHDOG=1")
        self.remember(self.room, self.app["sessionId"])
        self.stream = mirror.Stream(self.c, self.app, self.delay)
        self.stream.report()
        self.clock = time.monotonic()
        self.debug("the speaker takes the sound")

    def gone(self):
        """No connection: it broke, or the speaker, asked every 5 s, has said nothing for 16."""
        return self.c.lost or time.monotonic() - self.c.heard > 16

    def again(self):
        """A new connection to the same speaker, quickly or not at all."""
        self.c.close()
        self.c = cast.Cast(self.room["host"], self.room["port"], timeout=1.5)
        self.c.status()
        if rooms.is_it(self.room) is False:
            raise Over(f"{self.room['name']} has another address now")

    def let_go(self):
        """Give the speaker back, unless somebody else has it by now."""
        if self.stream:
            self.stream.close()
        if self.c and self.app and not self.c.lost and (self.c.app() or {}).get("sessionId") == self.app["sessionId"]:
            try:
                self.c.quit(self.app["sessionId"], 1.5)
            except cast.CastError:
                pass
        self.stream = self.app = None

    def check(self):
        """Is the speaker still there, and ours?"""
        if not self.stream:                             # let go: somebody may switch it off and on again in the meantime
            if not self.gone():
                self.missed, now = None, time.monotonic()
                if now - self.asked_at > 5:
                    self.asked_at = now
                    self.c.ping()
            elif time.monotonic() - (self.missed or (0, -9))[1] > 5:
                try:
                    self.again()
                except cast.CastError:
                    self.missed = (self.missed or (time.monotonic(),))[0], time.monotonic()
                    if self.missed[1] - self.missed[0] > 30:
                        raise Over(f"{self.room['name']} does not answer any more")
        elif self.c.lost:
            raise Over(f"the connection to {self.room['name']} broke")
        else:
            now = self.c.app()
            if not now or now.get("sessionId") != self.app["sessionId"]:
                name = (now or {}).get("displayName")
                raise Over(f"{self.room['name']} plays something else now ({name})" if name else f"{self.room['name']} was stopped")
            if self.stream.heard() > GONE_S:
                raise Over(f"{self.room['name']} does not answer any more")

    # -- the outputs of this computer
    def settle(self):
        """In a thread of its own, once the speaker takes the sound: everything to our outputs."""
        end = time.monotonic() + 4
        while not (self.stream.last_heard and set(sinks().values()) >= {s.name for s in self.sinks}):
            if self.over is not None:
                return
            if time.monotonic() > end:
                self.over = f"{self.room['name']} does not take the sound"
                return
            time.sleep(0.02)
        self.take_over()
        self.watch()
        tell_systemd("READY=1")
        self.debug("everything goes there")

    def take_over(self):
        """Make our output the default one: what plays by default moves along."""
        self.was, self.was_set = default(), configured()
        if self.was_set == NAME or self.was == NAME:                        # left over from a computer that was switched off
            self.was_set = None if self.was == NAME else self.was
        for s in self.sinks:                                                # the system remembers volumes, also ours
            run("pactl", "set-sink-mute", s.name, "0")
            run("pactl", "set-sink-volume", s.name, "100%")
        write(STATE, json.dumps({"room": self.room["name"], "id": self.room["id"], "pid": os.getpid(), "was": self.was, "was_set": self.was_set,
                                 "since": time.time(), "voice": self.sinks[1].name}))
        group = self.voice_group()
        # A reply being read on this computer moves along with the rest and is put back at once: nothing is let through until then.
        self.shut = bool(group and voice_here() and any(g == group for _, _, g in playing()))
        run("pactl", "set-default-sink", NAME)
        self.ours = True
        since = begun = time.monotonic()
        while True:                                     # the system may move it once more, a moment later: until it stays
            since, now = time.monotonic() if self.sort() else since, time.monotonic()
            if not self.shut or now - since > 0.3 or now - begun > 1.5:
                break
            time.sleep(0.02)
        self.shut = False

    def voice_group(self):
        try:
            return int(read(SAY_PID))
        except ValueError:
            return None

    def sort(self):
        """Every stream to where it belongs: the voice to the old output or to its own, and what sits on the old one to ours.
        True when the voice was moved."""
        group, voice = self.voice_group(), False
        for number, sink, g in playing():
            to = None
            if group and g == group:
                to = None if sink != NAME else self.was if voice_here() else self.sinks[1].name
                voice = voice or bool(to)
            elif sink == self.was:
                to = NAME
            if to and self.tries.get(number, 0) < 8:
                self.tries[number] = self.tries.get(number, 0) + 1
                run("pactl", "move-sink-input", str(number), to)
                if to == NAME:
                    self.moved[number] = self.was
                self.debug("moved stream", number, "to", to)
        return voice

    def watch(self):
        """What happens to streams and outputs, as it happens."""
        self.kick = subprocess.Popen(["pactl", "subscribe"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                     env={**os.environ, "LC_ALL": "C.UTF-8"}, text=True)

        def listen():
            for line in self.kick.stdout:
                if "'remove'" not in line and "on sink-input" in line or "on server" in line:
                    self.news.set()

        def act():
            again, voice = 0, False
            while self.over is None:                    # a new stream has no output yet, and may be sent elsewhere a moment later
                pause = 0.02 if voice else 0.1 * 2 ** (LOOKS - again) if again else None
                again = LOOKS if self.news.wait(pause) or voice else again - 1
                self.news.clear()
                if self.over is None and self.ours:
                    voice = self.sort()
                    now = default()
                    if now and now != NAME and not self.sinks[0].dead() and self.over is None:
                        self.debug("another output was chosen", now)
                        self.over = ""                  # by hand, in the settings: that is another way to switch it off
        for f in (listen, act):
            threading.Thread(target=f, daemon=True).start()
        self.news.set()

    # -- every 20 ms
    def mix(self):
        """The next 20 ms, or None when nothing plays."""
        music, voice, now = self.sinks[0].take(), self.sinks[1].take(), time.monotonic()
        if voice and audioop.max(voice, 2) > 100:
            self.spoke = now
        if self.shut:
            music = None
        want = 0.0 if self.glass else DUCK if now - self.spoke < HOLD_S else 1.0
        if music is None:
            self.gain = want
            return voice
        if self.gain != want:                           # in steps of 5 ms: down in 60 ms, up in 400
            parts = []
            for i in range(0, FRAME, FRAME // 4):
                self.gain = max(want, self.gain - 0.08) if want < self.gain else min(want, self.gain + 0.0125)
                parts.append(audioop.mul(music[i:i + FRAME // 4], 2, self.gain))
            music = b"".join(parts)
        elif want != 1:
            music = audioop.mul(music, 2, want)
        return audioop.add(music, audioop.mul(voice, 2, LIFT), 2) if voice else music

    def go(self):
        self.sinks = [Sink(NAME, "Speaker (all sound)"), Sink(NAME + "_voice", "Speaker (voice)")]
        self.connect()
        self.settling = threading.Thread(target=self.settle, daemon=True)
        self.settling.start()
        slept, last, silent = asleep(), time.monotonic(), bytes(FRAME)
        while self.over is None:
            if self.stream:
                sound = self.mix()
                self.stream.send(sound or silent, self.clock)
                self.clock += 0.02
                last = last if sound is None else time.monotonic()
            else:
                self.clock = time.monotonic() + 0.02
                if any(s.waiting() for s in self.sinks):
                    self.debug("there is sound again")
                    self.connect()
                    last = time.monotonic()
            self.check()
            if any(s.dead() for s in self.sinks):
                raise Over("the sound system of this computer was restarted")
            if asleep() - slept > 1:
                raise Over("this computer was asleep")
            now = time.monotonic()
            if self.stream or self.ears.muted or self.ears.unmuted:
                self.ears(self.c)
            if self.stream:
                recent = [t for t in self.stream.late if now - t < 10]
                if len(recent) >= 3 and self.delay < DELAYS[-1]:
                    self.delay = DELAYS[DELAYS.index(self.delay) + 1]
                    self.stream.set_delay(self.delay)
                    print(f"packets came late: {self.delay} ms from now on", file=sys.stderr, flush=True)
                if self.ours and now - last > QUIET_S:
                    self.debug("nothing plays: the speaker is let go")
                    self.let_go()
            if now - self.looked > 0.5:
                self.looked, self.glass = now, os.path.exists(GLASS)
                tell_systemd("WATCHDOG=1")
            if self.clock - now < -0.5:                 # held up for long: go on from here
                self.clock = now
            time.sleep(max(0, self.clock - time.monotonic()))

    def run(self):
        """Until it is over. Returns the reason, "" when it was asked to end."""
        try:
            self.go()
            why = self.over
        except Over as e:
            why = str(e)
        except (cast.CastError, rooms.NoRoom, OSError) as e:
            why = (f"{self.room['name']}: " if self.room and isinstance(e, cast.CastError) else "") + str(e)
        except Exception as e:                          # `speaker`'s own "Refused", and what nobody thought of
            why = str(e) or type(e).__name__
        self.over = why
        write(WHY, why)
        self.finish()
        return why

    def finish(self):
        if self.settling:
            self.settling.join(3)                       # not half over there
        if self.ours:
            back(self.was_set, self.was, self.moved)
        if self.ears:
            self.ears.close(self.c)                     # tidy() tries longer
        self.let_go()
        time.sleep(0.05)                                # what played has moved by now
        for s in self.sinks:
            s.close()
        if self.kick:
            self.kick.kill()
        forget(STATE)


def back(was_set, was, moved=()):
    """The sound to where it came from, unless somebody has chosen another output meanwhile."""
    if configured() == NAME or default() == NAME:
        configure(was_set)
        have = sinks().values()
        for _ in range(20):
            if default() != NAME or was not in have:
                break
            time.sleep(0.02)
    for number in moved:
        run("pactl", "move-sink-input", str(number), was)


def tidy(unmute):
    """After the service, however it ended (killed, hung, the sound system restarted). unmute(id) -> done?"""
    try:
        s = json.loads(read(STATE))
    except ValueError:
        s = None
    end = time.monotonic() + 15
    while s and time.monotonic() < end:
        if default():                                   # the sound system answers
            back(s["was_set"], s["was"])
            if configured() != NAME:
                break
        time.sleep(0.3)
    while not unmute() and time.monotonic() < end:
        time.sleep(1)
    forget(STATE)
    return s


# ---- the service, from outside -----------------------------------------------------------------------------------------
def start(me, room):
    """Start it and wait until the sound is there. Returns why not, or ""."""
    return service(UNIT, WHY, "All sound of this computer on a speaker (speaker everything)", [me, "everything", "--serve", room],
                   "After=graphical-session.target pipewire.service pipewire-pulse.service wireplumber.service", "WatchdogSec=6",
                   "TimeoutStartSec=20", "TimeoutStopSec=6", f"ExecStopPost={me} everything --tidy")


def service(unit, why, description, command, *properties):
    """Run a command as a service of this session until it says that it is ready. Returns "", or why it did not get there (it writes that to
    the file `why`)."""
    forget(why)
    path = os.environ.get("PATH") or "/usr/bin:/bin"
    mine = os.path.expanduser("~/.local/bin")
    env = {"PATH": path if mine in path.split(":") else f"{mine}:{path}", "XDG_RUNTIME_DIR": RUNTIME,
           **{k: v for k, v in os.environ.items() if k.startswith(("SPEAKER_", "MUSIC_", "PIPEWIRE_", "PULSE_")) or k in ("HOME", "DISPLAY", "DBUS_SESSION_BUS_ADDRESS")}}
    systemctl("reset-failed", unit)
    r = subprocess.run(["systemd-run", "--user", "--quiet", "--collect", f"--unit={unit}", "--service-type=notify", f"--description={description}",
                        *[f"--setenv={k}={v}" for k, v in env.items()],
                        *[x for p in ("PartOf=graphical-session.target", "WatchdogSignal=SIGKILL", *properties, *PROPERTIES) for x in ("-p", p)], *command],
                       capture_output=True, text=True, timeout=70, env=bus())
    if not r.returncode:
        return ""
    return read(why) or (r.stderr.strip().splitlines() or ["it did not start"])[-1]


def bus():
    """systemd is asked over the real session, also in tests that have a runtime folder of their own."""
    return {**{k: v for k, v in os.environ.items() if k != "NOTIFY_SOCKET"}, "XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}"}         # that one is for us, not for systemctl


def systemctl(*words):
    return subprocess.run(["systemctl", "--user", *words], capture_output=True, text=True, timeout=30, env=bus()).stdout.strip()


def stop():
    systemctl("stop", UNIT)
