#!/bin/bash
# Puts `speaker` and `music` in ~/.local/bin (links to this folder) and their one library, pinned with checksums, in .venv in this folder.
# Nothing is downloaded later. Undo: rm ~/.local/bin/{speaker,music}; rm -r ~/.cache/speaker; delete this folder.
set -eu
here="$(dirname "$(readlink -f "$0")")"; venv="$here/.venv"
command -v uv > /dev/null || { echo "uv is missing: https://docs.astral.sh/uv/"; exit 1; }
[ -x "$venv/bin/python" ] || uv venv -q --python 3.12 "$venv"           # 3.12: the last one with audioop
uv pip sync -q --require-hashes --python "$venv/bin/python" "$here/requirements.txt"
mkdir -p "$HOME/.local/bin"
for c in speaker music; do
  old=$(readlink -f "$HOME/.local/bin/$c" 2> /dev/null || true)
  [ ! -e "$HOME/.local/bin/$c" ] || [ "$old" = "$here/$c" ] || [ "${1:-}" = --replace ] ||
    { echo "there is a $HOME/.local/bin/$c already ($old); ./install.sh --replace takes its place"; exit 1; }
  ln -sfn "$here/$c" "$HOME/.local/bin/$c"; echo "installed: $HOME/.local/bin/$c"
done
command -v ffmpeg ffprobe > /dev/null || echo "music needs ffmpeg and ffprobe: they are missing"
