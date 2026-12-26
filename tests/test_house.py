"""The whole house at once, with six stand-in speakers and the groups they make: silent, nothing real is touched.
  .venv/bin/python -I tests/test_house.py [Class]      or: tests/run (all, side by side)"""
import itertools, json, os, re, signal, socket, subprocess, sys, threading, time, types, unittest, unittest.mock
HERE = os.path.dirname(os.path.realpath(__file__))
ROOT = os.path.dirname(HERE)
sys.dont_write_bytecode = True
sys.path[:0] = [ROOT, HERE]
import cast, house, jukebox, keeper, rooms, standin, stream, test_music                                                      # noqa: E402

RATE, COUNT = 24000, itertools.count(1)
SAID, SUNG = re.compile(r"/v\d+/\d+$"), re.compile(r"/g\d+/\d+$")                     # a piece of the voice, a song: how their addresses end
NAMES = ["Studio window", "Studio bookcase", "Studio hall", "Studio shelf", "Studio door", "Studio kitchen"]
WINDOW, BOOKCASE, HALL, SHELF, DOOR, KITCHEN = range(6)


def tone(seconds, k=1):
    return test_music.climbing(300 * k, seconds)


class House(test_music.Collection):
    TEAMS = [[DOOR, WINDOW, BOOKCASE, HALL, SHELF, KITCHEN]]

    def setUp(self):
        self.unit = f"music-test-{os.getpid()}-{next(COUNT)}"
        self.box = test_music.tempfile.TemporaryDirectory(prefix="house-test-", ignore_cleanup_errors=True)
        self.addCleanup(self.box.cleanup)
        self.tmp, n = self.box.name, next(COUNT)
        for d in ("run", "bin"):
            os.mkdir(f"{self.tmp}/{d}", 0o700)
        with open(self.tmp + "/bin/paplay", "w") as f:
            f.write(f'#!/bin/sh\nexec cat > {self.tmp}/paplay.raw\n')
        os.chmod(self.tmp + "/bin/paplay", 0o755)
        self.net = f"127.{1 + os.getpid() % 250}.{1 + os.getpid() // 250 % 250}."
        self.s = [standin.Standin(f"{self.net}{n * 8 % 240 + k}", name=name, ident=f"{k + 1}{os.getpid():031d}", folder=self.tmp) for k, name in enumerate(NAMES)]
        self.groups = [standin.Group([self.s[k] for k in team], folder=self.tmp) for team in self.TEAMS]
        for s in [*self.s, *self.groups]:
            self.addCleanup(s.close)
        self.remember()
        self.env = {"PATH": f"{self.tmp}/bin:/usr/bin:/bin", "HOME": self.tmp, "XDG_RUNTIME_DIR": self.tmp + "/run", "LANG": "C.UTF-8", "SPEAKER_CACHE": self.tmp + "/rooms.json", "SPEAKER_ALIASES": self.tmp + "/aliases",
                    "SPEAKER_CLOSE": "0", "SPEAKER_SEARCH": "0", "SPEAKER_PROPERTIES": "Nice=15 CPUWeight=20", "SPEAKER_REPLIES": self.tmp + "/replies", "SPEAKER_DEBUG": "1", "SPEAKER_COPY": "0", "MUSIC_FOLDER": self.folder, "MUSIC_INDEX": self.folder + "/.index.json",
                    "MUSIC_UNIT": self.unit, "MUSIC_LUFS": "off", "SPEAKER_UNIT": "all-" + self.unit, "SPEAKER_PORT": str(20000 + (os.getpid() * 40 + n * 10) % 30000)}
        self.addCleanup(lambda: self.systemctl("stop", self.unit + "-*"))

    def remember(self, *groups):
        """groups: what the network would tell of them; without: one of the name Home Sound, wherever its leaders are."""
        if not groups and self.groups:
            groups = [{**self.groups[0].room(), "leaders": [[g.host, g.port] for g in self.groups]}]
        with open(self.tmp + "/rooms.json", "w") as f:
            json.dump([{**s.room(), "seen": int(time.time())} for s in self.s] + list(groups), f)

    systemctl, until, log = test_music.WithRoom.systemctl, test_music.WithRoom.until, test_music.WithRoom.log

    def start(self, *args):
        p = subprocess.Popen([ROOT + "/speaker", *args], env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(lambda: (p.poll() is None and p.kill(), p.wait(), [f.close() for f in (p.stdin, p.stdout, p.stderr)]))
        return p

    def speaker(self, *args, sound=b"", code=0):
        r = subprocess.run([ROOT + "/speaker", *args], env=self.env, input=sound, capture_output=True, timeout=40)
        r.out, r.err = r.stdout.decode().strip(), "\n".join(x for x in r.stderr.decode().splitlines() if "@" not in x)
        self.assertEqual(r.returncode, code, r.out + r.stderr.decode() + self.log())
        return r

    def music(self, *args, code=0):
        r = subprocess.run([ROOT + "/music", *args], env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr + self.log())
        return r.stdout.strip()

    def heard(self, s):
        return b"".join(pcm for _, _, pcm in s.heard)

    def all_free(self):
        for s in [*self.s, *self.groups]:
            self.assertTrue(s.app is None or s.app["appId"] == cast.PLAYER and (not s.media or s.media["playerState"] == "IDLE"), (s.name, s.app))
        self.assertEqual([s.name for s in self.s if s.app and s.app["appId"] in cast.IN_GROUP], [])


class OneTeam(House):
    def test_the_group_says_it_once_and_is_free_again(self):
        sound = tone(1.2)
        r = self.speaker("pcm", "house", sound=sound)
        self.assertEqual(r.err, "")
        self.assertEqual(self.heard(self.groups[0]), sound)
        self.assertEqual([s.heard for s in self.s], [[]] * 6)
        self.all_free()                                             # so that the next reply finds the door free

    def test_all_the_words_for_it(self):
        for word in ("house", "everywhere", "All", "the whole house", "all rooms", "Home Sound", self.groups[0].room()["id"]):
            self.assertEqual(self.speaker("status", word).out, ("Home Sound" if "ound" in word or "-" in word else "The house") + " is one team: all six speakers.", word)
        self.assertEqual(self.speaker("list", "house").out, "The house is one team: all six speakers.")

    def test_a_long_speech_goes_out_in_few_pieces(self):
        """A group is silent for more than a second between two pieces."""
        words = [tone(0.9, k) + bytes(int(0.3 * RATE) * 2) for k in range(1, 7)]
        p = self.start("pcm", "house")
        begun = time.monotonic()
        for w in words:                                             # made about three times as fast as it speaks
            p.stdin.write(w)
            p.stdin.flush()
            time.sleep(0.4)
        p.stdin.close()
        self.assertEqual(p.wait(30), 0, p.stderr.read())
        pieces = self.groups[0].heard
        self.assertLessEqual(len(pieces), 2)
        self.assertLess(pieces[0][0] - begun, 2.6)
        self.assertEqual(self.heard(self.groups[0]).replace(b"\0\0", b""), b"".join(words).replace(b"\0\0", b""))

    def test_a_member_that_is_gone(self):
        self.s[KITCHEN].close()
        r = self.speaker("pcm", "house", sound=tone(0.5))
        self.assertEqual(r.err, "speaker: Studio kitchen does not answer")
        self.assertEqual(self.heard(self.groups[0]), tone(0.5))
        self.assertEqual(self.speaker("status", "house").out, "The house is one team of five; Studio kitchen does not answer.")

    def test_the_leader_is_gone(self):
        self.groups[0].close()
        self.s[DOOR].close()
        r = self.speaker("pcm", "house", sound=tone(0.5))
        self.assertIn("Studio door does not answer", r.err)
        self.assertEqual([self.heard(s) == tone(0.5) for s in self.s], [k != DOOR for k in range(6)])

    def test_each_volume_is_put_back(self):
        for k, s in enumerate(self.s):
            s.level = 0.3 + k / 20
        self.speaker("pcm", "house", "--volume", "40", sound=tone(0.4))
        self.assertEqual([round(s.level, 2) for s in self.s], [0.3, 0.35, 0.4, 0.45, 0.5, 0.55])
        self.assertEqual([s.volumes[0][1] for s in self.s if s.volumes], [0.4] * 5)     # one had it already

    def test_one_is_muted(self):
        self.s[BOOKCASE].muted = True
        self.assertEqual(self.speaker("pcm", "house", sound=tone(0.4)).err, "speaker: Studio bookcase is muted")
        self.assertTrue(self.s[BOOKCASE].muted)


class NotAll(House):
    """One team, and something in the way."""
    def test_somebody_else_plays_on_one_of_them(self):
        self.s[SHELF].start_app("CC32E753", "Spotify", {"mediaSessionId": 99, "playerState": "PLAYING", "media": {"contentId": "x"}})
        r = self.speaker("pcm", "house", sound=tone(0.5))
        self.assertEqual(r.err, "speaker: Studio shelf is in use: Spotify. Not interrupting it")
        self.assertEqual(self.s[SHELF].media["playerState"], "PLAYING")
        self.assertEqual(self.groups[0].log and [k for _, k, _ in self.groups[0].log if k in ("LAUNCH", "QUEUE_LOAD")], [])
        self.assertEqual([self.heard(s) == tone(0.5) for s in self.s], [k != SHELF for k in range(6)])

    def test_somebody_else_plays_on_the_group(self):
        self.groups[0].start_app("CC32E753", "Spotify", {"mediaSessionId": 99, "playerState": "PLAYING", "media": {"contentId": "x"}})
        r = self.speaker("pcm", "house", sound=tone(0.5), code=3)
        self.assertIn("its speaker group is playing", r.err)
        self.assertEqual(self.groups[0].media["playerState"], "PLAYING")
        self.assertEqual(self.speaker("pcm", "door", "--or-here", sound=tone(0.3)).returncode, 0)          # a reply: read here instead
        with open(self.tmp + "/paplay.raw", "rb") as f:
            self.assertEqual(f.read(), tone(0.3))

    def test_a_stop_silences_all(self):
        p = self.start("pcm", "house", "--volume", "20")
        p.stdin.write(tone(6))
        p.stdin.close()
        self.until(lambda: self.groups[0].heard)
        time.sleep(0.3)
        t = time.monotonic()
        p.send_signal(signal.SIGTERM)
        self.until(lambda: not self.groups[0].media or self.groups[0].media["playerState"] == "IDLE", 0.6)
        p.wait(5)
        self.assertLess(time.monotonic() - t, 2.5)
        self.assertEqual([s.level for s in self.s], [0.5] * 6)
        self.all_free()

    def test_killed_midway_a_reply_still_finds_the_desk(self):
        p = self.start("pcm", "house")
        p.stdin.write(tone(1))
        p.stdin.close()
        self.until(lambda: self.groups[0].heard and self.groups[0].heard[0][2])                 # PLAY has come
        p.kill()
        p.wait()
        self.assertEqual(self.s[DOOR].app["appId"], "531A4F84")
        self.until(lambda: self.groups[0].media["playerState"] == "IDLE")
        self.speaker("pcm", "door", sound=tone(0.3))
        self.assertEqual(self.heard(self.s[DOOR]), tone(0.3))

    def test_killed_before_the_start_a_reply_still_finds_the_desk(self):
        """All have the sound and wait for the word to begin, which never comes."""
        p = self.start("pcm", "house")
        p.stdin.write(tone(1))
        p.stdin.close()
        self.until(lambda: self.groups[0].heard)
        p.kill()
        p.wait()
        self.groups[0].play.paused = True
        self.groups[0].media["playerState"] = "PAUSED"
        self.speaker("pcm", "door", sound=tone(0.3))
        self.assertEqual(self.heard(self.s[DOOR]), tone(0.3))

    def test_the_replies_stay_in_one_room(self):
        with open(self.tmp + "/say", "w") as f:
            f.write("# knows SAY_PLAYER\n")
        self.env["SPEAKER_SAY"] = self.tmp + "/say"
        self.assertIn("one room only", self.speaker("replies", "house", code=2).err)
        self.assertIn("one room only", self.speaker("everything", "house", code=2).err)
        self.assertFalse(os.path.exists(self.tmp + "/replies"))

    def test_volume_mute_and_a_file(self):
        self.assertIn("Studio door: volume 20%", self.speaker("volume", "house", "20").out)
        self.assertEqual([s.level for s in self.s], [0.2] * 6)
        self.speaker("mute", "everywhere")
        self.assertTrue(all(s.muted for s in self.s))
        self.speaker("unmute", "everywhere")
        self.assertFalse(any(s.muted for s in self.s))
        with open(self.tmp + "/a.wav", "wb") as f:
            f.write(stream.wav(tone(4), RATE))
        self.assertEqual(self.speaker("play", "house", self.tmp + "/a.wav").out, "playing on Home Sound")
        self.assertEqual(self.groups[0].media["playerState"], "PLAYING")
        self.assertEqual(self.speaker("stop", "house").out, "Home Sound: stopped")
        self.until(lambda: self.groups[0].app is None, 4)
        self.assertIn("nothing is playing", self.speaker("stop", "house", code=1).err)


class SeveralTeams(House):
    TEAMS = [[WINDOW], [DOOR, BOOKCASE], [KITCHEN, HALL, SHELF]]

    def test_all_start_together(self):
        sound = tone(0.8)
        self.assertEqual(self.speaker("pcm", "house", sound=sound).err, "")
        players = [self.s[WINDOW], self.groups[1], self.groups[2]]                        # a team of one is a speaker by itself
        self.assertEqual([self.heard(p) == sound for p in players], [True] * 3)
        told = [next(t for t, k, _ in p.log if k == "PLAY") for p in players]
        print("three teams: told to play", round((max(told) - min(told)) * 1000, 1), "ms apart")
        self.assertLess(max(told) - min(told), 0.05)
        self.assertEqual([self.heard(self.s[k]) for k in (BOOKCASE, HALL, SHELF, DOOR, KITCHEN)], [b""] * 5)

    def test_it_says_how_it_is(self):
        self.assertEqual(self.speaker("status", "house").out, "The house is not one team: Studio kitchen, Studio hall and Studio shelf play together, and so do Studio door and Studio bookcase; Studio window plays by itself.")
        self.s[WINDOW].close()
        self.assertTrue(self.speaker("list", "house").out.endswith("Studio window does not answer."))

    def test_one_that_never_gets_ready(self):
        self.groups[2].deaf = True
        t = time.monotonic()
        r = self.speaker("pcm", "house", sound=tone(0.5))
        self.assertLess(time.monotonic() - t, 9)
        self.assertIn("did not get the sound in time", r.err)
        self.assertEqual([self.heard(p) for p in (self.s[WINDOW], self.groups[1])], [tone(0.5)] * 2)

    def test_no_group_at_all(self):
        for g in self.groups:
            g.close()
        self.assertEqual(self.speaker("status", "house").out, "The house has no team: six speakers play each by itself.")
        self.speaker("pcm", "house", sound=tone(0.5))
        self.assertEqual([self.heard(s) for s in self.s], [tone(0.5)] * 6)

    def test_somebody_stops_one_team(self):
        p = self.start("pcm", "house")
        p.stdin.write(tone(2))
        p.stdin.close()
        self.until(lambda: self.groups[2].heard)
        time.sleep(0.3)
        self.speaker("stop", "window")
        self.assertEqual(p.wait(10), 0)
        self.assertEqual(self.heard(self.groups[2]), tone(2))
        self.assertIn(b"it was stopped on Studio window", p.stderr.read())


class Floors(House):
    TEAMS = [[DOOR, WINDOW, BOOKCASE, HALL, SHELF, KITCHEN]]

    def setUp(self):
        super().setUp()
        self.up = standin.Group([self.s[k] for k in (DOOR, WINDOW, KITCHEN)], port=32300, folder=self.tmp)
        self.down = standin.Group([self.s[k] for k in (BOOKCASE, HALL, SHELF)], port=32301, folder=self.tmp)
        self.addCleanup(self.up.close)
        self.addCleanup(self.down.close)
        self.remember(self.groups[0].room(), self.up.room("Upstairs", "up"), self.down.room("Downstairs", "down"))

    def test_one_group_for_each_floor_rather_than_one_for_all(self):
        self.speaker("pcm", "house", sound=tone(0.5))
        self.assertEqual([self.heard(g) for g in (self.groups[0], self.up, self.down)], [b"", tone(0.5), tone(0.5)])
        self.assertEqual(self.speaker("status", "house").out, "The house is two teams that start together: Downstairs with Studio bookcase, Studio hall and Studio shelf, Upstairs with Studio door, Studio window and Studio kitchen.")

    def test_one_floor_by_its_name(self):
        self.speaker("pcm", "upstairs", sound=tone(0.5))
        self.assertEqual([self.heard(g) for g in (self.groups[0], self.up, self.down)], [b"", tone(0.5), b""])
        self.assertEqual(self.speaker("status", "upstairs").out, "Upstairs is one team: all three speakers.")

    def test_a_floor_whose_leader_is_silent_is_not_the_whole_house(self):
        self.up.close()
        self.assertIn("no speaker of Upstairs answers", self.speaker("pcm", "upstairs", sound=tone(0.5), code=3).err)       # never seen: nobody knows who belongs to it
        self.assertEqual([self.heard(p) for p in [*self.s, *self.groups, self.down]], [b""] * 8)

    def test_a_floor_that_is_known_is_reached_one_by_one(self):
        self.speaker("status", "upstairs")
        self.up.close()
        self.speaker("pcm", "upstairs", sound=tone(0.5))
        self.assertEqual([self.heard(s) == tone(0.5) for s in self.s], [k in (DOOR, WINDOW, KITCHEN) for k in range(6)])

    def test_the_big_group_when_a_floor_has_none(self):
        self.up.close()
        self.speaker("pcm", "house", sound=tone(0.5))
        self.assertEqual([self.heard(g) for g in (self.groups[0], self.down)], [tone(0.5), b""])


class MusicEverywhere(House):
    def play(self, *words):
        out = self.music("play", *(words or ("low",)), "in", "house")
        self.until(lambda: self.groups[0].media and self.groups[0].media["playerState"] == "PLAYING")
        return out

    def test_play_what_pause_stop(self):
        self.s[DOOR].level = 0.8
        self.assertEqual(self.play("the", "tones"), "Playing The Tones, 3 songs, in the whole house.")
        self.assertEqual([s.level for s in self.s], [0.5] * 6)                          # the first time in a room not louder than half
        self.assertEqual(self.music("what"), "Low by The Tones, on Home Sound. 2 more after it.")
        self.assertEqual(self.music("pause", "in", "house"), "Paused on Home Sound.")
        self.assertEqual(self.groups[0].media["playerState"], "PAUSED")
        self.assertIn("Going on", self.music("resume", "everywhere"[:0] or "in", "everywhere"))
        self.assertEqual(self.music("next", "in", "all"), "Next: Middle by The Tones, on Home Sound.")
        self.assertEqual(self.music("stop"), "The music is off on Home Sound.")
        self.until(lambda: self.groups[0].app is None, 4)
        self.all_free()

    def test_the_member_of_a_team_that_plays(self):
        self.play()
        self.assertIn("Studio door plays together with other speakers now", self.music("play", "middle", "in", "door", code=1))
        self.assertIn("Say it for all of them", self.music("stop", "in", "door", code=1))
        self.assertIn("plays music now together with other speakers", self.speaker("play", "door", self.folder + "/Tu Pac/Short.wav", code=3).err)
        self.assertEqual((self.groups[0].media["playerState"], self.groups[0].loads), ("PLAYING", 1))


class RepliesDuringMusic(MusicEverywhere):
    test_play_what_pause_stop = test_the_member_of_a_team_that_plays = None

    def reply(self, paused):
        muted, over = [], threading.Event()

        def look():
            while not over.is_set():
                g = self.groups[0]
                if g.media and SAID.search(g.media["media"]["contentId"]) and g.media["playerState"] == "PLAYING":
                    muted.append([s.muted for s in self.s])
                time.sleep(0.01)
        t = threading.Thread(target=look, daemon=True)
        t.start()
        self.speaker("pcm", "door", "--or-here", sound=tone(0.8, 5))
        over.set()
        t.join()
        self.assertGreater(len(muted), 20)
        wrong = [m for m in muted if m != [k != DOOR for k in range(6)]]
        self.assertEqual(wrong, [], f"heard in other rooms, {len(wrong)} of {len(muted)} looks, first at {next((i for i, m in enumerate(muted) if m in wrong), None)}" + self.log())
        self.assertFalse(os.path.exists(self.tmp + "/paplay.raw"))
        self.until(lambda: not any(s.muted for s in self.s), 2)
        self.assertEqual(self.groups[0].session, 1)                                     # the group was never let go
        self.until(lambda: self.groups[0].media and SUNG.search(self.groups[0].media["media"]["contentId"]))
        self.until(lambda: self.groups[0].media["playerState"] == ("PAUSED" if paused else "PLAYING"))

    def test_a_reply_on_the_desk_is_heard_on_the_desk_only(self):
        self.play()
        time.sleep(1)
        self.reply(False)
        self.assertIn("Low", self.music("what"))

    def test_a_reply_while_the_group_is_paused(self):
        self.play()
        self.groups[0].play.paused = True                                               # by hand, in the app
        self.groups[0].state(self.groups[0].play, "PAUSED")
        self.reply(True)

    def test_a_reply_that_others_would_hear_is_read_here(self):
        self.play()
        self.s[BOOKCASE].stays_loud = True
        self.speaker("pcm", "door", "--or-here", sound=tone(0.4))
        with open(self.tmp + "/paplay.raw", "rb") as f:
            self.assertEqual(f.read(), tone(0.4))
        self.assertFalse(any(SAID.search(url) for url, _ in self.groups[0].fetched))
        self.until(lambda: not any(s.muted for s in self.s), 1, "somebody stays muted")

    def test_killed_while_the_others_are_muted(self):
        self.play()
        p = self.start("pcm", "door")
        p.stdin.write(tone(5))
        p.stdin.flush()
        self.until(lambda: self.s[BOOKCASE].muted)
        unit = f"{self.unit}-team-{self.s[DOOR].ident}-32207"
        os.kill(int(self.systemctl("show", "-p", "MainPID", "--value", unit)), signal.SIGKILL)
        self.until(lambda: not any(s.muted for s in self.s), 8, "somebody stays muted")


class MusicGoesOn(MusicEverywhere):
    test_play_what_pause_stop = test_the_member_of_a_team_that_plays = None

    def test_an_announcement_over_the_music(self):
        self.play()
        time.sleep(0.5)
        self.speaker("pcm", "house", sound=tone(0.8, 5))
        self.assertTrue(any(SAID.search(url) for url, _ in self.groups[0].fetched))
        self.assertEqual([len(s.volumes) for s in self.s], [0] * 6)
        self.until(lambda: self.groups[0].media["playerState"] == "PLAYING" and SUNG.search(self.groups[0].media["media"]["contentId"]))

    def test_the_leader_changes(self):
        self.play()
        time.sleep(1.5)
        self.groups[0].close()
        self.s[DOOR].close()
        for s in self.s:
            s.app = None
        time.sleep(1)
        new = standin.Group([self.s[k] for k in (WINDOW, BOOKCASE, HALL, SHELF, KITCHEN)], folder=self.tmp)
        self.addCleanup(new.close)
        self.until(lambda: new.media and new.media["playerState"] == "PLAYING", 15, "the music did not go on")
        self.assertGreater(new.media["currentTime"], 0.9)                               # from where it was
        self.assertIn("Low", self.music("what"))
        self.assertIn("Studio window plays together", self.music("play", "middle", "in", "window", code=1))

    def test_what_ended_it_is_said(self):
        self.play()
        self.groups[0].start_app("CC32E753", "Spotify", {"mediaSessionId": 99, "playerState": "PLAYING", "media": {"contentId": "x"}})
        self.groups[0].tell(cast.RECEIVER, self.groups[0].receiver())
        self.until(lambda: "another sound took the speaker" in self.music("what", code=1), 5)

    def test_several_wishes(self):
        self.assertEqual(self.play("low", "by", "the", "tones,", "then", "glass", "and", "then", "tupac"), "Playing Low by The Tones, then Glass by Old Windows, then Tu Pac, 4 songs, in the whole house.")
        self.assertIn("Next: Glass", self.music("next"))
        self.env["MUSIC_LISTS"] = self.tmp + "/lists"
        self.assertEqual(self.music("save", "the", "chill", "list"), "Saved 4 songs as the chill list.")
        self.assertEqual(self.music("save", "loud:", "high", "then", "middle"), "Saved 2 songs as the loud list.")
        self.assertEqual(self.music("lists"), "There are chill and loud.")
        self.assertEqual(self.play("my", "loud", "playlist"), "Playing the loud list, 2 songs, in the whole house.")
        self.assertIn("High", self.music("what"))
        self.assertEqual(self.music("play", "the", "chil", "list", "everywhere"), "Playing the chill list, 4 songs, in the whole house.")
        self.assertEqual(self.music("play", "the", "sleepy", "list", code=1), "There is no list sleepy. There is chill and loud.")

    def test_a_group_by_its_identity_only(self):
        """As a script starts it."""
        g = self.groups[0].room()
        songs = [{"path": "The Tones/First Album/01 - Low.wav", "codec": "pcm_s16le", "seconds": 9, "title": "Low", "artist": "", "album": ""}]
        code = "import sys, json; sys.path.insert(0, %r); import jukebox; print(jukebox.start(%r, %r, 'Home Sound', json.loads(%r)))" % (ROOT, ROOT + "/music", g["id"], json.dumps({"name": "x", "songs": songs}))
        r = subprocess.run([sys.executable, "-B", "-c", code], env=self.env, capture_output=True, text=True)
        self.assertEqual((r.stdout, r.stderr), ("\n", ""))
        self.assertIn("Low", self.music("what", "in", "house"))
        self.speaker("pcm", "door", sound=tone(0.4))
        self.assertTrue(any(SAID.search(url) for url, _ in self.groups[0].fetched))


class MusicInTeams(House):
    TEAMS = [[DOOR, BOOKCASE, HALL], [KITCHEN, SHELF]]                                      # and one in no team

    def setUp(self):
        super().setUp()
        self.players = [self.groups[0], self.groups[1], self.s[WINDOW]]

    def test_together_and_kept_in_step(self):
        self.assertIn("in the whole house", self.music("play", "low", "everywhere"))
        self.until(lambda: all(p.media and p.media["playerState"] == "PLAYING" for p in self.players))
        told = [next(t for t, k, _ in p.log if k == "PLAY") for p in self.players]
        self.assertLess(max(told) - min(told), 0.06)
        self.assertEqual(self.music("what"), "Low by The Tones, on Studio window, Studio door, Studio bookcase and Studio hall and Studio kitchen and Studio shelf.")
        behind = self.players[-1]
        behind.play.jump = max(0, behind.play.at - 1.5)                                 # it stumbles
        self.until(lambda: all(p.media["playerState"] == "PAUSED" for p in self.players[:2]), 8, "nobody waits for it")           # they compare every 6 s
        self.until(lambda: all(p.media["playerState"] == "PLAYING" for p in self.players), 3)
        at = [p.play.at for p in self.players]
        self.assertLess(max(at) - min(at), 0.15)
        self.assertFalse([k for _, k, _ in behind.log if k in ("PAUSE", "SEEK")])
        self.music("stop", "in", "house")
        self.until(lambda: all(not p.media or p.media["playerState"] == "IDLE" for p in self.players), 4)

    def test_a_dictation_mutes_only_the_speakers_near_the_microphone(self):
        os.makedirs(self.tmp + "/.config/speaker")
        with open(self.tmp + "/.config/speaker/far", "w") as f:                         # of the first team one is far, of the second both, and the last
            f.write("\n".join(self.s[k].ident for k in (BOOKCASE, KITCHEN, SHELF, WINDOW)))
        self.music("play", "low", "everywhere")
        self.until(lambda: all(p.media and p.media["playerState"] == "PLAYING" for p in self.players))
        os.makedirs(self.tmp + "/run/dictate", exist_ok=True)
        with open(self.tmp + "/run/dictate/status", "w") as f:
            f.write("recording\n")
        self.until(lambda: self.s[DOOR].muted and self.s[HALL].muted, 2)
        time.sleep(0.7)
        self.assertEqual([k for k, s in enumerate(self.s) if s.muted], [HALL, DOOR])
        self.assertEqual([g.volumes for g in self.groups], [[], []])                    # and no team as a whole
        with open(self.tmp + "/run/dictate/status", "w") as f:
            f.write("transcribing now\n")
        self.until(lambda: not any(s.muted for s in self.s), 2)
        self.assertEqual([p.media["playerState"] for p in self.players], ["PLAYING"] * 3)

    def test_music_in_the_whole_house_replaces_that_of_one_room(self):
        self.music("play", "middle", "in", "shelf")
        self.assertIn("in the whole house", self.music("play", "low", "in", "house"))
        self.until(lambda: self.groups[1].media and self.groups[1].media["playerState"] == "PLAYING")

    def test_an_announcement_while_one_room_has_music(self):
        self.music("play", "low", "in", "shelf")
        time.sleep(0.5)
        self.speaker("pcm", "house", sound=tone(0.8, 5))
        self.assertTrue(any(SAID.search(url) for url, _ in self.s[SHELF].fetched))           # over the music there
        self.assertEqual([self.heard(p) for p in (self.groups[0], self.s[WINDOW], self.s[KITCHEN])], [tone(0.8, 5)] * 3)
        self.assertEqual(self.heard(self.groups[1]), b"")                               # its team would have ended the music
        self.until(lambda: self.s[SHELF].media["playerState"] == "PLAYING" and SUNG.search(self.s[SHELF].media["media"]["contentId"]))


class Dictating(House):
    """The whole house plays as one team, led by the kitchen, and the microphone hears the door only: that one is silent while a dictation records."""
    TEAMS = [[KITCHEN, DOOR, WINDOW, BOOKCASE, HALL, SHELF]]
    NEAR = (DOOR,)

    def setUp(self):
        super().setUp()
        os.makedirs(self.tmp + "/.config/speaker")
        with open(self.tmp + "/.config/speaker/far", "w") as f:
            f.write("\n".join(s.ident for k, s in enumerate(self.s) if k not in self.NEAR))
        os.makedirs(self.tmp + "/run/dictate")
        self.team = self.groups[0]

    def play(self):
        self.music("play", "low", "then", "middle", "then", "high", "in", "house")
        self.until(lambda: self.team.media and self.team.media["playerState"] == "PLAYING")
        time.sleep(0.3)

    def status(self, word):
        with open(self.tmp + "/run/dictate/status.x", "w") as f:
            f.write(word + "\n")
        os.replace(self.tmp + "/run/dictate/status.x", self.tmp + "/run/dictate/status")
        return time.monotonic()

    def muted(self):
        return [k for k, s in enumerate(self.s) if s.muted]

    def notes(self):
        return [n for n in os.listdir(self.tmp + "/run/speaker") if n.startswith("hush-")]

    def nothing_left(self):
        self.until(lambda: not self.muted(), 2, "somebody stays muted")
        self.until(lambda: not self.notes(), 2, "a note stays")
        time.sleep(0.3)
        self.assertEqual((self.muted(), self.team.muted, self.team.volumes), ([], False, []))

    def by_hand(self, s, muted=True):
        s.muted = muted
        s.tell(cast.RECEIVER, s.receiver())
        time.sleep(0.2)


class HereOnly(Dictating):
    def test_only_the_desk_is_silent(self):
        self.play()
        for _ in range(3):
            t = self.status("recording")
            self.until(lambda: self.s[DOOR].muted, 1)
            print(f"{type(self).__name__}: the door was told {(self.s[DOOR].volumes[-1][0] - t) * 1000:.0f} ms after the key")
            self.assertLess(self.s[DOOR].volumes[-1][0] - t, 0.2)
            time.sleep(0.5)
            self.assertEqual(self.muted(), [DOOR])
            self.status("transcribing")
            self.nothing_left()
        self.assertEqual([k for k, s in enumerate(self.s) if s.volumes], [DOOR])
        self.until(lambda: self.team.media["playerState"] == "PLAYING", 3)              # it may be between two songs
        self.assertEqual((self.team.media["playerState"], self.team.loads, [k for _, k, _ in self.team.log if k in ("PAUSE", "STOP")]), ("PLAYING", 1, []))

    def test_muted_by_hand_it_stays_so(self):
        self.play()
        for k in (DOOR, SHELF):
            self.by_hand(self.s[k])
        self.status("recording")
        time.sleep(0.4)
        self.status("transcribing")
        time.sleep(0.9)
        self.assertEqual((self.muted(), [s.volumes for s in self.s], self.notes()), ([SHELF, DOOR], [[]] * 6, []))

    def test_two_dictations_in_quick_succession(self):
        self.play()
        for gap in (0.03, 0.1, 0.3, 0.6):
            self.status("recording")
            self.until(lambda: self.s[DOOR].muted, 1)
            self.status("transcribing")
            time.sleep(gap)
            self.status("recording")
            time.sleep(0.2)
            end = time.monotonic() + 1.2
            while time.monotonic() < end:
                self.assertEqual(self.muted(), [DOOR], f"heard in the second dictation, {gap} s after the first")
                time.sleep(0.01)
            self.status("idle")
            self.nothing_left()


class HereOnlyLeading(HereOnly):
    """The same when the door leads the team."""
    TEAMS = [[DOOR, KITCHEN, WINDOW, BOOKCASE, HALL, SHELF]]


class HereWhileTheTeamChanges(Dictating):
    def test_the_desk_falls_out_and_gets_its_own_player(self):
        self.play()
        self.status("recording")
        self.until(lambda: self.s[DOOR].muted, 1)
        self.team.leave(self.s[DOOR])
        self.until(lambda: self.s[DOOR].loads, 14, "nobody helps it")                   # the keeper: with a player of its own
        time.sleep(1)
        self.assertEqual((self.muted(), [m for _, _, m in self.s[DOOR].volumes]), ([DOOR], [True]))         # and it was not heard for a moment
        self.status("transcribing")
        self.nothing_left()
        self.status("recording")
        self.until(lambda: self.s[DOOR].muted, 1)
        self.status("transcribing")
        self.nothing_left()

    def test_the_desk_falls_out_for_a_moment(self):
        self.play()
        self.status("recording")
        self.until(lambda: self.s[DOOR].muted, 1)
        self.team.leave(self.s[DOOR])
        time.sleep(1.2)
        self.team.join(self.s[DOOR])
        time.sleep(1.2)
        self.assertEqual((self.muted(), [m for _, _, m in self.s[DOOR].volumes]), ([DOOR], [True]))
        self.status("transcribing")
        self.nothing_left()


class HereALateOne(Dictating):
    NEAR = (DOOR, HALL)
    TEAMS = [[KITCHEN, DOOR, WINDOW, BOOKCASE, SHELF]]

    def test_a_near_one_joins_meanwhile_and_the_player_is_killed(self):
        """Also: nobody has written down at the start that this one belongs to it."""
        self.s[HALL].close()
        self.play()
        old = self.s[HALL]
        self.status("recording")
        self.until(lambda: self.s[DOOR].muted, 1)
        self.s[HALL] = standin.Standin(old.host, name=old.name, ident=old.ident, folder=self.tmp)
        self.addCleanup(self.s[HALL].close)
        self.team.join(self.s[HALL])
        took = self.until(lambda: self.s[HALL].muted, 3, "the late one is heard")
        print(f"one that joins is silent after {took:.1f} s")
        self.assertEqual(self.muted(), [HALL, DOOR])
        unit = f"{self.unit}-team-{self.s[KITCHEN].ident}-32207"
        os.kill(int(self.systemctl("show", "-p", "MainPID", "--value", unit)), signal.SIGKILL)
        self.until(lambda: not self.notes() and not self.muted(), 6, "somebody stays muted")

    def test_what_a_killed_player_left_is_undone_by_the_next(self):
        """The one before could not even tidy up."""
        os.makedirs(self.tmp + "/run/speaker", 0o700, exist_ok=True)
        with open(f"{self.tmp}/run/speaker/hush-{self.s[DOOR].ident}.json", "w") as f:
            json.dump({"muted": True, "pid": 2 ** 22 + 1}, f)
        self.s[DOOR].muted = True
        self.play()
        self.nothing_left()


class HereDuringAReply(Dictating):
    """The door leads and speaks, so the others are muted for that long. Then a dictation begins."""
    TEAMS = [[DOOR, KITCHEN, WINDOW, BOOKCASE, HALL, SHELF]]
    NEAR = (DOOR, SHELF)

    def speaks(self):
        p = self.start("pcm", "door")
        p.stdin.write(tone(5, 5))
        p.stdin.close()
        self.until(lambda: self.team.media["playerState"] == "PLAYING" and SAID.search(self.team.media["media"]["contentId"]))
        self.assertEqual(self.muted(), [WINDOW, BOOKCASE, HALL, SHELF, KITCHEN])
        return p

    def test_the_dictation_ends_the_reply(self):
        self.play()
        p = self.speaks()
        t = self.status("recording")
        self.until(lambda: self.s[DOOR].muted, 1)
        print(f"{type(self).__name__}: the door was told {(self.s[DOOR].volumes[-1][0] - t) * 1000:.0f} ms after the key, in the middle of a reply")
        p.send_signal(signal.SIGTERM)                                                   # as `dictate` does it
        self.until(lambda: self.muted() == [SHELF, DOOR], 6, "the others do not go on")
        time.sleep(1)
        self.assertEqual(self.muted(), [SHELF, DOOR])
        self.assertEqual([[m for _, _, m in self.s[k].volumes] for k in (SHELF, DOOR)], [[True], [True]])          # not heard for a moment in between
        self.status("transcribing")
        self.nothing_left()

    def test_the_dictation_is_over_before_the_reply(self):
        self.play()
        p = self.speaks()
        self.status("recording")
        self.until(lambda: self.s[DOOR].muted, 1)
        self.status("transcribing")
        self.until(lambda: not self.s[DOOR].muted, 1)
        time.sleep(0.8)
        self.assertEqual(self.muted(), [WINDOW, BOOKCASE, HALL, SHELF, KITCHEN])              # still not for them
        self.assertEqual(p.wait(15), 0)
        self.nothing_left()
        self.assertEqual([m for _, _, m in self.s[SHELF].volumes], [True, False])

    def test_a_desk_muted_by_hand_does_not_say_it_to_nobody(self):
        self.play()
        self.by_hand(self.s[DOOR])
        self.speaker("pcm", "door", "--or-here", sound=tone(0.4))
        with open(self.tmp + "/paplay.raw", "rb") as f:
            self.assertEqual(f.read(), tone(0.4))
        self.assertEqual((self.muted(), self.team.loads), ([DOOR], 1))


class HereItSpeaksAlone(Dictating):
    """Another one leads, so the door says a reply by itself, out of its team. Then a dictation begins."""
    def test_the_dictation_ends_the_reply(self):
        self.play()
        p = self.start("pcm", "door")
        p.stdin.write(tone(5, 5))
        p.stdin.close()
        door = self.s[DOOR]
        self.until(lambda: door.media and door.media["playerState"] == "PLAYING" and SAID.search(door.media["media"]["contentId"]))
        t = self.status("recording")
        self.until(lambda: door.muted, 1)
        print(f"{type(self).__name__}: the door was told {(door.volumes[-1][0] - t) * 1000:.0f} ms after the key, in the middle of a reply")
        p.send_signal(signal.SIGTERM)
        self.until(lambda: self.team.media and self.team.media["playerState"] == "PLAYING" and SUNG.search(self.team.media["media"]["contentId"]), 8, "the others do not go on")
        time.sleep(1)
        self.assertEqual(([m for _, _, m in door.volumes], self.muted()), ([True], [DOOR]))                         # it is in the team again, and silent
        self.assertIn(door.app["appId"], cast.IN_GROUP)
        self.status("transcribing")
        self.nothing_left()
        self.assertEqual([k for k, s in enumerate(self.s) if s.volumes], [DOOR])


class HereWithoutAConnection(Dictating):
    def cut(self):
        for c in list(self.s[DOOR].clients):
            c.sock.shutdown(socket.SHUT_RDWR)

    def hang(self):
        self.s[DOOR].hung |= set(self.s[DOOR].clients)

    def test_it_is_gone_when_the_key_is_pressed(self):
        self.play()
        for broken in (self.cut, self.hang):
            time.sleep(1)
            broken()
            self.status("recording")
            took = self.until(lambda: self.s[DOOR].muted, 4)
            print(f"connection gone ({broken.__name__}): the door is silent after {took:.2f} s")
            self.assertEqual(self.muted(), [DOOR])
            time.sleep(0.8)
            self.status("transcribing")
            self.nothing_left()

    def test_it_goes_while_the_desk_is_muted(self):
        self.play()
        for broken in (self.cut, self.hang):
            self.status("recording")
            self.until(lambda: self.s[DOOR].muted, 4)
            time.sleep(0.3)
            broken()
            self.status("transcribing")
            took = self.until(lambda: not self.muted(), 4, "it stays muted")
            print(f"connection gone ({broken.__name__}): the door is back after {took:.2f} s")
            self.nothing_left()


class FloorsApart(House):
    """As it happened in a real house: a group of all, one for each floor, and one speaker has fallen out of the team of its floor."""
    TEAMS = [[DOOR, WINDOW, BOOKCASE, HALL, SHELF, KITCHEN]]
    UP, DOWN = (DOOR, WINDOW, BOOKCASE), (SHELF, HALL)

    def setUp(self):
        super().setUp()
        self.up = standin.Group([self.s[k] for k in self.UP], port=32300, folder=self.tmp)
        self.down = standin.Group([self.s[k] for k in self.DOWN], port=32301, folder=self.tmp)
        self.addCleanup(self.up.close)
        self.addCleanup(self.down.close)
        self.rest = [self.s[k] for k in range(6) if k not in self.UP + self.DOWN]
        self.known()

    def known(self, **more):
        ids = lambda ks: sorted(self.s[k].ident for k in ks)
        self.remember({**self.groups[0].room(), "belong": ids(range(6))}, {**self.up.room("Rooms upstairs", "up"), "belong": ids((DOOR, WINDOW, BOOKCASE))},
                      {**self.down.room("Rooms downstairs", "down"), "belong": ids((SHELF, HALL, KITCHEN)), **more})

    def plays(self, *players):
        """These play a song, and nobody else does."""
        return all(p.media and p.media["playerState"] == "PLAYING" and SUNG.search(p.media["media"]["contentId"]) for p in players)

    def apart(self, *players):
        at = [p.play.at for p in players if p.play]
        return max(at) - min(at)

    def one_each(self):
        """Every speaker that is there plays, and in one place only: {speaker: how many play on it}."""
        teams = [g for g in (*self.groups, self.up, self.down, *getattr(self, "new", [])) if g.app and not g.gone and g.media and g.media["playerState"] == "PLAYING"]
        return [sum(s in g.members() for g in teams if s.app and s.app["appId"] in cast.IN_GROUP) + bool(s.app and s.app["appId"] == cast.PLAYER and s.media and s.media["playerState"] == "PLAYING") for s in self.s if not s.gone]


class Cover(FloorsApart):
    def test_the_floors_and_the_one_that_fell_out_rather_than_the_group_of_all(self):
        self.speaker("pcm", "house", sound=tone(0.5))
        self.assertEqual([self.heard(p) for p in (self.groups[0], self.up, self.down, self.s[KITCHEN])], [b"", *[tone(0.5)] * 3])
        self.assertEqual([self.heard(self.s[k]) for k in self.UP + self.DOWN], [b""] * 5)
        self.assertEqual(self.speaker("status", "house").out, "The house is not one team: Studio door, Studio window and Studio bookcase play together, and so do Studio shelf and Studio hall; Studio kitchen plays by itself.")

    def test_a_floor_in_pieces_only(self):
        self.down.close()
        self.speaker("pcm", "house", sound=tone(0.5))
        self.assertEqual([self.heard(p) for p in (self.groups[0], self.up, *(self.s[k] for k in (SHELF, HALL, KITCHEN)))], [b"", *[tone(0.5)] * 4])

    def test_the_group_of_all_has_lost_one_too(self):
        self.groups[0].leave(self.s[SHELF])
        self.speaker("pcm", "house", sound=tone(0.5))
        self.assertEqual([self.heard(p) for p in (self.groups[0], self.up, self.down, self.s[KITCHEN])], [b"", *[tone(0.5)] * 3])

    def test_between_two_teams_is_not_out_of_the_group(self):
        """The kitchen is in no team at the moment of the look: it stays downstairs for ten minutes, and is forgotten after that."""
        self.assertEqual(self.speaker("status", "downstairs").out, "Rooms downstairs is not one team: Studio shelf and Studio hall play together; Studio kitchen plays by itself.")
        self.known(missed={self.s[KITCHEN].ident: int(time.time()) - 700})
        self.assertEqual(self.speaker("status", "downstairs").out, "Rooms downstairs is one team: all two speakers.")


class Kept(FloorsApart):
    """Music while the teams change. Every test: within some seconds all six play again, each in one place, and in step."""
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with open(cls.folder + "/Old Windows/Old Windows - Marathon.wav", "wb") as f:           # long enough that no change of songs gets into it
            f.write(stream.wav(tone(1) * 90, RATE))

    def start_music(self):
        self.music("play", "marathon", "then", "low", "in", "house")
        self.until(lambda: self.plays(self.up, self.down, *self.rest))
        self.assertEqual(self.one_each(), [1] * 6)

    def whole_again(self, *players, seconds=16):
        took = self.until(lambda: self.plays(*players) and self.one_each() == [1] * len([s for s in self.s if not s.gone]), seconds, "not everybody plays")
        print(f"{self.id().split('.')[-1]}: all play again after {took:.1f} s, {self.apart(*players) * 1000:.0f} ms apart")
        time.sleep(1.5)
        self.assertEqual((self.plays(*players), self.one_each()), (True, [1] * len([s for s in self.s if not s.gone])), self.log())
        self.assertLess(self.apart(*players), 0.3, self.log())
        self.assertFalse(self.groups[0].loads)
        return took

    def test_one_joins_its_team_and_plays_along(self):
        self.start_music()
        self.down.join(self.s[KITCHEN])
        self.whole_again(self.up, self.down)
        self.until(lambda: "on Rooms downstairs and Rooms upstairs." in self.music("what"), 8, "the kitchen is not named")
        time.sleep(3)
        self.assertEqual((self.down.loads, self.s[KITCHEN].loads), (1, 1))                       # nobody was interrupted
        self.assertIn("Studio kitchen plays together", self.music("play", "middle", "in", "kitchen", code=1))


class KeptJoin(Kept):
    test_one_joins_its_team_and_plays_along = None

    def test_one_joins_its_team_and_is_silent(self):
        self.start_music()
        self.down.join(self.s[KITCHEN], along=False)
        self.whole_again(self.up, self.down, seconds=22)


class KeptSplit(Kept):
    test_one_joins_its_team_and_plays_along = None

    def test_one_falls_out_and_comes_back(self):
        self.start_music()
        self.down.leave(self.s[HALL])
        self.whole_again(self.up, self.down, self.s[HALL], self.s[KITCHEN])
        self.assertEqual((self.up.loads, self.down.loads), (1, 1))                              # those that played were left alone
        self.down.join(self.s[HALL])
        self.whole_again(self.up, self.down, self.s[KITCHEN])


class KeptLeader(Kept):
    test_one_joins_its_team_and_plays_along = None

    def test_the_leader_goes_and_another_one_leads(self):
        self.start_music()
        self.up.leave(self.s[DOOR])
        self.s[DOOR].close()
        time.sleep(1.5)
        self.new = [standin.Group([self.s[k] for k in (WINDOW, BOOKCASE)], port=32300, folder=self.tmp)]
        self.addCleanup(self.new[0].close)
        self.whole_again(self.new[0], self.down, self.s[KITCHEN])


class KeptPieces(Kept):
    test_one_joins_its_team_and_plays_along = None

    def test_a_team_is_gone_for_good(self):
        self.start_music()
        self.down.leave(self.s[SHELF])
        self.whole_again(self.up, *(self.s[k] for k in (SHELF, HALL, KITCHEN)), seconds=22)


class KeptAway(Kept):
    test_one_joins_its_team_and_plays_along = None

    def test_one_that_was_away_at_the_start(self):
        self.s[KITCHEN].close()
        self.rest = []
        self.assertIn("Studio kitchen does not answer; it plays along when it is back.", self.music("play", "marathon", "in", "house"))
        self.until(lambda: self.plays(self.up, self.down))
        old = self.s[KITCHEN]
        self.s[KITCHEN] = standin.Standin(old.host, name=old.name, ident=old.ident, folder=self.tmp)
        self.addCleanup(self.s[KITCHEN].close)
        self.whole_again(self.up, self.down, self.s[KITCHEN])


class KeptByHand(Kept):
    """What somebody ended stays ended."""
    test_one_joins_its_team_and_plays_along = None

    def test_what_was_ended_stays_so(self):
        self.start_music()
        self.music("stop", "in", "kitchen")
        self.s[HALL].start_app("CC32E753", "Spotify", {"mediaSessionId": 99, "playerState": "PLAYING", "media": {"contentId": "x"}})       # its team goes on without it
        self.s[HALL].tell(cast.RECEIVER, self.s[HALL].receiver())
        self.down.speakers.remove(self.s[HALL])
        self.up.end("CANCELLED")                                                                 # closed in the Google Home app
        self.up.app = self.up.media = None
        self.up.app_changed()
        self.up.tell(cast.RECEIVER, self.up.receiver())
        time.sleep(9)
        self.assertEqual((self.s[KITCHEN].loads, self.s[HALL].app["displayName"], self.up.loads, self.up.app, self.down.loads), (1, "Spotify", 1, None, 1), self.log())
        self.assertTrue(self.plays(self.down))
        self.assertEqual(self.music("stop"), "The music is off on Studio shelf.")
        time.sleep(4)
        self.assertEqual([p.loads for p in (self.up, self.down, self.s[KITCHEN])], [1, 1, 1])
        self.assertEqual(self.systemctl("list-units", "--no-legend", self.unit + "*"), "")


class KeptStop(Kept):
    test_one_joins_its_team_and_plays_along = None

    def test_a_stop_while_somebody_is_being_helped(self):
        self.start_music()
        self.down.leave(self.s[HALL])
        self.until(lambda: self.s[HALL].loads, 14, "nobody helps it")
        self.assertIn("The music is off", self.music("stop", "in", "house"))
        time.sleep(5)
        self.assertEqual(self.one_each(), [0] * 6)
        self.assertEqual(self.systemctl("list-units", "--no-legend", self.unit + "*"), "")


class KeptReply(Kept):
    """A reply in a room whose team another speaker leads: that room says it by itself, whole, and nobody else gets it."""
    test_one_joins_its_team_and_plays_along = None

    def reply_on(self, k, team):
        sound = tone(2.5, 5)
        self.speaker("pcm", NAMES[k], "--or-here", sound=sound)
        said = [(url, s) for s in (*self.s, self.up, self.down) for url, _ in s.fetched if SAID.search(url)]
        self.assertTrue(said)
        self.assertEqual({s.name for _, s in said}, {NAMES[k]})
        self.assertFalse(os.path.exists(self.tmp + "/paplay.raw"))
        pieces = [pcm for (at, _, pcm), url in zip(self.s[k].heard, [u for u, _ in self.s[k].fetched]) if SAID.search(url)]
        self.assertGreaterEqual(sum(map(len, pieces)), len(sound))
        self.assertEqual([v for s in self.s for v in s.volumes], [])                             # nobody was muted
        took = self.until(lambda: self.plays(team), 6, "the team does not go on")
        self.assertEqual(self.one_each(), [1] * 6)
        return took

    def test_the_desk_speaks_and_steps_leads(self):
        self.start_music()
        time.sleep(1)
        self.reply_on(HALL, self.down)
        time.sleep(3.5)
        self.assertLess(self.apart(self.up, self.down, self.s[KITCHEN]), 0.3, self.log())
        self.assertFalse([k for _, k, _ in self.up.log if k == "PAUSE"])                         # the other floor did not have to wait
        self.assertEqual(self.one_each(), [1] * 6)

    def test_a_muted_desk_says_it_elsewhere(self):
        self.start_music()
        self.s[HALL].muted = True
        self.speaker("pcm", NAMES[HALL], "--or-here", sound=tone(0.4))
        with open(self.tmp + "/paplay.raw", "rb") as f:
            self.assertEqual(f.read(), tone(0.4))
        self.assertEqual((self.down.session, self.down.loads), (1, 1))                           # the music did not notice

    def test_a_late_joiner_is_muted_when_the_leader_speaks(self):
        self.start_music()
        self.down.join(self.s[KITCHEN])                                                           # a moment before
        muted = []
        t = threading.Thread(target=lambda: [muted.append(self.s[KITCHEN].muted) or time.sleep(0.02) for _ in range(200)], daemon=True)
        t.start()
        self.speaker("pcm", "shelf", sound=tone(1.0, 5))
        t.join()
        self.assertIn(True, muted)
        self.until(lambda: not self.s[KITCHEN].muted, 3)


class Entry(unittest.TestCase):
    """Where in the music one begins that gets it again: no speakers, only the sums."""
    def entry(self, ref, places=("x",)):
        k = keeper.Keeper.__new__(keeper.Keeper)
        now = time.monotonic()
        k.length, k.places, k.ref = [100, 50, 0, 70], dict.fromkeys(places), ref and (ref[0], ref[1] - now, now)
        got = k.entry()
        return got and (got[0], round(got[1], 1), round(got[2] - now - keeper.LEAD_S, 1))

    def test_where_the_others_are_by_then(self):
        lead = keeper.LEAD_S
        self.assertEqual(self.entry((0, 40)), (0, 40 + lead, 0))
        self.assertEqual(self.entry((0, 95)), (1, 0, 5 - lead))                                  # this one is nearly over: the next, when it begins
        self.assertEqual(self.entry((0, 99)), (1, lead - 1, 0))
        self.assertEqual(self.entry((2, 500)), (2, 500 + lead, 0))                               # nobody knows how long it is
        self.assertIsNone(self.entry((3, 69)))
        self.assertEqual(self.entry(None), (0, 0, 0))

    def test_from_where_it_was_when_nobody_plays(self):
        self.assertEqual(self.entry((0, 99), places=()), (0, 99, 0))


class InStep(unittest.TestCase):
    """What a place of the house does when it compares itself with the others: no speakers, only the sums."""
    def compare(self, me, *others, steps=0):
        """Each: (song, seconds in it[, state]). Returns what it did: ("waits", s), ("jumps", song, s) or None."""
        did, now, sent = [], time.monotonic(), []
        p = jukebox.InRoom.__new__(jukebox.InRoom)
        p.where = lambda: {"state": "steady", "i": me[0], "zero": me[1] - now, "seconds": 100}
        p.others, p.steps, p.stepping, p.changed, p.over, p.todo, p.app, p.debug = list(range(len(others))), steps, False, 0, None, [], {"transportId": "t"}, lambda *_: None
        p.load = lambda i, at: did.append(("jumps", i, round(at)))
        p.c = types.SimpleNamespace(request=lambda *_: None, wait=lambda *_: None, control=lambda app, kind, timeout: sent.append((kind, time.monotonic())))
        answers = [{"state": (*o, "steady")[2], "i": o[0], "zero": o[1] - now, "seconds": 100} for o in others]
        with unittest.mock.patch.object(jukebox, "ask", lambda k, *_, **__: answers[k]):
            p.keep_step()
        if sent:
            self.assertEqual([k for k, _ in sent], ["PAUSE", "PLAY"])
            did.append(("waits", round(sent[1][1] - sent[0][1], 1)))
        self.assertLess(len(did), 2)
        return did[0] if did else None

    def test_who_is_ahead_waits(self):
        self.assertEqual(self.compare((0, 50.5), (0, 50)), ("waits", 0.5))
        self.assertEqual(self.compare((0, 50.5), (0, 50.2), (0, 49.9)), ("waits", 0.6))             # for the last of them
        self.assertEqual(self.compare((1, 0.2), (0, 99.9)), ("waits", 0.3))                         # it is in the next song already

    def test_who_is_behind_or_in_step_goes_on(self):
        for me, other in (((0, 50), (0, 50.5)), ((0, 50), (0, 49.9)), ((0, 99.9), (1, 0.2)), ((0, 50), (0, 45, "changing")), ((0, 50), (0, 45, "paused"))):
            self.assertIsNone(self.compare(me, other), (me, other))
        self.assertIsNone(self.compare((0, 51), (0, 50), steps=3))                                  # one that always stumbles does not stop the house

    def test_who_is_far_behind_jumps(self):
        self.assertEqual(self.compare((0, 20), (0, 50)), ("jumps", 0, 50))
        self.assertEqual(self.compare((0, 20), (3, 30), (3, 29.9)), ("jumps", 3, 30))
        self.assertIsNone(self.compare((0, 20), (3, 97)))                                           # the song there is nearly over: with the next one
        self.assertIsNone(self.compare((0, 50), (0, 20)))                                           # and the one ahead does not wait that long


class Names(unittest.TestCase):
    def setUp(self):
        self.t = test_music.tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        for k in ("CACHE", "ALIASES", "search"):
            self.addCleanup(setattr, rooms, k, getattr(rooms, k))
        rooms.CACHE, rooms.ALIASES = self.t.name + "/rooms.json", self.t.name + "/aliases"
        self.net = []
        rooms.search = lambda *a: rooms.remember({r["id"]: r for r in self.net}) or self.net

    def room(self, ident, name, host, **more):
        return {"id": ident * 32, "name": name, "host": host, "port": 8009, "model": "Nest Wifi point", "seen": int(time.time()), **more}

    def test_two_speakers_with_one_name(self):
        up, down, window = self.room("a", "Studio door", "192.168.1.11"), self.room("b", "Studio door", "192.168.1.12"), self.room("c", "Studio window", "192.168.1.13")
        self.net = [up, down, window]
        rooms.save(self.net)
        with self.assertRaisesRegex(rooms.NoRoom, "2 speakers are called Studio door"):
            rooms.find("Studio door")
        self.assertEqual(rooms.find("b" * 32), down)
        with open(rooms.ALIASES, "w") as f:
            f.write("door = " + "b" * 32)
        self.assertEqual(rooms.find("door"), down)
        self.net = [up, window]                                                           # it is unplugged, and forgotten: then the other one is not good enough
        rooms.save(self.net)
        with self.assertRaisesRegex(rooms.NoRoom, "not on the network"):
            rooms.find("door")
        self.net = [up, {**down, "name": "Studio hall"}, window]                         # one of them has another name by now
        rooms.save([up, down, window])
        self.assertEqual(rooms.find("Studio door"), up)

    def test_a_reset_speaker_at_the_same_address(self):
        rooms.save([self.room("a", "Green studio", "192.168.1.11"), self.room("c", "Studio window", "192.168.1.13")])
        rooms.remember({"b" * 32: self.room("b", "Studio door", "192.168.1.11")}, False)
        self.assertEqual([r["name"] for r in rooms.load()], ["Studio door", "Studio window"])

    def test_a_television_is_not_the_house(self):
        tv = self.room("b", "The Frame", "192.168.1.12", model="LS03D", screen=True)
        rooms.save([self.room("a", "Studio door", "192.168.1.11"), tv])
        self.assertEqual([r["name"] for r in house.everybody()], ["Studio door"])
        self.assertEqual(rooms.find("frame"), tv)                                       # by its own name it is there

    def test_words(self):
        rooms.save([self.room("a", "House studio", "192.168.1.11"), self.room("g", "Upstairs", "192.168.1.11", port=32207, model=rooms.GROUP)])
        self.assertIs(house.several("the whole house"), True)
        self.assertEqual(house.several("upstairs")["name"], "Upstairs")
        self.assertIsNone(house.several("studio"))
        rooms.save([self.room("a", "House", "192.168.1.11")])
        self.assertIsNone(house.several("house"))                                       # a speaker has that very name
        with open(rooms.ALIASES, "w") as f:
            f.write("party = everywhere")
        self.assertIs(house.several("party"), True)


if __name__ == "__main__":
    unittest.main(warnings="ignore")
