"""`speaker everything` in a sound system of its own (soundbox.py) with a stand-in speaker: silent, nothing real is touched. The service
runs under the real systemd, with a name of its own.
  .venv/bin/python -I tests/test_everything.py [Class]      or: tests/run (all, side by side)"""
import itertools, json, math, os, signal, socket, struct, subprocess, sys, tempfile, threading, time, unittest, warnings
HERE = os.path.dirname(os.path.realpath(__file__)); ROOT = os.path.dirname(HERE)
sys.dont_write_bytecode = True; sys.path[:0] = [ROOT, HERE]
import cast, soundbox, standin                                                                              # noqa: E402
with warnings.catch_warnings():
    warnings.simplefilter("ignore"); import audioop                                                         # noqa: E402
SPEAKER, OURS, COUNT, BIN = os.path.join(ROOT, "speaker"), "speaker_everything", itertools.count(1), os.path.expanduser("~/.local/bin")
FAKE_SAY = """#!/usr/bin/python3 -I
import os, subprocess, sys
os.getpgid(0) == os.getpid() or os.setsid()
open(os.environ["XDG_RUNTIME_DIR"] + "/say.pid", "w").write(str(os.getpid()))
w = os.environ.get("SAY_PLAYER", "").strip("\\n").split("\\n")
c = w[:2] + ["--rate=24000"] + w[2:] if w[0] else ["paplay", "--raw", "--rate=24000", "--channels=1", "--format=s16le"]
subprocess.run(c, input=sys.stdin.buffer.read())
os.unlink(os.environ["XDG_RUNTIME_DIR"] + "/say.pid")
"""


def tone(hz, level, seconds, rate=48000, channels=1):
    return b"".join(struct.pack("<h", int(level * math.sin(i * 2 * math.pi * hz / rate))) * channels for i in range(int(seconds * rate)))


def part(pcm, hz):
    """How loud this one pitch is in the sound (48000, mono)."""
    x = struct.unpack(f"<{len(pcm) // 2}h", pcm)
    a = sum(v * math.sin(i * 2 * math.pi * hz / 48000) for i, v in enumerate(x)); b = sum(v * math.cos(i * 2 * math.pi * hz / 48000) for i, v in enumerate(x))
    return 2 * math.hypot(a, b) / max(1, len(x))


class Box(unittest.TestCase):
    MORE = {}

    def setUp(self):
        n = next(COUNT)
        self.t = tempfile.TemporaryDirectory(prefix="speaker-all-", ignore_cleanup_errors=True); self.addCleanup(self.t.cleanup)
        self.tmp = self.t.name
        self.box = soundbox.SoundBox(self.tmp); self.addCleanup(self.box.close)
        self.s = standin.Standin(f"127.{1 + os.getpid() % 250}.{100 + os.getpid() // 250 % 150}.{n}", folder=self.tmp); self.addCleanup(self.s.close)
        os.mkdir(self.tmp + "/bin")
        for name, body in (("notify-send", f'#!/bin/sh\necho "$@" >> {self.tmp}/notes\n'), ("told", f'#!/bin/sh\n# knows SAY_PLAYER\n[ "$1" = --speaking ] && exit 1\necho "$@" >> {self.tmp}/said\n'), ("say", FAKE_SAY)):
            with open(f"{self.tmp}/bin/{name}", "w") as f: f.write(body)
            os.chmod(f"{self.tmp}/bin/{name}", 0o755)
        with open(self.tmp + "/rooms.json", "w") as f: json.dump([self.s.room()], f)
        self.unit = f"speaker-test-{os.getpid()}-{n}"
        self.env = {**self.box.env, "PATH": f"{self.tmp}/bin:{BIN}:/usr/bin:/bin", "HOME": self.tmp, "SPEAKER_CACHE": self.tmp + "/rooms.json",
                    "SPEAKER_REPLIES": self.tmp + "/replies", "SPEAKER_SAY": self.tmp + "/bin/told", "SPEAKER_UNIT": self.unit, "SPEAKER_DEBUG": "1", "SPEAKER_CLOSE": "0", "SPEAKER_SEARCH": "0", "SPEAKER_PROPERTIES": "Nice=15 CPUWeight=20", **self.MORE}
        self.addCleanup(self.systemctl, "stop", self.unit)

    # -- helpers
    def systemctl(self, *words):
        return subprocess.run(["systemctl", "--user", *words], capture_output=True, text=True).stdout.strip()

    def speaker(self, *words, code=0):
        r = subprocess.run([SPEAKER, *words], env=self.env, capture_output=True, text=True, timeout=40)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r.stdout + r.stderr

    def on(self):
        self.speaker("everything", "studio")
        self.assertEqual(self.box.default(), OURS)
        return self.s.lives[-1]

    def log(self):
        return subprocess.run(["journalctl", "--user", "-u", self.unit, "-o", "cat", "--no-pager"], capture_output=True, text=True).stdout

    def play(self, hz=440, level=8000, seconds=30, device=None):
        """A program that plays, like a music player. Its number among the streams."""
        before = set(self.streams())
        p = subprocess.Popen(["paplay", "--raw", "--rate=48000", "--channels=2", "--format=s16le", *([f"--device={device}"] if device else [])], env=self.env, stdin=subprocess.PIPE)
        sound = tone(hz, level, 1, channels=2)

        def feed():
            try:
                for _ in range(seconds): p.stdin.write(sound)
                p.stdin.close()
            except (OSError, ValueError): pass
        threading.Thread(target=feed, daemon=True).start()
        self.addCleanup(lambda: (p.kill(), p.wait()))
        self.until(lambda: set(self.streams()) - before)
        p.number = (set(self.streams()) - before).pop()
        return p

    def streams(self):
        names = {x.split("\t")[0]: x.split("\t")[1] for x in self.box.pactl("list", "short", "sinks").splitlines()}
        return {x.split("\t")[0]: names.get(x.split("\t")[1]) for x in self.box.pactl("list", "short", "sink-inputs").splitlines()}

    def until(self, true, seconds=5, why="waited in vain"):
        t = time.monotonic()
        while not true():
            self.assertLess(time.monotonic() - t, seconds, why); time.sleep(0.01)
        return time.monotonic() - t

    def back(self, seconds, output="headphones"):
        """The sound is back where it came from within so many seconds, and nothing silent stays behind."""
        took = self.until(lambda: self.box.default() == output, seconds, "the sound did not come back")
        self.until(lambda: OURS not in self.box.pactl("list", "short", "sinks"), 2, "our output is still there")
        self.until(lambda: self.systemctl("is-active", self.unit) != "active", 3)
        self.assertNotIn(OURS, self.box.pactl("info"))
        configured = lambda: subprocess.run(["pw-metadata", "0", "default.configured.audio.sink"], env=self.env, capture_output=True, text=True).stdout
        self.until(lambda: OURS not in configured(), 3, "our output is still the chosen one")
        return took

    def heard(self, live, hz, seconds=0.3):
        """How loud this pitch is in the last part of what the speaker got."""
        return part(live.sound()[-int(seconds * 48000) * 2:], hz)

    def say(self, hz=1500, level=8000, seconds=1.5, player=""):
        p = subprocess.Popen([self.tmp + "/bin/say"], env={**self.env, "SAY_PLAYER": player}, stdin=subprocess.PIPE, start_new_session=True)
        threading.Thread(target=lambda: (p.stdin.write(tone(hz, level, seconds, 24000)), p.stdin.close()), daemon=True).start()
        self.addCleanup(lambda: (p.poll() is None and os.killpg(p.pid, 9), p.wait()))
        return p


class Switching(Box):
    def test_on_and_off(self):
        music = self.play()
        live = self.on()
        self.until(lambda: self.streams()[music.number] == OURS)
        self.until(lambda: self.heard(live, 440) > 7500)
        self.assertIn("everything goes to Test studio", self.speaker("everything"))
        self.assertIn("already", self.speaker("everything", "studio"))
        self.assertIn("all the sound of this computer", self.speaker("status"))
        self.assertIn("all the sound", self.speaker("play", "studio", __file__, code=3))
        t = time.monotonic(); self.speaker("everything", "off")
        self.assertLess(time.monotonic() - t, 2)
        self.back(0.5)
        self.assertEqual(self.streams()[music.number], "headphones")
        self.assertIsNone(self.s.app)
        self.assertEqual((self.s.level, self.s.muted), (0.5, False))
        self.assertFalse(os.path.exists(self.tmp + "/said"))

    def test_the_other_output_and_a_stream_with_a_mind_of_its_own(self):
        self.box.pactl("set-default-sink", "jack")
        fixed, there = self.play(device="jack"), self.play(550, device="headphones")
        self.speaker("everything", "toggle", "studio")
        self.until(lambda: self.streams()[fixed.number] == OURS)
        self.assertEqual(self.streams()[there.number], "headphones")                # somebody put that one there
        self.speaker("everything", "toggle", "studio")
        self.back(0.5, "jack")
        self.assertEqual(self.streams()[fixed.number], "jack")

    def test_the_volume_of_our_output_is_not_remembered(self):
        self.on(); self.box.pactl("set-sink-volume", OURS, "20%"); self.box.pactl("set-sink-mute", OURS, "1"); time.sleep(1.2)
        self.speaker("everything", "off"); music = self.play(); live = self.on()
        self.until(lambda: self.heard(live, 440) > 7500)

    def test_in_use_by_somebody_else(self):
        self.s.start_app("CC32E753", "Spotify", {"mediaSessionId": 9, "playerState": "PLAYING", "media": {"contentId": "x"}})
        self.assertIn("in use: Spotify", self.speaker("everything", "studio", code=3))
        self.back(0.5); self.assertEqual(self.s.app["displayName"], "Spotify"); self.assertFalse(os.path.exists(self.tmp + "/said"))

    def test_muted_and_turned_down_is_put_right(self):
        self.s.muted, self.s.level = True, 0.02
        self.on(); self.assertEqual((self.s.level, self.s.muted), (0.1, False))


class Ends(Box):
    def told(self):
        self.until(lambda: os.path.exists(self.tmp + "/said") and os.path.exists(self.tmp + "/notes"), 4)

    def test_somebody_casts_something_else(self):
        self.on(); music = self.play()
        self.s.end("CANCELLED"); self.s.start_app("CC32E753", "Spotify", {"mediaSessionId": 9, "playerState": "PLAYING", "media": {"contentId": "x"}})
        self.s.tell(cast.RECEIVER, self.s.receiver())
        print("somebody else: back after", round(self.back(1.5), 2)); self.assertEqual(self.streams()[music.number], "headphones")
        self.assertEqual(self.s.app["displayName"], "Spotify"); self.told()

    def test_the_speaker_falls_silent(self):
        live = self.on(); music = self.play()
        live.silent = True
        print("speaker gone: back after", round(self.back(4.5), 2)); self.assertEqual(self.streams()[music.number], "headphones"); self.told()

    def test_a_hiccup_of_two_seconds_is_no_end(self):
        live = self.on(); live.silent = True; time.sleep(2); live.silent = False; time.sleep(2)
        self.assertEqual(self.box.default(), OURS)

    def test_the_connection_breaks(self):
        self.on()
        for c in list(self.s.clients): c.sock.shutdown(socket.SHUT_RDWR)
        print("connection broken: back after", round(self.back(4.5), 2)); self.told()

    def test_another_output_is_chosen_by_hand(self):
        self.on(); self.box.pactl("set-default-sink", "jack"); self.back(2, "jack"); time.sleep(0.5); self.assertEqual(self.box.default(), "jack")
        self.assertFalse(os.path.exists(self.tmp + "/said"))

    def test_speaker_stop_ends_it(self):
        self.on(); self.speaker("stop", "studio"); self.back(2)

    def test_off_in_the_middle_of_on(self):
        for wait in (0.15, 0.25, 0.35, 0.5):
            p = subprocess.Popen([SPEAKER, "everything", "studio"], env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.until(lambda: self.systemctl("is-active", self.unit) in ("activating", "active")); time.sleep(wait - 0.1)       # `off` waits its turn, systemctl does not
            self.systemctl("stop", self.unit); p.wait(10); time.sleep(0.3); self.back(1); self.assertIsNone(self.s.app)


class Killed(Box):
    def pid(self):
        return int(self.systemctl("show", "-p", "MainPID", "--value", self.unit))

    def test_killed_while_a_dictation_records(self):
        self.on(); music = self.play(); os.makedirs(self.box.run_dir + "/dictate")
        with open(self.box.run_dir + "/dictate/status", "w") as f: f.write("recording\n")
        self.until(lambda: self.s.muted)
        with open(self.tmp + "/rooms.json", "w") as f: json.dump([{**self.s.room(), "id": "c" * 32, "host": "127.0.0.9"}, self.s.room()], f)          # another one has the same name, as in the real house
        os.kill(self.pid(), signal.SIGKILL)
        print("killed: back after", round(self.back(2), 2)); self.assertEqual(self.streams()[music.number], "headphones")
        self.until(lambda: not self.s.muted, 5, "the speaker stays muted")
        with open(self.tmp + "/rooms.json", "w") as f: json.dump([self.s.room()], f)
        self.until(lambda: os.path.exists(self.tmp + "/said"), 4)
        self.on()                                                   # its old session on the speaker is not "somebody else's"

    def test_hanging(self):
        self.on(); os.kill(self.pid(), signal.SIGSTOP)
        print("hanging: back after", round(self.back(18), 2))

    def test_the_sound_system_is_restarted(self):
        self.on(); self.box.stop(); time.sleep(0.5); self.box.start()
        self.back(5)

    def test_after_sleep(self):
        wrapper = self.tmp + "/speaker"
        with open(wrapper, "w") as f:
            f.write(f"#!{sys.executable} -I\nimport os, sys, runpy\nsys.dont_write_bytecode = True; sys.path.insert(0, {ROOT!r}); import everything\n"
                    f"everything.asleep = lambda: 60 * os.path.exists({self.tmp + '/slept'!r})\nsys.argv[0] = {SPEAKER!r}\nrunpy.run_path({SPEAKER!r}, run_name='__main__')\n")
        os.chmod(wrapper, 0o755); p = subprocess.Popen([wrapper, "everything", "--serve", "studio"], env=self.env, stderr=subprocess.DEVNULL)
        self.until(lambda: self.box.default() == OURS); open(self.tmp + "/slept", "w").close()
        print("sleep: back after", round(self.back(1), 2)); p.wait(5)


class Voice(Box):
    def player(self):
        self.speaker("replies", "studio", "--volume", "50")
        with open(self.tmp + "/replies") as f: return f.read()

    def test_voice_on_the_speaker_over_music(self):
        player = self.player(); live = self.on(); self.play()
        self.until(lambda: self.heard(live, 440) > 7500)
        t = time.monotonic(); p = self.say(player=player)
        self.until(lambda: self.heard(live, 1500, 0.1) > 6000); print("voice in the stream after", round(time.monotonic() - t, 2))
        self.until(lambda: self.heard(live, 440, 0.1) < 2000, 0.5)                  # the music went down
        self.assertEqual(sorted(self.streams().values()), [OURS, OURS + "_voice"])
        p.wait(5); self.until(lambda: self.heard(live, 440, 0.1) > 7500, 3)         # and up again
        self.assertEqual(self.s.level, 0.5); self.assertEqual(self.s.loads, 0)
        p = self.say(player=player, seconds=5); self.until(lambda: self.heard(live, 1500, 0.1) > 6000)
        t = time.monotonic(); os.killpg(p.pid, signal.SIGTERM); self.until(lambda: self.heard(live, 1500, 0.02) < 200, 1); print("voice stopped after", round(time.monotonic() - t, 2))

    def test_reading_a_selection_aloud_joins_the_voice(self):
        self.player(); live = self.on(); self.play(); self.say(); self.until(lambda: self.heard(live, 440, 0.1) < 2000 and self.heard(live, 1500, 0.1) > 6000, 3); self.assertEqual(sorted(self.streams().values()), [OURS, OURS + "_voice"])

    def test_voice_on_the_headphones(self):
        live = self.on(); self.play()
        p = self.say(seconds=2); self.until(lambda: "headphones" in self.streams().values(), 1.5)
        n = len(live.frames); p.wait(6); time.sleep(0.2)
        leaked = [k for k in sorted(live.frames) if part(live.frames[k][2], 1500) > 500]
        print("voice for the headphones, on the speaker by mistake for", 20 * len(leaked), "ms"); self.assertLess(len(leaked), 8)
        self.assertGreater(self.heard(live, 440), 7000)                             # the music is not turned down for it

    def test_a_reply_being_read_on_the_headphones_stays_there(self):
        p = self.say(seconds=4); self.until(lambda: self.streams()); live = self.on(); time.sleep(0.5)
        self.assertEqual(list(self.streams().values()), ["headphones"])
        leaked = [(k, round(live.frames[k][1], 2)) for k in sorted(live.frames) if audioop.max(live.frames[k][2], 2) > 30]
        self.assertEqual(leaked, [], self.log())
        self.speaker("everything", "off"); self.assertEqual(list(self.streams().values()), ["headphones"])

    def test_voice_alone_on_the_speaker_as_before(self):
        p = self.say(player=self.player()); self.until(lambda: self.s.heard); self.assertEqual(self.box.default(), "headphones"); p.wait(6); self.assertEqual(self.s.lives, [])


class Room(Box):
    MORE = {"SPEAKER_QUIET": "1"}

    def status(self, word):
        os.makedirs(self.box.run_dir + "/dictate", exist_ok=True); path = self.box.run_dir + "/dictate/status"
        with open(path + ".x", "w") as f: f.write(word + "\n")
        os.replace(path + ".x", path); return time.monotonic()

    def test_a_dictation_mutes_the_speaker(self):
        self.on(); self.play(); time.sleep(0.3)
        t = self.status("recording"); self.until(lambda: self.s.muted); print("muted", round((self.s.volumes[-1][0] - t) * 1000), "ms after the dictation began")
        t = self.status("transcribing"); self.until(lambda: not self.s.muted); print("up again after", round((self.s.volumes[-1][0] - t) * 1000), "ms")
        self.assertEqual(self.s.level, 0.5); time.sleep(0.8)
        self.s.muted = True; self.s.tell(cast.RECEIVER, self.s.receiver()); time.sleep(0.2)       # muted by hand: stays so
        self.status("recording"); time.sleep(0.3); self.status("idle"); time.sleep(0.8); self.assertTrue(self.s.muted)

    def test_two_dictations_in_quick_succession(self):
        self.on(); self.play(); time.sleep(0.3)
        for gap in (0.05, 0.3):
            self.status("recording"); self.until(lambda: self.s.muted); self.status("transcribing"); time.sleep(gap); self.status("recording"); time.sleep(0.2); n = len(self.s.volumes)
            time.sleep(1.2); self.assertTrue(self.s.muted); self.assertEqual(len(self.s.volumes), n); self.status("idle"); self.until(lambda: not self.s.muted); time.sleep(0.8); self.assertFalse(self.s.muted)

    def test_a_dictation_leaves_a_far_speaker_alone(self):
        os.makedirs(self.tmp + "/.config/speaker"); open(self.tmp + "/.config/speaker/far", "w").write(self.s.ident)
        self.on(); self.play(); self.status("recording"); time.sleep(0.8); self.assertFalse(self.s.muted)

    def test_switched_off_while_muted(self):
        self.on(); self.status("recording"); self.play(); self.until(lambda: self.s.muted); self.speaker("everything", "off"); self.assertFalse(self.s.muted)

    def test_the_glass_hears_the_voice_only(self):
        live = self.on(); self.play(); self.until(lambda: self.heard(live, 440) > 7500)
        os.makedirs(self.box.run_dir + "/glass-live"); open(self.box.run_dir + "/glass-live/session.json", "w").close()
        self.until(lambda: self.heard(live, 440, 0.1) < 30, 2)
        self.speaker("replies", "studio"); self.say(player=open(self.tmp + "/replies").read()); self.until(lambda: self.heard(live, 1500, 0.1) > 6000)
        os.unlink(self.box.run_dir + "/glass-live/session.json"); self.until(lambda: self.heard(live, 440, 0.1) > 7500, 4)

    def test_let_go_and_taken_up_again(self):
        self.on(); self.until(lambda: self.s.app is None, 4); self.assertEqual(self.box.default(), OURS)
        self.s.start_app("CC32E753", "Spotify"); self.s.tell(cast.RECEIVER, self.s.receiver()); time.sleep(0.3); self.s.app = None; self.s.tell(cast.RECEIVER, self.s.receiver())
        self.assertEqual(self.box.default(), OURS)                                  # somebody else in between: none of our business
        p = subprocess.Popen(["paplay", "--raw", "--rate=48000", "--channels=1", "--format=s16le"], env=self.env, stdin=subprocess.PIPE)
        p.stdin.write(tone(700, 8000, 0.5)); p.stdin.close(); p.wait()
        self.until(lambda: len(self.s.lives) == 2); live = self.s.lives[1]; time.sleep(1)
        whole = sum(part(f[2], 700) > 6000 for f in list(live.frames.values())) * 0.02
        self.assertGreaterEqual(whole, 0.44); print("a sound of 0.5 s after a long quiet: heard", round(whole, 2), "s of it")

    def test_let_go_and_then_gone(self):
        self.on(); self.until(lambda: self.s.app is None, 4); self.until(lambda: "PING" in [k for _, k, _ in self.s.log], 6); time.sleep(0.2)
        n = len(self.s.clients); self.s.close(); [c.sock.shutdown(socket.SHUT_RDWR) for c in list(self.s.clients)]
        music = self.play(); print("gone when sound returns: back after", round(self.back(4), 2)); self.assertEqual(self.streams()[music.number], "headphones")

    def test_let_go_and_then_in_use(self):
        self.on(); self.until(lambda: self.s.app is None, 4)
        self.s.start_app("CC32E753", "Spotify", {"mediaSessionId": 9, "playerState": "PLAYING", "media": {"contentId": "x"}}); self.s.tell(cast.RECEIVER, self.s.receiver())
        music = self.play(); print("in use when sound returns: back after", round(self.back(2), 2)); self.assertEqual(self.s.app["displayName"], "Spotify")

    def test_lost_packets_come_again(self):
        live = self.on(); self.play(); time.sleep(0.4)
        for _ in range(5): self.s.lose = 3; time.sleep(0.2)
        time.sleep(0.3); self.assertGreaterEqual(live.lost, 10); n = sorted(live.frames); self.assertEqual(n, list(range(n[-1] + 1))); self.assertEqual(live.delays, [150])
        at = [live.frames[k][0] for k in n]; self.assertEqual({b - a for a, b in zip(at, at[1:])}, {960})          # and no gap in its time


if __name__ == "__main__":
    unittest.main(warnings="ignore")
