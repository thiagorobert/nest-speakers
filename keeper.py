"""While music plays in the whole house, or on a floor, somebody has to see that every speaker plays: a team falls apart and comes together by itself,
also in the middle of a song, a leader goes, a speaker whose Wi-Fi was away comes back.

One small service for each `music play ... in house`, there as long as that music is. It believes no list, only what each speaker says that it runs now:
its team's song, or its own from here. One that plays neither for some seconds gets the music again, from the place in the song where the others are, in
its team when it has one, else by itself. What somebody ended by hand, or gave another sound, is left alone. No speaker can play two things, and none
is given to two players: the places are always parts of house.Seen.cover() for those that have no music now."""
import concurrent.futures, json, os, sys, threading, time
import cast, everything, house, jukebox, rooms

LOOK_S = 1.0
SILENT_S = 2.0                                          # a speaker that plays nothing for so long gets the music again
JOIN_S = 6.0                                            # but so long is waited for speakers that join a team, or look for a new one: they do it by themselves
LEAD_S = 3.0                                            # from the decision to the first sound: by then it is loaded, and the others are at that place too
AGAIN_S = (10, 20, 40, 60)                              # when it did not help: the next try after so long
END_S = 180                                             # nothing plays anywhere for so long: over
BY_HAND = ("", jukebox.STOPPED, jukebox.LEFT)           # why a player ended: somebody wanted it, or all is played


def in_parallel(what, items):
    with concurrent.futures.ThreadPoolExecutor(max(1, len(items))) as pool:
        return list(pool.map(what, items))


def path(ident):
    return os.path.join(everything.RUN, f"keep-{ident}.json")


def noted(ident):
    try:
        return json.loads(everything.read(path(ident)) or "null")
    except ValueError:
        return None


def begin(me, queue, places, wanted):
    """places: {place: its team, or None for a speaker by itself}; wanted: the ids of all speakers that are to play. Returns "" or why it does not run."""
    everything.write(path(queue["id"]), json.dumps({"queue": queue, "places": places, "wanted": sorted(wanted), "starting": []}))
    return everything.service(f"{jukebox.UNIT}-keep-{queue['id']}", path(queue["id"])[:-4] + "why", "Sees to it that music plays on every speaker", [me, "--keep", queue["id"]],
                              "WatchdogSec=200", "TimeoutStartSec=20", "TimeoutStopSec=3", "Restart=on-failure", "RestartSec=1")


def end(which=lambda note: True):
    """End those that which(note) is true of, and what they are starting at this moment. Returns the places they had."""
    out = []
    for n in os.listdir(everything.RUN) if os.path.isdir(everything.RUN) else []:
        if n.startswith("keep-") and n.endswith(".json"):
            note = noted(n[5:-5])
            if note and which(note):
                everything.systemctl("stop", f"{jukebox.UNIT}-keep-{n[5:-5]}")
                note = noted(n[5:-5]) or note           # as it was in its last moment
                for p in note["starting"]:
                    everything.systemctl("stop", jukebox.unit(p))
                out += [*note["places"], *note["starting"]]
                everything.forget(path(n[5:-5]))
    return out


class Speaker:
    """What one speaker says that it runs. The connection stays open: it tells by itself when that changes."""
    def __init__(self, room):
        self.room, self.c, self.silent = room, None, None       # silent: since when it plays nothing
        self.tries, self.not_before, self.since = 0, 0.0, 0.0   # what was done for it, and when
        threading.Thread(target=self.listen, daemon=True).start()

    def listen(self):
        while True:
            c = self.c
            try:
                if not c or c.lost or time.monotonic() - c.heard > 12:
                    self.c = None
                    if c:
                        c.close()
                    c = cast.Cast(self.room["host"], self.room["port"], timeout=3)
                    c.status()
                    self.c = c
                c.ping()
            except cast.CastError:
                pass
            time.sleep(3)

    def app(self):
        """The id of its app, "" for none, None: it does not answer."""
        c = self.c
        return None if not c or c.lost else (c.app() or {}).get("appId") or ""


class Keeper:
    def __init__(self, me, ident, command):
        note = noted(ident)
        self.me, self.ident, self.command, self.queue, self.places = me, ident, command, note["queue"], note["places"]
        self.length = [s["seconds"] or 0 for s in self.queue["songs"]]
        self.speakers = {r["id"]: Speaker(r) for r in house.everybody() if r["id"] in note["wanted"]}
        self.ref = self.picture = self.trouble = None           # (song, its zero, when) as jukebox.where() told it last; the teams at the last look; since when somebody is silent
        self.ended, self.heard = [], time.monotonic()

    def write(self, starting=()):
        everything.write(path(self.ident), json.dumps({"queue": self.queue, "places": self.places, "wanted": sorted(self.speakers), "starting": list(starting)}))

    def of(self, place):
        """The speakers of a place."""
        team = self.places[place]
        return {r["id"] for r in team["members"]} if team else {i for i in self.speakers if i.replace("/", "_") == place}

    def leave(self, ids, why):
        """These are no business of ours any more."""
        for i in ids:
            if self.speakers.pop(i, None):
                self.command.debug("left alone:", i, why)

    # -- looking
    def run(self):
        everything.tell_systemd("READY=1")
        while self.speakers and time.monotonic() - self.heard < END_S:
            everything.tell_systemd("WATCHDOG=1")
            self.look()
            time.sleep(LOOK_S)
        everything.forget(path(self.ident))

    def look(self):
        now, before = time.monotonic(), json.dumps(self.places)
        answers = dict(zip(self.places, in_parallel(lambda p: jukebox.ask(p, 2, do="step"), list(self.places))))
        for p, a in answers.items():
            if a is None:
                s = jukebox.connect(p, 1)
                if s:                                   # there, and too busy to answer
                    s.close()
                else:
                    self.gone(p)
            elif a.get("id") != self.ident:
                self.leave(self.of(p), "other music plays there now")
                del self.places[p]
            elif self.places[p]:                        # the team as it is now
                known = {r["id"]: r for r in rooms.load()}
                self.places[p] = {**self.places[p], "members": [known[i] for i in a["members"] if i in known]}
        answers = {p: a for p, a in answers.items() if a and p in self.places}
        self.ref = next(((a["i"], a[k], now) for k in ("zero", "about") for a in answers.values() if k in a), self.ref)
        if json.dumps(self.places) != before:
            self.write()
        self.heard = now if answers else self.heard
        if answers and all(a["paused"] for a in answers.values()):
            self.trouble = None
            return
        inside = {i for p in answers if self.places[p] for i in self.of(p)}
        alone = {i for p in answers if not self.places[p] for i in self.of(p)}
        spared = {i for p, a in answers.items() if a["voice"] for i in self.of(p)}          # one speaks, the others are quiet meanwhile
        for i, s in self.speakers.items():
            app = s.app()
            if app is None or i in alone or i in spared or i in inside and app in cast.IN_GROUP:
                s.silent = None
                s.tries = 0 if now - s.since > AGAIN_S[-1] else s.tries         # it has played for a minute: what was, is forgotten
            else:
                s.silent = s.silent or now
        lone = [i for i, s in self.speakers.items() if s.silent and now > s.not_before and now - s.silent > (JOIN_S if i in inside or s.app() in cast.IN_GROUP else SILENT_S)]
        if not lone:
            self.trouble = self.picture = None
        else:
            self.trouble = self.trouble or now
            self.mend(set(lone), inside, answers)

    def gone(self, place):
        """This player has ended. By itself: its speakers get the music again."""
        why = everything.read(jukebox.path(place, "why")) if os.path.exists(jukebox.path(place, "why")) else None        # None: it was killed
        self.command.debug("ended:", place, why)
        ids, team = self.of(place), self.places.pop(place)
        if why in BY_HAND or why and jukebox.CANT in why:
            self.leave(ids, "it was ended there")
        elif why and why.startswith("it was ended on"):         # closed by hand? Or its team was closed because it is another one now: the next look tells
            self.ended.append((ids, team))

    # -- helping
    def mend(self, lone, inside, answers):
        seen, now = house.Seen(True), time.monotonic()
        try:
            picture = sorted((t["host"], t["port"], sorted(r["id"] for r in t["members"])) for t in seen.teams)
            before, self.picture = self.picture, picture
            if picture != before and now - self.trouble < JOIN_S + 2:
                return                                  # it still changes
            for ids, team in self.ended:
                if not team or any((t["host"], t["port"]) == (team["host"], team["port"]) for t in seen.teams):         # its leader is still there
                    self.leave({i for i in ids if i in lone and i not in inside and self.speakers[i].app() not in cast.IN_GROUP}, "it was closed there")
            self.ended = []
            lone &= set(self.speakers)
            broken = {p for p in answers if self.places[p] and lone & self.of(p)}       # it says that this one belongs to it, but it does not play along
            rest = {i for p in broken for i in self.of(p)} | lone
            here = {r["id"]: (r, c) for r, c in seen.here}
            rest &= set(here) & set(self.speakers)
            floors = [ids for ids in seen.belong.values() if ids & rest and len(ids) < len(here)]
            together = lambda ids: any(len(ids & {r["id"] for r in t["members"]}) > 1 for t in seen.teams)
            if now - self.trouble < JOIN_S and any(len(ids & rest) > 1 and not together(ids & rest) for ids in floors):
                return                                  # speakers of one floor, each for itself: they are still looking for each other
            in_parallel(lambda p: jukebox.ask(p, 10, do="stop"), list(broken))
            for p in broken:
                self.places.pop(p)
            end = time.monotonic() + 5
            while broken & set(jukebox.places()) and time.monotonic() < end:
                time.sleep(0.05)
            for i in list(rest):
                r, c = here[i]
                try:
                    c.status()
                    self.command.free_or_refuse(r, c)
                except (self.command.Refused, cast.CastError) as e:
                    rest.discard(i)
                    if isinstance(e, self.command.Refused) and self.command.music_place(r) not in self.places:
                        self.leave([i], str(e))
            if rest:
                self.start(seen.cover(rest))
        finally:
            seen.close()

    def entry(self):
        """(song, place in it, when): where the music will be in LEAD_S; the beginning of the next song when this one is nearly over then. None: it is over.
        When nobody plays any more, it goes on from where it was."""
        then = time.monotonic() + LEAD_S
        if not self.ref:
            return 0, 0.0, then
        i, zero, told = self.ref
        if not self.places:
            return i, max(0.0, zero + told), then
        while i < len(self.length):
            if not self.length[i] or zero + then < self.length[i] - 3:
                then = max(then, -zero)
                return i, max(0.0, zero + then), then
            i, zero = i + 1, zero - self.length[i]

    def start(self, targets):
        entry = self.entry()
        if not entry:
            return self.leave(list(self.speakers), "all is played")
        i, at, then = entry
        ids = {t["id"].replace("/", "_"): t for t in targets}
        self.command.debug("music again on", [t["name"] for t in targets], "song", i, "at", round(at, 1))
        everyone = [*self.places, *ids]
        self.write(ids)
        queue = lambda p, t: {**self.queue, "room": t if t.get("members") else None, "others": [o for o in everyone if o != p], "hold": True, "from": [i, at]}
        whys = in_parallel(lambda x: jukebox.start(self.me, x[0], x[1]["name"], queue(*x)), list(ids.items()))
        good = [p for p, why in zip(ids, whys) if not why]
        if good and self.places and time.monotonic() > then - 0.1:      # it took too long: once more, now that the player is open, or the whole house would wait for it
            self.command.debug("late by", round(time.monotonic() - then, 1), "s")
            entry = self.entry()
            if entry:
                i, at, then = entry
                in_parallel(lambda p: jukebox.ask(p, 40, do="play", queue=queue(p, ids[p])), good)
        in_parallel(lambda p: jukebox.ask(p, 20, do="go", at=then), good)
        old = in_parallel(lambda p: jukebox.ask(p, 2, do="step"), list(self.places))
        if old and all(a and a.get("paused") for a in old):     # paused meanwhile
            in_parallel(lambda p: jukebox.ask(p, 5, do="pause"), good)
        self.places.update({p: ids[p] if ids[p].get("members") else None for p in good})
        self.write()
        in_parallel(lambda p: jukebox.ask(p, 2, do="others", others=[o for o in self.places if o != p]), list(self.places))
        self.command.debug("it plays on", good, "not:", [w for w in whys if w])
        self.trouble, self.picture, now = None, None, time.monotonic()
        for s in self.speakers.values():
            s.silent = None
        for i in {r["id"] for t in targets for r in t.get("members") or [t]} & set(self.speakers):
            s = self.speakers[i]
            s.since, s.not_before, s.tries = now, now + AGAIN_S[min(s.tries, len(AGAIN_S) - 1)], s.tries + 1


if __name__ == "__main__":
    sys.exit("This is a part of `music`.")
