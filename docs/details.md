# Details

How it behaves, how it works, and what was measured. `speaker --help` and `music --help` list the commands. The files of your own are in
`~/.config/speaker/`: `rooms`, `far`, `music-folder` and `lists/`; none is needed.

## Rooms
A room is a part of a speaker's name, or a word from `~/.config/speaker/rooms`: `desk = Studio shelf`, where the right side is a part of a name or, safer, the
speaker's identity (in `~/.cache/speaker/rooms.json`): it stays when a speaker is renamed or two have one name. A word that fits several
speakers gets the question back which one is meant. Names and addresses are found on the network; none are built in.
`~/.config/speaker/far` lists the identities of speakers the desk microphone can't hear: a dictation does not mute those. Every speaker counts by itself, also in a
team: the identity of a group means nothing there. It is read when the music starts, or when somebody joins or leaves the team.

## The whole house (`speaker say house "..."`, `music play ... in house`)
- **house, everywhere, all, whole house** mean every speaker; the name of a speaker group from the Google Home app, or a part of it (upstairs), means its members. For `say`,
  `play`, `volume`, `mute`, `pause`, `resume`, `stop`, `list`, `status` and `music`. `replies` and `everything` take one room only.
- **A group is not always one team.** Its speakers find each other by themselves, and when they don't, each part answers to the group's name with a leader of its own. So nobody
  is believed: `house.py` asks every speaker (0.3 s for all) whether it leads a team and who belongs to it. One team gets the sound once and keeps step by itself. Several teams,
  and speakers in none, all get it at the same time, are held, and start on one word.
- **Floors before the group of all:** with a group for each floor (Upstairs, Downstairs), `house` is made of their teams, and whoever has fallen out of its floor's team plays by itself.
  In a group of all, the sound goes from its leader to all others and may cross a weak Wi-Fi link between the floors twice; ours stuttered. It is taken only when there are no two floors to put together. Who belongs to a floor is remembered
  (`belong` in rooms.json), and one that is in no team of it for less than ten minutes still does.
- **While music plays, somebody watches** (`keeper.py`, user unit `music-keep-…`, one for each `music play … in house`, there as long as the music is). It asks no list but the speakers
  themselves: who plays neither with a team of ours nor by itself for 2 s gets the music again, at the place in the song where the others are. With pretend speakers: 7 to 11 s until all play again,
  at most 20 ms apart. One that did not answer at the start is taken in when it is back. What somebody stopped, closed in the app or gave another sound is left alone.
- **A speaker that joins a team while it plays, plays along by itself** (a real one did, twice, some 4 s after the start). So nothing is started again then; the player only
  notes who belongs to it now (every 2 s), for `music what`, for muting, and for who gets the files.
- `speaker list house` says in one sentence whether it is one team, and who is missing.
- An announcement goes over music that plays from here, in the rooms that have it. A speaker with somebody else's sound is left out, and said.
- **A reply in a room whose group plays music.** When this speaker leads the team, the team plays the mix and the other members are muted that long, because a sound of its own on one
  member ends the group's music for all of them. When another one leads, the sentence would go by way of the leader, and may come out in pieces when its Wi-Fi is bad (it happened once): so the
  team lets go, this speaker says it by itself with the song under it, and the team goes on 2 s later at the place where the rest of the house is. Nobody can choose who leads: the speakers settle that. When a reply stays on the headphones, a note on the screen says why.
- Music in several teams is compared every 6 s: who is more than 0.15 s ahead pauses for that long, at most three times a song. Measured on two real speakers: one put 0.88 s off was
  3 to 25 ms off after one pause. Rooms named one by one (`in kitchen, office`) are only started together. When the leader of a team goes away, the music goes on with the new one.

## How it works
- `speaker say` runs your `~/.local/bin/say` with `SAY_PLAYER` set to `speaker pcm <room>`, which takes the raw sound instead of `paplay`. `extras/say` is a
  small one and says at its top what any other must do.
- The speaker fetches the sound from this process, from memory: port 8767 (or the next free one, up to 8776), one random address, only
  for the speaker's own address, only while it plays. Nothing is written to disk.
- `speaker replies <room>` writes `~/.cache/speak-replies.player`; a program that reads aloud (ours reads
  an AI assistant's answers; it is not published) hands its lines to `say` as `SAY_PLAYER`. `off` removes the file. When the room is busy, muted or gone, the reply is read on this computer.
- **A minute after its last sound the player on the speaker is closed** (`closer.py`, `SPEAKER_CLOSE`), also when the sender was killed: a small
  systemd user service per room, `speaker-close-…`, there only while a player is open. Whoever plays holds a lock on the room, so nothing is
  closed under a sentence that is just beginning. What somebody else plays is left alone.
- A remembered address is used at once and checked at the same time (name and identity), so no sentence lands in another room.

## All the sound of this computer (`speaker everything office | off | toggle office`)
- A service of its own (systemd user unit `speaker-everything`, made when it is switched on: nothing to install) owns two outputs of this
  computer: one becomes the default output, one is for the voice (`speaker replies`). It mixes them and sends them live, as Chrome sends the sound of a
  tab: Opus in RTP over UDP, encrypted (`mirror.py`), mono, about 0.16 Mbit/s, 3 to 4 % of one core.
- **Delay: 0.44 s** from this computer's output to a microphone on the desk. 0.15 s of it is ours to choose (`DELAYS`): in 12,000
  packets the slowest took 0.127 s. The rest is in the speaker. If packets come late, it goes to 0.25 s by itself, then 0.4 and 0.6.
- **It always ends on the headphones.** The outputs exist only while the service lives, so none can stay behind silent. After it, however it
  ended, systemd runs `speaker everything --tidy`: the output chosen before is set again, and the speaker is not left muted. It ends by
  itself when the speaker is silent for 3 s or plays something else, after sleep, at logout, when another output is chosen in the settings,
  or when it hangs (6 s). A notice and a few words on the headphones say so.
- **10 minutes without any sound:** the speaker is let go, so that it is free and no packets are sent all night. The next sound takes it
  back in 0.2 to 0.5 s. That sound is kept and comes that much later, until the next moment of silence.
- **The voice** (`speaker replies`): on the speaker it joins the live sound, and the music goes down by 16 dB while it speaks. On the
  headphones it is moved there as it starts: its first 0.1 s can come out of the speaker.
- **While a dictation records** (see below) the speaker is muted; it falls silent 0.3 s later.
- `journalctl --user -u speaker-everything` tells why it ended.

## Music (`music play trico quest in kitchen`)
- **Index** (`library.py`): every file in the music folder (`~/Music`, or the one line in `~/.config/speaker/music-folder`), by its tags and its folders, in `~/.cache/speaker/music.json`. Each `play` and `find`
  looks for new files first and asks ffprobe only about those. Files that begin with a dot are left out, also what rsync is still writing.
- **Matching:** letters, sounds and word order, for artists, albums, songs and folders; "Trico quest", "tupac", "fifty cent" work. Under a
  certain likeness it says what comes closest instead of playing something.
- **In a room** (`jukebox.InRoom`, user unit `music-<id>`): the speaker fetches the files itself from a web server in that service, which answers only this
  speaker, at a random address, and only with songs of the queue. What the speaker can't play (wma, old mpeg) becomes FLAC on the way.
- **Songs equally loud** (`loudness.py`): in our collection the files differ by up to 26 dB. How loud a song is as a whole (EBU R128) and its true peak are measured once, beside the
  music at the lowest priority: the next three songs, then the one that plays, or all with `music measure` (about 2 s of one processor core for a song; it may be ended and goes on
  where it was). The results are in `~/.cache/speaker/loudness.jsonl`. Each song is played at -14 LUFS (`MUSIC_LUFS`); a quiet one goes up only as far as its peak stays below -1 dB,
  and nothing goes down for its peak alone. An mp3 is not converted: the level that each of its frames carries is changed, in steps of 1.5 dB, in 0.02 to 0.1 s; its size and every place
  in it stay as they are. Other kinds become FLAC when they need more than 1 dB (1 to 2 s for a song, done while the one before it plays). Your files are only read.
  A song that has not been measured plays at once, as it is, and does not change while it plays. The song under the voice and the music on this computer follow the same measure.
  `MUSIC_LUFS=off` in the service's environment leaves all as it is.
- **The voice over it:** the speaker plays one thing at a time. So the voice goes out in pieces with the song mixed under it 16 dB lower, and
  the song is queued behind the last piece, from the place it has reached by then.
- **The voice has a level of its own, also over music** (`level.py`): `--volume` of the replies. The song stops, the level changes, the voice speaks, the level goes back, the song
  begins again; so neither is heard at the level of the other. With pretend speakers it is silent for 0.2 s before the voice and 0.4 s after it (0.1 s when no level is
  given). What is under the voice is turned down by as much as the voice is louder, by the curve of the Cast software (`CURVE`; not measured on a real speaker). Only the speaker
  that speaks is changed. Its old level is noted in a file: when the player is killed, `music --tidy` or the next command puts it back.
- **A knob or a key** (`speaker turn <room> +4`) is for what is heard there at that moment: a voice (at once, and the next replies; the music comes back as it was), else what
  plays there (this speaker only), else, without any sound or with the music paused, the next replies. With `speaker everything` on there is one level for all of it.
- **While you dictate, only the speakers near the microphone are silent**, not their team (`jukebox.Near`): each of them has a connection of its own, always open, and a look
  every 20 ms. With pretend speakers the command goes out 4 ms after the key (before: 30). If that connection is gone, a new one takes 0.2 s, or 1.2 s when it is open but
  dead. One that joins the team meanwhile is silent after about half a second; one that falls out stays silent until the dictation is over. What was muted by hand stays so.
  A reply that is for one speaker mutes the others by the same way, so neither undoes what the other did.
- A room's first music since the computer was started is not louder than 50 %. After that the volume is left alone.
- **On this computer** (`jukebox.Here`, unit `music`): ffmpeg into paplay, at 45 % the first time. It goes down while the voice comes out of the
  same output. With `speaker everything` on, it goes to that speaker with the rest.
- **Several rooms** (`in kitchen, office`): each gets the queue and is told to start at the same moment: 10, 59 and 145 ms apart with two rooms, a different number at every start,
  and steady to 2 ms while a song plays. That is an echo within one room, fine between rooms. In step is what a speaker group is for.
- **An update counts from the next `music play` on:** a service that still runs older code is replaced then, not given the new queue.
- **Lists:** `music play X then Y then Z` is one queue. `music save chill` keeps what plays now, `music play the chill list upstairs` plays it (m3u files in `~/.config/speaker/lists`).

## Programs it listens to
Two files in `$XDG_RUNTIME_DIR` let other programs of yours tell it to be quiet. Without them nothing happens.
- `dictate/status` holds the word `recording` while a microphone listens (with the recorder's number in `dictate/rec.pid`, and `dictate/rec.wav` on its command line): the speakers near the
  microphone are muted.
- `glass-live/session.json` is there while somebody looks and talks through a Google Glass ([glass-live-view](https://github.com/thiagorobert/glass-live-view)): music pauses, and a
  silent copy of the speech goes to an output `speaker_copy`, so that an echo remover knows it.

## What the speaker does (Nest Wifi point, measured)
- A sound without an end starts only with 2 s in hand, and stops for more when less is left. A complete one starts 0.1 s after it is asked
  for, the next in its queue 0.08 s after the end of one. So speech goes out as a queue of complete WAVs, cut at pauses.
- A sentence starts 0.08 s after it is sent when the player is open, 0.26 s when it was closed, and up to 1.3 s when it was closed only a few seconds
  ago. With a bad Wi-Fi link (ping 0.7 s, packets lost) both take 2 to 9 s. By itself the player closes after 5 minutes.
- From a song to the voice 0.1 s, from the voice back into the song 0.05 to 0.15 s. It keeps to `startTime`. For about 2 s after such a change the position it
  reports is wrong (0, or the start), so ours is counted from the moment it said PLAYING.
- Sound is heard 0.15 s after "PLAYING", and for 0.3 s after "STOP". Muting begins 0.2 s after the command, 0.3 s to silence; back in 0.2 s.
- An idle speaker says nothing on its connection by itself, but it answers a PING.
- **A group** (six speakers, silent): it is its leader at another port, and only the leader fetches the sound. Open after 0.08 s, a held sound ready after 0.22 s, playing 0.04 s after
  PLAY, but 1.36 s from one piece of a queue to the next (one speaker alone: 0.08 s). So an announcement goes to groups as one piece, not as a queue.
- **Six speakers without a group:** held and then started together they begin 26 to 43 ms apart in three rounds of six, and 117 to 205 ms in the other three, where one or two
  came late. Just told to play: 380 ms.
- **SEEK in an mp3 is coarse**, up to 1 s beside the place (the file's index has 100 marks). A pause is exact to 10 to 17 ms, also on a group.
- A member of a playing group shows the app `705D30C6`, its leader `531A4F84`; muting one member leaves the group alone.

## Files
| File | What |
|---|---|
| `speaker`, `music` | the commands |
| `cast.py`, `mirror.py` | the protocol; live sound (Cast streaming) |
| `rooms.py`, `house.py` | which address is which room; many speakers as one: teams, and one start for all |
| `stream.py` | the web server for one speaker, and the cutting of speech |
| `jukebox.py`, `library.py` | the services that play music; index and matching |
| `loudness.py` | how loud a song is, and an mp3 louder or quieter |
| `everything.py` | the service for all the sound |
| `level.py` | the levels of the voice and of the music on one speaker |
| `closer.py`, `keeper.py` | closes the idle player; sees to it that music plays on every speaker |
| `standin.py`, `tests/soundbox.py` | for the tests: a pretend speaker, and a sound system of its own |
| `tests/run [part]` | all tests, or one of `speaker music everything house dictating kept level`: 10 s to 2 minutes each |
| `tests/real_house.py <room>` | plays a song of silence on your real speakers for a minute and tells what they did |
