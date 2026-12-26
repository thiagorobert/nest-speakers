"""Songs equally loud: the files differ by as much as 26 LU. Each is measured once (ffmpeg's ebur128: how loud it is as a whole, in LUFS, and its true
peak); the results are kept beside the index, a line for each file. It is then played as far up or down as brings it to TARGET, but never so far up that its
peak comes above PEAK: such a song stays a little quieter, and one that has its peaks above that already is not turned up at all. One that has not been
measured is played as it is; nobody waits for that.

An mp3 is not converted: every frame of it says how loud it is (global_gain, in steps of 1.5 dB), and only that number is changed. So the file keeps its
size, and every place in it stays where it was."""
import concurrent.futures, json, math, os, re, socket, subprocess, threading, time, zlib
import library

TARGET = float("nan") if os.environ.get("MUSIC_LUFS") == "off" else float(os.environ.get("MUSIC_LUFS") or -14)
PEAK = -1.0                                             # dBTP
STEP = 20 * math.log10(2) / 4                           # dB, one step of global_gain
LEAST = 1.0                                             # dB: less than this is not worth it
ONE_ON_TWO = 3.0                                        # dB: ffmpeg makes one channel so much quieter when it becomes two
MOST = 15.0                                             # dB: what needs more than this is no song
FILE = os.path.join(os.path.dirname(library.CACHE), "loudness.jsonl")


# ---- measured --------------------------------------------------------------------------------------------------------------------------------
class Known:
    """What has been measured, also by others meanwhile: the file only grows, and what is new in it is read."""
    def __init__(self):
        self.at, self.songs, self.one = 0, {}, threading.Lock()

    def __call__(self, path):
        """(LUFS, peak, has it one channel) of a song as it is on the disk now, or (None, None, None): it can't be measured; or None: it has not been."""
        with self.one:
            try:
                with open(FILE, "rb") as f:
                    f.seek(self.at)
                    new = f.read()
            except OSError:
                new = b""
            new = new[:new.rfind(b"\n") + 1]
            self.at += len(new)
            for line in new.splitlines():
                try:
                    name, seen, lufs, peak, mono = json.loads(line)
                    self.songs[name] = seen, lufs, peak, mono
                except (ValueError, TypeError):
                    continue
        seen, *it = self.songs.get(path) or (None, None, None, None)
        return tuple(it) if seen and seen == as_seen(path) else None


def as_seen(path):
    try:
        s = os.stat(os.path.join(library.ROOT, path))
        return [s.st_size, int(s.st_mtime)]
    except OSError:
        return None


def measure(path, known):
    """Measure it, unless somebody has. It takes about 2 s for a song, at the lowest priority. When somebody does it just now, this waits for that:
    several players in the house have the same songs before them, and all are to know the same."""
    if math.isnan(TARGET) or known(path):
        return
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as mine:
        while True:
            try:                                        # a name of this kind is gone with its process
                mine.bind(f"\0song-loudness-{os.getuid()}-{zlib.crc32(os.fsencode(os.path.join(library.ROOT, path)))}")
                break
            except OSError:
                time.sleep(0.2)
        seen, file = as_seen(path), os.path.join(library.ROOT, path)
        if not seen or known(path):
            return
        r = subprocess.run(["nice", "-n", "19", "ffmpeg", "-hide_banner", "-nostats", "-threads", "1", "-i", "file:" + file, "-vn", "-af", "ebur128=peak=true:dualmono=true:framelog=quiet",
                            "-f", "null", "-"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        if r.returncode < 0:                            # ended by somebody: another time
            return
        said = r.stderr.decode("utf-8", "replace")
        found = [re.search(words + r":\s+(-?[\d.]+|-?inf|nan) ", said[said.rfind("Summary:"):]) for words in (r"\bI", r"\bPeak")]
        lufs, peak = [float(m[1]) if m else math.nan for m in found]
        good = math.isfinite(lufs) and math.isfinite(peak) and lufs > -60
        if good and library.kind(path) == ".mp3":       # is all of it frames that can be turned?
            good = turn(read(file), 0) > 0.9
        os.makedirs(os.path.dirname(FILE), mode=0o700, exist_ok=True)
        with open(FILE, "ab", buffering=0) as f:        # in one piece: others write too
            f.write(json.dumps([path, seen, *((lufs, peak, bool(re.search(r"Audio: .*, mono", said))) if good else (None, None, None))]).encode() + b"\n")


def measure_all(told=lambda done, of: None):
    """All songs that have not been measured, two at a time: hours for a big collection, and it can be ended at any time."""
    known = Known()
    todo = [p for p in library.index() if not known(p)]
    with concurrent.futures.ThreadPoolExecutor(2) as two:
        for n, _ in enumerate(two.map(lambda p: measure(p, known), todo), 1):
            told(n, len(todo))
    return len(todo)


def gain(it, mp3=False):
    """dB to play a song with, from what was measured; for an mp3 in whole steps: the nearest, but not up above the peak."""
    if not it or it[0] is None or math.isnan(TARGET):
        return 0.0
    lufs, peak, _ = it
    want = max(-MOST, min(MOST, TARGET - lufs))
    room = max(0.0, PEAK - peak)                        # only for what goes up: a song is never turned down for its peak
    if mp3:
        return min(round(want / STEP), math.floor(room / STEP)) * STEP
    return round(min(want, room), 1)


# ---- an mp3, louder or quieter ---------------------------------------------------------------------------------------------------------------
RATES = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}                       # by the version: MPEG 1, 2, 2.5
KBITS = {True: (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320), False: (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)}


def frame(head):
    """What the four bytes at the beginning of a frame say: (its length, where its global_gains are, in bits, how long its side information is, has it a
    checksum, what stays the same in the whole file), or None: this is no frame of an mp3."""
    if head >> 21 != 0x7ff:
        return None
    version, layer, plain, kbits, rate, padded, mode = head >> 19 & 3, head >> 17 & 3, head >> 16 & 1, head >> 12 & 15, head >> 10 & 3, head >> 9 & 1, head >> 6 & 3
    if version == 1 or layer != 1 or kbits in (0, 15) or rate == 3 or head & 3 == 2:
        return None
    first, mono = version == 3, mode == 3
    length = (144 if first else 72) * KBITS[first][kbits] * 1000 // RATES[version][rate] + padded
    begin, each, many = ((18, 59, 2) if mono else (20, 59, 4)) if first else ((9, 63, 1) if mono else (10, 63, 2))
    at = 32 + (0 if plain else 16) + begin + 21                             # behind part2_3_length (12 bits) and big_values (9)
    return length, tuple(at + each * k for k in range(many)), (17 if mono else 32) if first else (9 if mono else 17), not plain, (version, rate, mono)


def checksum(b):
    """The CRC-16 of a frame: over the last two bytes of its head and its side information."""
    crc = 0xffff
    for x in b:
        crc ^= x << 8
        for _ in range(8):
            crc = (crc << 1 ^ 0x8005 if crc & 0x8000 else crc << 1) & 0xffff
    return crc


def read(path):
    """As a bytearray, only once in the memory: some are 200 MB."""
    with open(path, "rb") as f:
        data = bytearray(os.fstat(f.fileno()).st_size)
        return data[:n] if (n := f.readinto(data)) < len(data) else data


def turn(data, by):
    """Every frame of the mp3 in this bytearray up or down by so many steps. Returns how much of it is frames (1.0: all)."""
    size, p, seen, kind, count, sound = len(data), 0, {}, None, 0, 0
    if data[:3] == b"ID3" and size > 10:                # what is written about the song, also its picture
        p = 10 + (data[6] << 21 | data[7] << 14 | data[8] << 7 | data[9]) + (10 if data[5] & 16 else 0)
    begins = min(p, size - 1)

    def look(p):
        head = int.from_bytes(data[p:p + 4], "big")
        if head not in seen:
            seen[head] = frame(head)
        return seen[head]
    while p + 4 <= size:
        f = look(p)
        if not f or f[4] != kind:                       # the first one, or something in between: a frame is followed by another one of its kind
            after = f and look(p + f[0])
            if not after or after[4] != f[4]:
                p = data.find(b"\xff", p + 1)
                if p < 0:
                    break
                continue
            kind = f[4]
        length, gains, side, sums, _ = f
        if p + length > size:
            break
        begin = p + (6 if sums else 4)
        if count or data[begin + side:begin + side + 4] not in (b"Xing", b"Info"):                # that one holds a table, no sound
            for at in gains:
                i, shift = p + (at >> 3), 8 - (at & 7)
                two = data[i] << 8 | data[i + 1]
                now = two >> shift & 255
                if now:                                 # 0: silence
                    two += (max(1, min(255, now + by)) - now) << shift
                    data[i], data[i + 1] = two >> 8, two & 255
            if sums:
                data[p + 4:p + 6] = checksum(data[p + 2:p + 4] + data[p + 6:p + 6 + side]).to_bytes(2, "big")
        count += 1
        sound += length
        p += length
    return sound / max(1, size - begins)
