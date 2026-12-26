"""Sound for one speaker, straight from this process: a web server that lives as long as the sound does, knows one address
(random, 32 characters), and answers only the speaker. Nothing is written to disk and there is no listing."""
import http.server, mimetypes, os, secrets, struct, threading, time

PORT = int(os.environ.get("SPEAKER_PORT") or 8767)      # the first free one of ten from here
MAX_S = 12.0            # one item of the queue is at most about this long: if this computer dies, the speaker soon stops too
HOLE_S = 0.08           # the speaker's own silence between two items: taken off the pause that ends the first
SENTENCE_S, PAUSE_S = 0.2, 0.035        # silence of exact zeros this long ends a sentence; this long, a part of one


class Server(http.server.ThreadingHTTPServer):
    daemon_threads, allow_reuse_address = True, True

    def handle_error(self, request, client_address):    # a player that hangs up is no news
        pass


def serve(address, only, body, suffix="", patience=60):
    """Start serving; body(handler, what follows the secret) writes the answer. only: the address of the speaker, or a set of them. patience: seconds for a player that has enough for now and
    does not go on reading. Returns (server, url)."""
    secret = "/" + secrets.token_urlsafe(24)
    only = {only} if isinstance(only, str) else only

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version, timeout = "HTTP/1.1", patience

        def log_message(self, *a):
            pass

        def version_string(self):
            return "speaker"

        def do_GET(self):
            mine = secrets.compare_digest(self.path[:len(secret)].encode(), secret.encode())
            if self.client_address[0] not in only or not mine or suffix and self.path != secret + suffix:
                self.close_connection = True
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body(self, self.path[len(secret) + 1:])
        do_HEAD = do_GET
    for port in range(PORT, PORT + 10):
        try:
            server = Server((address, port), Handler)
            break
        except OSError as e:
            last = e
    else:
        raise OSError(f"no free port from {PORT} to {PORT + 9}: {last}")
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    return server, f"http://{address}:{port}{secret}{suffix}"


# ---- speech, as it is made ---------------------------------------------------------------------------------------------
# The speaker (Nest Wifi point, measured) begins an endless stream only with 2 s in hand, and when less is left it
# stops until it has 6 s. A sound that is complete it begins at once, and the next in its queue 0.08 s after the end of one.
# So the speech goes out as a queue of complete WAVs, cut where the voice pauses: each holds all that is ready when the
# speaker asks for it.
def pauses(pcm, rate, start=0):
    """Where the voice pauses: [(end of the sound, end of the silence)], in bytes, for silences of exact zeros."""
    out, step, i, size = [], int(rate * PAUSE_S / 2) * 2, start - start % 2, len(pcm)
    zeros = bytes(step)
    while i + step <= size:
        if pcm[i:i + step] != zeros:
            i += step
            continue
        a = i
        while a >= start + 2 and pcm[a - 2:a] == b"\0\0":
            a -= 2
        z = i + step
        while pcm[z:z + step] == zeros:
            z += step
        while z + 2 <= size and pcm[z:z + 2] == b"\0\0":
            z += 2
        if z - a >= rate * PAUSE_S * 2:
            out.append((a, z))
        i = z
    return out


def wav(pcm, rate):
    return (b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
            + b"data" + struct.pack("<I", len(pcm)) + pcm)


class Speech:
    """Raw 16-bit mono sound, read as it is made, and given out in items. read() returns b"" at the end."""
    MAX_S = MAX_S

    def __init__(self, read, rate):
        self.read, self.rate = read, rate
        self.more = threading.Condition()
        self.data, self.finished, self.came = bytearray(), False, 0.0
        self.items = []                                 # each item given out: its sound
        self.closed = False                             # the last item has been given out: there is no more
        self.asked = threading.Event()
        self.next = threading.Lock()

    def begin(self):
        if not self.asked.is_set():
            self.asked.set()
            threading.Thread(target=self.collect, daemon=True).start()

    def collect(self):
        while True:
            b = self.read()
            with self.more:
                self.data += b
                self.came = time.monotonic()
                self.finished = not b
                self.more.notify_all()
            if not b:
                return

    def cut(self):
        """How much of what is there to give out now: (bytes of sound, bytes used up), or None: wait."""
        size = len(self.data) // 2 * 2
        limit = int(self.MAX_S * self.rate) * 2
        if self.finished and size <= limit:
            return (size, len(self.data)) if size else None
        if not self.finished and size <= limit and time.monotonic() - self.came < 0.03:
            return None                                 # more may be right behind it, or the end
        found = pauses(self.data, self.rate)
        some = [p for p in found if p[0] and p[1] <= max(limit, found[0][1])]
        if some:
            long = [p for p in some if p[1] - p[0] >= SENTENCE_S * self.rate * 2 and p[0] >= 4 * self.rate * 2]
            end, used = (long or some)[-1]
            return min(used, max(end, used - int(HOLE_S * self.rate) * 2)), used
        if size > limit or size and time.monotonic() - self.came > 0.5:
            return size, size                           # a voice without pauses: anywhere
        return None

    def item(self, k):
        """The sound of item k as a WAV, waiting for it to be made; None when there is no such item."""
        with self.next, self.more:                      # a player that asks twice gets the same again
            while k == len(self.items):
                at = self.cut()
                if at:
                    self.items.append(bytes(self.data[:at[0]]))
                    del self.data[:at[1]]
                    self.closed = self.finished and len(self.data) < 2
                    self.more.notify_all()
                elif self.finished:
                    self.closed = True
                    self.more.notify_all()
                    return None
                else:
                    self.more.wait(0.01)
            return wav(self.items[k], self.rate) if k < len(self.items) else None

    def body(self, h, rest):
        self.begin()
        b = self.item(int(rest)) if rest.isdigit() and int(rest) <= len(self.items) else None
        h.send_response(200 if b else 404)
        for k, v in (("Content-Type", "audio/wav"), ("Cache-Control", "no-store"), ("Content-Length", str(len(b or b"")))):
            h.send_header(k, v)
        h.end_headers()
        try:
            if b and h.command != "HEAD":
                h.wfile.write(b)
        except OSError:
            pass                                        # the player hung up: stopped, or something else plays now


class InOne(Speech):
    """For many speakers at once: as much as possible in one item, because a group of speakers needs 1.4 s from one to the next, and all have to
    wait for the slowest."""
    MAX_S, WAIT_S, ENOUGH_S = 25.0, 1.0, 3.0

    def __init__(self, read, rate):
        super().__init__(read, rate)
        self.since = None                               # when the first sound of the next item came

    def cut(self):
        size, now = len(self.data) // 2 * 2, time.monotonic()
        self.since = self.since or (now if size else None)
        if self.finished or size > int(self.MAX_S * self.rate) * 2:
            at = super().cut()
        else:                                           # the voice is made about twice as fast as it speaks: the rest is there in time
            enough = self.ENOUGH_S * self.rate * 2
            ends = [p for p in pauses(self.data, self.rate) if p[1] - p[0] >= SENTENCE_S * self.rate * 2 and p[0] >= enough] if size > enough else []
            at = ends[-1] if ends and now - self.since > self.WAIT_S else None
        self.since = None if at else self.since
        return at


# ---- a file ------------------------------------------------------------------------------------------------------------
TYPES = {".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/aac", ".wav": "audio/wav", ".flac": "audio/flac",
         ".ogg": "audio/ogg", ".oga": "audio/ogg", ".opus": "audio/ogg", ".webm": "audio/webm", ".mp4": "audio/mp4"}


def mime(name):
    end = os.path.splitext(name)[1].lower()
    return TYPES.get(end) or mimetypes.guess_type(name)[0] or "audio/mpeg"


def file_body(path, kind=None):
    """Answers for one file, any part of it (a player asks for the middle when somebody skips)."""
    def body(h, rest):
        with open(path, "rb") as f:
            size = os.fstat(f.fileno()).st_size
            first, last, part = 0, size - 1, h.headers.get("Range", "")
            if part.startswith("bytes=") and "," not in part:
                a, _, b = part[6:].partition("-")
                if a.isdigit():
                    first, last = int(a), min(int(b), size - 1) if b.isdigit() else size - 1
                elif b.isdigit():
                    first = max(0, size - int(b))
            if first > last:
                h.send_response(416)
                h.send_header("Content-Range", f"bytes */{size}")
                h.send_header("Content-Length", "0")
                h.end_headers()
                return
            h.send_response(206 if part else 200)
            if part:
                h.send_header("Content-Range", f"bytes {first}-{last}/{size}")
            for k, v in (("Content-Type", kind or mime(path)), ("Content-Length", str(last - first + 1)), ("Accept-Ranges", "bytes"),
                         ("Cache-Control", "no-store")):
                h.send_header(k, v)
            h.end_headers()
            if h.command == "HEAD":
                return
            f.seek(first)
            left = last - first + 1
            try:
                while left:
                    b = f.read(min(1 << 16, left))
                    if not b:
                        break
                    h.wfile.write(b)
                    left -= len(b)
            except OSError:
                pass
    return body
