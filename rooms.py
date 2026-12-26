"""Which speaker is "office": found by name on the network, remembered in a cache, and checked before every use, because
addresses change and a private sentence must not come out in another room."""
import http.client, json, os, re, tempfile, threading, time

CACHE = os.environ.get("SPEAKER_CACHE") or os.path.join(os.path.expanduser("~/.cache/speaker"), "rooms.json")
ALIASES = os.environ.get("SPEAKER_ALIASES") or os.path.expanduser("~/.config/speaker/rooms")        # lines like: desk = Studio shelf
FAR = os.environ.get("SPEAKER_FAR") or os.path.expanduser("~/.config/speaker/far")
INFO_PORT = 8008
GROUP = "Google Cast Group"                                 # several speakers in step, put together in the Google Home app


class NoRoom(Exception):
    pass


class Same(NoRoom):
    """Several speakers with one name."""


def load():
    try:
        with open(CACHE) as f:
            rooms = json.load(f)
        return [r for r in rooms if isinstance(r, dict) and {"id", "name", "host", "port"} <= set(r)]
    except (OSError, ValueError, TypeError):
        return []


def save(rooms):
    folder = os.path.dirname(CACHE)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder)
    with os.fdopen(fd, "w") as f:
        json.dump(rooms, f, indent=1)
    os.replace(tmp, CACHE)


def search(seconds=4.0, enough=None):
    """Ask the network for speakers (mDNS), until `enough(rooms)` or the time is up. Remembers all it finds."""
    if os.environ.get("SPEAKER_SEARCH") == "0":             # tests: never a real speaker
        return []
    from zeroconf import NotRunningException, ServiceBrowser, Zeroconf      # 0.2 s to load, so only here
    found, leaders, more = {}, {}, threading.Event()

    class Listener:
        def add_service(self, z, kind, name):
            try:
                i = z.get_service_info(kind, name, 2500)
            except NotRunningException:                      # a late answer: we have stopped asking
                return
            addresses = [a for a in (i.parsed_addresses() if i else []) if "." in a]
            if not addresses:
                return
            text = {k.decode(): (v or b"").decode("utf-8", "replace") for k, v in i.properties.items()}
            r = {"id": text.get("id") or name, "name": text.get("fn") or name, "host": addresses[0], "port": i.port, "model": text.get("md") or "", "seen": int(time.time())}
            if text.get("ca", "").isdigit() and int(text["ca"]) & 1:         # it shows pictures: a television, only by its own name
                r["screen"] = True
            if r["model"] == GROUP:                          # one that is split has several leaders, each says that it is the group
                leaders.setdefault(r["id"], {})[name] = [r["host"], r["port"]]
                r["leaders"] = list(leaders[r["id"]].values())
            found[r["id"]] = r
            more.set()
        update_service = add_service

        def remove_service(self, *a):
            pass
    z, end = Zeroconf(), time.monotonic() + seconds
    try:
        ServiceBrowser(z, "_googlecast._tcp.local.", Listener())
        while time.monotonic() < end:
            more.wait(max(0.0, end - time.monotonic()))
            more.clear()
            if enough and enough(list(found.values())):
                break
        else:
            seconds = 0                                      # the whole time: who is on the network has answered
    finally:
        z.close()
    found = dict(found)
    remember(found, not seconds)
    return sorted(found.values(), key=lambda r: r["name"].lower())


def remember(found, all_of_them=True):
    """These were found (by their ids). A speaker that was reset comes back as another one: with the same name, or at the same address."""
    names, places = {r["name"] for r in found.values()}, {(r["host"], r["port"]) for r in found.values()}
    known = load()
    for r in known:                                          # who belongs to a group is not part of what the network tells: house.py finds out
        if r["id"] in found and r.get("belong"):
            found[r["id"]].setdefault("belong", r["belong"])
            found[r["id"]].setdefault("missed", r.get("missed") or {})
    old = {r["id"]: r for r in known if r["id"] in found or not (all_of_them and r["name"] in names) and (r["host"], r["port"]) not in places}
    save(sorted({**old, **found}.values(), key=lambda r: r["name"].lower()))


def words(s):
    return re.findall(r"\w+", s.lower())


def pick(rooms, asked):
    """The one room meant by a short name: the whole name, or some of its words. None when there is none."""
    for r in rooms:                                         # its identity: that stays when a name changes, and no two have the same
        if r.get("id") == asked:
            return r
    want = words(asked)
    if want[:1] == ["the"]:
        del want[0]
    if not want:
        raise NoRoom("Which room? There is " + listed(rooms) + ".")
    exact = [r for r in rooms if words(r["name"]) == want]
    some = exact or [r for r in rooms if set(want) <= set(words(r["name"]))] or [r for r in rooms if "".join(want) in words(r["name"])]
    if len(some) > 1 and len({r["name"] for r in some}) == 1:
        raise Same(f"{len(some)} speakers are called {some[0]['name']}: one of them needs another name in the Google Home app.")
    if len(some) > 1:
        raise NoRoom(f"Which {' '.join(want)}: {listed(some, 'or')}?")
    return some[0] if some else None


def listed(rooms, last="and"):
    names = [r if isinstance(r, str) else r["name"] for r in rooms]
    return f"{', '.join(names[:-1])} {last} {names[-1]}" if len(names) > 1 else names[0] if names else "none"


def aliases():
    """{word: name of a speaker}, from the file ALIASES."""
    try:
        with open(ALIASES, encoding="utf-8", errors="replace") as f:
            lines = [line.split("#")[0].partition("=") for line in f]
    except OSError:
        return {}
    return {" ".join(words(a)): b.strip() for a, _, b in lines if words(a) and b.strip()}


def meant(asked):
    """What a word of one's own stands for."""
    return aliases().get(" ".join(w for w in words(asked) if w != "the"))


def which(rooms, asked):
    """The room: by its whole name, by a word of one's own, by a part of its name. None when there is none."""
    whole = [r for r in rooms if words(r["name"]) == words(asked)]
    if len(whole) == 1:
        return whole[0]
    return pick(rooms, meant(asked) or asked)                # one's own word means that speaker only, never the next best one


def far(room):
    """Is this speaker too far away for the microphone? Then its music goes on while a dictation records. The file FAR has an identity a line. Of
    a team each speaker is asked about by itself."""
    try:
        with open(FAR, encoding="utf-8", errors="replace") as f:
            return room["id"] in {line.split("#")[0].strip() for line in f}
    except OSError:
        return False


def identity(rooms, asked):
    """Is this asked by its identity (then a new name does not matter)?"""
    return any(r["id"] in (asked, meant(asked)) for r in rooms)


def short(rooms, room):
    """The shortest name that means this room only: its last word that no other room has."""
    for w in reversed(words(room["name"])):
        if sum(w in words(r["name"]) for r in rooms) == 1:
            return w
    return room["name"]


def is_it(room, timeout=1.0, renamed=False):
    """Does the speaker at the remembered address still have this identity and (unless renamed: then it takes the new one) this name?
    True, False, or None: no answer."""
    if room.get("model") == GROUP:                          # one of its speakers answers there, with its own name: only the network knows
        return any((r["host"], r["port"]) == (room["host"], room["port"]) for r in search(3, lambda rs: any(r["id"] == room["id"] for r in rs)) if r["id"] == room["id"]) or None
    c = http.client.HTTPConnection(room["host"], INFO_PORT, timeout=timeout)
    try:
        c.request("GET", "/setup/eureka_info")
        info = json.loads(c.getresponse().read(65536))
        udn = str(info.get("ssdp_udn") or "").replace("-", "")
        if renamed and udn and udn == room["id"].replace("-", ""):
            room["name"] = info.get("name") or room["name"]
            return True
        return info.get("name") == room["name"] and udn in ("", room["id"].replace("-", ""))
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        return None
    finally:
        c.close()


def find(asked):
    """The room, from the cache, else from the network."""
    try:
        return which(load(), asked) or find_again(asked)
    except Same:                                             # one of them may be gone, or have another name by now
        return find_again(asked)


def find_again(asked, seconds=4.0):
    known = load()
    alike = {r["id"] for r in known if sum(o["name"] == r["name"] for o in known) > 1}     # of these the first to answer need not be the one

    def enough(rooms):
        try:
            return which(rooms, asked) and len(rooms) > 1 and alike <= {r["id"] for r in rooms}
        except NoRoom:
            return True
    here = search(seconds, enough)
    room = which(here, asked)
    if room:
        return room
    if which(known, asked):
        raise NoRoom(f"{which(known, asked)['name']} is not on the network now.")
    if re.fullmatch("[0-9a-f-]{32,36}", meant(asked) or asked):
        raise NoRoom(f"The speaker that {asked} stands for is not on the network now." if meant(asked) else "That speaker is not on the network now.")
    if meant(asked):
        raise NoRoom(f"{asked} stands for {meant(asked)}, and there is no speaker of that name.")
    raise NoRoom(f"There is no speaker called {asked}. " + (f"There is {listed(here)}." if here else "No speaker answers on the network."))
