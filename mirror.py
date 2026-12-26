"""Live sound to a speaker with little delay: Cast streaming, as Chrome sends the sound of a tab. The media player of the speaker
(HTTP) wants 2 s in hand before it begins an endless sound; this one plays each piece a fixed time after it was made.

Opus in RTP over UDP, 20 ms a packet, encrypted with a key that goes to the speaker over the TLS connection of cast.py. The speaker
asks for packets it misses (RTCP) and gets them again. The codec and AES are the system's libopus and libcrypto."""
import ctypes, ctypes.util, json, os, secrets, socket, struct, threading, time
import cast

APP = "85CDB22F"                                        # the speaker's own player for this ("Chrome Audio Mirroring")
WEBRTC = "urn:x-cast:com.google.cast.webrtc"
RATE, FRAME = 48000, 960                                # 20 ms
KEEP = 150                                              # frames kept for the speaker to ask for again: 3 s
NTP = 2208988800


class Opus:
    def __init__(self, channels, bitrate):
        self.lib = lib = ctypes.CDLL("libopus.so.0")
        lib.opus_encoder_create.restype = ctypes.c_void_p
        lib.opus_encode.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_int32]
        lib.opus_encoder_ctl.argtypes = [ctypes.c_void_p, ctypes.c_int]
        error = ctypes.c_int()
        self.e = lib.opus_encoder_create(RATE, channels, 2051, ctypes.byref(error))         # RESTRICTED_LOWDELAY: 2.5 ms, not 6.5
        if error.value:
            raise OSError(f"libopus: error {error.value}")
        for request, value in ((4002, bitrate), (4010, 7)):                                 # bit rate, complexity
            lib.opus_encoder_ctl(self.e, request, ctypes.c_int32(value))
        self.out = ctypes.create_string_buffer(1400)

    def __call__(self, pcm):
        n = self.lib.opus_encode(self.e, pcm, FRAME, self.out, len(self.out))
        if n < 0:
            raise OSError(f"libopus: error {n}")
        return self.out.raw[:n]


class Aes:
    """AES-128 in counter mode, a new counter for every frame."""
    def __init__(self, key, mask):
        self.lib = lib = ctypes.CDLL("libcrypto.so.3")
        lib.EVP_CIPHER_CTX_new.restype = lib.EVP_aes_128_ctr.restype = ctypes.c_void_p
        lib.EVP_EncryptInit_ex.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
        lib.EVP_EncryptUpdate.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_int), ctypes.c_char_p, ctypes.c_int]
        self.c, self.key, self.mask = lib.EVP_CIPHER_CTX_new(), key, mask
        self.kind = lib.EVP_aes_128_ctr()

    def __call__(self, frame, data):
        counter = bytes(a ^ b for a, b in zip(bytes(8) + struct.pack(">I", frame) + bytes(4), self.mask))
        out, n = ctypes.create_string_buffer(len(data) + 16), ctypes.c_int()
        if not (self.lib.EVP_EncryptInit_ex(self.c, self.kind, None, self.key, counter)
                and self.lib.EVP_EncryptUpdate(self.c, out, ctypes.byref(n), data, len(data))):
            raise OSError("libcrypto: can't encrypt")
        return out.raw[:n.value]


class Stream:
    """One live sound on one speaker: send() every 20 ms. It is heard delay_ms and about 0.2 s after that."""
    def __init__(self, c, app, delay_ms, channels=1, bitrate=128000):
        self.c, self.app, self.delay_ms, self.channels = c, app, delay_ms, channels
        key, mask = secrets.token_bytes(16), secrets.token_bytes(16)
        self.ssrc = secrets.randbelow(1 << 30) + 1
        self.opus, self.aes = Opus(channels, bitrate), Aes(key, mask)
        c.others.pop(WEBRTC, None)
        c._connect(app["transportId"])
        c._send(app["transportId"], WEBRTC, {"type": "OFFER", "seqNum": 1, "offer": {"castMode": "mirroring", "supportedStreams": [{
            "index": 0, "type": "audio_source", "codecName": "opus", "rtpProfile": "cast", "rtpPayloadType": 127, "ssrc": self.ssrc,
            "targetDelay": delay_ms, "aesKey": key.hex(), "aesIvMask": mask.hex(), "bitRate": bitrate, "channels": channels,
            "timeBase": f"1/{RATE}", "sampleRate": RATE, "receiverRtcpEventLog": False}]}})
        c.wait(lambda: (c.others.get(WEBRTC) or {}).get("type") == "ANSWER", 4, "it did not answer the offer")
        answer = c.others[WEBRTC]
        if answer.get("result") != "ok":
            raise cast.CastError(f"it refused the sound: {json.dumps(answer.get('error') or answer)[:200]}")
        self.answer = answer["answer"]
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.IPPROTO_IP, socket.IP_TOS, 0xB8)                    # voice: first in the Wi-Fi's queue
        self.sock.connect((c.host, int(self.answer["udpPort"])))
        self.sock.settimeout(1)
        self.frame = self.seq = self.sent = self.octets = 0
        self.kept, self.times, self.again, self.resent, self.lock = {}, {}, {}, 0, threading.Lock()
        self.acked, self.last_heard, self.says_ms, self.closed = -1, None, None, False
        self.late, self.tell_delay = [], 0              # when packets came nearly too late; frames that still carry a new delay
        self.t0, self.start, self.reported = time.monotonic(), time.time(), 0.0
        self.rtp0 = secrets.randbelow(1 << 20)
        threading.Thread(target=self.listen, daemon=True).start()

    def stamp(self, at):
        """The RTP time of a moment (monotonic seconds)."""
        return (self.rtp0 + round((at - self.t0) * RATE)) & 0xffffffff

    def out(self, packet):
        try:
            self.sock.send(packet)
        except OSError:
            pass                                        # no network at this moment: heard() tells when it lasts

    def report(self):
        """The sender report: which RTP time is which moment. Without it the speaker can't place the sound."""
        now = time.monotonic()
        wall = self.start + now - self.t0 + NTP         # a clock that never jumps
        self.out(struct.pack(">BBHIIIIII", 0x80, 200, 6, self.ssrc, int(wall) & 0xffffffff, int(wall % 1 * (1 << 32)), self.stamp(now),
                             self.sent & 0xffffffff, self.octets & 0xffffffff))
        self.reported = now

    def send(self, pcm, at):
        """One frame: 20 ms of 16-bit sound, made at the moment `at`."""
        data = self.aes(self.frame, self.opus(pcm))
        with self.lock:
            more = b""
            if self.tell_delay:
                self.tell_delay, more = self.tell_delay - 1, struct.pack(">HH", 1 << 10 | 2, self.delay_ms)
            packet = struct.pack(">BBHIIBBHHB", 0x80, 0x80 | 127, self.seq & 0xffff, self.stamp(at), self.ssrc,
                                 0xC0 | bool(more), self.frame & 0xff, 0, 0, self.frame & 0xff) + more + data
            self.kept[self.frame] = packet
            self.times[self.frame] = at
            self.kept.pop(self.frame - KEEP, None)
            self.times.pop(self.frame - KEEP, None)
            self.seq, self.frame, self.sent, self.octets = self.seq + 1, self.frame + 1, self.sent + 1, self.octets + len(data)
        if time.monotonic() - self.reported > 0.4:
            self.report()
        self.out(packet)

    def whole(self, short):
        """The frame number whose last 8 bits the speaker says."""
        with self.lock:
            last = self.frame - 1
        return last - ((last - short) & 0xff)

    def listen(self):
        while not self.closed:
            try:
                b = self.sock.recv(2048)
            except TimeoutError:
                continue
            except OSError:
                if self.closed:
                    return
                time.sleep(0.1)                         # "connection refused": its port is gone, and heard() grows old
                continue
            i = 0
            while i + 8 <= len(b):
                size = (struct.unpack_from(">H", b, i + 2)[0] + 1) * 4
                self.told(b[i:i + size])
                i += size

    def told(self, b):
        if b[1] == 206 and b[0] & 31 == 15 and b[12:16] == b"CAST" and len(b) >= 20:
            self.last_heard = time.monotonic()
            done, losses, self.says_ms = struct.unpack_from(">BBH", b, 16)
            was, self.acked = self.acked, max(self.acked, self.whole(done))
            for f in range(max(was + 1, self.acked - KEEP), self.acked + 1):
                if self.last_heard - self.times.get(f, self.last_heard) > self.delay_ms / 1000 - 0.03:
                    self.late.append(self.last_heard)
            for k in range(losses):
                if 24 + 4 * k > len(b):
                    break
                self.resend(self.whole(b[20 + 4 * k]))

    def resend(self, frame):
        now = time.monotonic()
        with self.lock:
            packet = self.kept.get(frame)
            if packet is None or now - self.again.get(frame, 0) < 0.02:
                return
            self.again = {f: t for f, t in self.again.items() if t > now - 3} | {frame: now}
            packet = packet[:2] + struct.pack(">H", self.seq & 0xffff) + packet[4:]
            self.seq, self.resent = self.seq + 1, self.resent + 1
        self.out(packet)

    def set_delay(self, ms):
        """From now on, play everything this long after it was made. Said ten times, in case packets get lost."""
        self.delay_ms, self.tell_delay, self.late = ms, 10, []

    def heard(self):
        """Seconds since the speaker last said something about this sound."""
        return time.monotonic() - (self.last_heard or self.t0)

    def close(self):
        self.closed = True
        self.sock.close()
