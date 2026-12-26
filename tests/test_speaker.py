"""speaker against a stand-in receiver on this computer: silent, and no real speaker is touched.
  .venv/bin/python -I tests/test_speaker.py [Class]      or: tests/run (all, side by side)"""
import http.client, itertools, json, os, signal, struct, subprocess, sys, tempfile, threading, time, unittest

HERE = os.path.dirname(os.path.realpath(__file__))
ROOT = os.path.dirname(HERE)
sys.dont_write_bytecode = True
sys.path.insert(0, ROOT)
import cast, rooms, standin, stream                                                                          # noqa: E402

SPEAKER, RATE = os.path.join(ROOT, "speaker"), 24000
COUNT = itertools.count(1)


def tone(seconds, k=1):
    """A sound that can be told from any other k, without a silence in it."""
    return b"".join(struct.pack("<h", 1000 * k + i % 97 + 1) for i in range(int(seconds * RATE)))


def silence(seconds):
    return bytes(int(seconds * RATE) * 2)


class WithStandin(unittest.TestCase):
    OPTIONS = {}

    def setUp(self):
        self.box = tempfile.TemporaryDirectory(prefix="speaker-test-")
        self.addCleanup(self.box.cleanup)
        self.tmp, n = self.box.name, next(COUNT)
        host = f"127.{1 + os.getpid() % 250}.{1 + os.getpid() // 250 % 250}.{n}"
        self.s = standin.Standin(host, folder=self.tmp, **self.OPTIONS)
        self.addCleanup(self.s.close)
        self.port = 20000 + (os.getpid() * 40 + n * 10) % 30000
        for d in ("run", "bin", "home"):
            os.mkdir(os.path.join(self.tmp, d), 0o700)
        with open(self.tmp + "/bin/paplay", "w") as f:
            f.write(f'#!/bin/sh\necho "$@" > {self.tmp}/paplay.args\nexec cat > {self.tmp}/paplay.raw\n')
        os.chmod(self.tmp + "/bin/paplay", 0o755)
        self.cache(self.s.room())
        self.env = {"PATH": self.tmp + "/bin:/usr/bin:/bin", "HOME": self.tmp + "/home", "XDG_RUNTIME_DIR": self.tmp + "/run",
                    "SPEAKER_CACHE": self.tmp + "/rooms.json", "SPEAKER_PORT": str(self.port), "LANG": "C.UTF-8",
                    "SPEAKER_REPLIES": self.tmp + "/replies", "SPEAKER_CLOSE": "0", "SPEAKER_SEARCH": "0", "SPEAKER_PROPERTIES": "Nice=15 CPUWeight=20"}

    def cache(self, *found):
        with open(self.tmp + "/rooms.json", "w") as f:
            json.dump(found, f)

    def start(self, *args):
        p = subprocess.Popen([SPEAKER, *args], env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(lambda: (p.poll() is None and p.kill(), p.wait(), [f.close() for f in (p.stdin, p.stdout, p.stderr)]))
        return p

    def run_(self, *args, sound=b""):
        r = subprocess.run([SPEAKER, *args], env=self.env, input=sound, capture_output=True, timeout=40)
        r.out, r.err = r.stdout.decode(), r.stderr.decode()
        return r

    def heard(self):
        return b"".join(pcm for _, _, pcm in self.s.heard)

    def asked(self, *kinds):
        return [k for _, k, _ in self.s.log if k in kinds]

    def until(self, true, seconds=5):
        end = time.monotonic() + seconds
        while not true():
            self.assertLess(time.monotonic(), end, "waited in vain")
            time.sleep(0.005)

    def left_behind(self):
        """Files in the runtime folder, by name, and whether the web server still answers."""
        try:
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=1)
            c.request("GET", "/")
            web = c.getresponse().status
        except OSError:
            web = None
        return web, [f for _, _, files in os.walk(self.tmp + "/run") for f in files]


class Speaking(WithStandin):
    def test_everything_is_heard_in_order_and_the_volume_is_put_back(self):
        sound = tone(0.5, 1) + silence(0.29) + tone(0.6, 2) + silence(0.29) + tone(0.4, 3)
        r = self.run_("pcm", "studio", "--volume", "30", sound=sound)
        self.assertEqual(r.returncode, 0, r.err)
        self.assertEqual(self.heard(), sound)                       # all of it was ready: one piece
        self.assertEqual([v for _, v, _ in self.s.volumes], [0.3, 0.5])
        self.assertGreater(self.s.volumes[-1][0], self.s.heard[-1][0] + len(self.s.heard[-1][2]) / 48000)
        self.assertEqual(self.asked("STOP"), [])                    # the player stays loaded: the next sentence starts at once

    def test_pieces_that_come_late_lose_nothing(self):
        p = self.start("pcm", "studio")
        parts = [tone(0.5, 1) + silence(0.29), tone(0.7, 2) + silence(0.29), tone(0.3, 3)]
        for i, b in enumerate(parts):
            p.stdin.write(b)
            p.stdin.flush()
            time.sleep((0.3, 1.6, 0)[i])
        p.stdin.close()
        self.assertEqual(p.wait(15), 0, p.stderr.read())
        self.assertEqual(self.heard().replace(b"\0\0", b""), b"".join(parts).replace(b"\0\0", b""))
        self.assertEqual(len(self.s.heard), 3)
        a, b = self.s.heard[:2]                                     # the speaker's own hole is taken off the pause
        self.assertAlmostEqual(b[0] - a[0], 0.79, delta=0.06)

    def test_the_first_words_do_not_wait_for_the_rest(self):
        p = self.start("pcm", "studio")
        t = time.monotonic()
        p.stdin.write(tone(0.4) + silence(0.29))
        p.stdin.flush()
        self.until(lambda: self.s.heard)
        self.assertLess(self.s.heard[0][0] - t, 0.6)
        p.stdin.close()
        self.assertEqual(p.wait(10), 0)

    def test_the_queue_running_dry_starts_a_new_one(self):
        self.s.deaf_to_inserts = True
        p = self.start("pcm", "studio")
        p.stdin.write(tone(0.3, 1) + silence(0.29))
        p.stdin.flush()
        time.sleep(0.8)
        p.stdin.write(tone(0.3, 2))
        p.stdin.close()
        self.assertEqual(p.wait(15), 0, p.stderr.read())
        self.assertEqual(self.heard().replace(b"\0\0", b""), tone(0.3, 1) + tone(0.3, 2))

    def test_no_sound_at_all_is_3(self):
        self.assertEqual(self.run_("pcm", "studio").returncode, 3)

    def test_nothing_is_left_lying_around_and_nobody_else_can_listen(self):
        p = self.start("pcm", "studio", "--volume", "30")
        p.stdin.write(tone(1.5))
        p.stdin.close()
        self.until(lambda: self.s.heard)
        url = self.s.fetched[0][0]
        self.assertNotIn(b"studio", url.encode())
        for path in ("/", "/" + "x" * 32 + "/0", url.split("/", 3)[3] and "/" + url.split("/", 3)[3]):
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=2)
            c.request("GET", path)                                  # from another address than the speaker's
            a = c.getresponse()
            self.assertEqual((a.status, a.read()), (404, b""), path)
        self.assertEqual(p.wait(10), 0, p.stderr.read())
        web, files = self.left_behind()
        self.assertIsNone(web)
        self.assertEqual(sorted(files), [f"last-{self.s.ident}.json", f"use-{self.s.ident}.json"])      # only the dead address, to know our own sound again
        with open(f"{self.tmp}/run/speaker/{sorted(files)[0]}") as f:
            self.assertEqual(list(json.load(f)), ["url", "session"])


class NotNow(WithStandin):
    def refused(self, *why, args=()):
        r = self.run_("pcm", "studio", *args, sound=tone(0.3))
        self.assertEqual(r.returncode, 3)
        for w in why:
            self.assertIn(w, r.err)
        self.assertEqual(self.asked("QUEUE_LOAD", "LOAD", "LAUNCH", "STOP", "PAUSE", "SET_VOLUME"), [])
        self.assertEqual(self.s.level, 0.5 if self.s.level else 0)

    def music(self):
        self.s.start_app("CC32E753", "Spotify", {"mediaSessionId": 9, "playerState": "PLAYING",
                                                 "media": {"contentId": "x", "metadata": {"title": "A song"}}})

    def test_somebody_elses_music_goes_on(self):
        self.music()
        self.refused("in use", "Spotify", "A song", args=("--volume", "30"))

    def test_the_default_player_with_somebody_elses_sound_is_theirs(self):
        self.s.start_app(media={"mediaSessionId": 9, "playerState": "PAUSED", "media": {"contentId": "http://radio/x"}})
        self.refused("in use")

    def test_or_here_plays_it_all_on_this_computer(self):
        self.music()
        r = self.run_("pcm", "studio", "--or-here", sound=tone(0.4))
        self.assertEqual(r.returncode, 0, r.err)
        with open(self.tmp + "/paplay.raw", "rb") as f:
            self.assertEqual(f.read(), tone(0.4))
        self.assertEqual(self.asked("QUEUE_LOAD", "SET_VOLUME"), [])

    def test_or_here_says_why_on_the_screen(self):
        self.music()
        with open(self.tmp + "/bin/notify-send", "w") as f:
            f.write(f'#!/bin/sh\necho "$@" >> {self.tmp}/told\n')
        os.chmod(self.tmp + "/bin/notify-send", 0o755)
        self.env["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/nowhere"
        self.assertEqual(self.run_("pcm", "studio", "--or-here", sound=tone(0.4)).returncode, 0)
        time.sleep(0.3)
        with open(self.tmp + "/told") as f:
            self.assertRegex(f.read(), r"Read on the headphones Test studio is in use: Spotify")

    def test_a_muted_speaker_stays_muted(self):
        self.s.muted = True
        self.refused("muted")
        self.refused("muted", args=("--volume", "30"))

    def test_turned_down_to_nothing(self):
        self.s.level = 0
        self.refused("nobody would hear it")
        self.assertEqual(self.run_("pcm", "studio", "--volume", "30", sound=tone(0.3)).returncode, 0)
        self.assertEqual([v for _, v, _ in self.s.volumes], [0.3, 0])

    def test_our_own_idle_player_is_free(self):
        self.assertEqual(self.run_("pcm", "studio", sound=tone(0.3)).returncode, 0)
        self.assertEqual(self.run_("pcm", "studio", sound=tone(0.3)).returncode, 0)
        self.assertEqual(self.asked("LAUNCH"), ["LAUNCH"])

    def test_another_room_at_the_remembered_address(self):
        """Addresses change: a sentence for the studio must not come out where somebody else lives now."""
        self.s.name = "Bathroom"
        r = self.run_("pcm", "Test studio", sound=tone(0.3))
        self.assertEqual(r.returncode, 3)
        self.assertIn("not on the network", r.err)
        self.assertEqual(self.asked("QUEUE_LOAD", "SET_VOLUME", "LAUNCH"), [])

    def test_a_speaker_that_never_fetches(self):
        self.s.deaf = True
        r = self.run_("pcm", "studio", "--or-here", "--volume", "30", sound=tone(0.4))
        self.assertIn("firewall", r.err)
        with open(self.tmp + "/paplay.raw", "rb") as f:
            self.assertEqual(f.read(), tone(0.4))
        self.assertEqual(self.s.level, 0.5)


class Stopping(WithStandin):
    def speak(self, *args):
        p = self.start("pcm", "studio", *args)
        p.stdin.write(tone(6))
        p.stdin.flush()
        self.until(lambda: self.s.heard and self.s.heard[0][2])
        time.sleep(0.2)
        return p

    def test_a_stop_reaches_the_speaker_at_once(self):
        p = self.speak("--volume", "30")
        t = time.monotonic()
        p.send_signal(signal.SIGTERM)
        p.wait(5)
        at = next(t for t, k, _ in self.s.log if k == "STOP")
        self.assertLess(at - t, 0.1)
        self.assertLess(len(self.heard()) / 48000, 1)
        self.assertEqual(p.returncode, 143)
        self.assertEqual(self.s.level, 0.5)

    def test_killed_midway_the_next_one_puts_the_volume_back(self):
        p = self.speak("--volume", "30")
        p.kill()
        p.wait()
        self.assertEqual(self.s.level, 0.3)
        self.assertEqual(self.run_("pcm", "studio", sound=tone(0.3)).returncode, 0)
        self.assertEqual(self.s.level, 0.5)

    def test_a_volume_somebody_changed_meanwhile_stays(self):
        p = self.speak("--volume", "30")
        self.assertEqual(self.run_("volume", "studio", "20").returncode, 0)
        p.send_signal(signal.SIGTERM)
        p.wait(5)
        self.assertEqual(self.s.level, 0.2)

    def test_speaker_stop_ends_the_speech(self):
        p = self.speak()
        self.assertEqual(self.run_("stop", "studio").returncode, 0)
        self.assertEqual(p.wait(5), 1)

    def test_an_app_that_takes_the_speaker_keeps_it(self):
        p = self.speak()
        self.s.end("INTERRUPTED")
        self.s.start_app("CC32E753", "Spotify", {"mediaSessionId": 9, "playerState": "PLAYING", "media": {"contentId": "x"}})
        self.s.tell(cast.RECEIVER, self.s.receiver())
        self.assertEqual(p.wait(5), 1)
        self.assertEqual(self.s.media["playerState"], "PLAYING")

    def test_pause_and_resume(self):
        p = self.speak()
        self.assertIn("paused", self.run_("pause", "studio").out)
        n = len(self.heard())
        time.sleep(0.4)
        self.assertLess(len(self.heard()) - n, 4000)
        self.assertIn("going on", self.run_("resume", "studio").out)
        time.sleep(0.3)
        self.assertGreater(len(self.heard()) - n, 8000)
        self.assertIsNone(p.poll())


class Closing(WithStandin):
    """The player goes a while after the last sound (here 1.2 s, really 60)."""
    AFTER = 1.2

    def setUp(self):
        super().setUp()
        self.unit = f"speaker-close-test-{os.getpid()}-{next(COUNT)}"
        self.env |= {"SPEAKER_CLOSE": str(self.AFTER), "SPEAKER_CLOSER": self.unit}
        self.addCleanup(lambda: subprocess.run(["systemctl", "--user", "stop", self.unit + "-*"], capture_output=True))

    def closers(self):
        r = subprocess.run(["systemctl", "--user", "list-units", "--no-legend", "--plain", self.unit + "-*"], capture_output=True, text=True)
        return len(r.stdout.splitlines())

    def gone_after(self, since, seconds=6):
        self.until(lambda: self.s.app is None, seconds)
        return time.monotonic() - since

    def ended(self):
        at, rate, pcm = self.s.heard[-1]
        return at + len(pcm) / 2 / rate

    def test_after_a_sentence(self):
        self.assertEqual(self.run_("pcm", "studio", sound=tone(0.4)).returncode, 0)
        self.assertGreater(self.gone_after(self.ended()), self.AFTER - 0.1)
        self.until(lambda: self.closers() == 0)
        self.assertEqual(self.left_behind()[1].count(f"closer-{self.s.ident}.json"), 0)
        self.assertEqual(self.run_("pcm", "studio", sound=tone(0.4)).returncode, 0)     # and the next one starts it again
        self.gone_after(0)
        self.assertEqual(self.asked("LAUNCH"), ["LAUNCH"] * 2)

    def test_the_sender_is_killed_in_the_middle(self):
        p = self.start("pcm", "studio")
        p.stdin.write(tone(1.5))
        p.stdin.flush()
        self.until(lambda: self.s.heard and self.s.heard[0][2])
        p.kill()
        p.wait()
        self.until(lambda: self.s.media["playerState"] == "IDLE")
        self.assertGreater(self.gone_after(self.ended()), self.AFTER - 0.1)

    def test_sentence_after_sentence_it_stays(self):
        for _ in range(4):
            self.assertEqual(self.run_("pcm", "studio", sound=tone(0.3)).returncode, 0)
            time.sleep(0.6)
            self.assertIsNotNone(self.s.app)
        self.assertEqual((self.asked("LAUNCH"), self.closers()), (["LAUNCH"], 1))
        self.gone_after(0)

    def test_a_sentence_at_the_moment_of_closing_is_heard(self):
        for wait in (1.0, 1.1, 1.2, 1.3):
            self.run_("pcm", "studio", sound=tone(0.2))
            time.sleep(wait)
            n = len(self.s.heard)
            r = self.run_("pcm", "studio", sound=tone(0.3))
            self.assertEqual((r.returncode, len(self.s.heard)), (0, n + 1), r.err)
            self.assertEqual(self.s.heard[-1][2], tone(0.3))

    def test_what_somebody_else_plays_stays(self):
        theirs = {"mediaSessionId": 9, "playerState": "PLAYING", "media": {"contentId": "http://radio/x"}}
        for app in ("CC32E753", cast.PLAYER):                       # another app; the same player, opened anew
            self.run_("pcm", "studio", sound=tone(0.2))
            self.s.start_app(app, "Radio", dict(theirs))
            self.s.tell(cast.RECEIVER, self.s.receiver())
            self.until(lambda: self.closers() == 0, 6)
            self.assertEqual(self.s.media["playerState"], "PLAYING")
            self.s.app = self.s.media = None
        self.run_("pcm", "studio", sound=tone(0.2))                 # and the same player, taken over as it is
        self.s.media = dict(theirs)
        self.s.tell(cast.MEDIA, self.s.media_message(), None, self.s.app["transportId"])
        self.until(lambda: self.closers() == 0, 6)
        self.assertIsNotNone(self.s.app)
        self.assertEqual(self.asked("STOP"), [])

    def test_a_file_is_played_to_its_end(self):
        path = self.tmp + "/song.wav"
        with open(path, "wb") as f:
            f.write(stream.wav(tone(3), RATE))
        self.assertEqual(self.run_("play", "studio", path).returncode, 0)
        self.until(lambda: len(self.s.heard[0][2]) == len(tone(3)), 6)
        self.assertIsNotNone(self.s.app)
        self.gone_after(0, 9)


class Commands(WithStandin):
    def fake_say(self):
        path = self.tmp + "/bin/say"
        with open(path, "w") as f:
            f.write(f'#!/bin/bash\nps -o args= -p $$ > {self.tmp}/ps\nprintf %s "$SAY_PLAYER" > {self.tmp}/player\ncat > {self.tmp}/text\n')
        os.chmod(path, 0o755)
        self.env["SPEAKER_SAY"] = path

    def read(self, name):
        with open(f"{self.tmp}/{name}") as f:
            return f.read()

    def test_say_hands_the_text_over_out_of_sight(self):
        self.fake_say()
        r = self.run_("say", "studio", "--volume", "35", "--stop it,", "he said")
        self.assertEqual(r.returncode, 0, r.err)
        self.assertEqual(self.read("text"), "--stop it, he said")
        self.assertNotIn("he said", self.read("ps"))
        self.assertEqual(self.read("player").split("\n"), [SPEAKER, "pcm", "--volume", "35", "--", self.s.ident])

    def test_say_from_stdin(self):
        self.fake_say()
        self.assertEqual(self.run_("say", "studio", sound=b"from a file").returncode, 0)
        self.assertEqual(self.read("text"), "from a file")

    def test_an_older_say_is_not_used(self):
        self.fake_say()
        with open(self.tmp + "/bin/say", "w") as f:
            f.write(f"#!/bin/bash\ncat > {self.tmp}/text\n")
        r = self.run_("say", "studio", "hi")
        self.assertEqual(r.returncode, 1)
        self.assertFalse(os.path.exists(self.tmp + "/text"))

    def test_the_player_command_is_one_pcm_understands(self):
        self.fake_say()
        self.run_("say", "studio", "--volume", "35", "hi")
        words = self.read("player").split("\n")
        r = subprocess.run(words[:2] + ["--rate=24000"] + words[2:], env=self.env, input=tone(0.3), capture_output=True, timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.heard(), tone(0.3))

    def test_replies_on_and_off(self):
        self.fake_say()
        self.assertIn("this computer", self.run_("replies").out)
        self.assertIn("Test studio", self.run_("replies", "studio", "--volume", "30").out)
        self.assertEqual(self.read("replies").splitlines(), [SPEAKER, "pcm", "--or-here", "--volume", "30", "--", self.s.ident])
        self.assertIn("Test studio", self.run_("replies").out)
        self.run_("replies", "off")
        self.assertFalse(os.path.exists(self.tmp + "/replies"))
        self.assertEqual(self.asked("SET_VOLUME", "LAUNCH", "QUEUE_LOAD"), [])

    def test_status_volume_and_mute(self):
        self.assertIn("volume 50%; nothing is playing", self.run_("status", "studio").out)
        self.assertIn("20%", self.run_("volume", "studio", "20").out)
        self.assertIn("muted", self.run_("mute", "studio").out)
        self.assertTrue(self.s.muted)
        self.assertIn("20%", self.run_("unmute", "studio").out)
        self.assertFalse(self.s.muted)
        self.assertNotEqual(self.run_("volume", "studio", "120").returncode, 0)
        self.assertEqual(self.s.level, 0.2)

    def test_play_a_file_and_stop_it(self):
        path = self.tmp + "/a song.wav"
        with open(path, "wb") as f:
            f.write(stream.wav(tone(4), RATE))
        r = self.run_("play", "studio", path)
        self.assertEqual(r.returncode, 0, r.err)
        self.assertIn("playing", r.out)
        self.until(lambda: self.s.heard)
        self.assertIn("playing: Default Media Receiver (a song.wav)", self.run_("status", "studio").out)
        self.assertIsNotNone(self.left_behind()[0])                 # served while it plays
        self.run_("stop", "studio")
        self.until(lambda: self.left_behind()[0] is None, 6)        # and no longer than that

    def test_play_what_is_not_there(self):
        self.assertIn("no such file", self.run_("play", "studio", self.tmp + "/nothing.mp3").err)


class Parts(unittest.TestCase):
    def test_a_closed_connection_writes_into_no_file(self):
        """Its number is that of the next file at once. Before, the last packet of the thread that reads could end up there: 24 bytes in rooms.json."""
        with tempfile.TemporaryDirectory() as d:
            s = standin.Standin(f"127.{1 + os.getpid() % 250}.{50 + os.getpid() // 250 % 150}.240", folder=d)
            self.addCleanup(s.close)
            c = cast.Cast(s.host)
            c.status()
            with c.wire.lock:                           # another thread is inside OpenSSL
                t = threading.Thread(target=c.close)
                t.start()
                time.sleep(0.05)
                self.assertGreater(c.wire.sock.fileno(), -1, "closed under the other one's hands")
            t.join(1)
            self.assertEqual(c.wire.sock.fileno(), -1)
            c.wait(lambda: c.lost, 1, "the thread that reads hangs on")
            for _ in range(150):
                c = cast.Cast(s.host)
                c.status()
                c.close()
                fd, path = tempfile.mkstemp(dir=d)
                with os.fdopen(fd, "wb") as f:
                    time.sleep(0.001)
                    f.write(b"mine")
                with open(path, "rb") as f:
                    self.assertEqual(f.read(), b"mine")

    def test_messages(self):
        m = {"type": "LOAD", "x": "ä" * 200}
        self.assertEqual(cast.unpack(cast.pack("a", "b", "urn:c", m)[4:]), ("a", "b", "urn:c", m))

    def test_a_speaker_that_was_reset_replaces_its_old_self(self):
        with tempfile.TemporaryDirectory() as d:
            old, new = [{"id": i, "name": "Green studio", "host": h, "port": 8009} for i, h in (("a", "192.168.1.11"), ("b", "192.168.1.12"))]
            other = {"id": "c", "name": "Kitchen", "host": "10.0.0.2", "port": 8009}
            cache, rooms.CACHE = rooms.CACHE, d + "/rooms.json"
            try:
                rooms.save([old, other])
                rooms.remember({"b": new})
                self.assertEqual(rooms.find("studio"), new)
                self.assertEqual(rooms.find("kitchen"), other)
            finally:
                rooms.CACHE = cache

    def test_short_names(self):
        have = [{"name": n} for n in ("Green studio", "Tall downstairs bookcase", "Kitchen", "Kitchen display")]
        self.assertEqual(rooms.pick(have, "studio")["name"], "Green studio")
        self.assertEqual(rooms.pick(have, "tall bookcase")["name"], "Tall downstairs bookcase")
        self.assertEqual(rooms.pick(have, "Kitchen")["name"], "Kitchen")
        self.assertIsNone(rooms.pick(have, "garage"))
        self.assertEqual([rooms.short(have, r) for r in have], ["studio", "bookcase", "Kitchen", "display"])
        with self.assertRaises(rooms.NoRoom):
            rooms.pick([{"name": "Blue studio"}, {"name": "Green studio"}], "studio")

    def test_pauses(self):
        sound = tone(0.5) + silence(0.29) + tone(0.2) + silence(0.01) + tone(0.2) + silence(0.05)
        a, b = int(0.5 * RATE) * 2, int(0.5 * RATE) * 2 + len(silence(0.29))
        self.assertEqual(stream.pauses(sound, RATE), [(a, b), (len(sound) - len(silence(0.05)), len(sound))])

    def test_a_long_speech_is_cut_at_sentences(self):
        s = stream.Speech(None, RATE)
        s.data = bytearray(b"".join(tone(3.1, k) + silence(0.29 if k % 2 else 0.05) for k in range(1, 9)))
        s.finished, whole, k = True, bytes(s.data), 0
        while s.item(k):
            k += 1
        self.assertTrue(s.closed)
        self.assertEqual(b"".join(s.items).replace(b"\0\0", b""), whole.replace(b"\0\0", b""))
        self.assertTrue(all(len(i) / 2 / RATE <= stream.MAX_S for i in s.items))
        self.assertLess(len(s.items), 5)                            # and into few: each item holds several sentences

    def test_file_types(self):
        self.assertEqual([stream.mime(n) for n in ("a.MP3", "b.flac", "c.wav", "d")], ["audio/mpeg", "audio/flac", "audio/wav", "audio/mpeg"])


if __name__ == "__main__":
    unittest.main(warnings="ignore")
