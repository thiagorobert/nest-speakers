"""The music on this computer: what there is (an index, kept in a cache), and what a few spoken words mean.

The index holds a line for every song, from its tags and its folders. Only files that are new or have changed are looked into (ffprobe), so
it is up to date a moment after files were added. Names of any kind are carried along: what is not UTF-8 is shown as well as it can be."""
import concurrent.futures, difflib, functools, heapq, json, os, re, subprocess, tempfile, unicodedata


def folder():
    """Where the music is: MUSIC_FOLDER, or the one line in ~/.config/speaker/music-folder, or ~/Music."""
    try:
        with open(os.path.expanduser("~/.config/speaker/music-folder")) as f:
            told = f.read().strip()
    except OSError:
        told = ""
    return os.path.realpath(os.path.expanduser(os.environ.get("MUSIC_FOLDER") or told or "~/Music"))


ROOT = folder()
CACHE = os.environ.get("MUSIC_INDEX") or os.path.expanduser("~/.cache/speaker/music.json")
VERSION = 1
KINDS = {".mp3", ".m4a", ".mp4", ".aac", ".ogg", ".oga", ".opus", ".flac", ".wav", ".wma", ".aif", ".aiff", ".mpg", ".mpeg"}
EXTRA = re.compile(r" \(invalid unicode\)$", re.I)      # what a Windows program once put behind names it could not write


# ---- names -----------------------------------------------------------------------------------------------------------------------------------
def kind(path):
    return os.path.splitext(EXTRA.sub("", path))[1].lower()


def readable(name):
    """A name as people read it: bytes that are not UTF-8 are taken for the old Western letters."""
    try:
        name.encode()
        return name
    except UnicodeEncodeError:
        return name.encode("utf-8", "surrogateescape").decode("cp1252", "replace")


def tag(value):
    """Tags too: some were written as Latin-1, a few of them were read as UTF-8 and written once more."""
    return re.sub(r"\s+", " ", readable(value).replace("\0", " ")).strip()


JUNK = re.compile(r"\b(www\.\S+|https?:\S+|\S+\.(com|net|org)(\.br)?)\b|\[[^]]*\]|\{[^}]*\}|[_~]+", re.I)
EMPTY = {"", "unknown", "unknown artist", "unknown album", "artist", "album", "various", "various artists", "va", "untitled", "no artist", "desconhecido",
         "artista desconhecido", "album desconhecido", "faixa", "track", "other", "outros", "misc", "noartist", "unknown disc", "no title"}


@functools.lru_cache(None)
def given(text):
    """The text, or "" when it says nothing."""
    text = re.sub(r"\.(mp3|ogg|wma|m4a|wav)$", "", JUNK.sub(" ", text or "").strip(" -."), flags=re.I)
    return "" if plain(text) in EMPTY or re.fullmatch(r"(track|faixa|audiotrack|title|titulo)? ?\d*", plain(text)) else re.sub(r"\s+", " ", text)


def from_name(path):
    """(artist, album, title, number) as the folders and the file name tell them."""
    *folders, name = [readable(p) for p in path.split("/")]
    name = os.path.splitext(EXTRA.sub("", name))[0]
    name = re.sub(r"(\.mp3)+$", "", name, flags=re.I).replace("_", " ")
    parts = [p.strip() for p in re.split(r"\s+-+\s+|(?<=\d)-(?=\D)", name) if p.strip()]
    number = 0
    for i, p in enumerate(parts):                       # "03 - Title", "Artist - 03 - Title", "03. Title"
        m = re.fullmatch(r"(\d{1,3})\.?", p)
        if m and len(parts) > 1:
            number = int(m[1])
            del parts[i]
            break
    m = re.match(r"(\d{1,2})[. ]\s*(?=\D)", parts[0]) if parts and not number else None
    if m and (len(folders) > 1 or m[0][-1] != " " or m[1][0] == "0"):
        number, parts[0] = int(m[1]), parts[0][m.end():].strip() or parts[0]
    title = parts[-1] if parts else name
    if len(folders) > 2 and re.fullmatch(r"(disc|disk|cd|disco) ?\d+", folders[-1], re.I):
        folders.pop()
    artist = folders[0] if folders else parts[0] if len(parts) > 1 else ""
    return artist, folders[-1] if len(folders) > 1 else "", title, number


# ---- the index -------------------------------------------------------------------------------------------------------------------------------
def files():
    """Every music file: {path below ROOT: [size, time]}. Files that begin with a dot are the Mac's shadows and what is still being copied."""
    found, todo = {}, [""]
    while todo:
        folder = todo.pop()
        try:
            with os.scandir(os.path.join(ROOT, folder)) as entries:
                for e in entries:
                    path = folder + "/" + e.name if folder else e.name
                    if e.name.startswith("."):
                        continue
                    if e.is_dir(follow_symlinks=False):
                        todo.append(path)
                    elif kind(e.name) in KINDS and e.is_file(follow_symlinks=False):
                        s = e.stat(follow_symlinks=False)
                        found[path] = [s.st_size, int(s.st_mtime)]
        except OSError:
            continue
    return found


def look_into(path):
    """What ffprobe says of one file: {"codec", "seconds", "artist", ...}, or {} when there is no sound in it."""
    try:
        r = subprocess.run([b"ffprobe", b"-v", b"quiet", b"-of", b"json", b"-show_entries",
                            b"format=duration:format_tags:stream=codec_type,codec_name,codec_tag_string,channels:stream_tags",
                            b"file:" + os.fsencode(os.path.join(ROOT, path))], capture_output=True, timeout=20, stdin=subprocess.DEVNULL)
        d = json.loads(r.stdout.decode("utf-8", "surrogateescape") or "{}")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {}
    sound = [s for s in d.get("streams") or [] if s.get("codec_type") == "audio"]
    if not sound or sound[0].get("codec_tag_string") == "drms":                     # none, or locked by a shop
        return {}
    form = d.get("format") or {}
    t = {k.lower(): tag(str(v)) for k, v in {**(sound[0].get("tags") or {}), **(form.get("tags") or {})}.items()}
    number = lambda text: int((re.match(r"\d{1,4}", text or "") or [0])[0])
    try:
        seconds = round(float(form.get("duration") or 0), 1)
    except ValueError:
        seconds = 0
    return {"codec": sound[0].get("codec_name") or "", "seconds": seconds, "artist": t.get("artist", ""), "by": t.get("album_artist", ""),
            "album": t.get("album", ""), "title": t.get("title", ""), "track": number(t.get("track")), "disc": number(t.get("disc"))}


def load():
    try:
        with open(CACHE) as f:
            d = json.load(f)
        return d["files"] if d["version"] == VERSION and d["root"] == ROOT else {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def save(known):
    os.makedirs(os.path.dirname(CACHE), mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(CACHE))
    with os.fdopen(fd, "w") as f:
        json.dump({"version": VERSION, "root": ROOT, "files": known}, f)
    os.replace(tmp, CACHE)


def index(told=None):
    """{path: facts} of all that is there now. told(number) is called before it looks into many files."""
    known, now = load(), files()
    new = [p for p, seen in now.items() if (known.get(p) or {}).get("seen") != seen]
    if new or len(known) != len(now):
        if told and len(new) > 200:
            told(len(new))
        with concurrent.futures.ThreadPoolExecutor(max(2, min(8, (os.cpu_count() or 4) - 2))) as pool:
            facts = dict(zip(new, pool.map(look_into, new)))
        known = {p: {**facts[p], "seen": now[p]} if p in facts else known[p] for p in now}
        save(known)
    return {p: f for p, f in known.items() if f.get("codec")}


class Song:
    __slots__ = ("path", "codec", "seconds", "artist", "by", "album", "title", "order", "folders")

    def __init__(self, path, f):
        artist, album, title, number = from_name(path)
        self.path, self.codec, self.seconds = path, f["codec"], f["seconds"]
        self.artist = given(f["artist"]) or given(f["by"]) or given(artist)
        self.by = given(f["by"]) or self.artist
        self.album = given(f["album"]) or given(album)
        self.title = given(f["title"]) or given(title) or title
        self.folders = [readable(p) for p in path.split("/")[:-1]]
        self.order = (os.path.dirname(path).lower() if not f["album"] else "", f["disc"], f["track"] or number, path.lower())

    def __str__(self):
        return f"{self.title} by {self.artist}" if self.artist else self.title


def songs(told=None):
    return [Song(p, f) for p, f in sorted(index(told).items())]


# ---- what is meant ---------------------------------------------------------------------------------------------------------------------------
ONES = dict(zip("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split(), range(20)))
TENS = dict(zip("twenty thirty forty fifty sixty seventy eighty ninety".split(), range(20, 100, 10)))


@functools.lru_cache(None)
def plain(text):
    """Small letters and digits, no accents, one space between words."""
    text = re.sub(r"['’`´]", "", text.lower().replace("&", " and ").replace("$", "s"))
    if not text.isascii():
        text = "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch))
    return " ".join("junior" if w == "jr" else w for w in re.findall(r"[^\W_]+", text))


def digits(text):
    """plain text with its numbers as digits: "fifty cent" is "50 cent", "blink one eighty two" is "blink 182"."""
    out, number = [], ""
    for w in text.split():
        if w in TENS:
            number = number[:-1] + str(TENS[w]) if number.endswith("00") else number + str(TENS[w])
        elif w in ONES:
            number = number[:-1] + str(ONES[w]) if ONES[w] and ONES[w] < 10 and number[-1:] == "0" else number + str(ONES[w])
        else:
            out += [number] * bool(number) + [w]
            number = ""
    return " ".join(out + [number] * bool(number))


SOUNDS = [(r"ph", "f"), (r"[ck]h?r", "kr"), (r"sch|sh|ch", "x"), (r"th", "t"), (r"wh", "w"), (r"gh", "g"), (r"ck|q[ue]?|c(?![eiy])", "k"), (r"c", "s"), (r"z", "s"),
          (r"y", "i"), (r"oo|ou", "u"), (r"ee|ea|ie", "i"), (r"ai|ei", "e"), (r"(.)\1+", r"\1"), (r"(?<=.{2})e$", "")]


@functools.lru_cache(None)
def sound(word):
    """Roughly how a word sounds, in English or Portuguese."""
    for a, b in SOUNDS:
        word = re.sub(a, b, word)
    return word


SMALL = set("the a an of and by from in on to o os as da do de dos das e no na feat ft featuring with".split())


class Name:
    """A name made ready for comparing."""
    __slots__ = ("text", "words", "sounds", "joined", "heard", "pairs")

    def __init__(self, text):
        self.text = digits(plain(text))
        self.words = self.text.split()
        self.sounds = [sound(w) for w in self.words]
        self.joined = "".join(w for w in self.words if w not in SMALL) or "".join(self.words)
        self.heard = sound(self.joined.replace("2", "tu").replace("4", "for"))
        self.pairs = {s[i:i + 2] for s in (self.joined, self.heard) for i in range(len(s) - 1)} or {self.joined}


def close(a, b):
    """How alike two strings are, 0 to 1."""
    if a == b:
        return 1.0
    m = difflib.SequenceMatcher(None, a, b, False)
    return m.ratio() if m.quick_ratio() > 0.5 else 0.0


def word_like(w, s, name):
    """How well one word (and its sound) is found in the name."""
    best = 0.0
    for v, t in zip(name.words, name.sounds):
        if w == v:
            return 1.0
        if s == t:
            best = max(best, 0.95)
        elif len(w) > 2 and len(v) > 2:
            best = max(best, close(w, v), 0.95 * close(s, t))
    return best if best > 0.6 else 0.0


def in_order(q, n):
    """How much of q is found in n in its order, in pieces: "tricoquest" in "tribecalledquest". Every piece costs a little."""
    pieces = [b.size for b in difflib.SequenceMatcher(None, q, n, False).get_matching_blocks() if b.size]
    return (sum(pieces) - 0.35 * max(0, len(pieces) - 1)) / len(q)


def score(q, n):
    """How likely the words q mean the name n: 1 the very name, over 0.8 surely, under 0.62 hardly."""
    if q.joined == n.joined:
        return 1.0
    whole = max(close(q.joined, n.joined), 0.97 * close(q.heard, n.heard))          # "tupac", "tu pac"; "beetles", "beatles"
    weigh = lambda w: 0.3 if w in SMALL else 1 + len(w) / 6
    total = sum(map(weigh, q.words))
    found = sum(weigh(w) * word_like(w, s, n) for w, s in zip(q.words, q.sounds)) / total       # each word somewhere in it
    rest = sum(map(weigh, n.words))
    covered = min(1.0, total * found / rest)
    words = found * (0.80 + 0.17 * covered) if found > 0.7 else 0.0
    order = 0.0
    if len(q.joined) >= 7 and 1 < len(n.joined) / len(q.joined) < 2.2 and q.joined[0] == n.joined[0]:
        order = 0.9 * in_order(q.joined, n.joined)
    return max(whole * 0.97, words, order)


# ---- the choice ------------------------------------------------------------------------------------------------------------------------------
ALL = {"everything", "anything", "all", "something", "whatever", "music", "all music", "any music", "some music", "all my music", "my music", "all songs"}
FILLER = {"play", "please", "some", "any", "music", "songs", "something", "anything", "stuff", "by", "from", "of", "me", "a", "little", "bit", "toca", "musica"}
KINDS_SAID = {"artist": "artist", "band": "artist", "album": "album", "record": "album", "song": "song", "track": "song"}
SURE, HARDLY = 0.90, 0.72


class Choice:
    """What some words mean: kind (artist, album, song, folder, all), its name, its songs, and how sure that is."""
    def __init__(self, kind, name, songs, points=1.0, others=()):
        self.kind, self.name, self.songs, self.points, self.others = kind, name, songs, points, others


def things(songs):
    """Everything that has a name: {(kind, key): (name to say, [names to be asked for by], [songs])}."""
    out = {}

    def add(kind, key, name, asked, song):
        entry = out.setdefault((kind, key), (name, set(), []))
        entry[1].update(asked)
        if not entry[2] or entry[2][-1] is not song:
            entry[2].append(song)
    for s in songs:
        for a in {s.artist, s.by, given(s.folders[0]) if s.folders else ""} - {""}:
            add("artist", plain(a), a, [a], s)
        if s.album:
            owner = given(s.folders[0]) if s.folders else s.by
            add("album", (plain(s.album), plain(owner)), s.album, [s.album, f"{s.album} {s.by}", f"{s.album} {owner}"], s)
        for f in s.folders[1:]:
            if given(f):
                add("folder", plain(f), given(f), [f], s)
        add("song", (plain(s.title), plain(s.artist)), str(s), [s.title, f"{s.title} {s.artist}"], s)
    return out


def ranked(asked, songs, kind=None):
    """[(points, kind, key, entry)], the likeliest first."""
    q = Name(asked)
    if not q.words:
        return []
    have, names = things(songs), {}
    for key, entry in have.items():
        if not kind or key[0] == kind:
            for n in entry[1]:
                names.setdefault(n, []).append(key)
    ready = [Name(n) for n in names]
    likely = heapq.nlargest(250, zip(ready, names), key=lambda x: len(q.pairs & x[0].pairs) * (1 + 1 / (1 + abs(len(x[0].joined) - len(q.joined)))))
    points = {}
    for n, text in likely:
        p = score(q, n)
        for key in names[text]:
            points[key] = max(points.get(key, 0), p)
    first = {"artist": 0.03, "album": 0.02, "folder": 0.0, "song": 0.01}
    return sorted(((p + first[key[0]], key[0], key, have[key]) for key, p in points.items() if p > 0.5), key=lambda x: (-x[0], -len(x[3][2])))


def choose(asked, songs):
    """What is meant, or None; then others holds the names that come closest."""
    words = plain(asked).split()
    if " ".join(words) in ALL:
        return Choice("all", "everything", list(songs))
    kind, rest = None, list(words)
    while len(rest) > 1 and (rest[0] in FILLER or rest[0] in KINDS_SAID or rest[0] == "the" and rest[1] in KINDS_SAID):
        kind = KINDS_SAID.get(rest[0], kind)
        rest.pop(0)
    found = ranked(" ".join(words), songs)
    if rest != words and (not found or found[0][0] < 1):    # "some bob marley", but "Some Might Say"
        found = max(found, ranked(" ".join(rest), songs, kind), key=lambda f: f[0][0] if f else 0)
    if not found or found[0][0] < HARDLY:
        return Choice("nothing", "", [], 0, [f[3][0] for f in found[:2] if f[0] > 0.63])
    points, kind, key, (name, _, mine) = found[0]
    others = []
    heard = lambda n: sound(plain(n).replace(" ", ""))
    for p, k, key2, (name2, _, theirs) in found[1:12]:
        if (k == kind == "artist" and close(heard(name), heard(name2)) > 0.84
                or k == kind == "album" and heard(name) == heard(name2) and {heard(s.by) for s in mine} & {heard(s.by) for s in theirs}):
            name = name2 if len(theirs) > len(mine) else name
            mine = mine + theirs                            # the same one, written in two ways: Gorillaz, Gorrilaz
        elif points < SURE and p > points - 0.03 and k in ("artist", "album") and plain(name2) not in map(plain, [name, *others]):
            others.append(name2)
    if kind == "song":
        mine = [max(mine, key=lambda s: s.seconds)]
    return Choice(kind, name, in_turn(mine), min(1.0, points), others[:2])


def in_turn(songs):
    """Album after album, every song once: the same one lies in several folders."""
    out, had = [], set()
    for s in sorted(songs, key=lambda s: (plain(s.album) or "~", s.order)):
        key = (plain(s.title), sound(plain(s.artist).replace(" ", "")), round(s.seconds / 8))
        if key not in had:
            had.add(key)
            out.append(s)
    return out
