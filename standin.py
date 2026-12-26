"""A stand-in for a Nest speaker, for the tests: same protocol, no sound. It fetches what it is told to play, with
the real one's delays, and keeps what would have been heard, sample by sample.

  Standin("127.0.0.2", name=...)   listens on that address: 8009 (Cast) and 8008 (who are you)
  Group([leader, other, ...])      a group of them, which play in step: another door (port) on its leader's address
"""
import ctypes, http.client, http.server, json, os, socket, ssl, struct, subprocess, sys, threading, time, urllib.parse, wave
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import cast, mirror


class Standin:
    def __init__(self, host="127.0.0.2", name="Test studio", ident="ab" * 16, folder="/tmp", launch_s=0.05, volume=0.5, stop_s=0.05,
                 sink=None, port=8009):
        self.port, self.gone = port, False
        self.host, self.name, self.ident, self.launch_s, self.stop_s = host, name, ident, launch_s, stop_s
        self.level, self.muted, self.app, self.media, self.session, self.loads = volume, False, None, None, 0, 0
        self.sink = sink                                    # an output of this computer that is its loudspeaker, else silent
        self.deaf = self.deaf_to_inserts = False            # never fetches; drops what is added to a queue
        self.stays_loud = False                             # does not let itself be muted
        self.mute_as_a_fish = False                         # answers no sign of life
        self.hung = set()                                   # connections that nobody listens to any more, though they are open
        self.live, self.lives, self.lose = None, [], 0      # the live sound it receives; all so far; packets to lose
        self.log, self.volumes, self.heard, self.fetched, self.kinds = [], [], [], [], []
        self.names = []                                     # the address of each piece in heard
        self.lock, self.clients, self.play = threading.RLock(), [], None
        cert = os.path.join(folder, "standin.pem")
        if not os.path.exists(cert):
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", cert, "-out", cert + ".crt", "-days",
                            "30", "-subj", "/CN=standin"], check=True, capture_output=True)
            with open(cert, "a") as f, open(cert + ".crt") as g:
                f.write(g.read())
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.tls.load_cert_chain(cert)
        self.sock = socket.create_server((host, port))
        threading.Thread(target=self.accept, daemon=True).start()
        outer = self
        self.info = None
        if port != 8009:
            return

        class Info(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                b = json.dumps({"name": outer.name, "ssdp_udn": outer.ident}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)
        http.server.ThreadingHTTPServer.allow_reuse_address = True
        self.info = http.server.ThreadingHTTPServer((host, 8008), Info)
        threading.Thread(target=self.info.serve_forever, daemon=True).start()

    def room(self):
        return {"id": self.ident, "name": self.name, "host": self.host, "port": 8009, "model": "stand-in", "seen": 0}

    def close(self):
        """As if unplugged: every connection ends too."""
        if self.gone:
            return
        self.gone = True
        if self.info:
            self.info.shutdown()
            self.info.server_close()
        for s in list(self.clients):
            try:
                s.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self.end("INTERRUPTED")
        try:
            self.sock.shutdown(socket.SHUT_RDWR)            # or it takes one more
        except OSError:
            pass
        self.sock.close()

    # -- the protocol
    def accept(self):
        while True:
            try:
                s, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self.client, args=(s,), daemon=True).start()

    def client(self, raw):
        s = None
        try:
            s = cast.Wire(self.tls.wrap_socket(raw, server_side=True))
            self.clients.append(s)
            while True:
                source, to, namespace, m = s.read()
                if s in self.hung:
                    continue
                self.log.append((time.monotonic(), m.get("type"), m))
                self.message(s, to, namespace, m)
        except (OSError, EOFError, ValueError):
            pass
        finally:
            if s in self.clients:
                self.clients.remove(s)

    def tell(self, namespace, m, only=None, source="receiver-0"):
        """The answer to one client; every other one hears of it as well, as from the real one."""
        for s in list(self.clients):
            if s in self.hung:
                continue
            if only and s is not only:
                if not m["type"].endswith("STATUS") or self.log[-1][1] == "GET_STATUS":
                    continue
            try:
                s.send(cast.pack(source, "*", namespace, {**m, "requestId": m.get("requestId", 0) if s is only else 0}))
            except (OSError, ValueError):
                pass

    def receiver(self, number=0):
        st = {"volume": {"level": self.level, "muted": self.muted}}
        if self.app:
            st["applications"] = [self.app]
        return {"type": "RECEIVER_STATUS", "requestId": number, "status": st}

    def media_message(self, number=0):
        return {"type": "MEDIA_STATUS", "requestId": number, "status": [self.media] if self.media else []}

    def start_app(self, app_id="CC1AD845", name="Default Media Receiver", media=None):
        self.end("INTERRUPTED")
        self.session += 1
        self.app = {"appId": app_id, "displayName": name, "sessionId": f"s{self.session}", "transportId": f"t{self.session}",
                    "namespaces": [{"name": cast.MEDIA}]}
        self.media = media
        self.app_changed()

    def app_changed(self):
        pass

    def message(self, s, to, namespace, m):
        kind, n = m.get("type"), m.get("requestId", 0)
        if namespace == cast.HEARTBEAT and kind == "PING" and not self.mute_as_a_fish:
            s.send(cast.pack("receiver-0", "sender-0", namespace, {"type": "PONG"}))
        if namespace == cast.RECEIVER:
            if kind == "GET_STATUS":
                self.tell(namespace, self.receiver(n), s)
            elif kind == "LAUNCH":
                def go():
                    time.sleep(self.launch_s)
                    self.start_app(m["appId"])
                    self.tell(namespace, self.receiver(n), s)
                threading.Thread(target=go, daemon=True).start()
            elif kind == "STOP":
                self.end("CANCELLED")
                self.app = self.media = None
                self.app_changed()
                self.tell(namespace, self.receiver(n), s)
            elif kind == "SET_VOLUME":
                v = m["volume"]
                self.level, self.muted = v.get("level", self.level), v.get("muted", self.muted) if not self.stays_loud else self.muted
                self.volumes.append((time.monotonic(), self.level, self.muted))
                self.tell(namespace, self.receiver(n), s)
        elif namespace == cast.MULTIZONE:
            devices = [{"deviceId": s.ident, "name": s.name, "volume": {"level": s.level, "muted": s.muted}} for s in self.members()]
            self.tell(namespace, {"type": "MULTIZONE_STATUS", "requestId": n, "status": {"devices": devices}}, s)
        elif namespace == mirror.WEBRTC and kind == "OFFER":
            self.live = Live(self, m["offer"]["supportedStreams"][0])
            self.lives.append(self.live)
            self.tell(namespace, {"type": "ANSWER", "seqNum": m["seqNum"], "result": "ok", "answer": {
                "castMode": "mirroring", "sendIndexes": [0], "ssrcs": [self.live.ssrc + 1], "udpPort": self.live.port}}, s, to)
        elif namespace == cast.MEDIA:
            if kind == "GET_STATUS":
                self.tell(namespace, self.media_message(n), s, to)
            elif kind in ("LOAD", "QUEUE_LOAD"):
                self.end("INTERRUPTED")
                items = m.get("items") or [{"media": m["media"]}]
                self.loads += 1
                self.media = {"mediaSessionId": self.loads, "playerState": "IDLE", "media": items[0]["media"], "currentItemId": 1}
                self.play = p = Play(self, items)
                self.tell(namespace, self.media_message(n), s, to)
                threading.Thread(target=p.run, daemon=True).start()
            elif not self.media or m.get("mediaSessionId") != self.media["mediaSessionId"] or self.media["playerState"] == "IDLE":
                self.tell(namespace, {"type": "INVALID_REQUEST", "requestId": n, "reason": "INVALID_MEDIA_SESSION_ID"}, s, to)
            else:
                if kind == "QUEUE_INSERT":
                    self.play.items += [] if self.deaf_to_inserts else m["items"]
                elif kind == "STOP":
                    time.sleep(self.stop_s)
                    self.end("CANCELLED")
                elif self.play and kind in ("PAUSE", "PLAY"):
                    self.play.paused = kind == "PAUSE"
                    self.media["playerState"] = "PAUSED" if kind == "PAUSE" else "PLAYING"
                elif self.play and kind == "SEEK":
                    self.play.jump = float(m["currentTime"]) // 1.2 * 1.2       # as in an mp3 of two minutes: only to one of its 100 marks
                self.tell(namespace, self.media_message(n), s, to)

    def members(self):
        return [self]

    def end(self, why):
        if self.live:
            self.live.over = True
            self.live = None
        if self.play:
            self.play.over = True
            self.play = None
        if self.media and self.media["playerState"] != "IDLE":
            self.media = {**self.media, "playerState": "IDLE", "idleReason": why}

    def state(self, play, state, why=None):
        if self.play is not play or not self.media:
            return
        self.media = {**self.media, "playerState": state, "currentTime": play.at}
        if why:
            self.media["idleReason"] = why
        self.tell(cast.MEDIA, self.media_message(), None, self.app["transportId"])

    # -- what was heard
    def wav(self, path=None):
        """The heard sound, silences between items included, as 16-bit mono. Returns its length in seconds."""
        out, rate = b"", 24000
        for i, (at, rate, pcm) in enumerate(self.heard):
            out += bytes(max(0, round((at - self.heard[0][0]) * rate) * 2 - len(out))) + pcm
        if path:
            with wave.open(path, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(rate)
                w.writeframes(out)
        return len(out) / 2 / rate


class Group(Standin):
    """Speakers that found each other: the first leads. As the real ones: each says that it runs something, but not what, and between
    two pieces of a queue they need longer than one alone."""
    HOLE = 1.36

    def __init__(self, speakers, port=32207, **more):
        self.speakers = speakers
        super().__init__(speakers[0].host, name="group", ident="f" * 32, port=port, **more)

    def members(self):
        return [s for s in self.speakers if not s.gone]

    def app_changed(self):
        for k, s in enumerate(self.members()):
            s.app = {"appId": "705D30C6" if k else "531A4F84", "displayName": "", "sessionId": f"m{k}-{self.session}" if k else self.app["sessionId"], "statusText": self.app["displayName"],
                     "transportId": f"m{k}" if k else "", "namespaces": []} if self.app else None
            s.tell(cast.RECEIVER, s.receiver())

    def join(self, s, along=True):
        """A speaker finds the team, also while it plays: then it plays along (as a real one did), and what it played itself ends."""
        s.end("INTERRUPTED")
        s.media, s.app = None, None
        self.speakers.append(s)
        if along:
            self.app_changed()
        else:
            s.tell(cast.RECEIVER, s.receiver())

    def leave(self, s):
        """A speaker falls out of the team and is silent; the others go on. The leader: the team is no more, and its door is shut."""
        if s is self.speakers[0]:
            members = self.members()
            self.close()
        else:
            self.speakers.remove(s)
            members = [s]
        for m in members:
            m.app = None
            m.tell(cast.RECEIVER, m.receiver())

    def room(self, name="Home Sound", ident="0123abcd-0000-4000-8000-00000000cafe"):
        return {"id": ident, "name": name, "host": self.host, "port": self.port, "model": "Google Cast Group", "seen": int(time.time())}


class Live:
    """A live sound (Cast streaming): what comes in, taken apart again: frames[n] = (its RTP time, when it came, its sound)."""
    def __init__(self, standin, offer):
        self.s, self.offer, self.ssrc, self.over, self.silent = standin, offer, offer["ssrc"], False, False
        self.frames, self.asked, self.delays, self.report, self.lost = {}, 0, [offer["targetDelay"]], None, 0
        self.aes = mirror.Aes(bytes.fromhex(offer["aesKey"]), bytes.fromhex(offer["aesIvMask"]))
        self.lib = ctypes.CDLL("libopus.so.0")
        self.lib.opus_decoder_create.restype = ctypes.c_void_p
        self.lib.opus_decode.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int32, ctypes.c_char_p, ctypes.c_int, ctypes.c_int]
        self.d = self.lib.opus_decoder_create(mirror.RATE, 1, ctypes.byref(ctypes.c_int()))
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((standin.host, 0))
        self.sock.settimeout(0.05)
        self.port, self.done = self.sock.getsockname()[1], -1
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        out = ctypes.create_string_buffer(2 * mirror.FRAME)
        while not self.over:
            try:
                b, sender = self.sock.recvfrom(2048)
            except TimeoutError:
                continue
            if b[1] == 200:
                self.report = struct.unpack(">IIIII", b[4:24]) + (time.monotonic(),)
                continue
            if self.s.lose and b[1] & 127 == 127:
                self.s.lose, self.lost = self.s.lose - 1, self.lost + 1
                continue
            _, _, _, at, ssrc, flags, short = struct.unpack_from(">BBHIIBB", b)
            assert ssrc == self.ssrc
            i, n = 19, self.done + 1 + ((short - self.done - 1) & 0xff)
            for _ in range(flags & 63):
                kind, value = struct.unpack_from(">HH", b, i)
                i += 4
                if kind >> 10 == 1 and self.delays[-1] != value:
                    self.delays.append(value)
            data = self.aes(n, b[i:])
            if n not in self.frames and self.lib.opus_decode(self.d, data, len(data), out, mirror.FRAME, 0) == mirror.FRAME:
                self.frames[n] = (at, time.monotonic(), out.raw)
            while self.done + 1 in self.frames:
                self.done += 1
            missing = [k for k in range(self.done + 1, max(self.frames, default=0)) if k not in self.frames][:8]
            self.asked += len(missing)
            if not self.silent:
                self.sock.sendto(struct.pack(">BBHII4sBBH", 0x8F, 206, 4 + len(missing), self.ssrc + 1, self.ssrc, b"CAST", self.done & 0xff,
                                             len(missing), self.delays[-1])
                                 + b"".join(struct.pack(">BHB", k & 0xff, 0xffff, 0) for k in missing), sender)
        self.sock.close()

    def sound(self):
        """All that came, in the order of its time, as 16-bit mono at 48000."""
        return b"".join(self.frames[k][2] for k in sorted(self.frames))


class Play:
    """One queue. The real one starts a complete sound 0.05 s after asking for it, and a WAV without an end after 2 s of it."""
    HOLE = 0.08

    def __init__(self, standin, items):
        self.HOLE = getattr(standin, "HOLE", self.HOLE)
        self.jump = None
        self.s, self.items, self.over, self.paused, self.first_heard, self.stalls = standin, items, False, False, None, 0
        self.at = 0.0                                       # how far in the item it is

    def fetch(self, url):
        u = urllib.parse.urlsplit(url)
        c = http.client.HTTPConnection(u.hostname, u.port, timeout=30, source_address=(self.s.host, 0))
        try:
            c.request("GET", u.path, headers={"Range": "bytes=0-"})
            r = c.getresponse()
            self.s.fetched.append((url, r.status))
            return r.read() if r.status in (200, 206) else b""
        except (OSError, http.client.HTTPException) as e:
            self.s.fetched.append((url, repr(e)))
            return b""
        finally:
            c.close()

    def run(self):
        k = 0
        while self.s.deaf and not self.over:
            time.sleep(0.02)
        while k < len(self.items) and not self.over:
            if k:
                time.sleep(self.HOLE - 0.02)
                if self.over:
                    return
            item = self.items[k]
            self.s.media = {x: v for x, v in self.s.media.items() if x != "idleReason"} | {"media": item["media"], "currentItemId": k + 1}
            self.s.state(self, "BUFFERING")
            data = self.fetch(item["media"]["contentId"])
            if self.over:
                return
            if not data:
                return self.s.state(self, "IDLE", "ERROR")
            time.sleep(0.02)
            self.s.kinds.append((item["media"]["contentId"], data[:4]))
            if data[:4] != b"RIFF":                         # not raw: as the real one, it knows many kinds
                data = subprocess.run(["ffmpeg", "-v", "quiet", "-i", "-", "-f", "wav", "-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le", "-bitexact", "-"], input=data,
                                      capture_output=True).stdout
                if len(data) < 100:
                    self.s.state(self, "IDLE", "ERROR")
                    k += 1
                    continue
            rate, channels, pcm = int.from_bytes(data[24:28], "little"), data[22], data[44:]
            assert channels == 1, "the tests' songs are mono"
            self.at = start = float(item.get("startTime") or 0)
            pcm = pcm[int(start * rate) * 2:]
            if not item.get("autoplay", True):
                self.paused = True
            self.s.state(self, "PAUSED" if self.paused else "PLAYING")
            self.first_heard = self.first_heard or time.monotonic()
            at, entry = time.monotonic(), len(self.s.heard)
            self.s.names.append(item["media"]["contentId"])
            self.s.heard.append((at, rate, b""))
            played, last, loud, given = 0.0, at, None, 0
            if self.s.sink:
                loud = subprocess.Popen(["paplay", "--raw", f"--device={self.s.sink}", f"--rate={rate}", "--channels=1", "--format=s16le",
                                         "--latency-msec=30"], stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
            while played < len(pcm) / 2 / rate and not self.over:
                time.sleep(0.005)
                now = time.monotonic()
                played += 0 if self.paused else now - last
                last = now
                at = at if played else now                  # it waits: heard from later on
                if self.jump is not None:                   # heard from there on: an entry of its own
                    self.s.heard[entry] = (at, rate, pcm[:int(played * rate) * 2])
                    pcm, start, self.jump, played, at, entry = pcm[int((self.jump - start) * rate) * 2:], self.jump, None, 0.0, now, len(self.s.heard)
                    self.s.names.append(item["media"]["contentId"])
                    self.s.heard.append((at, rate, b""))
                    self.at = start
                    self.s.state(self, "PLAYING")
                self.at = start + played
                if self.over or not self.s.media:
                    break
                self.s.media["currentTime"] = self.at
                self.s.heard[entry] = (at, rate, pcm[:int(played * rate) * 2])
                if loud and given < len(pcm):
                    more = int((played + 0.05) * rate) * 2
                    loud.stdin.write(pcm[given:more])
                    loud.stdin.flush()
                    given = more
            if loud:
                loud.stdin.close()
                if self.over:
                    loud.terminate()
            k += 1
            if not self.over:
                self.s.state(self, "IDLE", "FINISHED")
