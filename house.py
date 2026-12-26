"""The whole house as one room: who is there, which speakers play in step as a team, and how to start the same sound on all of them.

A group from the Google Home app is one team when its speakers have found each other. If not, it falls into several, each with a leader that
says it is the group. So nobody is believed: every speaker is asked whether it leads a team, and a leader who belongs to it. What is in no team
plays by itself. All get the sound first and are then told to start at the same moment."""
import subprocess, threading, time
import cast, rooms, stream

NAMES = {"house", "whole house", "entire house", "everywhere", "all", "all rooms", "every room", "all speakers", "every speaker"}
LOOK_S = 1.5                                            # a speaker that has not answered by then is not there
READY_S = 3.0                                           # one that is not ready to play so long after the others is left out
TAIL_S = 0.7                                            # a group is heard later than it says: closed so long after its end
FORGET_S = 14 * 24 * 3600                               # not seen for two weeks: nobody misses it
LEAVES_S = 600                                          # in no team of its group for so long: it is not in the group any more
NUMBERS = "no one two three four five six seven eight nine ten eleven twelve".split()


def number(n):
    return NUMBERS[n] if n < len(NUMBERS) else str(n)


# ---- who is meant ----------------------------------------------------------------------------------------------------------------------------
def everybody():
    """Every speaker that is known, no groups, and no television: nobody who says "the whole house" wants the film to stop."""
    known = sorted((r for r in rooms.load() if r.get("model") != rooms.GROUP and not r.get("screen")), key=lambda r: -r.get("seen", 0))
    return [r for k, r in enumerate(known) if (r["host"], r["port"]) not in [(o["host"], o["port"]) for o in known[:k]]]     # reset: it has a new name there


def several(asked):
    """What stands for more than one speaker: the group with that name, or True for the whole house. Else None: it is one speaker, or unknown."""
    text = " ".join(w for w in rooms.words(rooms.meant(asked) or asked) if w not in ("the", "of", "my"))
    known = rooms.load()
    if text in NAMES and not any(rooms.words(r["name"]) == text.split() and r.get("model") != rooms.GROUP for r in known):
        return True
    room = rooms.find(asked)
    return room if room.get("model") == rooms.GROUP else None


# ---- who is there ----------------------------------------------------------------------------------------------------------------------------
class Seen:
    """The speakers as they answer now. here: [(room, connection)]; gone: [room]; teams: [room], each with its members, the largest first."""
    def __init__(self, meant=True, speakers=None, seconds=LOOK_S):
        speakers_given, speakers = bool(speakers), speakers or everybody()
        groups = [r for r in rooms.load() if r.get("model") == rooms.GROUP] if meant is True else [meant]
        ports = {p: g for g in groups for p in [g["port"], *(p for _, p in g.get("leaders") or [])]}
        doors = {(h, p): g for g in groups for h, p in [(g["host"], g["port"]), *map(tuple, g.get("leaders") or [])]}
        self.name = "the house" if meant is True else meant["name"]
        self.found, self.led, self.shut, lock = {}, {}, False, threading.Lock()

        def meet(r):
            try:
                if rooms.is_it(r, seconds, renamed=True):
                    c = cast.Cast(r["host"], r["port"], timeout=seconds)
                    c.status()
                    with lock:
                        self.found[r["id"]] = r, c
                        if self.shut:
                            c.close()
            except cast.CastError:
                pass

        def leads(r, port):
            try:
                c = cast.Cast(r["host"], port, timeout=seconds)
                self.led[r["id"], port] = c.members(seconds)
                c.close()
            except cast.CastError:
                pass
        threads = [threading.Thread(target=meet, args=(r,), daemon=True) for r in speakers]
        threads += [threading.Thread(target=leads, args=(r, p), daemon=True) for r in speakers for p in ports if p != r["port"]]
        end = time.monotonic() + seconds + 0.3
        for t in threads:
            t.start()
        for t in threads:
            t.join(max(0, end - time.monotonic()))
        with lock:
            found, led, self.shut = dict(self.found), dict(self.led), True
        by_id = {r["id"].replace("-", ""): r for r in speakers}
        self.teams = []
        for (leader, port), ids in led.items():
            members = [by_id[i] for i in ids if i in by_id]
            if members:
                host = by_id[leader.replace("-", "")]["host"]
                self.teams.append({"id": f"team-{leader}-{port}", "group": (doors.get((host, port)) or ports[port])["id"], "host": host, "port": port, "model": rooms.GROUP, "members": members})
        self.teams.sort(key=lambda t: (-len(t["members"]), t["id"]))
        self.belong = belong = {} if speakers_given else self.keep(groups, found)
        names = {g["id"]: g["name"] for g in groups}
        for t in self.teams:                            # a group that has fallen apart: which part of it is this?
            whole = len(t["members"]) > 1 and sum(o["group"] == t["group"] for o in self.teams) == 1 and belong.get(t["group"], set()) & set(found) <= {r["id"] for r in t["members"]}
            t["name"] = names[t["group"]] if whole else rooms.listed([r["name"] for r in t["members"]])
        if meant is not True and not speakers_given:         # a group by its name: its speakers, and never anybody else
            speakers = [r for r in speakers if r["id"] in belong.get(meant["id"], [])]
        self.here = [found[r["id"]] for r in speakers if r["id"] in found]
        self.gone = [r for r in speakers if r["id"] not in found and time.time() - r.get("seen", 0) < FORGET_S]
        self.all = len(self.here) + len(self.gone)

    def close(self):
        for _, c in self.here:
            c.close()

    def keep(self, groups, found):
        """Remember who belongs to which group: {group: {speaker}}. One that is gone may. One that answers and is in none of its teams is, as a rule, only
        between two of them (its Wi-Fi changed): it has left the group when that is so for longer than LEAVES_S."""
        belong, changed, clock = {}, {}, int(time.time())
        for g in groups:
            now, old, missed = {r["id"] for t in self.teams if t["group"] == g["id"] for r in t["members"]}, set(g.get("belong") or []), g.get("missed") or {}
            if now:
                missed = {i: missed.get(i, clock) for i in old - now if i in found}
            belong[g["id"]] = now | {i for i in old if clock - missed.get(i, clock) < LEAVES_S}
            new = {"belong": sorted(belong[g["id"]]), "missed": {i: t for i, t in missed.items() if i in belong[g["id"]]}}
            if new != {"belong": g.get("belong") or [], "missed": g.get("missed") or {}}:
                changed[g["id"]] = new
        known = rooms.load() if changed else []
        if known:                                       # a list that can't be read is not replaced by an empty one
            rooms.save([{**r, **changed.get(r["id"], {})} for r in known])
        return belong

    def cover(self, free):
        """The places to play in that reach each of these speakers (ids) once: teams, all of whose speakers are free, then single speakers.
        When there is a group for each floor: their teams, and by itself whoever has fallen out of its floor's team. The sound for a group of all
        crosses the weak link between the floors twice and stutters, so that one is taken only when there are no floors to put together. Else as few places as possible."""
        free, here = set(free), {r["id"] for r, _ in self.here}

        def places(teams):
            left, out = set(free), []
            for t in teams:
                mine = {r["id"] for r in t["members"]} & here
                if len(t["members"]) > 1 and mine and mine <= left:
                    out.append(t)
                    left -= mine
            return out + [r for r, _ in self.here if r["id"] in left]
        floors = [g for g, ids in self.belong.items() if ids & free and not free <= ids]        # a group with all of them is none, however many parts it is in now
        if len(floors) > 1:
            return places([t for t in self.teams if t["group"] in floors])
        return min((places(ts) for ts in [self.teams, *([t for t in self.teams if t["group"] == g] for g in {t["group"] for t in self.teams})]), key=len)

    def sentence(self):
        """How the house is now, in one short sentence."""
        if not self.here:
            return f"No speaker of {self.name} answers."
        here, places, parts = {r["id"]: r["name"] for r, _ in self.here}, self.cover({r["id"] for r, _ in self.here}), []
        teams = [[here[r["id"]] for r in t["members"] if r["id"] in here] for t in places if t.get("members")]
        alone = [r["name"] for r in places if not r.get("members")]
        if len(teams) > 1 and not alone and len({t["group"] for t in places}) == len(teams):
            parts.append(f"{self.name[:1].upper() + self.name[1:]} is {number(len(teams))} teams that start together: {', '.join(t['name'] + ' with ' + rooms.listed(n) for t, n in zip(places, teams))}")
        elif len(teams) == 1 and not alone:
            parts.append(f"{self.name[:1].upper() + self.name[1:]} is one team{'' if self.gone else ':'} {'of' if self.gone else 'all'} {number(len(here))}{'' if self.gone else ' speakers'}")
        elif teams:
            parts.append(f"{self.name[:1].upper() + self.name[1:]} is not one team: {', '.join(rooms.listed(n) for n in teams[:-1])}{' play together, and so do ' if teams[1:] else ''}{rooms.listed(teams[-1])}{'' if teams[1:] else ' play together'}")
            if alone:
                parts.append(f"{rooms.listed(alone)} {'plays by itself' if len(alone) == 1 else 'play by themselves'}")
        else:
            parts.append(f"{self.name[:1].upper() + self.name[1:]} has no team: {number(len(here))} speaker{'s play each by itself' if len(here) > 1 else ' plays'}")
        if self.gone:
            parts.append(f"{rooms.listed([r['name'] for r in self.gone])} {'does' if len(self.gone) == 1 else 'do'} not answer")
        return "; ".join(parts) + "."


def refresh():
    """For the next time: who is on the network, and which groups. Takes a few seconds; nobody waits for it."""
    threading.Thread(target=lambda: rooms.search(4.0), daemon=True).start()


# ---- the places the sound goes to ------------------------------------------------------------------------------------------------------------
class Player:
    """A team through its leader, or one speaker by itself. who: [(room, connection)] of the speakers in it."""
    def __init__(self, command, place, who, volume):
        self.command, self.place, self.name, self.who, self.wanted = command, place, place["name"], who, volume
        self.team, self.c, self.app, self.held, self.volumes, self.notes, self.over_at, self.url = bool(place.get("members")), None, None, [], [], [], None, None

    def open(self):
        com = self.command
        self.c = self.who[0][1]
        if self.team:
            self.c = cast.Cast(self.place["host"], self.place["port"], timeout=READY_S)
            self.c.status()
            com.note(com.state_file("team", self.place), self.place)
            self.held = [com.closer.Hold(com.state_file("use", r)) for r, _ in self.who]
            com.ours(self.place, self.c, self.c.app()) if self.c.app() else None
        self.held.append(com.use(self.place, self.c))
        quiet = []
        for r, c in self.who:
            try:
                self.volumes.append(com.own_level(r, c, self.wanted))
            except com.Refused as e:
                quiet.append(str(e))
        if len(quiet) == len(self.who):
            raise com.Refused("; ".join(quiet))
        self.notes += quiet
        self.app = com.player(self.c)

    def load(self, base, address, kind):
        self.url, self.over_at = address, None
        self.command.note(self.command.state_file("last", self.place), {"url": base, "session": self.app["sessionId"]})
        self.c.queue_items(self.app, [{"media": {"contentId": address, "contentType": kind, "streamType": "BUFFERED"}, "autoplay": False, "preloadTime": 20}], timeout=0)

    def state(self):
        return self.c.media.get("playerState") if (self.c.media.get("media") or {}).get("contentId") == self.url else None

    def loaded(self):
        return self.state() in ("PAUSED", "PLAYING")

    def go(self, sound, last):
        self.c.control(self.app, "PLAY", timeout=0)

    def over(self):
        """It has come to the end of what it was given, one way or the other."""
        return bool(self.lost() or self.state() == "IDLE" and self.c.media.get("idleReason"))

    def lost(self):
        """Why it can't go on: somebody stopped it, something else plays there, it does not answer. Else None."""
        if self.c.lost:
            return f"the connection to {self.name} broke"
        if (self.c.app() or {}).get("sessionId") != self.app["sessionId"]:
            return f"something else plays on {self.name} now"
        if self.state() == "IDLE" and self.c.media.get("idleReason") in ("CANCELLED", "INTERRUPTED"):
            return f"it was stopped on {self.name}"

    def stop(self):
        """Silence, at once."""
        if self.app and not self.lost() and self.c.media.get("mediaSessionId") is not None and self.state() != "IDLE":
            self.c.control(self.app, "STOP", timeout=0)
            end = time.monotonic() + 1
            while time.monotonic() < end and self.state() != "IDLE" and not self.lost():
                time.sleep(0.01)

    def close(self, wait=2):
        backs = [threading.Thread(target=v.back, args=(wait,), daemon=True) for v in self.volumes]
        for t in backs:
            t.start()
        if self.team and self.app and not self.c.lost:
            if self.state() == "IDLE" and self.c.media.get("idleReason") == "FINISHED":
                time.sleep(TAIL_S)
            try:                                        # at once: as long as the group has the speakers, none of them takes anything else
                if (self.c.app() or {}).get("sessionId") == self.app["sessionId"]:
                    self.c.quit(self.app["sessionId"], wait)
            except cast.CastError:
                pass
        for t in backs:
            t.join(wait + 1)
        for h in self.held:
            h.close()
        if self.c:
            self.c.close()


class OverMusic:
    """Music from here plays there: its service says it over the music."""
    notes, team = [], False

    def __init__(self, place, name, rate):
        self.place, self.name, self.rate, self.s, self.code, self.until = place, name, rate, None, None, None

    def open(self):
        import jukebox
        self.s, no = jukebox.voice(self.place, self.rate)
        if not self.s:
            raise cast.CastError(no or f"the music on {self.name} does not answer")

    def load(self, *a):
        pass

    def loaded(self):
        return True

    def go(self, sound, last):
        import jukebox
        self.until = None if last else time.monotonic() + len(sound) / 2 / self.rate

        def send():
            self.code = jukebox.hand_over(self.s, [sound, *([b""] if last else [])])
        threading.Thread(target=send, daemon=True).start()

    def over(self):
        return self.code is not None if self.until is None else time.monotonic() > self.until

    def lost(self):
        return f"the music on {self.name} did not take it" if self.code else None

    def stop(self):
        self.s and self.s.close()

    def close(self, wait=2):
        self.stop()


class WithEverything:
    """All the sound of this computer goes there: the voice joins it."""
    notes, team = [], False

    def __init__(self, name, sink, rate):
        self.name, self.words, self.p, self.until = name, ["paplay", "--raw", f"--device={sink}", f"--rate={rate}", "--channels=1", "--format=s16le", "--latency-msec=60"], None, 0
        self.rate = rate

    def open(self):
        self.p = subprocess.Popen(self.words, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def load(self, *a):
        pass

    def loaded(self):
        return True

    def go(self, sound, last):
        self.until = time.monotonic() + len(sound) / 2 / self.rate

        def send():
            try:
                self.p.stdin.write(sound)
                self.p.stdin.flush()
                if last:
                    self.p.stdin.close()
            except (OSError, ValueError):
                pass
        threading.Thread(target=send, daemon=True).start()

    def over(self):
        return time.monotonic() > self.until

    def lost(self):
        return None

    def stop(self):
        self.p and self.p.poll() is None and self.p.terminate()

    def close(self, wait=2):
        if self.p:
            try:
                self.p.wait(0.5)
            except subprocess.TimeoutExpired:
                self.p.terminate()


# ---- all together ----------------------------------------------------------------------------------------------------------------------------
class Together:
    """The same sound in all these places. command: the functions of `speaker`. left_out: sentences, who does not hear it and why."""
    def __init__(self, command, seen, volume=None, rate=None):
        """rate: it is a voice, which may go over music; None: a sound of its own."""
        self.command, self.seen, self.parts, self.ready, self.left_out, self.stopped = command, seen, [], [], [], False
        self.left_out += [f"{r['name']} does not answer" for r in seen.gone] or ([] if seen.here else [f"no speaker of {seen.name} answers"])
        free, music = {}, {}
        for r, c in seen.here:
            all_sound, place = command.everything_in(r), command.music_place(r)
            if rate and all_sound:
                self.parts.append(WithEverything(r["name"], all_sound["voice"], rate))
            elif rate and place:
                music.setdefault(place, []).append(r["name"])
            else:
                try:
                    command.free_or_refuse(r, c)
                    free[r["id"]] = r, c
                except (command.Refused, cast.CastError) as e:
                    self.left_out.append(str(e))
        self.parts += [OverMusic(place, rooms.listed(names), rate) for place, names in music.items()]
        for place in seen.cover(free):
            ids = [m["id"] for m in place.get("members") or [place]]
            self.parts.append(Player(command, place, [free[i] for i in ids if i in free], volume))

    def addresses(self):
        return {r["host"] for p in self.parts if isinstance(p, Player) for r in [p.place, *(r for r, _ in p.who)]}

    def local(self):
        return self.seen.here[0][1].local

    def open(self, hurry=None):
        """Make every place ready. hurry(): the sound is there, now nobody waits long for the slow ones."""
        self.opening = {}

        def one(p):
            try:
                p.open()
                self.opening[p] = ""
            except (self.command.Refused, cast.CastError, OSError) as e:
                self.opening[p] = str(e) if p.name in str(e) else f"{p.name} {e}"
            if p in self.late:
                p.close(0.5)
        self.late, begun = set(), time.monotonic()
        for p in self.parts:
            threading.Thread(target=one, args=(p,), daemon=True).start()
        while len(self.opening) < len(self.parts) and not (time.monotonic() - begun > READY_S and (self.ready_now() or time.monotonic() - begun > 3 * READY_S) and (not hurry or hurry())):
            time.sleep(0.01)
        self.ready = self.ready_now()
        for p in self.parts:
            if p not in self.ready:
                self.late.add(p)
                self.left_out.append(self.opening.get(p) or f"{p.name} is not ready in time")
                if p in self.opening:
                    p.close(0.5)
        self.left_out += [n for p in self.ready for n in p.notes]
        return self.ready

    def ready_now(self):
        return [p for p in self.parts if self.opening.get(p) == ""]

    def drop(self, p, why):
        self.ready.remove(p)
        self.left_out.append(why)
        threading.Thread(target=p.close, args=(0.5,), daemon=True).start()

    def play(self, base, address, kind, sound=b"", last=True, seconds=None, copy=None):
        """One sound, to its end, on all that are ready. False: nobody plays it any more."""
        for p in list(self.ready):
            try:
                p.load(base, address, kind)
            except cast.CastError as e:
                self.drop(p, f"{p.name} {e}")
        begun, first = time.monotonic(), None
        while self.ready and not all(p.loaded() or p.over() for p in self.ready):
            now = time.monotonic()
            first = first or (now if any(p.loaded() for p in self.ready) else None)
            if first and now - first > READY_S or now - begun > 3 * READY_S:
                break
            time.sleep(0.003)
        for p in list(self.ready):
            if not p.loaded():
                self.drop(p, p.lost() or f"{p.name} did not get the sound in time")
        if not self.ready or self.stopped:
            return False
        self.command.debug("start", [p.name for p in self.ready], "after", round(time.monotonic() - begun, 3))
        for p in list(self.ready):
            try:
                p.go(sound, last)
            except cast.CastError as e:
                self.drop(p, f"{p.name} {e}")
        self.began = time.monotonic()
        if copy:
            copy(self.began + 0.05)
        end = self.began + (seconds or 12 * 3600) + 4
        while not self.stopped and not all(p.over() for p in self.ready):
            now = time.monotonic()
            if now > end:
                if any(isinstance(p, Player) and p.state() == "PAUSED" for p in self.ready) and now < end + 900:
                    time.sleep(0.05)
                    continue
                for p in [p for p in self.ready if not p.over()]:
                    p.stop()
                    self.drop(p, f"nothing happens on {p.name} any more")
                break
            time.sleep(0.01)
        for p in list(self.ready):
            if p.lost():
                self.drop(p, p.lost())
        return bool(self.ready)

    def stop(self):
        self.stopped = True
        self.all(lambda p: p.stop())

    def close(self, wait=2):
        self.all(lambda p: p.close(wait))
        self.seen.close()

    def all(self, what):
        def one(p):
            try:
                what(p)
            except (cast.CastError, OSError):
                pass
        threads = [threading.Thread(target=one, args=(p,), daemon=True) for p in self.ready]
        for t in threads:
            t.start()
        for t in threads:
            t.join(5)


def speak(command, seen, read, rate, volume):
    """Say what comes in, everywhere at once. Returns (exit status, who was left out and why, the sound)."""
    speech = stream.InOne(read, rate)
    speech.begin()                                      # it is made while the speakers get ready
    all_ = Together(command, seen, volume, rate)
    copy = command.Copy(rate) if command.Copy.wanted() else None
    command.at_stop(lambda: (all_.stop(), all_.close(1), copy and copy.close()))
    server, k = None, 0
    try:
        if not all_.parts:
            return command.NOTHING, all_.left_out, speech
        server, base = stream.serve(all_.local(), all_.addresses(), speech.body)
        if not all_.open(lambda: speech.data or speech.finished):
            return command.NOTHING, all_.left_out, speech
        while True:
            item = speech.item(k)
            if item is None:
                return 0 if k else command.NOTHING, all_.left_out, speech
            sound = item[44:]
            on = all_.play(base, f"{base}/{k}", "audio/wav", sound, speech.closed, len(sound) / 2 / rate, copy and (lambda at: copy.add(at, sound)))
            if not on:
                return 1 if all_.stopped or k else command.NOTHING, all_.left_out, speech
            k += 1
            if speech.closed:
                return 0, all_.left_out, speech
    finally:
        command.let_it_stop()
        all_.close()
        if copy:
            copy.close()
        if server:
            server.shutdown()
