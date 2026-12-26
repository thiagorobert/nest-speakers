"""`music` with a small collection of tones, stand-in speakers and a sound system of its own: silent, nothing real is touched.
  .venv/bin/python -I tests/test_music.py [Class]      or: tests/run (all, side by side)"""
import http.client, itertools, json, math, os, signal, struct, subprocess, sys, tempfile, threading, time, unittest, wave
HERE = os.path.dirname(os.path.realpath(__file__)); ROOT = os.path.dirname(HERE)
sys.dont_write_bytecode = True; sys.path[:0] = [ROOT, HERE]
import cast, level, library, loudness, rooms, soundbox, standin                                                              # noqa: E402
MUSIC, SPEAKER, COUNT, BIN = os.path.join(ROOT, "music"), os.path.join(ROOT, "speaker"), itertools.count(1), os.path.expanduser("~/.local/bin")
RATE = 24000


def climbing(first, seconds, level=8000):
    """A tone that goes up by 100 Hz every second: it tells where in the song one is."""
    return b"".join(struct.pack("<h", int(level * math.sin(2 * math.pi * (first + 100 * (i // RATE)) * (i % RATE) / RATE))) for i in range(int(seconds * RATE)))


def part(pcm, hz, rate=RATE):
    x = struct.unpack(f"<{len(pcm) // 2}h", pcm)
    a = sum(v * math.sin(i * 2 * math.pi * hz / rate) for i, v in enumerate(x)); b = sum(v * math.cos(i * 2 * math.pi * hz / rate) for i, v in enumerate(x))
    return 2 * math.hypot(a, b) / max(1, len(x))


def pitch(pcm, first=300, last=2900):
    """The loudest of the pitches, in a piece of 0.1 s."""
    return max(range(first, last, 100), key=lambda hz: part(pcm, hz))


SONGS = [("The Tones/First Album/01 - Low.wav", 300, 9, {}), ("The Tones/First Album/02 - Middle.mp3", 1300, 9, {}), ("The Tones/Second Album/01 - High.ogg", 2000, 9, {}),
         ("Old Windows/Old Windows - Glass.wma", 500, 6, {}), ("Tu Pac/Short.wav", 700, 2, {}), ("Tu Pac/Shorter.wav", 900, 2, {})]


def collection(folder):
    """Made once for all tests of this run."""
    for name, hz, seconds, _ in SONGS:
        path = os.path.join(folder, name); os.makedirs(os.path.dirname(path), exist_ok=True)
        with wave.open(folder + "/x.wav", "wb") as w: w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE); w.writeframes(climbing(hz, seconds))
        if name.endswith("wav"): os.rename(folder + "/x.wav", path)
        else: subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", folder + "/x.wav", path], check=True); os.unlink(folder + "/x.wav")


class Later:
    """What a failure tells, made only when there is one: to read the journal is slow, and a test that waits would do nothing else."""
    def __init__(self, make): self.make = make
    def __radd__(self, before): return Later(lambda: str(before) + self.make())
    def __str__(self): return self.make()
    __repr__ = __str__


class Collection(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shared = tempfile.TemporaryDirectory(prefix="music-files-"); cls.addClassCleanup(cls.shared.cleanup); cls.folder = cls.shared.name; collection(cls.folder)


class WithRoom(Collection):
    SOUND, MORE = False, {}

    def setUp(self):
        n = next(COUNT); self.t = tempfile.TemporaryDirectory(prefix="music-test-", ignore_cleanup_errors=True); self.addCleanup(self.t.cleanup); self.tmp = self.t.name
        self.box = None
        if self.SOUND: self.box = soundbox.SoundBox(self.tmp); self.addCleanup(self.box.close)
        else: os.mkdir(self.tmp + "/run", 0o700)
        names = ("Test studio", "Bookcase")
        self.both = [standin.Standin(f"127.{1 + os.getpid() % 250}.{50 + os.getpid() // 250 % 150}.{2 * n + k}", name=names[k], ident=f"{k + 1}{os.getpid():031d}", folder=self.tmp) for k in (0, 1)]
        for s in self.both: self.addCleanup(s.close)
        self.s = self.both[0]
        with open(self.tmp + "/rooms.json", "w") as f: json.dump([s.room() for s in self.both], f)
        with open(self.tmp + "/aliases", "w") as f: f.write("# my words\ndesk = Test studio\nGarage = Not there\n")
        self.unit = f"music-test-{os.getpid()}-{n}"
        base = self.box.env if self.box else {"XDG_RUNTIME_DIR": self.tmp + "/run", "LANG": "C.UTF-8"}
        self.env = {**base, "PATH": f"{BIN}:/usr/bin:/bin", "HOME": self.tmp, "SPEAKER_CACHE": self.tmp + "/rooms.json", "SPEAKER_ALIASES": self.tmp + "/aliases", "SPEAKER_CLOSE": "0", "SPEAKER_SEARCH": "0", "SPEAKER_PROPERTIES": "Nice=15 CPUWeight=20",
                    "SPEAKER_REPLIES": self.tmp + "/replies", "SPEAKER_DEBUG": "1", "MUSIC_FOLDER": self.folder, "MUSIC_INDEX": self.folder + "/.index.json", "MUSIC_UNIT": self.unit, "MUSIC_LUFS": "off",
                    "SPEAKER_UNIT": "all-" + self.unit, "SPEAKER_SINK": "speaker_everything", "SPEAKER_PORT": str(20000 + (os.getpid() * 40 + n * 10) % 30000), **self.MORE}
        self.addCleanup(lambda: self.systemctl("stop", self.unit, self.unit + "-*", "all-" + self.unit))

    def systemctl(self, *words): return subprocess.run(["systemctl", "--user", *words], capture_output=True, text=True).stdout.strip()

    def music(self, *words, code=0):
        r = subprocess.run([MUSIC, *words], env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr + self.log()); return r.stdout.strip()

    def saved_twice(self, *where):
        """The second queue goes to the service that runs, and that one is saved, not the first."""
        lists, playing = self.tmp + "/.config/speaker/lists/now.m3u", lambda: [os.path.basename(line.strip()) for line in open(lists)]
        self.music("play", "low", "then", "middle", *where); self.music("save", "now", *where); self.assertEqual(playing(), ["01 - Low.wav", "02 - Middle.mp3"])
        self.music("play", "glass", "then", "high", "then", "low", *where); self.assertIn("Saved 3 songs", self.music("save", "now", *where))
        self.assertEqual(playing(), ["Old Windows - Glass.wma", "01 - High.ogg", "01 - Low.wav"]); self.assertIn("Glass", self.music("what", *where))

    def log(self): return Later(lambda: "\n" + subprocess.run(["journalctl", "--user", "-u", self.unit + "*", "-o", "cat", "--no-pager"], capture_output=True, text=True).stdout[-1800:])

    def until(self, true, seconds=5, why="waited in vain"):
        t = time.monotonic()
        while not true():
            self.assertLess(time.monotonic() - t, seconds, why + self.log()); time.sleep(0.01)
        return time.monotonic() - t

    def now(self, s=None, seconds=0.1):
        """The last tenth of a second that was heard."""
        s = s or self.s; return s.heard[-1][2][-int(seconds * RATE) * 2:] if s.heard else b""

    def playing(self, s=None): return (s or self.s).media and (s or self.s).media["playerState"]

    def pcm(self, sound, *more):
        p = subprocess.Popen([SPEAKER, "pcm", *more, "studio"], env=self.env, stdin=subprocess.PIPE, stderr=subprocess.PIPE); self.addCleanup(lambda: (p.poll() is None and p.kill(), p.wait(), p.stdin.close(), p.stderr.close()))
        threading.Thread(target=lambda: (p.stdin.write(sound), p.stdin.close()), daemon=True).start(); return p


class InARoom(WithRoom):
    def test_an_artist_album_after_album(self):
        self.s.level = 0.82
        self.assertEqual(self.music("play", "the tones", "in", "the", "studio"), "Playing The Tones, 3 songs, on Test studio.")
        self.assertEqual(self.playing(), "PLAYING"); self.assertEqual(self.s.level, 0.5)                    # the first time not louder than half
        self.until(lambda: len(self.now()) == 4800); self.assertIn(pitch(self.now()), (300, 400))
        self.assertEqual(self.music("what"), "Low by The Tones, on Test studio. 2 more after it.")
        self.assertEqual(self.music("next", "in", "desk"), "Next: Middle by The Tones, on Test studio."); self.until(lambda: len(self.now()) == 4800 and pitch(self.now()) in (1300, 1400))
        self.assertEqual(self.music("next"), "Next: High by The Tones, on Test studio."); self.until(lambda: len(self.now()) == 4800 and pitch(self.now()) in (2000, 2100))
        self.assertEqual(self.music("next"), "That was the last song."); self.assertEqual([k for _, k in self.s.kinds], [b"RIFF", b"ID3\x04", b"OggS"])     # as they are
        self.assertEqual(self.music("stop"), "The music is off on Test studio."); self.until(lambda: self.playing() == "IDLE"); self.assertEqual(self.music("what", code=1), "No music plays.")
        self.until(lambda: self.systemctl("is-active", f"{self.unit}-{self.s.ident}") != "active")
        self.s.level = 0.7; self.music("play", "middle", "in", "studio"); self.assertEqual(self.s.level, 0.7)                  # somebody turned it up: that counts

    def test_songs_follow_each_other_and_it_ends(self):
        self.assertEqual(self.music("play", "tupac in test studio"), "Playing Tu Pac, 2 songs, on Test studio.")
        self.until(lambda: self.systemctl("is-active", f"{self.unit}-{self.s.ident}") != "active", 9)
        self.assertEqual([len(p) for _, _, p in self.s.heard], [2 * RATE * 2] * 2); self.assertLess(self.s.heard[1][0] - self.s.heard[0][0], 2.4); self.assertEqual(self.s.loads, 1)

    def test_pause_and_resume(self):
        self.music("play", "low", "in", "studio"); self.until(lambda: len(self.now()) == 4800); self.assertEqual(self.music("pause"), "Paused on Test studio."); n = len(self.s.heard[-1][2]); time.sleep(0.5)
        self.assertLess(len(self.s.heard[-1][2]) - n, 3000); self.assertEqual(self.music("what"), "Low by The Tones, paused on Test studio.")
        self.assertEqual(self.music("resume"), "Going on with Low by The Tones, on Test studio."); time.sleep(0.3); self.assertGreater(len(self.s.heard[-1][2]) - n, 5000)
        self.music("pause", "desk"); self.assertIn("Going on", self.music("play"))

    def test_what_the_speaker_cannot_play_is_converted(self):
        self.assertEqual(self.music("play", "glass", "in", "studio"), "Playing Glass by Old Windows, on Test studio."); self.until(lambda: len(self.now()) == 4800)
        self.assertIn(pitch(self.now()), (500, 600)); self.assertEqual(self.s.kinds[-1][1], b"fLaC")

    def test_only_this_speaker_gets_only_these_songs(self):
        self.music("play", "low", "in", "studio"); url = self.s.fetched[-1][0]; host, _, rest = url[7:].partition("/"); host, _, port = host.partition(":")
        def get(path, source):
            c = http.client.HTTPConnection(host, int(port), timeout=3, source_address=(source, 0)); c.request("GET", path, headers={"Range": "bytes=0-9"}); r = c.getresponse(); return r.status
        self.assertEqual(get("/" + rest, self.s.host), 206); self.assertEqual(get("/" + rest, self.both[1].host), 404); self.assertEqual(get("/" + rest, "127.0.0.1"), 404)
        base = "/" + rest.rsplit("/", 1)[0]
        for bad in ("/1", "/7", "/-1", "/0/", "/../0", "/%2e%2e/x", "/"): self.assertEqual(get(base + bad, self.s.host), 404, bad)
        self.assertEqual(get("/", self.s.host), 404)

    def test_two_rooms_start_together(self):
        self.assertEqual(self.music("play", "low", "in", "studio", "and", "bookcase"), "Playing Low by The Tones, on Test studio and Bookcase."); self.until(lambda: all(len(self.now(s)) == 4800 for s in self.both))
        a, b = [next(t for t, k, _ in s.log if k == "PLAY") for s in self.both]; print("two rooms: told to play", round(abs(a - b) * 1000, 1), "ms apart"); self.assertLess(abs(a - b), 0.05)
        self.assertEqual(self.music("what", "in", "bookcase"), "Low by The Tones, on Bookcase."); self.music("stop", "in", "bookcase"); self.assertEqual(self.playing(), "PLAYING"); self.assertEqual(self.music("stop"), "The music is off on Test studio.")

    def test_wrong_rooms(self):
        with open(self.tmp + "/rooms.json", "w") as f: json.dump([{**self.s.room(), "id": str(i), "name": n} for i, n in enumerate(("Green studio", "Studio window", "Studio bookcase"))], f)
        self.assertEqual(self.music("play", "low", "in", "studio", code=1), "Which studio: Green studio, Studio window or Studio bookcase?")
        with open(self.tmp + "/say", "w") as f: f.write("# knows SAY_PLAYER\n")
        r = subprocess.run([SPEAKER, "say", "studio", "hello"], env={**self.env, "SPEAKER_SAY": self.tmp + "/say"}, capture_output=True, text=True); self.assertIn("Which studio: Green studio, Studio window or Studio bookcase?", r.stderr); self.assertEqual(self.s.log, [])


class Around(WithRoom):
    """What else happens while music plays in a room."""
    def status(self, word):
        os.makedirs(self.tmp + "/run/dictate", exist_ok=True)
        with open(self.tmp + "/run/dictate/status.x", "w") as f: f.write(word + "\n")
        os.replace(self.tmp + "/run/dictate/status.x", self.tmp + "/run/dictate/status")

    def test_a_dictation_mutes_it_also_when_it_is_killed(self):
        self.music("play", "low", "in", "studio"); self.status("recording"); self.until(lambda: self.s.muted, 1); subprocess.run([SPEAKER, "volume", "studio"], env=self.env, capture_output=True); self.assertTrue(self.s.muted)
        self.status("transcribing"); self.until(lambda: not self.s.muted, 1); time.sleep(0.7); self.status("recording"); self.until(lambda: self.s.muted, 1)
        os.kill(int(self.systemctl("show", "-p", "MainPID", "--value", f"{self.unit}-{self.s.ident}")), signal.SIGKILL); self.until(lambda: not self.s.muted, 5, "it stays muted")

    def test_two_dictations_in_quick_succession(self):
        self.music("play", "low", "in", "studio")
        for gap in (0.05, 0.3):
            self.status("recording"); self.until(lambda: self.s.muted, 1); self.status("transcribing"); time.sleep(gap); self.status("recording"); time.sleep(0.2); n = len(self.s.volumes)
            time.sleep(1.2); self.assertTrue(self.s.muted); self.assertEqual(len(self.s.volumes), n); self.status("idle"); self.until(lambda: not self.s.muted, 1); time.sleep(0.8); self.assertFalse(self.s.muted)

    def test_a_dictation_leaves_a_far_room_alone(self):
        os.makedirs(self.tmp + "/.config/speaker"); open(self.tmp + "/.config/speaker/far", "w").write(f"# far away\n{self.s.ident}   # this one\n")
        self.music("play", "low", "in", "studio"); self.status("recording"); time.sleep(1); self.assertFalse(self.s.muted); self.assertEqual(self.playing(), "PLAYING")

    def test_the_list_that_is_saved_is_what_plays_now(self): self.saved_twice("in", "studio")

    def test_an_update_counts_from_the_next_play_on(self):
        import shutil
        root = os.path.dirname(MUSIC); copy = self.tmp + "/copy"; os.mkdir(copy)
        for f in os.listdir(root):
            if os.path.isfile(root + "/" + f): shutil.copy2(root + "/" + f, copy)
        os.symlink(root + "/.venv", copy + "/.venv")
        def play(what):
            r = subprocess.run([copy + "/music", "play", what, "in", "studio"], env=self.env, capture_output=True, text=True, timeout=60); self.assertEqual(r.returncode, 0, r.stdout + r.stderr + self.log())
            self.assertIn(what, self.music("what").lower()); return self.systemctl("show", "-p", "MainPID", "--value", f"{self.unit}-{self.s.ident}")
        first = play("low"); self.assertEqual(play("middle"), first); os.utime(copy + "/jukebox.py"); second = play("high"); self.assertNotEqual(second, first); self.assertEqual(play("low"), second); self.assertEqual(self.playing(), "PLAYING")

    def test_a_view_from_the_glass_pauses_it(self):
        self.music("play", "low", "in", "studio"); os.makedirs(self.tmp + "/run/glass-live"); open(self.tmp + "/run/glass-live/session.json", "w").close(); self.until(lambda: self.playing() == "PAUSED", 2)
        os.unlink(self.tmp + "/run/glass-live/session.json"); self.until(lambda: self.playing() == "PLAYING", 2)

    def test_somebody_else_takes_the_speaker(self):
        self.music("play", "low", "in", "studio"); self.s.end("INTERRUPTED"); self.s.start_app("CC32E753", "Spotify", {"mediaSessionId": 99, "playerState": "PLAYING", "media": {"contentId": "x"}}); self.s.tell(cast.RECEIVER, self.s.receiver())
        self.until(lambda: self.systemctl("is-active", f"{self.unit}-{self.s.ident}") != "active", 3); self.assertEqual(self.s.media["playerState"], "PLAYING")
        self.assertIn("in use: Spotify", self.music("play", "low", "in", "studio", code=1)); self.assertEqual(self.s.media["playerState"], "PLAYING")

    def test_the_connection_breaks_and_the_music_goes_on(self):
        import socket
        self.music("play", "low", "in", "studio")
        for c in list(self.s.clients):
            try: c.sock.shutdown(socket.SHUT_RDWR)
            except OSError: pass                        # that one is gone already
        time.sleep(1.5); self.assertEqual(self.playing(), "PLAYING"); self.assertEqual(self.s.loads, 1); self.assertIn("Low", self.music("what")); self.music("stop"); self.until(lambda: self.playing() == "IDLE")

    def test_other_commands_do_not_cut_it_off(self):
        self.music("play", "low", "in", "studio"); r = subprocess.run([SPEAKER, "play", "studio", self.folder + "/Tu Pac/Short.wav"], env=self.env, capture_output=True, text=True)
        self.assertEqual((r.returncode, self.s.loads), (3, 1)); self.assertIn("plays music now", r.stderr); self.assertEqual(self.music("play", "short", "in", "studio"), "Playing Short by Tu Pac, on Test studio."); self.assertEqual(self.playing(), "PLAYING")


class VoiceOver(WithRoom):
    """The voice (here a tone of 2500 Hz) while a song plays."""
    def places(self, since):
        """Where in the song one was, for every piece heard since: [(time, seconds into the song by its pitch, voice?)]"""
        out = []
        for at, rate, pcm in list(self.s.heard):
            for i in range(0, len(pcm) - 4799, 4800):
                t = at + i / 2 / rate
                if t >= since: x = pcm[i:i + 4800]; out.append((t, (pitch(x, 300, 1200) - 300) // 100, part(x, 2500) > 1500))
        return out

    def test_the_song_goes_on_under_it_and_after_it(self):
        self.music("play", "low", "in", "studio"); self.until(lambda: len(self.now()) == 4800); began = self.s.heard[0][0]; time.sleep(0.6); t = time.monotonic()
        voice = b"".join(struct.pack("<h", int(6000 * math.sin(2 * math.pi * 2500 * i / RATE))) for i in range(int(2.5 * RATE)))
        p = self.pcm(voice, "--volume", "80"); self.assertEqual(p.wait(12), 0); time.sleep(1); self.assertEqual(self.s.level, 0.5)
        heard = self.places(t); spoken = [h for h in heard if h[2]]; print("the voice was there after", round(spoken[0][0] - t, 2), "s; its last piece to the song alone", round(min(h[0] for h in heard if h[0] > spoken[-1][0] and not h[2]) - spoken[-1][0], 2), "s")
        self.assertAlmostEqual(len(spoken) * 0.1, 2.5, delta=0.25); self.assertLess(spoken[0][0] - t, 1.2)
        for at, second, _ in heard: self.assertAlmostEqual(at - began - 0.5, second, delta=1.1)              # never far from where it would be without the voice
        loud = [part(self.now(), 300 + 100 * k) for k in range(9)]; self.assertGreater(max(loud), 7000)       # and as loud as before
        under = next(pcm for _, _, pcm in self.s.heard if part(pcm[:4800], 2500) > 1500)[4800:9600]; quiet = max(part(under, 300 + 100 * k) for k in range(9)) * 10 ** ((level.db(0.8) - level.db(0.5)) / 20); self.assertTrue(600 < quiet < 1800, quiet)       # as it is heard, at the level of the voice
        self.assertEqual(self.music("what"), "Low by The Tones, on Test studio.")

    def test_a_voice_that_comes_in_pieces(self):
        self.music("play", "low", "in", "studio"); piece = b"".join(struct.pack("<h", int(6000 * math.sin(2 * math.pi * 2500 * i / RATE))) for i in range(int(0.8 * RATE)))
        p = subprocess.Popen([SPEAKER, "pcm", "studio"], env=self.env, stdin=subprocess.PIPE); time.sleep(0.5); self.assertEqual(self.s.loads, 1); t = time.monotonic()      # not a word yet: the song goes on
        for wait in (0.1, 1.4, 0): p.stdin.write(piece + bytes(int(0.29 * RATE) * 2)); p.stdin.flush(); time.sleep(wait)
        p.stdin.close(); self.assertEqual(p.wait(12), 0); time.sleep(0.8); self.assertAlmostEqual(sum(h[2] for h in self.places(t)) * 0.1, 2.4, delta=0.35); self.assertEqual(self.playing(), "PLAYING"); n = self.now(); self.assertGreater(part(n, pitch(n)), 4500)       # a change of pitch may lie in it

    def test_a_speaker_that_takes_its_time_between_the_pieces(self):
        self.addCleanup(setattr, standin.Play, "HOLE", standin.Play.HOLE); standin.Play.HOLE = 0.35         # as the real one now and then
        self.music("play", "low", "in", "studio"); piece = b"".join(struct.pack("<h", int(6000 * math.sin(2 * math.pi * 2500 * i / RATE))) for i in range(int(1.2 * RATE))) + bytes(int(0.29 * RATE) * 2); t = time.monotonic()
        p = subprocess.Popen([SPEAKER, "pcm", "studio"], env=self.env, stdin=subprocess.PIPE); p.stdin.write(piece); p.stdin.flush(); time.sleep(0.6); p.stdin.write(piece); p.stdin.close()
        self.assertEqual(p.wait(12), 0); time.sleep(0.6); self.assertAlmostEqual(sum(h[2] for h in self.places(t)) * 0.1, 2.4, delta=0.35); self.assertEqual(self.s.loads, 2, self.log()); self.assertEqual(self.playing(), "PLAYING")

    def test_a_look_whether_music_plays_does_not_cut_it_off(self):
        self.music("play", "low", "in", "studio"); p = self.pcm(climbing(2500, 1.5)); self.until(lambda: any("/v1/" in url for url, _ in self.s.fetched))
        for _ in range(4): subprocess.run([SPEAKER, "status", "studio"], env=self.env, capture_output=True); self.music("what")
        self.assertEqual(p.wait(10), 0)

    def test_stopped_in_the_middle(self):
        self.music("play", "low", "in", "studio"); self.until(lambda: len(self.now()) == 4800); began = self.s.heard[0][0]; voice = b"".join(struct.pack("<h", int(6000 * math.sin(2 * math.pi * 2500 * i / RATE))) for i in range(6 * RATE)); p = self.pcm(voice)
        self.until(lambda: len(self.now()) == 4800 and part(self.now(), 2500) > 1500); time.sleep(0.7); t = time.monotonic(); p.send_signal(signal.SIGTERM); p.wait(3)
        time.sleep(1.2); after = self.places(t); alone = [h for h in after if not h[2]]; print("voice stopped: the song alone again after", round(alone[0][0] - t, 2), "s"); self.assertLess(alone[0][0] - t, 0.7); self.assertFalse(any(h[2] for h in after if h[0] > alone[0][0]))
        self.assertAlmostEqual(alone[-1][0] - began - 0.5, alone[-1][1], delta=1.1); n = self.now(); self.assertGreater(max(part(n, hz) for hz in range(300, 1200, 100)), 4500)

    def test_paused_stays_paused(self):
        self.music("play", "low", "in", "studio"); self.music("pause"); p = self.pcm(climbing(2500, 0.8)); self.assertEqual(p.wait(9), 0); time.sleep(0.5); self.assertEqual(self.playing(), "PAUSED"); self.assertEqual(self.music("resume"), "Going on with Low by The Tones, on Test studio.")

    def test_muted_it_is_read_on_this_computer(self):
        self.music("play", "low", "in", "studio"); self.s.muted = True; self.s.tell(cast.RECEIVER, self.s.receiver()); time.sleep(0.2); p = self.pcm(climbing(2500, 0.3)); self.assertEqual(p.wait(9), 3); self.assertEqual(self.playing(), "PLAYING"); self.assertEqual(self.s.loads, 1)


class OnThisComputer(WithRoom):
    SOUND = True

    def setUp(self):
        super().setUp(); self.heard, self.stop = bytearray(), False
        self.rec = subprocess.Popen(["parecord", "--raw", "--device=headphones.monitor", f"--rate={RATE}", "--channels=1", "--format=s16le", "--latency-msec=20"], env={**self.env}, stdout=subprocess.PIPE)
        def read():
            while b := self.rec.stdout.read1(4096): self.heard += b
        threading.Thread(target=read, daemon=True).start(); self.addCleanup(lambda: (self.rec.kill(), self.rec.wait()))

    def last(self): return bytes(self.heard[-4800:])

    def loud(self, hz=(300, 1200)): return max(part(self.last(), f) for f in range(*hz, 100))

    def test_the_list_that_is_saved_is_what_plays_now(self): self.saved_twice()

    def test_play_next_pause_stop(self):
        self.assertEqual(self.music("play", "first album"), "Playing First Album, 2 songs, on this computer."); level = 8000 * 0.45 ** 3 * 0.707;       # one channel on two
        self.until(lambda: self.loud() > level * 0.8); self.assertLess(self.loud(), level * 1.2)
        self.assertEqual(self.music("what"), "Low by The Tones, on this computer. 1 more after it."); self.assertEqual(self.music("pause"), "Paused on this computer."); self.until(lambda: self.loud() < 5, 2); time.sleep(0.4)
        self.assertEqual(self.music("resume"), "Going on with Low by The Tones, on this computer."); self.until(lambda: self.loud() > level * 0.8, 2)
        self.assertEqual(self.music("next"), "Next: Middle by The Tones, on this computer."); self.until(lambda: self.loud((1300, 2200)) > level * 0.8, 2); self.assertEqual(self.music("stop"), "The music is off on this computer."); self.until(lambda: self.loud((300, 2200)) < 5, 2)
        self.assertEqual(self.s.log, [])

    def test_the_voice_turns_it_down(self):
        self.music("play", "low"); level = 8000 * 0.45 ** 3 * 0.707;       # one channel on two
        self.until(lambda: self.loud() > level * 0.8)
        p = subprocess.Popen(["paplay", "--raw", f"--rate={RATE}", "--channels=1", "--format=s16le"], env=self.env, stdin=subprocess.PIPE, start_new_session=True)
        with open(self.box.run_dir + "/say.pid", "w") as f: f.write(str(p.pid))
        p.stdin.write(b"".join(struct.pack("<h", int(6000 * math.sin(2 * math.pi * 2500 * i / RATE))) for i in range(2 * RATE))); p.stdin.close()
        self.until(lambda: self.loud() < level * 0.2, 2); self.assertGreater(part(self.last(), 2500), 3500); p.wait(); os.unlink(self.box.run_dir + "/say.pid"); self.until(lambda: self.loud() > level * 0.8, 3)

    def test_songs_are_equally_loud_here_too(self):
        folder = self.tmp + "/uneven"; uneven(folder); self.env.update(MUSIC_FOLDER=folder, MUSIC_INDEX=folder + "/.index.json", MUSIC_LUFS="-14"); self.music("measure"); level = EVEN * 0.45 ** 3 * 0.707
        self.music("play", "shout", "then", "whisper"); self.until(lambda: self.loud((300, 900)) > level * 0.8); time.sleep(1.2); a = lufs(bytes(self.heard[-48000:]))
        self.music("next"); self.until(lambda: self.loud((1300, 1900)) > level * 0.5); time.sleep(1.2); b = lufs(bytes(self.heard[-48000:])); print("a loud and a quiet song on this computer:", round(a - b, 1), "LU apart"); self.assertLess(abs(a - b), 1.5)

    def test_with_all_the_sound_on_a_speaker_it_goes_there(self):
        r = subprocess.run([SPEAKER, "everything", "studio"], env={**self.env, "SPEAKER_SAY": "/bin/true"}, capture_output=True, text=True); self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.music("play", "low", "in", "studio"), "Playing Low by The Tones, on Test studio."); live = self.s.lives[-1]; self.until(lambda: max(part(live.sound()[-9600:], f, 48000) for f in range(300, 1200, 100)) > 300)
        subprocess.run([SPEAKER, "everything", "off"], env=self.env, capture_output=True); self.until(lambda: self.loud() > 300, 3)


EVEN = 6300                                              # a tone of 300 to 900 Hz that is as loud as TARGET has about this level
UNEVEN = [("Uneven/01 - Shout.mp3", 300, 26000, 0), ("Uneven/02 - Whisper.mp3", 1300, 1500, 0), ("Uneven/03 - Murmur.ogg", 2000, 1800, 0), ("Uneven/04 - Roar.wma", 500, 26000, 0), ("Uneven/05 - Bang.mp3", 900, 1500, 13000)]


def uneven(folder):
    """Songs that are 25 dB apart; the last is quiet but for one bang."""
    for name, hz, loud, bang in UNEVEN:
        path = os.path.join(folder, name); os.makedirs(os.path.dirname(path), exist_ok=True); x = climbing(hz, 12 if hz == 300 else 7, loud); n = 6 * RATE * 2
        if bang: x = x[:n] + climbing(hz, 0.05, bang) + x[n + 2400:]
        with wave.open(folder + "/x.wav", "wb") as w: w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE); w.writeframes(x)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", folder + "/x.wav", path], check=True); os.unlink(folder + "/x.wav")


def tone_level(pcm):
    """Of a tone, also when its pitch changes in this piece."""
    x = struct.unpack(f"<{len(pcm) // 2}h", pcm); return math.sqrt(2 * sum(v * v for v in x) / len(x))


def lufs(pcm):
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-f", "s16le", "-ar", str(RATE), "-ac", "1", "-i", "-", "-af", "ebur128=framelog=quiet:dualmono=true", "-f", "null", "-"], input=pcm, capture_output=True).stderr.decode()
    return float(r[r.rindex("I:") + 2:].split()[0])


class EquallyLoud(VoiceOver):
    """loudness.py: songs of 25 dB apart are heard equally loud, and what has not been measured plays at once."""
    MORE = {"MUSIC_LUFS": "-14"}

    def setUp(self): super().setUp(); self.folder = self.tmp + "/uneven"; uneven(self.folder); self.env.update(MUSIC_FOLDER=self.folder, MUSIC_INDEX=self.folder + "/.index.json"); self.measured = self.folder + "/loudness.jsonl"

    def heard_at(self, hz):
        """(the level of the tone, the loudness in LUFS) of a second of this song."""
        self.until(lambda: len(self.now(seconds=1)) == 48000 and pitch(self.now()) in range(hz, hz + 300, 100)); n = self.now(seconds=1); return tone_level(n[-4800:]), lufs(n)

    def tone(self, seconds): return b"".join(struct.pack("<h", int(6000 * math.sin(2 * math.pi * 2500 * i / RATE))) for i in range(int(seconds * RATE)))

    def test_all_measured(self):
        self.assertIn("5 songs measured.", self.music("measure")); self.assertEqual(self.music("measure"), "0 songs measured."); self.music("play", "uneven", "in", "studio"); all_ = []
        for name, hz, *_ in UNEVEN: all_.append(self.heard_at(hz)); name == UNEVEN[-1][0] or self.music("next")
        print("26000, 1500, 1800, 26000 and (with a bang) 1500 are heard at", [round(b, 1) for _, b in all_], "LUFS")
        for _, b in all_[:4]: self.assertAlmostEqual(b, -14, delta=1.5)
        self.assertTrue(2000 < all_[4][0] < 1500 * 32768 / 13000, all_[4])                                              # only so far that the bang is not clipped
        kinds = {url.rsplit("/", 1)[1]: k for url, k in self.s.kinds}; self.assertEqual([kinds[str(k)] for k in range(5)], [b"ID3\x04", b"ID3\x04", b"fLaC", b"fLaC", b"ID3\x04"])

    def test_not_measured_it_plays_at_once_and_does_not_change_after_a_voice(self):
        self.music("play", "shout", "then", "whisper", "in", "studio"); self.assertGreater(self.heard_at(300)[0], 24000)
        self.until(lambda: os.path.exists(self.measured) and len(open(self.measured).readlines()) == 2); self.assertEqual(self.pcm(self.tone(0.8)).wait(12), 0); time.sleep(0.5); self.assertGreater(tone_level(self.now()), 24000)
        self.music("next"); self.assertAlmostEqual(self.heard_at(1300)[1], -14, delta=1.5)                          # measured meanwhile

    def test_a_voice_over_a_song_that_is_turned_down(self):
        self.music("measure"); self.music("play", "shout", "in", "studio"); self.heard_at(300); began = self.s.heard[0][0]; t = time.monotonic(); self.assertEqual(self.pcm(self.tone(1.6)).wait(12), 0); time.sleep(0.7)
        for at, second, _ in self.places(t):
            if at - began < 8: self.assertAlmostEqual(at - began - 0.5, second, delta=1.1)                              # it keeps its place
        under = next(pcm for _, _, pcm in self.s.heard if part(pcm[:4800], 2500) > 1500)[4800:9600]; quiet = sum(part(under, 300 + 100 * k) for k in range(7)); print("under the voice", round(quiet)); self.assertTrue(EVEN * 0.15 * 0.8 < quiet < EVEN * 0.15 * 1.5, quiet)
        self.assertTrue(EVEN * 0.8 < tone_level(self.now()) < EVEN * 1.2, tone_level(self.now()))


for name in [n for n in dir(VoiceOver) if n.startswith("test_")]: setattr(EquallyLoud, name, None)                     # those are done


class Turned(unittest.TestCase):
    """The frames of an mp3 turned up or down: nothing else changes in the file, and the sound is the same, only louder or quieter."""
    def test_all_kinds(self):
        with tempfile.TemporaryDirectory() as t:
            with wave.open(t + "/x.wav", "wb") as w: w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE); w.writeframes(climbing(300, 4, 6000))
            def level_of(data): return [float(line.rsplit(b" ", 1)[1]) for line in subprocess.run(["ffmpeg", "-hide_banner", "-f", "mp3", "-i", "-", "-af", "astats=measure_perchannel=none", "-f", "null", "-"], input=data, capture_output=True).stderr.splitlines() if b"RMS level dB" in line or b"Number of samples" in line]
            for kind in ("-ar 44100 -ac 2 -b:a 128k", "-ar 44100 -ac 2 -q:a 4", "-ar 48000 -ac 1 -b:a 320k", "-ar 32000 -ac 2 -joint_stereo 0", "-ar 22050 -ac 1", "-ar 24000 -ac 2 -q:a 2", "-ar 11025 -ac 1", "-ar 8000 -ac 2"):
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", t + "/x.wav", *kind.split(), "-metadata", "title=\u00ff\u00fb", t + "/x.mp3"], check=True); data = open(t + "/x.mp3", "rb").read(); was = level_of(data)
                for by in (-5, 4):
                    out = bytearray(data); share = loudness.turn(out, by); now = level_of(out); self.assertEqual(len(out), len(data)); self.assertGreater(share, 0.99, kind); self.assertAlmostEqual(now[0] - was[0], by * loudness.STEP, delta=0.1, msg=kind); self.assertEqual(now[1:], was[1:])
                    loudness.turn(out, -by); self.assertEqual(out, data, kind)

    def test_what_is_no_mp3(self):
        for data in (b"", b"\xff", b"ID3", bytes(5000), os.urandom(20000), b"\xff\xfb\x90\x00" * 300): out = bytearray(data); share = loudness.turn(out, 3); self.assertEqual(len(out), len(data)); self.assertLess(share, 0.9)

    def test_the_checksum(self): self.assertEqual(loudness.checksum(b"123456789"), 0xaee7)                              # CRC-16 as in the standard

    def test_how_far(self):
        for it, by in ((None, 0), ((None, None, None), 0), ((-9.0, 0.5, False), -5.0), ((-9.0, 21.0, False), -5.0), ((-23.0, -12.0, False), 9.0), ((-23.0, -4.0, False), 3.0), ((-14.0, 1.0, True), 0), ((-20.0, 0.4, False), 0), ((-50.0, -40.0, False), 15.0)):
            mp3 = loudness.gain(it, True); self.assertAlmostEqual(loudness.gain(it), by, msg=it); self.assertLessEqual(abs(mp3 - by), loudness.STEP, it)
            if mp3 > 0: self.assertLessEqual(it[1] + mp3, loudness.PEAK + 1e-9)                                         # what goes up is not clipped; for its peak alone nothing goes down
            self.assertFalse(by == 0 and mp3 < 0, it)


class Rooms(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory(); self.addCleanup(self.t.cleanup); self.was = {k: getattr(rooms, k) for k in ("CACHE", "ALIASES", "search")}; self.addCleanup(lambda: [setattr(rooms, k, v) for k, v in self.was.items()])
        rooms.CACHE, rooms.ALIASES, rooms.search = self.t.name + "/rooms.json", self.t.name + "/rooms", lambda *a: []
        rooms.save([{"id": str(i), "name": n, "host": "127.0.0.9", "port": 8009} for i, n in enumerate(("Green studio", "Studio window", "Studio bookcase", "Studio tall shelf"))])
        with open(rooms.ALIASES, "w") as f: f.write("# mine\ndesk = Green studio\nPiano=window   # for now\nattic = Attic\nstudio window = Green studio\n")

    def test_words_for_rooms(self):
        for asked, name in {"desk": "Green studio", "the desk": "Green studio", "Piano": "Studio window", "bookcase": "Studio bookcase", "book case": "Studio bookcase", "shelf": "Studio tall shelf", "the tall shelf": "Studio tall shelf", "green": "Green studio", "Studio window": "Studio window"}.items(): self.assertEqual(rooms.find(asked)["name"], name, asked)

    def test_wrong_words(self):
        for asked, words in {"studio": "Which studio: Green studio, Studio window, Studio bookcase or Studio tall shelf?", "kitchen": "There is no speaker called kitchen.", "attic": "attic stands for Attic, and there is no speaker of that name.", "": "Which room? There is"}.items():
            with self.assertRaises(rooms.NoRoom) as e: rooms.find(asked)
            self.assertIn(words, str(e.exception))
        with open(rooms.ALIASES, "a") as f: f.write("studio = Green studio\n")
        self.assertEqual(rooms.find("studio")["name"], "Green studio")          # one's own word settles it

    def test_a_group_of_speakers_is_looked_up_on_the_network(self):
        group = {"id": "g", "name": "Everywhere", "host": "127.0.0.9", "port": 32001, "model": rooms.GROUP}; rooms.search = lambda *a: [group]
        self.assertTrue(rooms.is_it(group)); self.assertFalse(rooms.is_it({**group, "port": 32002})); rooms.search = lambda *a: []; self.assertIsNone(rooms.is_it(group))


class Library(Collection):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory(); self.addCleanup(self.t.cleanup); self.root = self.t.name + "/music"; os.symlink(self.folder, self.t.name + "/x")
        subprocess.run(["cp", "-r", self.folder, self.root], check=True); self.was = library.ROOT, library.CACHE; library.ROOT, library.CACHE = os.path.realpath(self.root), self.t.name + "/index.json"
        self.addCleanup(lambda: (setattr(library, "ROOT", self.was[0]), setattr(library, "CACHE", self.was[1])))

    def put(self, name, like="Tu Pac/Short.wav"):
        path = os.path.join(os.fsencode(self.root), name); os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(os.path.join(self.root, like), "rb") as f, open(path, "wb") as g: g.write(f.read())

    def test_names_of_every_kind(self):
        self.put(b"Legi\xe3o Urbana/Tempo Perdido.wav"); self.put("Cássia Eller/Malandragem.wav".encode()); self.put(b"Chimarruts/Chimarruts - Iemanja.wav (invalid Unicode)"); self.put(b"Tu Pac/._Short.wav"); self.put(b"Tu Pac/.Hidden.wav.x7Tq2")
        with open(self.root + "/Tu Pac/broken.mp3", "wb") as f: f.write(b"no music at all" * 99)
        songs = library.songs(); self.assertEqual(len(songs), len(SONGS) + 3); find = lambda w: library.choose(w, songs)
        self.assertEqual((find("legiao urbana").name, find("legion urbana").name, find("kasia eller").name, find("iemanja").songs[0].artist), ("Legião Urbana", "Legião Urbana", "Cássia Eller", "Chimarruts"))
        json.dumps([find("legiao urbana").songs[0].path]); self.assertTrue(os.path.exists(os.path.join(library.ROOT, find("legiao urbana").songs[0].path)))

    def test_only_what_is_new_is_looked_into(self):
        looked, real = [], library.look_into; library.look_into = lambda p: looked.append(p) or real(p); self.addCleanup(lambda: setattr(library, "look_into", real))
        library.songs(); self.assertEqual(len(looked), len(SONGS)); looked.clear(); library.songs(); self.assertEqual(looked, []); self.put(b"New/New.wav"); os.unlink(self.root + "/Tu Pac/Short.wav")
        songs = library.songs(); self.assertEqual(looked, ["New/New.wav"]); self.assertEqual(len(songs), len(SONGS)); self.assertNotIn("Short", [s.title for s in songs])

    def test_misheard(self):
        make = lambda artist, album="", title="Something Else Entirely": library.Song(f"{artist}/{album or 'Songs'}/{title}.mp3", {"codec": "mp3", "seconds": 200, "artist": artist, "by": "", "album": album, "title": title, "track": 1, "disc": 0})
        songs = [make(*x) for x in (("A Tribe Called Quest", "Midnight Marauders", "Award Tour"), ("Jota Quest",), ("Tu Pac",), ("50 Cent",), ("Blink 182", "Enema of the State"), ("The Beatles", "Abbey Road", "Come Together"), ("Gorillaz",), ("Gorrilaz",), ("Radiohead", "Pablo Honey", "Creep"),
                 ("Pink",), ("Pink Floyd", "The Wall"), ("Bonobo", "Black Sands"), ("Zeca Pagodinho",), ("AC DC", "Back in Black", "Back in Black"), ("Dr. Dre",), ("Outkast",), ("Kiss",), ("Bone",), ("Snoop Dogg",))]
        for asked, name in {"Trico quest": "A Tribe Called Quest", "tribe called quest": "A Tribe Called Quest", "tupac": "Tu Pac", "two pack": "Tu Pac", "2pac": "Tu Pac", "fifty cent": "50 Cent", "blink one eighty two": "Blink 182", "the beetles": "The Beatles",
                            "some beatles": "The Beatles", "gorillas": "Gorillaz", "creep": "Creep by Radiohead", "the song creep by radio head": "Creep by Radiohead", "pink": "Pink", "pink floyd": "Pink Floyd", "the album black sands": "Black Sands", "black sands by bonobo": "Black Sands", "seca pagodinho": "Zeca Pagodinho",
                            "outcast": "Outkast", "snoop dog": "Snoop Dogg", "jota quest": "Jota Quest"}.items(): self.assertEqual(library.choose(asked, songs).name, name, asked)
        self.assertEqual(len(library.choose("gorillaz", songs).songs), 1)       # the same title by the same artist, written in two ways
        more = [make("2Pac", "All Eyez on Me", f"Track {k} of many") for k in range(5)] + [make("2Pac", "All Eyes on Me"), make("Charlie Brown Jr", "Acustico"), make("Racionais MC\u00b4s"), make("Racionais Mc`s"), make("Bob Marley", "Greatest Hits"), make("Queen", "Greatest Hits")]
        self.assertEqual([(library.plain(c.name), len(c.songs), c.others) for c in (library.choose(w, more) for w in ("all eyes on me", "charlie brown junior", "racionais emicis"))], [("all eyez on me", 6, []), ("charlie brown junior", 1, []), ("racionais mcs", 1, [])]); self.assertEqual(len(library.choose("greatest hits", more).songs), 1)
        for asked in ("taylor swift", "ed sheeran", "vivaldi four seasons", "xqzw", "simon and garfunkel"): self.assertEqual(library.choose(asked, songs).songs, [], asked)
        self.assertEqual(library.choose("everything", songs).kind, "all")

    def test_numbers(self):
        self.assertEqual([library.digits(x) for x in ("fifty cent", "blink one eighty two", "twenty one", "nineteen eighty four", "one", "seven nation")], ["50 cent", "blink 182", "21", "1984", "1", "7 nation"])


if __name__ == "__main__":
    unittest.main(warnings="ignore")
