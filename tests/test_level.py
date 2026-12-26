"""The voice has a level of its own, also over music, and the knob turns only what is heard at that moment. Stand-in speakers: silent.
  .venv/bin/python -I tests/test_level.py [Class]      or: tests/run level"""
import json, os, re, signal, subprocess, sys, time, unittest
HERE = os.path.dirname(os.path.realpath(__file__))
sys.dont_write_bytecode = True
sys.path[:0] = [os.path.dirname(HERE), HERE]
import cast, level, standin, test_house, test_music                                                                  # noqa: E402
from test_house import BOOKCASE, DOOR, HALL, KITCHEN, SHELF, SUNG, WINDOW, tone                                                     # noqa: E402

MUSIC, VOICE = 0.3, 0.7                                 # the levels


class Levels(test_house.Dictating):
    """Six speakers in one team, and the replies are read at the door."""
    TEAMS = [[DOOR, KITCHEN, WINDOW, BOOKCASE, HALL, SHELF]]

    def setUp(self):
        super().setUp()
        self.first = [MUSIC, 0.2, 0.25, 0.35, MUSIC, 0.45]
        for s, x in zip(self.s, self.first):
            s.level = x
        self.replies(70)

    def replies(self, percent=None):
        """Sets where they are read, or tells how loud they are."""
        if percent is None:
            with open(self.tmp + "/replies") as f:
                return int(f.read().split("\n")[4])
        with open(self.tmp + "/replies", "w") as f:
            f.write("\n".join((test_house.ROOT + "/speaker", "pcm", "--or-here", "--volume", str(percent), "--", self.s[DOOR].ident)) + "\n")

    def reply(self, seconds):
        """As `say` does it. Returns when it is heard."""
        with open(self.tmp + "/replies") as f:
            words = f.read().split()
        p = self.start(*words[1:])
        p.stdin.write(tone(seconds, 5))
        p.stdin.close()
        self.until(lambda: self.spoken(), 9, "no voice")
        return p

    def players(self):
        """Where the voice for the door comes from, and the song: the team, or the door by itself."""
        return [self.team, self.s[DOOR]]

    def pieces(self):
        """All that was heard at the door, in its order: (from, to, a voice?, the sound)."""
        out = []
        for p in self.players():
            for (at, rate, pcm), url in zip(list(p.heard), list(p.names)):
                out.append((at, at + len(pcm) / 2 / rate, not SUNG.search(url), pcm))
        return sorted(out)

    def spoken(self):
        return [p for p in self.pieces() if p[2] and p[1] > p[0]]

    def level_at(self, k, t):
        return ([self.first[k]] + [x for at, x, _ in self.s[k].volumes if at <= t])[-1]

    def levels(self, since, until):
        """The levels that the door had in this time."""
        return {round(x, 2) for x in [self.level_at(DOOR, since)] + [x for at, x, _ in self.s[DOOR].volumes if since < at <= until]}

    def each_at_its_own(self, voice=(VOICE,), music=(MUSIC,)):
        """Not a moment of the song at the level of the voice, and none of the voice at that of the song."""
        pieces = [p for p in self.pieces() if p[1] > p[0]]
        self.assertIn(True, [p[2] for p in pieces])
        for a, b, said, _ in pieces:
            self.assertLessEqual(self.levels(a, b), set(voice if said else music), ("voice" if said else "song", self.s[DOOR].volumes, a, b, self.log()))
        self.assertEqual([k for k, s in enumerate(self.s) if s.level != self.first[k] and k != DOOR], [])
        self.assertEqual([round(x, 2) for s in self.s if s is not self.s[DOOR] for _, x, _ in s.volumes if x not in self.first], [])        # nobody else's was changed for a moment
        self.assertEqual([x for g in self.groups for x in g.volumes], [])

    def sings(self, level=MUSIC):
        """The song is back, at its level, and nothing is left behind."""
        self.until(lambda: self.pieces() and not self.pieces()[-1][2] and self.pieces()[-1][1] > self.pieces()[-1][0] and any(p.media and p.media["playerState"] == "PLAYING" for p in self.players()), 9, "the song does not come back")
        time.sleep(0.3)
        self.assertEqual((round(self.s[DOOR].level, 2), self.notes("volume-")), (level, []), self.log())

    def notes(self, kind="hush-"):
        return [n for n in os.listdir(self.tmp + "/run/speaker") if n.startswith(kind) and n.endswith(".json")]

    def turn(self, by, *more):
        return self.speaker("turn", "door", by, *more).out


class Leads(Levels):
    """The door leads the team: the voice goes by way of the team, and all others are muted meanwhile."""
    def test_the_voice_at_its_level_and_the_song_at_its_own(self):
        self.play()
        p = self.reply(1.5)
        self.assertEqual(p.wait(15), 0)
        self.sings()
        self.each_at_its_own()
        a, b = [p for p in self.pieces() if p[2]][-1], [p for p in self.pieces() if not p[2]][-1]
        print(f"{type(self).__name__}: from the voice back to the song {b[0] - a[1]:.2f} s; to the voice {[p for p in self.pieces() if p[2]][0][0] - self.pieces()[0][1]:.2f} s")
        self.until(lambda: not self.muted(), 3)

    def test_the_knob_while_it_speaks(self):
        self.play()
        p = self.reply(4)
        self.assertIn("the voice, volume 74%", self.turn("+4"))
        self.assertEqual((self.s[DOOR].level, self.replies()), (0.74, 74))                      # at once, and for the next ones
        self.assertIn("the voice, volume 66%", self.turn("-8"))
        self.assertEqual(p.wait(15), 0)
        self.sings()
        self.each_at_its_own(voice=(0.7, 0.74, 0.66))
        self.assertEqual(self.reply(0.8).wait(15), 0)
        self.sings()
        self.assertEqual(self.replies(), 66)

    def test_the_knob_while_the_music_plays(self):
        self.play()
        self.assertIn("what plays there, volume 34%", self.turn("+4"))
        self.assertEqual((self.s[DOOR].level, self.replies()), (0.34, 70))
        self.assertEqual(self.reply(0.8).wait(15), 0)
        self.sings(0.34)
        self.each_at_its_own(music=(0.3, 0.34))
        self.assertIn("what plays there, volume 26%", self.turn("-8"))                          # and after a voice it is the music's again
        self.assertEqual(self.replies(), 70)


class LeadsAndIsCutOff(Levels):
    def test_the_stop_key(self):
        self.play()
        p = self.reply(5)
        time.sleep(0.3)
        t = time.monotonic()
        p.send_signal(signal.SIGTERM)
        self.sings()
        self.each_at_its_own()
        self.assertLess([p for p in self.pieces() if p[2]][-1][1] - t, 0.4)

    def test_a_dictation_ends_it(self):
        self.play()
        p = self.reply(5)
        self.status("recording")
        self.until(lambda: self.s[DOOR].muted, 1)
        p.send_signal(signal.SIGTERM)
        self.sings()
        self.until(lambda: self.muted() == [DOOR], 1, "the others are heard again")             # right behind the beginning of the song
        self.assertEqual([m for _, _, m in self.s[DOOR].volumes if m], [True] * len([1 for _, _, m in self.s[DOOR].volumes if m]))
        n = next(i for i, (_, _, m) in enumerate(self.s[DOOR].volumes) if m)
        self.assertTrue(all(m for _, _, m in self.s[DOOR].volumes[n:]), "heard for a moment in the dictation")
        self.status("transcribing")
        self.nothing_left()
        self.each_at_its_own()


class LeadsAndTheMusicEnds(Levels):
    def test_the_player_is_killed(self):
        self.play()
        self.reply(6)
        self.assertEqual(self.s[DOOR].level, VOICE)
        units = self.systemctl("list-units", "--no-legend", "--plain", self.unit + "-team*").split()
        os.kill(int(self.systemctl("show", "-p", "MainPID", "--value", units[0])), signal.SIGKILL)
        self.until(lambda: round(self.s[DOOR].level, 2) == MUSIC and not self.notes("volume-"), 8, "it stays as loud as the voice")
        self.until(lambda: not self.muted(), 8)

    def test_the_music_is_stopped_while_it_speaks(self):
        self.play()
        p = self.reply(6)
        self.music("stop")
        p.wait(10)
        self.until(lambda: round(self.s[DOOR].level, 2) == MUSIC and not self.notes("volume-"), 8)


class LeadsAndIsTurnedOtherwise(Levels):
    def test_its_volume_is_set_while_it_speaks(self):
        self.play()
        p = self.reply(3)
        self.assertEqual(self.speaker("volume", "door", "20").out, "Studio door: volume 20%, as soon as the voice is over")
        self.assertEqual(self.s[DOOR].level, VOICE)
        self.assertEqual(p.wait(15), 0)
        self.sings(0.2)
        self.each_at_its_own(music=(0.3, 0.2))

    def test_somebody_turns_the_speaker_itself(self):
        """In the app, or by hand on it: also meant for what is heard then."""
        self.play()
        p = self.reply(3)
        c = cast.Cast(self.s[DOOR].host)
        self.addCleanup(c.close)
        c.set_volume(level=0.9)
        self.assertEqual(p.wait(15), 0)
        self.sings()


class Follows(Leads):
    """Another one leads: the team lets the door go, and it speaks by itself."""
    TEAMS = [[KITCHEN, DOOR, WINDOW, BOOKCASE, HALL, SHELF]]


class FollowsAndIsCutOff(LeadsAndIsCutOff):
    TEAMS = Follows.TEAMS


class FollowsAndTheMusicEnds(LeadsAndTheMusicEnds):
    TEAMS = Follows.TEAMS


class FollowsAndIsTurnedOtherwise(LeadsAndIsTurnedOtherwise):
    TEAMS = Follows.TEAMS


class BetweenTwoSongs(Levels):
    def test_the_music_goes_on_after_it(self):
        """The team is silent for more than a second there. That is not a pause."""
        self.team.HOLE = 3
        self.music("play", "short", "then", "low", "in", "house")
        self.until(lambda: self.team.media and self.team.media.get("idleReason") == "FINISHED")
        self.assertEqual(self.reply(0.8).wait(15), 0)
        self.sings()
        self.each_at_its_own()


    def test_it_comes_while_the_next_song_is_loaded(self):
        """The speaker tells the new song then, and still the place in the old one: the new one begins at its beginning all the same."""
        fetch = standin.Play.fetch
        self.addCleanup(setattr, standin.Play, "fetch", fetch)

        def slowly(play, url):
            if url.endswith("/1"):
                standin.Play.fetch = fetch
                time.sleep(2)
            return fetch(play, url)
        standin.Play.fetch = slowly
        self.music("play", "short", "then", "low", "in", "house")
        self.until(lambda: self.team.media and self.team.media["playerState"] == "BUFFERING" and self.team.media["media"]["contentId"].endswith("/1"))
        self.assertGreater(self.team.media["currentTime"], 1.5)
        self.assertEqual(self.reply(0.8).wait(15), 0)
        self.sings()
        self.until(lambda: len(self.pieces()[-1][3]) > 9600)
        self.assertLess(test_music.pitch(self.pieces()[-1][3][4800:9600], 300, 1200), 600)      # 300 Hz, and 100 more for each second
        self.each_at_its_own()


class Teams(Levels):
    """The house in two teams. The one that spoke meets the other one again at the same place of the song."""
    TEAMS = [[DOOR, HALL, SHELF], [KITCHEN, WINDOW, BOOKCASE]]

    def test_the_other_team_does_not_have_to_wait(self):
        self.music("play", "low", "then", "middle", "in", "house")
        self.until(lambda: all(g.media and g.media["playerState"] == "PLAYING" for g in self.groups))
        time.sleep(0.5)
        self.assertEqual(self.reply(1).wait(15), 0)
        self.sings()
        self.each_at_its_own()
        self.until(lambda: all(g.media["playerState"] == "PLAYING" for g in self.groups), 4)
        time.sleep(0.3)
        at = [g.play.at + 9 * bool(re.search(r"/1$", g.media["media"]["contentId"])) for g in self.groups]
        self.assertLess(abs(at[0] - at[1]), 0.3)
        self.assertFalse([k for _, k, _ in self.groups[1].log if k == "PAUSE"])


class ByItself(Levels):
    """Music in one room only, no team."""
    TEAMS = [[KITCHEN, WINDOW]]

    def players(self):
        return [self.s[DOOR]]

    def play(self, *songs):
        self.music("play", *(songs or ("low", "then", "middle")), "in", "door")
        self.until(lambda: self.s[DOOR].heard and self.s[DOOR].heard[-1][2])
        time.sleep(0.3)

    test_the_voice_at_its_level_and_the_song_at_its_own = Leads.test_the_voice_at_its_level_and_the_song_at_its_own
    test_the_knob_while_it_speaks = Leads.test_the_knob_while_it_speaks

    def test_the_song_under_the_voice_is_no_louder_with_it(self):
        """The voice at 70 % is much louder than the song at 30 %; what is under it stays as it would be with both at 30 %."""
        self.play()
        self.assertEqual(self.reply(1.2).wait(15), 0)
        said = b"".join(pcm for _, _, voice, pcm in self.pieces() if voice)
        song = max(test_music.part(said[4800:14400], hz) for hz in range(300, 1200, 100))
        self.assertLess(song, 8000 * 0.15 * 0.12)                                               # 22 dB less than the 16 dB under the song that it is without
        heard = song * 10 ** ((level.db(VOICE) - level.db(MUSIC)) / 20)
        self.assertTrue(500 < heard < 1500, heard)

    def test_a_voice_without_a_level_and_the_knob(self):
        """`speaker say` without --volume is at the level of the music. Turned meanwhile, it is the voice that was meant."""
        self.play()
        p = self.start("pcm", "door")
        p.stdin.write(tone(3, 5))
        p.stdin.close()
        self.until(self.spoken, 9)
        self.assertIn("the voice, volume 34%", self.turn("+4"))
        self.assertEqual(self.replies(), 70)                                                    # not a reply
        self.assertEqual(p.wait(15), 0)
        self.sings()


class ByItselfAndIsCutOff(ByItself):
    test_the_voice_at_its_level_and_the_song_at_its_own = test_the_knob_while_it_speaks = test_the_song_under_the_voice_is_no_louder_with_it = test_a_voice_without_a_level_and_the_knob = None
    test_the_stop_key = LeadsAndIsCutOff.test_the_stop_key
    test_a_dictation_ends_it = LeadsAndIsCutOff.test_a_dictation_ends_it
    test_somebody_turns_the_speaker_itself = LeadsAndIsTurnedOtherwise.test_somebody_turns_the_speaker_itself

    def test_the_connection_breaks_while_it_speaks(self):
        self.play()
        p = self.reply(4)
        for c in list(self.s[DOOR].clients):
            c.sock.shutdown(2)
        self.assertEqual(p.wait(15), 0)
        self.sings()
        self.each_at_its_own()


class ByItselfAndIsTurned(ByItself):
    test_the_voice_at_its_level_and_the_song_at_its_own = test_the_knob_while_it_speaks = test_the_song_under_the_voice_is_no_louder_with_it = test_a_voice_without_a_level_and_the_knob = None

    def test_paused_music(self):
        """Nobody hears it: a turn is for the next reply, and after that it is paused still."""
        self.play()
        self.music("pause")
        self.assertIn("the replies, volume 66%", self.turn("-4"))
        self.assertEqual((self.s[DOOR].level, self.replies()), (MUSIC, 66))
        self.assertEqual(self.reply(0.8).wait(15), 0)
        self.until(lambda: self.s[DOOR].media["playerState"] == "PAUSED")
        self.assertEqual((self.s[DOOR].level, self.notes("volume-")), (MUSIC, []))

    def test_fast_turning_adds_up(self):
        self.play()
        many = [self.start("turn", "door", "+4") for _ in range(6)]
        self.assertEqual([p.wait(15) for p in many], [0] * 6)
        self.assertEqual((round(self.s[DOOR].level, 2), self.replies()), (0.54, 70))
        p = self.reply(5)
        many = [self.start("turn", "door", "-4") for _ in range(5)]
        self.assertEqual([p.wait(15) for p in many], [0] * 5)
        self.assertEqual((round(self.s[DOOR].level, 2), self.replies()), (0.5, 50))
        self.assertEqual(p.wait(15), 0)
        self.sings(0.54)


class Silence(Levels):
    """No music."""
    TEAMS = [[KITCHEN, WINDOW]]

    def test_a_turn_is_for_the_next_reply(self):
        self.assertIn("the replies, volume 74%", self.turn("+4"))
        self.assertEqual((self.s[DOOR].volumes, self.replies()), ([], 74))
        p = self.reply(3)
        self.assertEqual(self.s[DOOR].level, 0.74)
        self.assertIn("the voice, volume 70%", self.turn("-4"))
        self.assertEqual((self.s[DOOR].level, self.replies()), (0.7, 70))
        self.assertEqual(p.wait(9), 0)
        self.assertEqual((self.s[DOOR].level, self.notes("volume-")), (MUSIC, []))

    def test_replies_without_a_level_get_one(self):
        with open(self.tmp + "/replies", "w") as f:
            f.write("\n".join((test_house.ROOT + "/speaker", "pcm", "--or-here", "--", "door")) + "\n")
        self.assertIn("the replies, volume 34%", self.turn("+4"))
        self.assertEqual((self.s[DOOR].volumes, self.replies()), ([], 34))

    def test_as_far_as_it_goes(self):
        self.replies(96)
        self.assertIn("100%", self.turn("+8"))
        self.replies(12)
        self.assertIn("10%", self.turn("-4"))
        self.assertIn("10%", self.turn("-4"))
        self.assertEqual(self.replies(), 10)

    def test_another_room_than_that_of_the_replies(self):
        self.assertIn("what plays there, volume 49%", self.speaker("turn", "kitchen", "+4").out)
        self.assertEqual((round(self.s[KITCHEN].level, 2), self.replies()), (0.49, 70))

    def test_somebody_elses_music(self):
        self.s[DOOR].start_app("CC32E753", "Spotify", {"mediaSessionId": 9, "playerState": "PLAYING", "media": {"contentId": "x"}})
        self.assertIn("what plays there, volume 34%", self.turn("+4"))
        self.s[DOOR].media["playerState"] = "PAUSED"
        self.assertIn("the replies, volume 74%", self.turn("+4"))
        self.assertEqual((self.s[DOOR].level, self.replies()), (0.34, 74))

    def test_a_voice_that_was_killed(self):
        p = self.reply(5)
        p.kill()
        p.wait()
        self.assertEqual(self.s[DOOR].level, VOICE)
        self.speaker("status", "door")
        self.assertEqual((self.s[DOOR].level, self.notes("volume-")), (MUSIC, []))

    def test_a_house_is_not_turned(self):
        self.assertIn("one room only", self.speaker("turn", "house", "+4", code=2).err)


if __name__ == "__main__":
    unittest.main(warnings="ignore")
