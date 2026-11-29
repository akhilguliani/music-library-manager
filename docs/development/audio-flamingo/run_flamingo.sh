#!/usr/bin/env bash
# Run an Audio/Music Flamingo model (audio.cpp, Metal) on one audio file with one prompt.
# Usage: run_flamingo.sh <audio-file> "<prompt>" <out.txt> [max_tokens]
# Any input format is accepted; non-WAV input (or WAV with other rate/channels) is
# converted to a temporary 16 kHz mono WAV with ffmpeg (source file is only read).
# Writes the model's text answer to <out.txt>, the framework log to <out.txt>.log,
# and /usr/bin/time -l stats (incl. "maximum resident set size") to <out.txt>.time.
set -euo pipefail
HOME_DIR="${AUDIOCPP_HOME:-$HOME/.vdj_manager/audiocpp}"
CLI="${AUDIOCPP_CLI:-$HOME_DIR/bin/audiocpp_cli}"
MODEL="${FLAMINGO_MODEL:-$HOME_DIR/models/music-flamingo-2601-q8_0.gguf}"
BACKEND="${AUDIOCPP_BACKEND:-metal}"

[ $# -ge 3 ] || { echo "usage: $0 <audio> <prompt> <out.txt> [max_tokens]" >&2; exit 2; }
AUDIO="$1"; PROMPT="$2"; OUT="$3"; MAXTOK="${4:-512}"

TMP=""
cleanup() { if [ -n "$TMP" ]; then rm -f "$TMP"; fi; }
trap cleanup EXIT
if [[ "$AUDIO" != *.wav ]]; then
  TMP="$(mktemp -t flamingo).wav"
  ffmpeg -nostdin -v error -y -i "$AUDIO" -ac 1 -ar 16000 -c:a pcm_s16le "$TMP"
  AUDIO="$TMP"
fi

/usr/bin/time -l -o "$OUT.time" \
  "$CLI" --task asr --family audio_flamingo \
    --model "$MODEL" --backend "$BACKEND" \
    --audio "$AUDIO" \
    --request-option "instruct=$PROMPT" \
    --request-option "max_tokens=$MAXTOK" ${FLAMINGO_EXTRA:-} \
    --text-out "$OUT" --log --metrics >"$OUT.log" 2>&1

echo "== $(grep -E 'real|maximum resident' "$OUT.time" | tr -s ' ' | paste -sd ';' -)"
cat "$OUT"; echo
