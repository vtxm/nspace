#!/usr/bin/env sh
# macOS / Linux: install the speech dependencies (PortAudio is needed by sounddevice).
set -e
PY="${PYTHON:-python3}"
DIR="$(cd "$(dirname "$0")" && pwd)"
case "$(uname -s)" in
  Linux)  command -v apt-get >/dev/null && ! ldconfig -p 2>/dev/null | grep -q libportaudio && echo "run: sudo apt install libportaudio2" ;;
  Darwin) command -v brew >/dev/null && ! brew list portaudio >/dev/null 2>&1 && brew install portaudio ;;
esac
"$PY" -m pip install -e "$DIR/.."
"$PY" "$DIR/setup_speech.py" "$@"
