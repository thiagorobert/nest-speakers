"""Music from this computer, in a room or here: the services behind `music`. One for every place, as long as music plays there.

InRoom   the speaker (or the leader of a team of speakers, house.py) fetches the files itself, from a web server that knows only the songs of this queue and answers only this speaker.
Here     this computer plays them, on whatever output it uses now.

Each listens on a socket of its own: one line of JSON asks (play, go, pause, resume, next, stop, what, voice), one line answers. After
"voice" comes the voice, as raw sound: a speaker can play only one thing, so the voice goes out with the song mixed under it,
quietly, and the song goes on behind it from the place it has reached by then."""
import json, os, re, select, signal, socket, struct, subprocess, tempfile, threading, time, warnings, zlib
import cast, everything, level, library, loudness, rooms, stream
with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    import audioop

UNIT = os.environ.get("MUSIC_UNIT") or "music"          # "music" may also be a player of your own: one ends the other
DUCK, LIFT = everything.DUCK, everything.LIFT           # the song under the voice; the voice over it
AHEAD = 10                                              # songs the speaker knows of in advance
FIRST_LEVEL = 0.5                                       # a room's first music since this computer was started is not louder than this
HERE_LEVEL = 45                                         # %, the same for our stream on this computer
LEFT_PAUSED_S = 2 * 3600                                # paused for this long: over
RATE = 44100
GROUP_HOLE_S = 1.36                                     # a group of speakers needs so long from one piece to the next (measured)
MEASURED = 3                                            # songs ahead whose loudness is measured
STEP_S, STEP_OFF_S = 6, 0.15                            # several teams: how often they compare, and how far apart they may be
STEADY_S, FAR_BEHIND_S = 3, 8                           # for this long after a change a speaker tells wrong positions; more than this behind: it jumps
COUNT_S = 2                                             # how often a team is asked who belongs to it now
TAKEN, STOPPED, LEFT = "another sound took the speaker", "it was stopped on the speaker", "it was paused for two hours"
LOST, CANT = "its team of speakers has changed", "can't play these files"
NOTHING = 3                                             # `speaker pcm`: no sound came
# What the speaker plays as it is: the sound in the file, the kinds of file, and what to call it. Everything else is converted (FLAC: nothing is lost).
PLAYS = {"mp3": ({".mp3"}, "audio/mpeg"), "aac": ({".m4a", ".mp4"}, "audio/mp4"), "vorbis": ({".ogg", ".oga"}, "audio/ogg"),
         "opus": ({".ogg", ".opus", ".oga"}, "audio/ogg"), "flac": ({".flac"}, "audio/flac"), "pcm_s16le": ({".wav"}, "audio/wav")}


# ---- from outside ----------------------------------------------------------------------------------------------------------------------------
def path(place, end):
    """place: the id of a room, or "here"."""
    os.makedirs(everything.RUN, mode=0o700, exist_ok=True)
    return os.path.join(everything.RUN, f"music-{place.replace('/', '_')}.{end}")


def connect(place, timeout=10):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(path(place, "sock"))
        return s
    except OSError:
        s.close()


def ask(place, timeout=10, **request):
    """The answer of the music service of this place, or None: there is none."""
    s = connect(place, timeout)
    if not s:
        return None
    try:
        with s, s.makefile("rwb") as f:
            f.write(json.dumps(request).encode() + b"\n")
            f.flush()
            return json.loads(f.readline() or b"null")
    except (OSError, ValueError):
        return None


def places():
    """Where music from here plays (or is paused) now."""
    try:
        found = [n[6:-5] for n in os.listdir(everything.RUN) if n.startswith("music-") and n.endswith(".sock")]
    except OSError:
        return []
    out = []
    for p in sorted(found):
        s = connect(p, 1)
        if s:
            s.close()
            out.append(p)
    return out


def team(place):
    """The identities of the speakers that play together there; none when it is a single one."""
    try:
        return [r["id"] for r in json.loads(everything.read(path(place, "team")) or "null")["members"]]
    except (ValueError, KeyError, TypeError):
        return []


def voice(place, rate, only=None, loud=None, reply=False):
    """(connection, "") to the music that plays there and will take a voice now, or (None, why not). only: the one speaker of the team that says it;
    loud: its level meanwhile, None: that of the music; reply: it is one of `speaker replies`."""
    s = connect(place, 6)
    if not s:
        return None, ""
    try:
        s.sendall(json.dumps({"do": "voice", "rate": rate, "only": only, "level": loud, "reply": reply}).encode() + b"\n")
        line = b""
        while not line.endswith(b"\n"):
            b = s.recv(1)
            if not b:
                break
            line += b
        answer = json.loads(line or b"null")
        if answer and not answer.get("no"):
            s.settimeout(None)
            return s, ""
        no = (answer or {}).get("no") or ""
    except (OSError, ValueError):
        no = ""
    s.close()
    return None, no


def hand_over(s, pieces):
    """The sound, piece by piece, an empty one for its end. Returns the exit status, or None: more is to come. When we are killed, the
    connection ends without the empty piece."""
    try:
        for b in pieces:
            s.sendall(struct.pack(">I", len(b)) + b)
            if not b:
                with s.makefile("rb") as f:
                    return json.loads(f.readline() or b"null")["code"]
    except (OSError, ValueError, TypeError):
        return 1


def speak(place, rate, only=None, loud=None, reply=False):
    """Hand the voice on stdin over to the music that plays there. Returns the exit status of `speaker pcm`, or None: it does not take it."""
    s, no = voice(place, rate, only, loud, reply)
    return hand_over(s, iter(lambda: os.read(0, 1 << 16), None)) if s else None


def code():
    """Which version of these programs is on the disk now."""
    here = os.path.dirname(os.path.realpath(__file__))
    return str(max(os.stat(os.path.join(here, f)).st_mtime_ns for f in os.listdir(here) if f.endswith(".py") or f in ("speaker", "music")))


CODE = code()                                           # and which one runs here


def unit(place):
    return UNIT if place == "here" else f"{UNIT}-{place.replace('/', '_')}"


def start(me, place, name, queue):
    """Start the service of this place, or give the one that runs another queue. Returns "", or why there is no music. One that still runs an
    older version than the disk has now is replaced: an update counts from the next `play` on."""
    now = ask(place, 3, do="what")
    if now is not None and now.get("code") == code():
        answer = ask(place, 40, do="play", queue=queue)
        if answer is not None:
            return answer.get("no") or ""
    everything.write(path(place, "json"), json.dumps(queue))
    everything.systemctl("stop", unit(place))
    return everything.service(unit(place), path(place, "why"), "Music " + ("on this computer" if place == "here" else f"on {name} (music)"), [me, "--serve", place],
                              "WatchdogSec=40", "TimeoutStartSec=60", "TimeoutStopSec=6", *([] if place == "here" else [f"ExecStopPost={me} --tidy {place}"]))


# ---- what both have in common ----------------------------------------------------------------------------------------------------------------
class Over(Exception):
    """It ends, and why. An empty reason: it was asked to, or all is played."""


class Request:
    def __init__(self, connection):
        self.connection, self.f = connection, connection.makefile("rwb")
        connection.settimeout(5)
        self.asked = json.loads(self.f.readline() or b"null") or {}
        connection.settimeout(None)
        self.do, self.killed, self.whole = str(self.asked.get("do")), False, False

    def answer(self, last=True, **words):
        try:
            self.f.write(json.dumps(words).encode() + b"\n")
            self.f.flush()
            if last:
                self.f.close()
                self.connection.close()
        except (OSError, ValueError):
            self.killed = True

    def sound(self):
        """The next piece of the voice; b"" at its end, also when who sent it is gone (then killed is set)."""
        try:
            head = self.f.read(4)
            b = self.f.read(struct.unpack(">I", head)[0]) if len(head) == 4 else b""
            self.whole = head == bytes(4)
            self.killed = self.killed or not b and not self.whole
            return b
        except (OSError, ValueError):
            self.killed = True
            return b""

    def gone(self):
        if self.whole and not self.killed:              # nothing more is to come: what can be read now is the end
            try:
                self.killed = bool(select.select([self.connection], [], [], 0)[0])
            except (OSError, ValueError):
                self.killed = True
        return self.killed


class Player:
    def __init__(self, place, queue, debug):
        self.place, self.debug, self.over, self.todo, self.news = place, debug, None, [], threading.Event()
        self.measured_songs = loudness.Known()
        self.take(queue)
        for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(s, lambda *_: self.end(""))

    def take(self, queue):
        self.name, self.songs, self.i, self.hold = queue["name"], queue["songs"], 0, bool(queue.get("hold"))
        self.ident, self.first = queue.get("id"), queue.get("from") or (0, 0.0)         # which `play` it comes from; the song and the place in it to begin with
        self.gains = {}

    # -- songs equally loud (loudness.py)
    def as_it_is(self, song):
        """Is the file played as it is, not converted?"""
        return True

    def louder(self, song):
        """dB to play it with. This stays while it plays: also when it has been measured only meanwhile, a song does not change after a voice."""
        return self.gained(song)[0]

    def gained(self, song):
        """(dB to play it with, dB for ffmpeg when it makes two channels of it)"""
        if song["path"] not in self.gains:
            it = self.measured_songs(song["path"])
            by = loudness.gain(it, mp3=song["codec"] == "mp3" and library.kind(song["path"]) == ".mp3")
            by = by if abs(by) >= loudness.LEAST else 0.0
            return self.gains.setdefault(song["path"], (by, round(by + (loudness.ONE_ON_TWO if it and it[2] else 0), 1)))
        return self.gains[song["path"]]

    def only(self, i):
        """From now on this song plays: for all others it is decided anew."""
        self.gains = {p: by for p, by in self.gains.items() if p == self.songs[i]["path"]}

    def look_ahead(self):
        """Beside the music: how loud the next songs are, and then this one, for another time. Nobody waits for it."""
        done = None
        while self.over is None:
            songs, i = self.songs, self.i
            if done == (id(songs), i) or i >= len(songs):       # (another queue comes just now)
                time.sleep(0.5)
                continue
            try:
                for song in [*songs[i + 1:i + 1 + MEASURED], songs[i]]:
                    if self.over is None and self.songs is songs and self.i == i:
                        loudness.measure(song["path"], self.measured_songs)
                        self.ready(songs[i + 1:i + 2])
            except OSError as e:
                self.debug("not measured:", e)
            done = id(songs), i

    def ready(self, songs):
        """Make the files of these before they are asked for."""

    def end(self, why):
        self.over = why if self.over is None else self.over
        self.news.set()

    def listen(self):
        where = path(self.place, "sock")
        everything.forget(where)
        self.door = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.door.bind(where)
        self.door.listen(8)

        def come_in():
            while True:
                try:
                    connection, _ = self.door.accept()
                except OSError:
                    return
                threading.Thread(target=hear, args=(connection,), daemon=True).start()

        def hear(connection):
            try:
                r = Request(connection)
                if not r.asked:                         # it only looked whether somebody is here (places()): no reason to stop speaking
                    return connection.close()
                if r.do == "step":                      # at once: two that ask each other must not wait for each other
                    return r.answer(**self.where())
                if r.do == "others":                    # at once too: it must not end a voice
                    self.others = r.asked["others"]
                    return r.answer(ok=True)
                self.todo.append(r)
                self.news.set()
            except (OSError, ValueError):
                connection.close()
        threading.Thread(target=come_in, daemon=True).start()

    def where(self):
        return {"state": "alone"}

    def what(self):
        s = self.songs[self.i]
        return {"title": s["title"], "artist": s["artist"], "album": s["album"], "paused": self.paused(), "left": len(self.songs) - self.i - 1, "name": self.name, "code": CODE}

    def obey(self, r):
        """One request, except a voice."""
        if r.do == "what":
            return r.answer(**self.what())
        try:
            if r.do == "stop":
                r.answer(**self.what())
                raise Over("")
            if r.do == "play":
                self.take(r.asked["queue"])
                everything.write(path(self.place, "json"), json.dumps(r.asked["queue"]))      # what plays now, for `music save`
                self.load(*self.first)
                self.begun()
            elif r.do == "next":
                if self.i + 1 >= len(self.songs):
                    return r.answer(no="that was the last song", **self.what())
                self.load(self.i + 1)
            elif r.do == "pause":
                self.pause()
            elif r.do in ("resume", "go"):
                time.sleep(max(0, min(10, r.asked.get("at", 0) - time.monotonic())))
                self.resume()
            else:
                return r.answer(no="what?")
            r.answer(**self.what())
        except cast.CastError as e:
            r.answer(no=str(e))

    def run(self):
        """Until all is played or somebody ends it. Returns the reason, "" when there is nothing to tell."""
        try:
            self.open()
            self.listen()
            self.load(*self.first)
            self.begun()
            threading.Thread(target=self.look_ahead, daemon=True).start()
            everything.tell_systemd("READY=1")
            while self.over is None:
                everything.tell_systemd("WATCHDOG=1")
                while self.todo:
                    self.obey(self.todo.pop(0))
                self.look()
                self.news.wait(self.STEP)
                self.news.clear()
            why = self.over
        except Over as e:
            why = str(e)
        except (cast.CastError, rooms.NoRoom, OSError) as e:
            why = str(e)
        except Exception as e:                          # `speaker`'s own "Refused", and what nobody thought of
            why = str(e) or type(e).__name__
            self.debug("ended by", repr(e))
        everything.write(path(self.place, "why"), why)
        everything.forget(path(self.place, "sock"))
        self.close()
        for r in self.todo:
            r.answer(no="the music has ended")
        return why


# ---- in a room -------------------------------------------------------------------------------------------------------------------------------
class Bed:
    """The song under the voice: quiet raw sound from one place in it on. ratio(): how much quieter still, because the voice has a higher level.
    gain: the dB that the song itself is played with."""
    def __init__(self, song, at, rate, hole=stream.HOLE_S, ratio=lambda: 1.0, gain=0.0):
        self.rate, self.used, self.hole, self.ratio = rate, 0, hole, ratio
        self.p = subprocess.Popen(["ffmpeg", "-v", "quiet", "-ss", f"{at:.2f}", "-i", "file:" + full(song), "-vn", "-f", "s16le", "-ac", "1", "-ar", str(rate),
                                   "-af", f"volume={DUCK * 10 ** (gain / 20):.4f}", "-"], stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def under(self, voice):
        """The voice with the song under it."""
        song = self.p.stdout.read(len(voice)).ljust(len(voice), b"\0")
        self.used += len(voice) + int(self.hole * self.rate) * 2
        self.p.stdout.read(int(self.hole * self.rate) * 2)          # goes by while the speaker takes the next piece
        return audioop.add(audioop.mul(voice, 2, LIFT), audioop.mul(song, 2, self.ratio()), 2)

    def seconds(self):
        return self.used / 2 / self.rate

    def close(self):
        self.p.kill()
        self.p.stdout.close()
        self.p.wait()


def full(song):
    """The file of a song: inside the music folder, or an error."""
    p = os.path.realpath(os.path.join(library.ROOT, song["path"]))
    if not p.startswith(library.ROOT + os.sep):
        raise OSError("not in the music folder")
    return p


class Near:
    """A speaker that the microphone hears. It alone is muted while a dictation records, whatever its team does, over a connection of its own: that is
    always open, or the key would have to wait for it, and a thread looks every 20 ms, because the player may be waiting for something at that moment.
    Who wants it silent for another reason (a voice that is for another speaker) asks here: so there is one who mutes it, and undoes that when the last reason is gone."""
    STEP, PING_S, DEAD_S, NO_WORD_S = 0.02, 4, 12, 1

    def __init__(self, room, note, debug):
        self.room, self.debug, self.ears = room, debug, everything.Ears(note, debug)
        self.c, self.wanted, self.voice, self.over, self.tried, self.pinged = None, True, False, False, -9.0, 0.0       # wanted: it belongs to the team; voice: the other reason
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        while not self.over:
            try:
                if not (self.wanted or self.voice or self.ears.muted or self.ears.unmuted):
                    self.drop()
                elif self.there():
                    self.ears.far = not self.wanted and not self.ears.muted         # it has left the team: silent to the end of this dictation, not for the next one
                    self.ears(self.c, self.voice)
            except (cast.CastError, OSError) as e:
                self.debug(self.room["name"], e)
            time.sleep(self.STEP)
        if self.c:
            self.ears.close(self.c)                     # when it can't be told now, tidy() does it
        self.drop()

    def there(self):
        """Is there a connection that works? If not, a new one, tried once a second."""
        c, now = self.c, time.monotonic()
        if c and not c.lost and now - c.heard < self.DEAD_S and not c.heard < self.ears.owes < now - self.NO_WORD_S:
            if now - self.pinged > self.PING_S:
                self.pinged = now
                c.ping()
            return True
        if now - self.tried < 1:
            return False
        self.tried = now
        self.drop()
        room = next((r for r in rooms.load() if r["id"] == self.room["id"]), self.room)         # where it is now
        c = cast.Cast(room["host"], room["port"], timeout=1.5)
        try:
            c.status()
        except cast.CastError:
            c.close()
            raise
        self.c, self.ears.sure = c, False
        pid = (everything.noted(self.ears.note) or {}).get("pid")
        if pid and pid != os.getpid() and not everything.alive(pid):         # muted by a player that was killed: ours to undo
            self.ears.unmuted = now
        return True

    def drop(self):
        if self.c:
            self.c.close()
            self.c = None

    def silent(self):
        """Is it muted, by us or by hand?"""
        c = self.c
        return self.ears.muted or bool(c and not self.ears.unmuted and c.volume()[1])

    def hush(self):
        """Something is said that is not for this one. Returns when it says that it is muted; it stays so until voice is False again."""
        self.voice, end = True, time.monotonic() + 2.5
        while True:
            c = self.c
            if c and not c.lost and c.volume()[1] and not self.ears.unmuted:
                return
            if time.monotonic() > end:
                raise cast.CastError("does not say that it is muted" if c and not c.lost else "does not answer")
            time.sleep(0.01)


class InRoom(Player):
    STEP = 0.05
    LEAD_S = 0.2                                        # the song goes on for this long until the first piece of the voice is heard
    LOWER_S = 4                                         # the song waits for so long for a speaker that does not go back to its level
    BACK_S = 2.0                                        # from the end of a voice that one of a team spoke alone until the team plays again
    TAIL_S = 0.4                                        # of the song alone under the end of the voice, when its end came as a surprise

    def __init__(self, room, c, queue, hush_note, remember, copy, debug, hold=lambda r: None):
        """remember(url, session) notes what is ours; copy(rate) makes the silent copy of the voice for the Glass, or None; hold(room): the room is
        in use for as long as what this returns is open."""
        super().__init__(room["id"], queue, debug)
        self.members, self.hush_note, self.silenced = room.get("members") or [], hush_note, []
        self.whole, self.counted, self.lone = self.members, time.monotonic(), None       # who was in the team at first; when it was last asked; who of them speaks alone now
        self.hosts, self.hold_it, self.held = {r["host"] for r in [room, *self.members]}, hold, {r["id"]: hold(r) for r in self.members}
        self.hole = GROUP_HOLE_S if self.members else stream.HOLE_S
        self.room, self.c, self.remember, self.copy = room, c, remember, copy
        self.near, self.recording = {}, everything.Dictation()                          # the speakers that the microphone hears
        self.app = self.server = self.voice = None
        self.sung, self.begin = None, (0, 0.0)              # the last song that was heard; the one that was loaded, and from where on
        self.longest = 0.0                                  # of the pieces of the last voice, in seconds
        self.stepping, self.changed, self.last, self.known, self.measured, self.compared, self.steps = False, 0.0, None, None, 0.0, 0.0, 0
        self.turn, self.loaded, self.errors, self.since, self.asked_at, self.glass, self.quiet = 0, 0, 0, 0.0, 0.0, False, None
        self.box, self.converting = tempfile.TemporaryDirectory(prefix="music-"), threading.Lock()

    def take(self, queue):
        super().take(queue)
        self.others = queue.get("others") or []             # the other places of the house, to keep step with
        self.kept = bool(queue.get("kept"))                 # keeper.py sees to it that every speaker plays: a team that is gone is its business

    # -- the files
    def body(self, h, rest):
        """The web server's answer: one song of this queue, or one piece of the voice."""
        m = re.fullmatch(r"([gv])(\d+)/(\d+)", rest)
        try:
            if m and m[1] == "v" and self.voice and int(m[2]) == self.voice["turn"]:
                return self.voice_body(h, int(m[3]))
            if m and m[1] == "g" and int(m[2]) == self.of and int(m[3]) < len(self.songs):
                song = self.songs[int(m[3])]
                return stream.file_body(self.made(song) if self.louder(song) or not self.as_it_is(song) else full(song), self.kind(song))(h, "")
        except OSError as e:
            self.debug("can't give out", rest, e)
        h.send_response(404)
        h.send_header("Content-Length", "0")
        h.end_headers()

    def as_it_is(self, song):
        return library.kind(song["path"]) in PLAYS.get(song["codec"], ((),))[0]

    def kind(self, song):
        """What to call the file that the speaker gets. An mp3 stays one, louder or not."""
        return PLAYS[song["codec"]][1] if self.as_it_is(song) and (song["codec"] == "mp3" or not self.louder(song)) else "audio/flac"

    def made(self, song):
        """The file of a song as the speaker can play it, and as loud as the others."""
        by, mp3 = self.louder(song), self.kind(song) == PLAYS["mp3"][1]
        out = os.path.join(self.box.name, f"{zlib.crc32(os.fsencode(song['path'])):08x}{by:+.1f}.{'mp3' if mp3 else 'flac'}")
        if os.path.exists(out):                         # the song that plays does not wait while the next one is made
            os.utime(out)
            return out
        with self.converting:                           # asked for twice: once is enough
            if os.path.exists(out):
                return out
            for old in sorted(os.scandir(self.box.name), key=lambda e: e.stat().st_mtime)[:-2]:
                os.unlink(old.path)
            t = time.monotonic()
            if mp3:
                data = loudness.read(full(song))
                loudness.turn(data, round(by / loudness.STEP))
                with open(out + ".part", "wb") as f:
                    f.write(data)
            else:
                r = subprocess.run(["ffmpeg", "-v", "error", "-i", "file:" + full(song), "-vn", "-af", f"volume={self.gained(song)[1]}dB", "-ac", "2", "-ar", str(RATE), "-sample_fmt", "s16",
                                    "-compression_level", "1", "-f", "flac", out + ".part"], stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
                if not os.path.exists(out + ".part") or os.path.getsize(out + ".part") < 10000:
                    raise OSError(r.stderr.decode("utf-8", "replace")[-200:])
            os.rename(out + ".part", out)
            self.debug("made", song["path"], f"{by:+.1f} dB,", round(time.monotonic() - t, 2), "s")
            return out

    def ready(self, songs):
        for song in songs:
            try:
                if self.louder(song) or not self.as_it_is(song):
                    self.made(song)
            except (OSError, subprocess.SubprocessError) as e:
                self.debug("can't make", song["path"], e)

    def item(self, i, at=0.0, wait=False):
        s = self.songs[i]
        about = {k: v for k, v in (("title", s["title"]), ("artist", s["artist"]), ("albumName", s["album"])) if v}
        return {"media": {"contentId": f"{self.url}/g{self.of}/{i}", "contentType": self.kind(s), "streamType": "BUFFERED", "metadata": {"metadataType": 3, **about}},
                "autoplay": not wait, "preloadTime": 20, **({"startTime": round(at, 2)} if at > 0.05 else {})}

    # -- the speaker
    def open(self):
        self.of = 0
        threading.Thread(target=self.ready, args=(self.songs[self.first[0]:][:1],), daemon=True).start()        # while the speaker makes ready too
        self.gently(self.members or [self.room])
        self.told()
        self.listeners()
        self.server, self.url = stream.serve(self.c.local, self.hosts, self.body, patience=LEFT_PAUSED_S)
        self.launch()

    def gently(self, speakers):
        """A room's first music since this computer was started is not louder than FIRST_LEVEL."""
        for r in speakers:
            first = path(r["id"], "level")
            if not os.path.exists(first):
                try:
                    c = cast.Cast(r["host"], r["port"], timeout=2) if self.members else self.c
                    c.status()
                    if c.volume()[0] > FIRST_LEVEL:
                        c.set_volume(level=FIRST_LEVEL)
                    if self.members:
                        c.close()
                except cast.CastError:
                    continue
            everything.write(first, "")

    def listeners(self):
        """Which speakers does the microphone hear? Each has its own way to be silent. One that has left the team keeps it: it may come back."""
        here = {r["id"]: r for r in self.members or [self.room] if not rooms.far(r)}
        for i, r in here.items():
            if i not in self.near:
                self.near[i] = Near(r, self.hush_note(r), self.debug)
        for i, n in self.near.items():
            n.wanted = i in here

    def count(self):
        """Who is in the team now? Speakers join one that plays, and play along at once (a real one did, 4 s after the start), and they drop out of it."""
        self.counted = time.monotonic()
        try:
            now = self.c.members(1)
        except cast.CastError:
            return
        known = {r["id"].replace("-", ""): r for r in [*rooms.load(), *self.whole]}
        members = [known[i] for i in now if i in known]
        if {r["id"] for r in members} == {r["id"] for r in self.members} or self.room["host"] not in {r["host"] for r in members}:
            return                                      # nothing new, or an answer in which its own leader is missing
        new = [r for r in members if r["id"] not in {m["id"] for m in self.members}]
        self.debug("the team is now", [r["name"] for r in members])
        group = next((g for g in rooms.load() if g["id"] == self.room.get("group")), {})
        whole = len(members) > 1 and set(group.get("belong") or [""]) <= {r["id"] for r in members}
        self.hosts |= {r["host"] for r in new}
        self.members = members
        self.held.update({r["id"]: self.hold_it(r) for r in new})
        for i in set(self.held) - {r["id"] for r in members}:
            gone = self.held.pop(i)                     # free for a player of its own
            if gone:
                gone.close()
        self.room = {**self.room, "members": members, "name": group["name"] if whole else rooms.listed([r["name"] for r in members])}
        self.listeners()
        self.told()
        threading.Thread(target=self.gently, args=(new,), daemon=True).start()

    def told(self):
        """For the others: which speakers play here."""
        if self.members:
            everything.write(path(self.place, "team"), json.dumps(self.room))

    def launch(self):
        app = self.c.app()
        self.app = app if app and app.get("appId") == cast.PLAYER and app.get("transportId") else self.c.launch(20)
        self.remember(self.url, self.app["sessionId"])

    def load(self, i, at=0.0, wait=False):
        """Play from this place on."""
        self.of += 1
        self.only(i)
        self.begin = i, at
        self.i, self.loaded, self.since = i, min(len(self.songs), i + AHEAD), time.monotonic()
        self.c.queue_items(self.app, [self.item(k, at if k == i else 0, k == i and (wait or self.hold)) for k in range(i, self.loaded)], timeout=0)

    def begun(self):
        """Wait until the speaker plays (or, when it is to wait for `go`, could)."""
        end = time.monotonic() + 40
        while time.monotonic() < end:
            self.check()
            self.follow()
            if self.state() in (("PAUSED", "PLAYING") if self.hold else ("PLAYING",)) and self.mine():
                self.hold = False
                return
            everything.tell_systemd("WATCHDOG=1")
            with self.c.changed:
                self.c.changed.wait(0.05)
        raise Over(f"{self.room['name']} does not start the music")

    def state(self):
        return self.c.media.get("playerState")

    def address(self):
        return str((self.c.media.get("media") or {}).get("contentId") or "")

    def mine(self):
        """The number of the song that the speaker tells of, if it is of the queue as it is now."""
        head = f"{self.url}/g{self.of}/"
        return self.address().startswith(head) and (int(self.address()[len(head):]) + 1)

    def position(self):
        if not self.mine():
            return 0.0
        m = self.c.media
        return float(m.get("currentTime") or 0) + (time.monotonic() - m["at"] if m.get("playerState") == "PLAYING" else 0)

    def reached(self):
        """How far the song is, also before it is heard: between two songs a speaker tells the new song already, but still the place in the old one."""
        if self.state() in ("PLAYING", "PAUSED") or self.sung == (self.of, self.mine()):
            return self.position()
        return self.begin[1] if self.mine() == self.begin[0] + 1 else 0.0

    def paused(self):
        return self.state() == "PAUSED"

    def pause(self):
        self.glass = False
        if self.state() != "PAUSED":
            self.c.control(self.app, "PAUSE")

    def resume(self):
        self.glass = False
        if self.state() == "PAUSED":
            self.c.control(self.app, "PLAY")
        elif self.state() == "IDLE":
            self.load(self.i)

    def check(self):
        """Is the speaker still there, and is it still our music that plays?"""
        if self.over is not None:
            raise Over(self.over)
        now = time.monotonic()
        if now - self.asked_at > 5:
            self.asked_at = now
            try:
                self.c.ping()
            except cast.CastError:
                pass
        if self.c.lost or now - self.c.heard > (12 if self.kept else 25):
            self.again()
        app = self.c.app()
        if not app or app.get("sessionId") != self.app["sessionId"]:
            raise Over(TAKEN if app else f"it was ended on {self.room['name']}, or another sound took the speaker")
        if self.address() and not self.address().startswith(self.url) and self.state() not in (None, "IDLE"):
            raise Over(TAKEN)

    def again(self):
        """The connection broke: the speaker goes on playing by itself for a while, so there is time to find it again."""
        self.debug("the connection broke:", self.c.lost)
        if self.lone:
            raise cast.CastError("the connection broke")
        if self.members and not self.kept:
            return self.gather()
        end = time.monotonic() + (5 if self.members else 60)
        while True:
            self.c.close()
            try:
                self.c = cast.Cast(self.room["host"], self.room["port"], timeout=4)
                self.c.status()
                if not self.members and rooms.is_it(self.room) is False:
                    raise Over(f"{self.room['name']} has another address now")
                app = self.c.app()
                if app and app.get("sessionId") == self.app["sessionId"]:
                    self.c.media_status(app)
                elif self.kept:                         # nobody stopped it: it was restarted, or its team was made anew
                    raise Over(LOST)
                return
            except cast.CastError as e:
                if time.monotonic() > end:
                    raise Over(LOST if self.members else f"{self.room['name']} {e}")
                everything.tell_systemd("WATCHDOG=1")
                if self.over is not None:
                    raise Over(self.over)
                time.sleep(1)

    def gather(self, i=None, at=0.0):
        """The leader of the team is gone. The others find a new one by themselves within some seconds, and the music goes on there from where it was."""
        import house
        end, was = time.monotonic() + 60, self.room["host"]
        i, at = (self.i, self.reached()) if i is None else (i, at)
        paused = self.state() == "PAUSED"
        self.c.close()
        while time.monotonic() < end:
            everything.tell_systemd("WATCHDOG=1")
            if self.over is not None:
                raise Over(self.over)
            seen = house.Seen(self.room, self.whole)
            seen.close()
            ours = {r["id"] for r in self.whole}
            for t in sorted(seen.teams, key=lambda t: (-len(t["members"]), t["host"] != was)):
                if len(t["members"]) < 2 and time.monotonic() < end - 40:
                    continue                            # they are still looking for each other
                if any(p != self.place and ours & set(team(p)) & {r["id"] for r in t["members"]} for p in places()):
                    raise Over("its speakers play with another team now")
                try:
                    self.c = cast.Cast(t["host"], t["port"], timeout=3)
                    self.c.status()
                    self.debug("the team now:", t["name"], "led by", t["host"])
                    self.room = {**self.room, "host": t["host"], "port": t["port"]}
                    app = self.c.app()
                    if app and app.get("appId") == cast.PLAYER and app.get("transportId"):
                        self.c.media_status(app)
                        if self.address().startswith(self.url) and self.state() not in (None, "IDLE"):
                            self.app = app              # it was only the connection
                            return
                    self.launch()
                    self.load(i, at, paused)
                    self.told()
                    return
                except cast.CastError as e:
                    self.debug("the new leader:", e)
            time.sleep(1)
        raise Over(f"{self.room['name']}: no answer any more")

    def follow(self):
        """Keep up with the speaker: which song it plays, what it needs next, what it could not play."""
        now, number, state = time.monotonic(), self.mine(), self.state()
        if (self.of, number, state) != self.last:
            if number and self.last and (self.of, number) != self.last[:2]:
                self.compared, self.steps = 0.0, 0
            self.last, self.changed, self.known = (self.of, number, state), now, None
        if number:
            self.i = number - 1
        if number and state == "PLAYING":
            self.since, self.sung = now, (self.of, number)
            if self.position() > 5:
                self.errors = 0
            if self.loaded < len(self.songs) and self.i >= self.loaded - 4:
                more = range(self.loaded, min(len(self.songs), self.loaded + AHEAD))
                self.loaded = more.stop
                self.c.queue_items(self.app, [self.item(k) for k in more], insert=True, timeout=0)
        elif number and state == "IDLE" and self.c.media.get("idleReason") in ("FINISHED", "ERROR", "CANCELLED"):
            why = self.c.media["idleReason"]
            if why == "CANCELLED":
                raise Over(STOPPED)
            if why == "FINISHED" and self.i + 1 < self.loaded and now - self.c.media["at"] < 1.5:
                return                                  # the next one is on its way
            self.errors += why == "ERROR"
            self.debug("the speaker says", why, "at", self.songs[self.i]["path"])
            if self.i + 1 >= len(self.songs) or self.errors > 4:
                raise Over(f"{self.room['name']} {CANT}" if self.errors > 4 or self.errors == len(self.songs) else "")
            self.load(self.i + 1)
        elif state == "PAUSED":
            if now - self.since > LEFT_PAUSED_S:
                raise Over(LEFT)
        elif now - self.since > 60:                     # not a word of it
            raise Over(f"{self.room['name']} does not play the music")

    def look(self):
        self.check()
        try:
            self.follow()
            if self.members and time.monotonic() - self.counted > (COUNT_S / 4 if self.recording() else COUNT_S):       # one that joins now must be silent soon
                self.count()
            if (self.others or self.kept) and self.state() == "PLAYING" and time.monotonic() - max(self.changed + STEADY_S, self.measured + 2) > 0:
                self.measured = time.monotonic()
                self.measure()
                if self.known and self.others and time.monotonic() - self.compared > STEP_S:
                    self.compared = time.monotonic()
                    self.keep_step()
            glass = os.path.exists(everything.GLASS)
            if glass and not self.glass and self.state() == "PLAYING":
                self.debug("a view from the Glass runs: paused, or the singing would be taken for a person")
                self.pause()
                self.glass = True
            elif self.glass and not glass:
                self.resume()
        except cast.CastError as e:
            self.debug("the speaker:", e)               # check() decides

    def where(self):
        """For the other places of the house, and for the keeper: which song, and how far it is ahead of the clock that all processes here share."""
        known, state = self.known, self.state()
        more = {"id": self.ident, "members": [r["id"] for r in self.members], "paused": state == "PAUSED" and not self.stepping and not self.hold and not self.voice, "voice": bool(self.voice or self.silenced or self.lone)}
        if not known or self.stepping or self.lone or self.c.lost or state != "PLAYING":
            if self.mine() and state == "PLAYING" and not self.c.lost and time.monotonic() - self.changed > 0.5:             # to a second or so: over a slow link nothing better may come
                more.update(i=self.mine() - 1, about=self.position() - time.monotonic())
            return {"state": "changing", **more}
        return {"state": "steady", "i": known[0], "zero": known[1], "seconds": self.songs[known[0]]["seconds"] or 0, **more}

    def measure(self):
        """Asked, because it stumbles without a word; and only a quick answer counts, or the way it took would look like a difference."""
        number, t = self.mine(), time.monotonic()
        now = self.c.request(self.app["transportId"], cast.MEDIA, {"type": "GET_STATUS"}, 2)["status"]
        took, self.known = time.monotonic() - t, None
        if took < 0.1 and now and now[0].get("playerState") == "PLAYING" and number and self.mine() == number:
            self.known = number - 1, float(now[0].get("currentTime") or 0) - t - took / 2

    def keep_step(self):
        """The house in several teams: each goes from song to song in its own time. Who is ahead pauses for as long as it is ahead: that is exact to
        0.02 s, while a jump in an mp3 lands up to 1 s beside the place. Only who is far behind jumps."""
        me, others = self.where(), [m for m in (ask(p, 1, do="step") for p in self.others) if m and m.get("state") == "steady"]
        if me["state"] != "steady" or not others:
            return
        ahead = {}
        for m in others:
            songs, first = me["i"] - m["i"], min(me, m, key=lambda x: x["i"])
            ahead[me["zero"] - m["zero"] + (0 if not songs else (1 if songs > 0 else -1) * (first["seconds"] if abs(songs) == 1 else 9999))] = m
        by, far_ahead = max([d for d in ahead if d < FAR_BEHIND_S], default=0), ahead[min(ahead)]
        if min(ahead) < -FAR_BEHIND_S:
            at = far_ahead["zero"] + time.monotonic() + 0.3
            if at < far_ahead["seconds"] - 5:
                self.debug("far behind the others: to song", far_ahead["i"], "at", round(at, 1))
                self.load(far_ahead["i"], at)
        elif by > STEP_OFF_S and self.steps < 3:        # one that stumbles all the time must not stop the whole house
            self.steps += 1
            self.debug("ahead of the others: waits for", round(by, 2), "s")
            end, self.stepping = time.monotonic() + by, True
            try:
                self.c.control(self.app, "PAUSE", timeout=0)
                while (left := end - time.monotonic()) > 0 and self.over is None and not self.todo:
                    time.sleep(min(left, 0.02))
                self.c.control(self.app, "PLAY", timeout=0)
                self.c.wait(lambda: self.state() == "PAUSED", 0.5, "")
                self.c.wait(lambda: self.state() != "PAUSED", 2, "it does not go on")
            finally:
                self.changed, self.stepping, self.known = time.monotonic(), False, None

    def mute_others(self, only):
        """What is said now is for one speaker of the team: all others are muted until it is over. Returns "", or why not: then nothing is said."""
        def mute(r):
            if r["id"] in self.near:                    # a dictation may begin or end meanwhile: one of the two would undo what the other did
                self.silenced.append((r, None))
                return self.near[r["id"]].hush()
            c = cast.Cast(r["host"], r["port"], timeout=1.5)
            c.status()
            if not c.volume()[1]:
                everything.write(self.hush_note(r), json.dumps({"muted": True, "pid": os.getpid()}))
                self.silenced.append((r, c))
                c.set_volume(muted=True, timeout=2)
            if not c.volume()[1]:
                raise cast.CastError("does not say that it is muted")

        def one(r):
            try:
                mute(r)
            except (cast.CastError, OSError) as e:
                failed.append(f"{r['name']} {e}, and it would be heard there")
        failed, others = [], [r for r in self.members if r["id"] != only]
        threads = [threading.Thread(target=one, args=(r,), daemon=True) for r in others]
        for t in threads:
            t.start()
        for t in threads:
            t.join(4)
        if failed or any(t.is_alive() for t in threads):
            self.debug("not muted:", failed)
            self.unmute_others()
            return failed[0] if failed else "the other speakers do not answer"
        time.sleep(0.3)                                 # until it is silent there
        return ""

    def unmute_others(self):
        def one(r, c):
            if not c:
                self.near[r["id"]].voice = False
                return
            for _ in range(3):
                try:
                    c.set_volume(muted=False, timeout=2)
                    everything.forget(self.hush_note(r))
                    return c.close()
                except cast.CastError:
                    try:
                        c = cast.Cast(r["host"], r["port"], timeout=2)
                    except cast.CastError:
                        pass                            # the note stays: whoever comes there next does it
        threads = [threading.Thread(target=one, args=x, daemon=True) for x in self.silenced]
        self.silenced = []
        for t in threads:
            t.start()
        for t in threads:
            t.join(5)

    def obey(self, r):
        if r.do == "voice":
            self.speak(r)
        else:
            super().obey(r)

    # -- the voice over it
    def voice_body(self, h, k):
        v = self.voice
        with v["one"]:
            while len(v["given"]) <= k:
                b = v["speech"].item(len(v["given"]))
                if b is None:                           # the voice ended where nobody expected it: a moment of the song
                    v["tail"], b = True, stream.wav(bytes(int(self.TAIL_S * v["speech"].rate) * 2), v["speech"].rate)
                pcm = b[44:]
                v["given"].append(v["bed"].under(pcm) if v["bed"] else pcm)
                self.longest = max(self.longest, len(pcm) / 2 / v["speech"].rate)
                if v["tail"]:
                    break
            b = stream.wav(v["given"][min(k, len(v["given"]) - 1)], v["speech"].rate)
        h.send_response(200)
        for key, value in (("Content-Type", "audio/wav"), ("Cache-Control", "no-store"), ("Content-Length", str(len(b)))):
            h.send_header(key, value)
        h.end_headers()
        try:
            if h.command != "HEAD":
                h.wfile.write(b)
        except OSError:
            pass

    def speak(self, r):
        """Say what comes in over the song, and go on with the song."""
        if self.c.volume()[1]:
            return r.answer(no=f"{self.room['name']} is muted")
        only = r.asked.get("only")
        if only:
            self.count()                                # one that has joined a moment ago must not hear it
        who = next((m for m in self.members if m["id"] == only), None)
        if only and not who:
            return r.answer(no="that speaker is not one of them")
        c, leads = None, bool(who) and who["host"] == self.room["host"]
        if who:                                         # to say it by itself when another one leads, and in any case for its own level
            try:
                c = cast.Cast(who["host"], who["port"], timeout=2)
                c.status()
            except cast.CastError as e:
                self.debug("no way to", who["name"], "but the team:", e)
                c = c and c.close()
        alone = c and not leads
        if c and c.volume()[1] or only in self.near and self.near[only].silent():
            if c:
                c.close()
            return r.answer(no=f"{who['name']} is muted")
        no = self.mute_others(only) if only and not alone else ""
        if no:
            if c:
                c.close()
            return r.answer(no=no)
        loud = None
        if c or not self.members:                       # one speaker says it: at a level of its own
            loud = level.Volume(who or self.room, c or self.c, r.asked.get("level"), bool(r.asked.get("reply")), firm=True)
        try:
            self.say_over(r, who if alone else None, c, loud)
        finally:
            if c:
                c.close()
            if self.silenced:
                end = time.monotonic() + stream.InOne.MAX_S + 5             # not before the speaker itself says that the voice is over
                while "/v" in self.address()[len(self.url):] and self.state() != "IDLE" and not self.c.lost and time.monotonic() < end:
                    everything.tell_systemd("WATCHDOG=1")
                    time.sleep(0.02)
                if self.c.lost:                                             # it can't say so: as long as it could still be speaking
                    self.debug("no connection: the others stay muted for a while")
                    time.sleep(min(20, self.longest))
                time.sleep(0.4)
                self.unmute_others()

    def aside(self, who, c):
        """One speaker of the team says it, and another one leads: through the team the sentence would go by way of the leader, and may come out in pieces
        when the leader's Wi-Fi is bad (it did once, most likely for that). So the team lets go, and this one speaks by itself, over its own way. Returns what home() needs."""
        team = self.c, self.app, self.hole
        try:
            self.lone = who["id"]
            self.c.quit(self.app["sessionId"], 2)
            c.wait(lambda: (c.app() or {}).get("appId") not in cast.IN_GROUP, 2, "is not let go by its team")
            self.c, self.hole = c, stream.HOLE_S
            self.launch()
            return team
        except cast.CastError:
            self.c, self.app, self.hole = team
            raise

    def home(self, team, i, at):
        """The team has all its speakers again."""
        self.c, self.app, self.hole = team
        self.lone, self.counted = None, time.monotonic()
        try:
            self.launch()
        except cast.CastError as e:
            self.debug("the team does not come back:", e)
            if self.kept:
                raise Over(LOST)
            self.gather(i, at)

    def lower(self, loud, plays=False):
        """The level of the song again, before the song is (plays: it is there already). A speaker that does not do it now must not end the music, so it is
        asked again and again."""
        end = time.monotonic() + self.LOWER_S
        while not loud.lower(0 if plays else level.TAIL_S - 0.1, 1.5):      # 0.1 s have gone by since its last word
            if time.monotonic() > end:
                self.debug("it stays at the level of the voice for now:", loud.room["name"])

                def later():
                    while self.over is None and not loud.lower(0, 1.5):
                        time.sleep(1)
                    loud.end()
                return threading.Thread(target=later, daemon=True).start()
            everything.tell_systemd("WATCHDOG=1")
            time.sleep(0.05)
        time.sleep(0 if plays else level.SETTLE_S)

    def cut(self, loud):
        """The music ends in the middle of a voice: silence, and the level as it was."""
        try:
            if (self.c.app() or {}).get("sessionId") == self.app["sessionId"] and "/v" in self.address()[len(self.url):] and self.state() != "IDLE":
                self.c.control(self.app, "STOP", timeout=0)
        except cast.CastError:
            pass
        loud.back(0.1, 1.5)                             # if it can't be told now, tidy() does it

    def say_over(self, r, who=None, c=None, loud=None):
        """who: the one of the team that says it by itself, c: the connection to it, loud: its level, for as long as nothing but the voice is heard."""
        r.answer(last=False, ok=True)
        speech = (stream.InOne if self.members and not who else stream.Speech)(r.sound, int(r.asked.get("rate") or 24000))
        speech.begin()
        while not speech.data and not speech.finished:  # the song goes on until there is a word to say
            self.look()
            with speech.more:
                speech.more.wait(0.02)
        if not speech.data:
            return r.answer(code=NOTHING)
        if loud:
            try:
                loud.take(True)                         # from now on the knob turns the voice
            except (cast.CastError, OSError) as e:
                self.debug("no level of its own:", e)
                loud = None
        own = bool(loud) and loud.wanted is not None
        # (between two songs it says neither PLAYING nor PAUSED: the music goes on after the voice all the same)
        playing, i, at, song, clock = self.state() != "PAUSED" and bool(self.mine()), self.i, self.reached(), self.songs[self.i], time.monotonic()
        team, was = None, at
        if who:
            team = self.c, self.app, self.hole
            try:
                team = self.aside(who, c)
            except cast.CastError as e:                 # then by way of the team after all
                self.debug(who["name"], "can't say it by itself:", e)
                self.home(team, i, at)
                team, no = None, self.mute_others(who["id"])
                if no:
                    self.go_on(i, at, not playing)
                    if loud:
                        loud.end()
                    return r.answer(code=1)
        self.turn += 1
        self.longest = 0.0
        self.voice = v = {"turn": self.turn, "speech": speech, "bed": Bed(song, at + self.LEAD_S, speech.rate, self.hole, loud.ratio if loud else lambda: 1.0, self.louder(song)) if playing else None,
                          "given": [], "tail": False, "one": threading.Lock(), "loud": loud, "own": own}
        copy = self.copy(speech.rate)
        self.debug("the voice, over", song["title"], "at", round(at, 1), "by " + who["name"] if team else "")
        url, code, back, began = f"{self.url}/v{self.turn}", 1, False, None
        try:
            self.c.queue(self.app, [f"{url}/0"], "audio/wav", timeout=0, wait=own)
            code, back, began = self.say(r, v, url, i, at, playing, copy)
        except cast.CastError as e:
            self.debug("the voice broke off:", e)
        except Over as e:
            if self.over is not None or not team:
                if loud:
                    self.cut(loud)
                raise
            self.debug("the voice was ended:", e)       # on that one speaker: the team still has its song
        finally:
            if copy:
                copy.close()
            if v["bed"]:
                v["bed"].close()
        if not back:                                    # stopped, or the song could not be put behind it
            if code:
                try:
                    self.c.control(self.app, "STOP", timeout=0)
                except cast.CastError:
                    pass
                at += time.monotonic() - began if began and playing else 0
            else:
                at += self.LEAD_S + v["bed"].seconds() if v["bed"] else 0
            if team:
                time.sleep(0.4)                         # until the last word is heard
            if loud:
                self.lower(loud)
            if team:
                self.home(team, i, at)
            if (team or own) and playing and self.others:       # to where the other places of the house are by then, or they would have to wait for this one
                then = time.monotonic() + self.BACK_S
                self.go_on(i, was + then - clock, True)
                while time.monotonic() < then + 4 and not (self.mine() and self.paused()) and not self.c.lost:
                    time.sleep(0.02)
                time.sleep(max(0, then - time.monotonic()))
                self.c.control(self.app, "PLAY", timeout=0)
            else:
                self.go_on(i, at, not playing)
        elif loud:
            self.lower(loud, True)
        if loud:
            loud.end()                                  # from now on the knob turns the music
        self.voice = None
        r.answer(code=code)

    def go_on(self, i, at, wait):
        length = self.songs[i]["seconds"]
        if length and at > length - 1 and i + 1 < len(self.songs):
            i, at = i + 1, max(0.0, at - length)
        self.load(i, at, wait)

    def say(self, r, v, url, i, at, playing, copy):
        """Keep the queue one piece ahead of the voice, the song behind the last. Returns (exit status, the song is there, when it began)."""
        speech, queued, last, began, quiet, loud = v["speech"], 1, -1, None, None, v["loud"]
        moved, seen, behind, held, of = time.monotonic(), None, False, v["own"], self.of
        while True:
            now = time.monotonic()
            self.check()
            everything.tell_systemd("WATCHDOG=1")
            for q in [q for q in self.todo if q.do == "what"]:
                self.todo.remove(q)
                q.answer(**{**self.what(), "paused": not playing})
            if r.gone() or self.todo and self.todo[0].do != "voice":
                return 1, False, began
            address, state = self.address(), self.state()
            if (address, state, len(v["given"])) != seen:
                moved, seen = now, (address, state, len(v["given"]))
            if now - moved > stream.MAX_S + 30:
                return 1, False, began
            if self.of != of and self.mine():
                self.i = self.mine() - 1
                return 0 if behind else 1, True, began  # the song is back (not behind the voice: the leader of the team was gone, and gather() began again)
            k = int(address.rsplit("/", 1)[1]) if address.startswith(url + "/") else -1
            if k == 0 and state in ("PAUSED", "PLAYING") and loud and not loud.up:       # it is loaded, and the song is not heard any more
                try:
                    loud.rise(1.5)
                    time.sleep(level.SETTLE_S if held else 0)
                except cast.CastError as e:
                    self.debug("the voice at the level of the music:", e)
            if held and state == "PAUSED" and k == 0:
                held = False
                self.c.control(self.app, "PLAY", timeout=0)
            if state == "PLAYING" and k > last and k < len(v["given"]):
                last, began = k, began or now
                if copy:
                    copy.add(self.c.media["at"], v["given"][k])
            done = v["tail"] or speech.closed and queued <= len(v["given"])
            if state == "IDLE" and k >= 0 and self.c.media.get("idleReason"):
                if self.c.media["idleReason"] == "CANCELLED":
                    raise Over(STOPPED)
                quiet, broken = quiet or now, self.c.media["idleReason"] == "ERROR"
                all_said = done and k >= len(v["given"]) - 1        # else the next piece is on its way: that can take 0.2 s
                if now - quiet > (3 if behind and not broken else 0.1 if all_said or broken else 1.0):
                    if all_said or broken:
                        return 0, False, began
                    self.debug("the queue ran out: a new one from piece", k + 1)
                    behind = False
                    self.c.queue(self.app, [f"{url}/{k + 1}"], "audio/wav", timeout=0)
                    queued, quiet = k + 2, None
            elif k >= 0 and self.c.media.get("mediaSessionId") is not None:
                quiet = None
                if queued == len(v["given"]) and not done:
                    self.c.queue(self.app, [f"{url}/{queued}"], "audio/wav", insert=True, timeout=0)
                    queued += 1
                elif done and playing and not behind and not self.lone and not v["own"] and not (loud and loud.turned()):
                    behind = True
                    self.of += 1                        # the song from where it will be by then, right behind the last piece
                    then, length = at + self.LEAD_S + v["bed"].seconds(), self.songs[i]["seconds"]
                    if length and then > length - 1 and i + 1 < len(self.songs):
                        i, then = i + 1, 0.0
                    self.loaded, self.since, self.begin = i + 1, now, (i, then)
                    self.debug("the song again at", round(then, 2), "after pieces of", [round((len(b) / 2) / speech.rate, 2) for b in v["given"]], "s, tail", v["tail"])
                    self.c.queue_items(self.app, [self.item(i, then)], insert=True, timeout=0)
            with self.c.changed:
                self.c.changed.wait(0.02)

    def close(self):
        self.unmute_others()
        everything.forget(path(self.place, "team"))
        app = self.c.app()
        if self.app and app and app.get("sessionId") == self.app["sessionId"] and self.address().startswith(self.url) and self.state() != "IDLE" and not self.c.lost:
            try:
                self.c.control(self.app, "STOP", timeout=2)
            except cast.CastError:
                pass
        if self.members and self.app and (self.c.app() or {}).get("sessionId") == self.app["sessionId"] and not self.c.lost:
            try:                                        # at once: until then none of its speakers takes anything else
                self.c.quit(self.app["sessionId"], 2)
            except cast.CastError:
                pass
        for n in self.near.values():                    # not before it is over: a dictation may still record
            n.over = True
        for n in self.near.values():
            n.thread.join(2)
        if self.server:
            self.server.shutdown()
        self.box.cleanup()


# ---- on this computer ------------------------------------------------------------------------------------------------------------------------
class Here(Player):
    STEP = 0.0                                          # the output sets the pace
    BLOCK = RATE // 50 * 4                              # 20 ms, stereo

    def __init__(self, queue, debug):
        super().__init__("here", queue, debug)
        self.out = self.song = None
        self.still, self.gain, self.done, self.looked, self.over_us, self.fails, self.began = False, 1.0, 0, 0.0, False, 0, 0.0

    def open(self):
        pass

    def output(self):
        """Our stream. The system remembers how loud it was; the very first is not at full volume."""
        first = path("here", "level")
        level = [] if os.path.exists(first) else [f"--volume={int(65536 * HERE_LEVEL / 100)}"]
        self.out = subprocess.Popen(["paplay", "--raw", f"--rate={RATE}", "--channels=2", "--format=s16le", "--latency-msec=150", "--client-name=music",
                                     "--stream-name=music", *level], stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.began = time.monotonic()
        everything.write(first, "")

    def load(self, i, at=0.0):
        self.shut()
        self.only(i)
        self.i, self.done, self.still = i, int(at * RATE) * 4, False
        self.song = subprocess.Popen(["ffmpeg", "-v", "quiet", "-ss", f"{at:.2f}", "-i", "file:" + full(self.songs[i]), "-vn", "-af", f"volume={self.gained(self.songs[i])[1]}dB",
                                      "-f", "s16le", "-ac", "2", "-ar", str(RATE), "-"],
                                     stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def shut(self):
        if self.song:
            self.song.kill()
            self.song.stdout.close()
            self.song.wait()
            self.song = None

    def quiet(self):
        """What is on its way to the output is dropped."""
        if self.out:
            self.out.kill()
            try:
                self.out.stdin.close()
            except OSError:
                pass
            self.out.wait()
            self.out = None

    def begun(self):
        self.hold = False
        while self.over is None and not self.done:
            self.look()

    def position(self):
        return self.done / 4 / RATE

    def paused(self):
        return self.still

    def pause(self):
        self.still, self.stopped = True, time.monotonic()
        self.quiet()

    def resume(self):
        self.still = False

    def obey(self, r):
        if r.do == "voice":
            return r.answer(no="not here")
        if r.do in ("next", "play"):
            self.quiet()
        super().obey(r)

    def spoken_over(self):
        """The voice comes out of the same output as we do. (With all the sound on a speaker, that service turns us down.)"""
        try:
            group = int(everything.read(everything.SAY_PID))
            os.kill(group, 0)
        except (ValueError, OSError):
            return False
        if self.over_us == group:
            return group
        now = everything.playing()
        ours = [sink for _, sink, g in now if g == os.getpgid(0)]
        there = [sink for _, sink, g in now if g == group]
        return group if there and ours and there[0] == ours[0] and ours[0] != everything.NAME else False

    def look(self):
        now = time.monotonic()
        if self.still:
            if now - self.stopped > LEFT_PAUSED_S:
                raise Over("it was paused for two hours")
            time.sleep(0.05)
            return
        if now - self.looked > 0.1:
            self.looked, self.over_us = now, self.spoken_over()
        b = self.song.stdout.read(self.BLOCK)
        if not b:
            self.fails = self.fails + 1 if not self.done else 0
            if self.i + 1 >= len(self.songs) or self.fails > 4:
                if self.out and self.over is None:
                    self.out.stdin.close()              # to the end of what is on its way
                    self.out.wait(5)
                    self.out = None
                raise Over("these files can't be played" if self.fails else "")
            return self.load(self.i + 1)
        if not self.out:
            self.output()
        want = DUCK if self.over_us else 1.0
        if self.gain != want:                           # down in 0.1 s, up in half a second
            self.gain = max(want, self.gain - 0.17) if want < self.gain else min(want, self.gain + 0.034)
        if self.gain != 1:
            b = audioop.mul(b[:len(b) // 2 * 2], 2, self.gain)
        try:
            self.out.stdin.write(b)
            self.out.stdin.flush()
            self.done += len(b)
        except OSError:                                 # the sound system was restarted
            self.quiet()
            if now - self.began < 1:
                raise Over("this computer's sound output does not work")
            time.sleep(0.5)

    def close(self):
        self.shut()
        self.quiet()
