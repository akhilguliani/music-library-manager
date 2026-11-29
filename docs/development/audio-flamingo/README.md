# Audio / Music Flamingo via audio.cpp (experiment)

Local audio-language models that answer questions about a track in words
(style, vocals, language, instruments, mood). Experimental: not part of the
VDJ Manager pipeline. See the dev log (`../dance-tagging-devlog.md`) for
results and the plan to use them as a narrow, fixed-choice second opinion.

## Layout (outside the repo)

```
~/.vdj_manager/audiocpp/
├── bin/       # audio.cpp prebuilt macOS arm64 Metal release (v0.9.6)
└── models/    # GGUF models (not committed: 5-9 GB each)
```

`run_flamingo.sh` defaults to that location; override with `AUDIOCPP_HOME`,
`AUDIOCPP_CLI`, `FLAMINGO_MODEL`, `AUDIOCPP_BACKEND` (default `metal`).

## Install

```bash
mkdir -p ~/.vdj_manager/audiocpp/{bin,models} && cd ~/.vdj_manager/audiocpp
gh release download v0.9.6 -R 0xShug0/audio.cpp -p 'audio-v0.9.6-bin-macos-arm64-metal.tar.gz'
tar -xzf audio-v0.9.6-bin-macos-arm64-metal.tar.gz -C bin
xattr -dr com.apple.quarantine bin
bin/audiocpp_cli --list-devices   # should list the Apple GPU (MTL0)
```

Alternative: `brew tap 0xShug0/audio-cpp && brew install audio-cpp`.

## Models (Hugging Face `audio-cpp/Audio-Flamingo-GGUF`, no login)

| File | Size | Notes |
|------|------|-------|
| `music-flamingo-2601-q8_0.gguf` | 8.7 GiB | Music-specialised; ~11 GB RAM in use |
| `audio-flamingo-next-q4_k.gguf` | 5.1 GiB | General audio, half the memory |
| `audio-flamingo-3-q4_k.gguf` | 5.1 GiB | Older general model |

```bash
curl -L -C - -o models/audio-flamingo-next-q4_k.gguf \
  https://huggingface.co/audio-cpp/Audio-Flamingo-GGUF/resolve/main/audio-flamingo-next-q4_k.gguf
```

Licence: NVIDIA OneWay Noncommercial (personal use only).

## Run

```bash
# 90 s, 16 kHz mono excerpt (read-only on the source)
ffmpeg -nostdin -v error -ss 70 -t 90 -i "/path/track.mp3" -ac 1 -ar 16000 -c:a pcm_s16le x.wav

./run_flamingo.sh x.wav "Describe the instruments, rhythm, and mood." out.txt 512
FLAMINGO_MODEL=~/.vdj_manager/audiocpp/models/audio-flamingo-next-q4_k.gguf \
  ./run_flamingo.sh x.wav "Lead vocal: none, male, female or mixed?" out.txt 20
```

Many requests in one session avoid the ~30-35 s model load per call:

```bash
~/.vdj_manager/audiocpp/bin/audiocpp_cli --task asr --family audio_flamingo \
  --model ~/.vdj_manager/audiocpp/models/music-flamingo-2601-q8_0.gguf --backend metal \
  --request-sequence requests.json --out-dir out --log --metrics
# requests.json: {"requests":[{"id":"t1","audio":"/abs/x.wav","instruct":"...","max_tokens":40}]}
```

## Measured (Apple M2 Pro, 16 GB; Music Flamingo q8_0, 90 s excerpts)

- ~35 s model load, then per request ~2 s encoder + ~10 s prompt prefill +
  ~22 tokens/s decode (short fixed-choice answer ~12-16 s)
- Peak RSS ~11 GB: do not run alongside a full `analyze features` run

## Gotchas

- `--request-sequence` writes no per-request files; answers are the
  `text_output=` blocks in the `--log` output (split on `request_index=`).
- "JSON" answers come back as Python-style dicts; keys drift. Prefer
  fixed-choice questions with one short answer each.
- Lists can loop: add `--request-option repetition_penalty=1.15` and a small
  `max_tokens`.
- Long descriptions invent lyrics, BPM and key; DJ edits (e.g. zouk remixes
  of hip-hop/R&B) can be labelled by the original song's style.
