"""A small Cast (CASTV2) client: what `speaker` needs, standard library only, so that it starts in a tenth of a second.

One TLS connection to port 8009 of the speaker. Messages are JSON in a protobuf envelope (CastMessage), each after a
4-byte length. A thread reads them; request() waits for the answer with its requestId, wait() for a state.
"""
import itertools, json, select, socket, ssl, struct, threading, time

RECEIVER, MEDIA = "urn:x-cast:com.google.cast.receiver", "urn:x-cast:com.google.cast.media"
CONNECTION, HEARTBEAT = "urn:x-cast:com.google.cast.tp.connection", "urn:x-cast:com.google.cast.tp.heartbeat"
MULTIZONE = "urn:x-cast:com.google.cast.multizone"
IN_GROUP = {"705D30C6", "531A4F84"}      # what a speaker says it runs while its group plays: as a member, and as the leader
PLAYER = "CC1AD845"              # Google's plain "Default Media Receiver"
IDLE_APPS = {"E8C28D3C"}         # the backdrop: nothing is playing
MAX_MESSAGE = 1 << 20


class CastError(Exception):
    pass


# ---- the envelope -----------------------------------------------------------------------------------------------------
def varint(n):
    out = bytearray()
    while n > 127:
        out.append(n & 127 | 128)
        n >>= 7
    out.append(n)
    return bytes(out)


def pack(source, destination, namespace, payload):
    body = b"\x08\x00"                                       # protocol_version = CASTV2_1_0
    for field, text in ((2, source), (3, destination), (4, namespace)):
        b = text.encode()
        body += bytes([field << 3 | 2]) + varint(len(b)) + b
    b = json.dumps(payload, separators=(",", ":")).encode()
    body += b"\x28\x00\x32" + varint(len(b)) + b             # payload_type = STRING, payload_utf8
    return struct.pack(">I", len(body)) + body


def unpack(body):
    """(source, destination, namespace, payload or None)"""
    def number(i):
        n = shift = 0
        while True:
            c = body[i]
            i += 1
            n |= (c & 127) << shift
            shift += 7
            if c < 128:
                return n, i
    i, fields = 0, {}
    while i < len(body):
        key, i = number(i)
        if key & 7 == 0:
            fields[key >> 3], i = number(i)
        elif key & 7 == 2:
            n, i = number(i)
            fields[key >> 3] = body[i:i + n]
            i += n
        else:
            raise CastError(f"a message I can't read (wire type {key & 7})")
    text = [fields.get(k, b"").decode("utf-8", "replace") for k in (2, 3, 4)]
    try:
        payload = json.loads(fields[6]) if 6 in fields else None
    except ValueError:
        payload = None
    return (*text, payload if isinstance(payload, dict) else None)


class Wire:
    """Whole messages over TLS. One thread may read while others send: OpenSSL can't do both at once on one connection, so
    each touches it only briefly, under a lock, and waits for the network outside of it."""
    def __init__(self, sock):
        sock.setblocking(False)
        self.sock, self.lock, self.turn, self.data = sock, threading.Lock(), threading.Lock(), bytearray()

    def send(self, message):
        with self.turn:                                     # messages stay whole
            while message:
                try:
                    with self.lock:
                        message = message[self.sock.send(message):]
                except ssl.SSLWantWriteError:
                    select.select([], [self.sock], [], 1)
                except ssl.SSLWantReadError:
                    select.select([self.sock], [], [], 0.05)

    def read(self):
        """The next message, unpacked. EOFError at the end."""
        while True:
            if len(self.data) >= 4:
                (n,) = struct.unpack(">I", self.data[:4])
                if n > MAX_MESSAGE:
                    raise CastError("an oversized message")
                if len(self.data) >= 4 + n:
                    body = bytes(self.data[4:4 + n])
                    del self.data[:4 + n]
                    return unpack(body)
            try:
                with self.lock:
                    b = self.sock.recv(1 << 16)
                if not b:
                    raise EOFError
                self.data += b
            except ssl.SSLWantReadError:
                select.select([self.sock], [], [])
            except ssl.SSLWantWriteError:
                select.select([], [self.sock], [], 1)

    def close(self):
        """Not while another thread is inside OpenSSL: that would go on with the number of the closed socket, which by then may be that of a file just opened,
        and write its last packet into it (it happened: 24 bytes in rooms.json, and all speakers were forgotten). shutdown() wakes the one who reads."""
        got = self.lock.acquire(timeout=1)
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except (OSError, ValueError):
            pass
        finally:
            self.sock.close()
            if got:
                self.lock.release()


# ---- the connection ---------------------------------------------------------------------------------------------------
class Cast:
    def __init__(self, host, port=8009, timeout=3):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname, context.verify_mode = False, ssl.CERT_NONE     # speakers sign their own certificates
        try:
            raw = socket.create_connection((host, port), timeout=timeout)
            raw.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.local = raw.getsockname()[0]
            self.wire = Wire(context.wrap_socket(raw))
        except OSError as e:
            raise CastError(f"does not answer ({e.__class__.__name__})") from e
        self.host, self.ids, self.answers = host, itertools.count(1), {}
        self.changed = threading.Condition()
        self.receiver, self.media, self.lost, self.connected = {}, {}, None, set()
        self.others = {}                                    # the last message of every other kind, by its namespace
        self.heard = time.monotonic()                       # when it last said anything
        threading.Thread(target=self._read, daemon=True).start()
        self._connect("receiver-0")

    def _send(self, destination, namespace, payload):
        try:
            self.wire.send(pack("sender-0", destination, namespace, payload))
        except (OSError, ValueError) as e:
            raise CastError("the connection to it broke") from e

    def _connect(self, destination):
        if destination not in self.connected:
            self.connected.add(destination)
            self._send(destination, CONNECTION, {"type": "CONNECT", "origin": {}})

    def _read(self):
        try:
            while True:
                source, _, namespace, m = self.wire.read()
                self.heard = time.monotonic()
                if m is None:
                    continue
                kind = m.get("type")
                if namespace == HEARTBEAT and kind == "PING":
                    self._send(source, HEARTBEAT, {"type": "PONG"})
                with self.changed:
                    if kind == "RECEIVER_STATUS":
                        self.receiver = m.get("status") or {}
                    elif kind == "MEDIA_STATUS" and m.get("status"):
                        new = m["status"][0]
                        old = self.media if new.get("mediaSessionId") in (None, self.media.get("mediaSessionId")) else {}
                        self.media = {**{k: v for k, v in old.items() if k != "idleReason"}, **new, "at": time.monotonic()}      # why the last one ended is no news of this one
                    elif namespace == CONNECTION and kind == "CLOSE":
                        self.connected.discard(source)
                        if source == "receiver-0":
                            raise CastError("it closed the connection")
                    elif namespace not in (RECEIVER, MEDIA, HEARTBEAT):
                        self.others[namespace] = m
                    if m.get("requestId"):
                        self.answers[m["requestId"]] = m
                    self.changed.notify_all()
        except (OSError, EOFError, ValueError, IndexError, struct.error, CastError) as e:
            with self.changed:
                self.lost = str(e) or e.__class__.__name__
                self.changed.notify_all()

    def request(self, destination, namespace, payload, timeout=5):
        """Send and wait for the answer; timeout 0 sends only."""
        number = next(self.ids)
        self._connect(destination)
        self._send(destination, namespace, {**payload, "requestId": number})
        if not timeout:
            return None
        self.wait(lambda: number in self.answers, timeout, "no answer to " + payload["type"])
        answer = self.answers.pop(number)
        if answer.get("type") in ("LOAD_FAILED", "LAUNCH_ERROR", "INVALID_REQUEST", "INVALID_PLAYER_STATE", "LOAD_CANCELLED"):
            raise CastError(f"{payload['type']}: {answer['type']} {answer.get('reason') or ''}".strip())
        return answer

    def wait(self, true, timeout, why):
        with self.changed:
            self.changed.wait_for(lambda: self.lost or true(), timeout)
            if true():
                return
            raise CastError(f"the connection broke ({self.lost})" if self.lost else why)

    def ping(self):
        """Ask for a sign of life: `heard` tells when it came. By itself an idle speaker says nothing."""
        self._send("receiver-0", HEARTBEAT, {"type": "PING"})

    # -- the speaker
    def status(self):
        self.request("receiver-0", RECEIVER, {"type": "GET_STATUS"})
        return self.receiver

    def app(self):
        """The app that has the speaker, or None when it is idle."""
        for a in self.receiver.get("applications") or []:
            if a.get("appId") not in IDLE_APPS and not a.get("isIdleScreen"):
                return a
        return None

    def volume(self):
        v = self.receiver.get("volume") or {}
        return round(float(v.get("level") or 0), 3), bool(v.get("muted"))

    def set_volume(self, level=None, muted=None, timeout=5):
        v = {k: x for k, x in (("level", level), ("muted", muted)) if x is not None}
        return self.request("receiver-0", RECEIVER, {"type": "SET_VOLUME", "volume": v}, timeout)

    def launch(self, timeout=12, app=PLAYER):
        self.request("receiver-0", RECEIVER, {"type": "LAUNCH", "appId": app}, timeout)
        self.wait(lambda: (self.app() or {}).get("appId") == app and self.app().get("transportId"), timeout,
                  "its player did not start")
        return self.app()

    def members(self, timeout=3):
        """Asked at the door of a group, on its leader: who belongs to it now, by identity: {id: name}."""
        a = self.request("receiver-0", MULTIZONE, {"type": "GET_STATUS"}, timeout)
        return {str(d.get("deviceId")).replace("-", ""): str(d.get("name")) for d in (a.get("status") or {}).get("devices") or []}

    def quit(self, session, timeout=5):
        return self.request("receiver-0", RECEIVER, {"type": "STOP", "sessionId": session}, timeout)

    # -- what plays on it
    def media_status(self, app):
        self.media = {}
        self.request(app["transportId"], MEDIA, {"type": "GET_STATUS"})
        return self.media

    def load(self, app, url, mime, live=False, title=None, timeout=10):
        item = {"contentId": url, "contentType": mime, "streamType": "LIVE" if live else "BUFFERED"}
        if title:
            item["metadata"] = {"metadataType": 0, "title": title}
        self.media = {}
        return self.request(app["transportId"], MEDIA, {"type": "LOAD", "sessionId": app["sessionId"], "media": item,
                                                        "autoplay": True, "currentTime": 0}, timeout)

    def queue(self, app, urls, mime, insert=False, timeout=5, wait=False):
        """Play these one after the other; insert: after those of the queue that is playing; wait: loaded, and then it waits for PLAY."""
        return self.queue_items(app, [{"media": {"contentId": u, "contentType": mime, "streamType": "BUFFERED"}, "autoplay": not wait, "preloadTime": 20}
                                      for u in urls], insert, timeout)

    def queue_items(self, app, items, insert=False, timeout=5):
        if insert:
            return self.request(app["transportId"], MEDIA, {"type": "QUEUE_INSERT", "mediaSessionId": self.media.get("mediaSessionId"),
                                                            "items": items}, timeout)
        self.media = {}
        return self.request(app["transportId"], MEDIA, {"type": "QUEUE_LOAD", "sessionId": app["sessionId"], "items": items,
                                                        "startIndex": 0, "repeatMode": "REPEAT_OFF"}, timeout)

    def control(self, app, kind, timeout=5):
        """PLAY, PAUSE or STOP what is playing."""
        if self.media.get("mediaSessionId") is None:
            self.media_status(app)
        if self.media.get("mediaSessionId") is None:
            raise CastError("nothing is playing")
        return self.request(app["transportId"], MEDIA, {"type": kind, "mediaSessionId": self.media["mediaSessionId"]}, timeout)

    def close(self):
        try:
            self.wire.close()
        except OSError:
            pass
