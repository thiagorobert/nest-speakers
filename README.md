# nest-speakers

Two commands for Linux, `speaker` and `music`, that use Google Nest speakers (and other Cast speakers) as loudspeakers of your
computer: say a sentence in a room, play your own music in the whole house, or send all the sound of the computer to one room.
No cloud and no account; everything stays on your own network.

    speaker say kitchen "Dinner is ready."
    music play a tribe called quest in house
    speaker everything office

## Why

Our old Google Nest Wifi was replaced by another Wi-Fi system. Its "points" have a good loudspeaker inside, and after a reset the
Google Home app still sets them up as plain speakers. So six speakers would have gone into a box, and an AI assistant on the desk
computer had a voice that only the headphones could play. The first command just said one sentence on one speaker. Then came music, then the
voice over the music, then the whole house, and most of the work went into keeping six speakers together.

## How it was useful

- The assistant's answers come out of the speaker on the desk, usually 0.1 to 0.3 seconds after the first words are ready, also
  over music. The voice has a level of its own there, and the music comes back as loud as it was.
- Six old speakers play our own music in the whole house. Without a group they start 26 to 43 ms apart at best, 0.2 s at worst;
  with a group they keep step by themselves.
- Loud and quiet songs play about equally loud: ours were up to 26 dB apart. Each file is measured once and never changed.
- Speaker groups fall apart now and then, in the middle of a song too. A small watcher brings a silent speaker back, in tests
  after 7 to 11 seconds and at the right place in the song.
- All the sound of the computer can go to a room, with a delay of 0.44 s: fine for music, not for films.

## What you need

- Nest or other Cast speakers, already set up with the Google Home app, in the same network as the computer.
- Linux with systemd and PipeWire (or PulseAudio), `ffmpeg`, `libopus`, and [uv](https://docs.astral.sh/uv/), which fetches Python 3.12 if you have none.
- For `speaker say`: a voice. A small one with `espeak-ng` is in `extras/say`; it sounds like a robot. How to use a better one is
  written in that file.
- A firewall must let the speakers in: TCP ports 8767 to 8776, only from your own network.

## Start

    git clone https://github.com/thiagorobert/nest-speakers && cd nest-speakers
    ./install.sh                                  # makes .venv here, and links in ~/.local/bin (must be in your PATH)
    speaker list                                  # your speakers and the short names to use
    speaker volume kitchen 30
    speaker play kitchen some.mp3

    ln -s "$PWD/extras/say" ~/.local/bin/say      # only if you have no `say` yet
    speaker say kitchen "Hello."

    echo ~/Music > ~/.config/speaker/music-folder # only if your music is somewhere else (mkdir -p ~/.config/speaker first)
    music play some artist in kitchen
    music measure                                 # once, may take hours: how loud each song is. Also happens bit by bit while you listen

`speaker --help` and `music --help` list all commands. Names of your own for rooms, groups, how it works and what was measured:
[docs/details.md](docs/details.md).

Tests: `tests/run`, about five minutes, silent, with pretend speakers. A few check the timing and fail now and then on a busy computer:
repeat those alone.

## What it can't do

- Use the microphones of the speakers. Only Google can.
- Set up a speaker, or make a group: that is done in the Google Home app.
- Play from Spotify or other services; only files and web addresses.
- Promise anything: the speakers' protocol is not documented by Google and may change with any update.

It was used in one house, with six Nest Wifi points. Written with Claude (Anthropic's AI), which did most of the typing. Google, Nest and
Chromecast are trademarks of Google; this project is not affiliated with Google. MIT license, see [LICENSE](LICENSE).
