"""How loud. A speaker has one level, and two want one: what plays there, and the voice. So the voice has a level of its own, and only while it speaks:
Volume sets it when nothing else is heard there, and puts the other one back before that is heard again.

What it was is noted in a file. The note tells everybody else that a voice speaks there now, so that a turn of the knob is meant for the voice
(`speaker turn`); and when the one who wrote it was killed, the next to come there puts the level back (put_back)."""
import contextlib, itertools, json, os, socket, time
import cast, everything, rooms

LOW, HIGH = 0.10, 1.0                                   # as far as a turn goes
TAIL_S = 0.25                                           # what the speaker reports, one hears 0.15 s later
SETTLE_S = 0.1                                          # a new level is heard 0.2 s after the command, a sound 0.15 s
# What a level means in dB: the curve of the Cast software (Chromium, volume_map.cc). A speaker may have another one of its own.
CURVE = ((0.0, -120.0), (0.01, -58.0), (0.090909, -48.0), (0.818182, -8.0), (1.0, 0.0))
COUNT = itertools.count(1)


def db(level):
    for (a, low), (b, high) in zip(CURVE, CURVE[1:]):
        if level < b:
            return low + (high - low) * (max(level, a) - a) / (b - a)
    return CURVE[-1][1]


def near(a, b):
    """The same level: a speaker rounds what it is told."""
    return abs(a - b) < 0.015


def step(level, by):
    """One turn. What is quieter than LOW already does not get louder by turning it down."""
    return round(min(HIGH, level + by) if by > 0 else max(min(LOW, level), level + by), 3)


# ---- the note --------------------------------------------------------------------------------------------------------------------------------
# {"was": the level of what plays there, "set": that of the voice, "up": is it set now, "firm": was comes back whatever happens, "reply": one of
#  `speaker replies`, "pid": who speaks, "by": which voice of it}
def path(room):
    return os.path.join(everything.RUN, f"volume-{room['id'].replace('/', '_')}.json")


def noted(room):
    n = everything.noted(path(room))
    return {"up": True, "firm": False, "reply": False, "pid": 0, **n} if n else None


def write(room, note):
    everything.write(path(room), json.dumps(note))


def living(pid):
    """Is it one of our commands, and does it live?"""
    try:
        with open(f"/proc/{int(pid)}/cmdline", "rb") as f:
            return any(os.path.basename(w) in (b"speaker", b"music") for w in f.read().split(b"\0"))
    except (OSError, ValueError, TypeError):
        return False


def speaking(room):
    """The note of the voice that speaks there now, or None."""
    note = noted(room)
    return note if note and living(note["pid"]) else None


@contextlib.contextmanager
def alone(room, seconds=4):
    """One at a time looks at the level of a speaker and changes it, or two turns at once would be one. The lock is a name that only one can have: it
    is gone with its process, and leaves no file. One that hangs does not keep the others for longer than this."""
    s, end = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM), time.monotonic() + seconds
    try:
        while True:
            try:
                s.bind(f"\0speaker-level-{os.getuid()}-{room['id']}")
                break
            except OSError:
                if time.monotonic() > end:
                    break
                time.sleep(0.005)
        yield
    finally:
        s.close()


# ---- the level of a voice --------------------------------------------------------------------------------------------------------------------
class Volume:
    """take(): from now on a voice speaks there. rise(): nothing else is heard there any more. lower(): it has spoken. end(): what plays there is heard
    again. For a voice alone in the room take() and rise() come at once, and so do the other two: back()."""
    def __init__(self, room, c, wanted=None, reply=False, firm=False):
        """wanted: its level, None: that of the speaker. firm: over music. Then the music comes back as it was, whatever somebody did meanwhile; else a
        level that somebody has set on the speaker itself stays."""
        self.room, self.c, self.wanted, self.reply, self.firm, self.up, self.broken = room, c, wanted, reply, firm, False, False
        self.by = f"{os.getpid()}-{next(COUNT)}"

    def mine(self):
        note = noted(self.room)
        return note if note and note.get("by") == self.by else None

    def take(self, fresh=False):
        with alone(self.room):
            if fresh:                                   # somebody may have turned it a moment ago
                self.c.status()
            was, left = self.c.volume()[0], noted(self.room)
            up = bool(left and left["up"] and near(was, left["set"]))        # another voice was killed there, or its level is not put back yet
            was = left["was"] if up else was
            write(self.room, {"was": was, "set": was if self.wanted is None else self.wanted, "up": up, "firm": self.firm, "reply": self.reply, "pid": os.getpid(), "by": self.by})

    def rise(self, wait=2):
        self.up = True
        with alone(self.room):
            note = self.mine()
            if note:
                write(self.room, {**note, "up": True})
                self.to(note["set"], wait)

    def to(self, level, wait):
        now, muted = self.c.volume()
        if not near(now, level):
            self.c.set_volume(level=level, muted=muted or None, timeout=wait)        # a dictation may have muted it: that stays

    def turned(self):
        """Is what plays there to come back at another level than the voice has?"""
        note = self.mine()
        return bool(note and not (near(note["was"], note["set"]) and near(note["was"], self.c.volume()[0])))

    def ratio(self):
        """How much what is mixed under the voice has to be turned down, not to become louder with it."""
        note = self.mine()
        return min(1.0, 10 ** ((db(note["was"]) - db(note["set"])) / 20)) if note else 1.0

    def lower(self, tail=TAIL_S, wait=2):
        """Returns False when the speaker did not do it: the note stays, for another try or for the next one who comes there."""
        note, new = self.mine(), None
        if not note or not note["up"]:
            return True
        if not self.firm and near(note["was"], note["set"]):
            write(self.room, {**note, "up": False})
            return True
        if self.turned():
            time.sleep(tail)                            # the last sound is still on its way: not louder all at once
        try:
            if self.firm and (self.broken or self.c.lost):
                new = self.c = self.again(wait)
            with alone(self.room):
                note = self.mine()
                if not note:
                    return True
                if not self.firm:
                    self.c.status()
                if self.firm or near(self.c.volume()[0], note["set"]):
                    self.to(note["was"], wait)
                write(self.room, {**note, "up": False})
            return True
        except cast.CastError:
            self.broken = True
            return False
        finally:
            if new:
                new.close()

    def again(self, wait):
        """A new connection to it, where it is now."""
        room = next((r for r in rooms.load() if r["id"] == self.room["id"]), self.room)
        c = cast.Cast(room["host"], room["port"], timeout=wait)
        try:
            c.status()
            return c
        except cast.CastError:
            c.close()
            raise

    def end(self):
        with alone(self.room):
            if (self.mine() or {"up": True})["up"] is False:
                everything.forget(path(self.room))

    def back(self, tail=TAIL_S, wait=2):
        if self.lower(tail, wait):
            self.end()


# ---- the others ------------------------------------------------------------------------------------------------------------------------------
def left_behind(room):
    """The note of a voice that was killed, or None."""
    note = noted(room)
    return note if note and not living(note["pid"]) else None


def put_back(room, c):
    """What a voice that was killed has left there."""
    if left_behind(room):
        with alone(room):
            note = left_behind(room)
            if note:
                now, muted = c.volume()
                if note["up"] and (note["firm"] or near(now, note["set"])) and not near(now, note["was"]):
                    c.set_volume(level=note["was"], muted=muted or None)
                everything.forget(path(room))


def settle(room, c, level):
    """The level of this speaker from now on. When a voice with one of its own speaks there, this is what comes after it. Returns False then."""
    with alone(room):
        note = speaking(room)
        if note:
            alike = near(note["was"], note["set"])
            write(room, {**note, "was": level, "set": level if alike else note["set"]})
            if note["up"] and not alike:
                return False
        else:
            everything.forget(path(room))
        c.set_volume(level=level)
        return True
