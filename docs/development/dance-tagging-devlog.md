# Dance Tagging & Elements — Dev Log

Running log for the dance-feel tagging, elemental tagging (Earth / Water /
Fire / Wind) and nested VirtualDJ folder export project. Branch:
`feature/dance-tagging-elements`. Each phase ends at a review checkpoint.

## Plan

| Phase | Scope | Status |
|-------|-------|--------|
| 0 | Baseline: tests, library stats, tag provenance | Done |
| 1 | Shared feature layer `features:v2` (`analyze features`) | Done, `3cc0094` |
| 1b | Online metadata layer `metadata:v1` (`analyze metadata`) | Done, `8e79fa6` |
| — | Long-run guards + `/simplify` pass over Phases 1-1b | Done, `5cfeed9` |
| — | Mixed In Key 11 on untagged tracks | In progress |
| 2 | Energy learned from MIK, two calibrations, compare mode | Next |
| 3 | Dance mood vocabulary, per-class thresholds | Built (preview); awaiting full-library calibration |
| 4 | Elements (`analyze elements`) + GUI sub-tab | Planned |
| 5 | VirtualDJ nested folder export | Planned |

## Decisions

- **Tag ownership:** the tool may only rewrite exact lowercase MTG-Jamendo
  class names plus `#bright` and `#unknown`. Hand tags (mixed case, e.g.
  `#ClearBeat`, `#Kiz`) and lowercase non-MTG tags (`#neo`, `#rnb`) are
  preserved. Future runs record exactly which tags the tool wrote.
- **Mixed In Key may write tags into audio files.** This is an explicit
  exception for MIK only; this project's code never writes audio files.
  MIK runs before the full feature run, because tag writes change mtime and
  invalidate cached features.
- **Energy:** learned from MIK energy, delivered with both a percentile
  1-10 spread and MIK's own scale, chosen at the Phase 2 checkpoint.
  Existing Grouping values are never overwritten without an explicit flag.
- **Metadata** is secondary evidence; a remix usually matches its original
  recording, whose metadata describes the source song.
- **Long runs** use cool-down pauses and a thermal guard; switch/reseat the
  drive cables before starting.

## Findings

### Phase 0 (15,220 tracks after skips)
- Energy clusters at 5-7 (83% of rated tracks); 18% have no energy.
- `#energetic` is on 39% of tracks, mostly from the old heuristic model
  (with `#bright`), not MTG-Jamendo.
- All database paths are `D:/...` and resolve to `/Volumes/MyNVMe/...`.

### Phase 1 pilot (200 tracks)
- Model inference is 1.4 s/track alone; TensorFlow already uses all
  cores, so 4 workers match 8 workers' throughput with 8 GB instead of
  11 GB peak. About 1.2 s wall per track, ~5 h for the library.
- No valence/arousal head exists for Discogs-EffNet (used MSD-MusiCNN).
- Discogs-400 has "Zouk" (Antillean) and Compas but no Kizomba.
- Danceability saturates (median 0.98); party, relaxed, arousal and the
  signal features spread well.
- A `.zip` in the database crashed a worker: non-audio files now skipped,
  worker crashes isolated.

### MIK and key analysis
- MIK energy is in 65% of eligible files' tags but rarely in Grouping.
- Rank correlation with MIK energy: party +0.69, brightness +0.64,
  relaxed −0.57, arousal +0.52, felt tempo +0.15, old Grouping +0.32.
- Major/minor from file keys agrees with VirtualDJ 86% of the time; the
  audio chroma estimate only 68%, so stored keys are preferred.

### Phase 1b pilot (200 tracks)
- 49 file-ISRC + 50 text matches confirmed, 15 review-only candidates,
  60 not found (mostly DJ edits), 26 retry while MusicBrainz was busy.
- ReccoBeats accepts ISRCs directly (no key); Sonovault's free tier is
  1,000 requests/month, so it is opt-in.

### Operations log
- 2026-11-28: MIK 11 fed 5,365 untagged files. The drive disconnected
  twice under sustained load. Every MIK-modified file was fully decoded
  with ffmpeg: none truncated (old rips show pre-existing bad frames).
  MIK was restarted and the 4,232 remaining files re-queued with a
  drive-aware feeder.

### `/simplify` pass over Phases 1-1b (4 parallel reviewers)
- Safety: the `D:/` catch-all moved out of `DEFAULT_PATH_MAPPINGS` (which
  `files remap --apply` uses to rewrite database paths) into a resolver-only
  `ANALYSIS_PATH_FALLBACKS`.
- New shared `batch_runner.run_tracks()`: sliding window instead of a
  25-track barrier, crash isolation, outage-epoch retry for drive dropouts,
  cool-downs and thermal guard. Cached tracks are filtered in the parent
  (a no-op rerun went from minutes to 0 s).
- Per-process AnalysisCache (was one per track, each running a full-table
  migration under the write lock); models skipped when essentia is absent.
- Loudness: one K-weighting per window, O(N) block powers (removed a
  ~130 MB temporary per track per worker).
- Metadata: ReccoBeats batched 40 ISRCs/request (~75-100 min -> ~3 min over
  the library), MusicBrainz records memoised, fresh entries skipped without
  reading tags, shared per-service rate limiters with the old mood code.
- Deferred: MTG mood backend reading cached model outputs (changes mood
  scores; Phase 3), GUI workers on `run_tracks`, HTTP keep-alive.

### Operations log (continued)
- 2026-11-28 23:0x: second drive disconnect; MIK recovered on its own. All
  475 files touched since the retry verified with ffmpeg (none truncated).
  Agreed: one more disconnect -> stop and reconfigure; switch cables before
  the long feature run, which will use cool-down pauses.

### Phase 3 draft (vocabulary, 200-track pilot)
- Raw MTG scores are tiny and skewed (love median 0.11; sexy max 0.044),
  so a global 0.1 threshold cannot work. Draft blends library-percentile
  MTG groups, binary heads and signal features per tag, with per-tag
  thresholds set from a target library share.
- User feedback: number of tags must be threshold-based (no fixed cap),
  with more information for set building. Added voice/instrumental and
  vocal-gender heads before the full run (gender is unreliable on high
  male voices: experimental, strong thresholds only).

### Phase 3 build
- Approved: threshold-based tag counts, plain hashtags, suggested names,
  and a local tag version history.
- `analyze dance-tags` (preview default, `--apply`), `analyze tag-history`,
  `~/.vdj_manager/tags.db`.
- `/simplify` (4 reviewers) before commit: ownership per vocabulary family
  (so elements and dance never delete each other's tags), calibration keyed
  on vocab+features+models (the new vocal heads would otherwise never fire),
  legacy mood tags stripped only on a track's first run (later hand-typed
  `#happy` survives), shared `prepare_run`/`apply_run` service and generic
  `Vocabulary` for Phase 4, scope-only loading for `--sample`, one
  percentile pass per track, batched history writes, `files remap` keeps
  history in step, one shared legacy tag set.
- Preview on 226 cached tracks: shares on target, 1-7 tags per track.
- MIK: second retry tagged only 35 of 350; 315 + 100 WMA remain without MIK
  data (Phase 2 scores them from audio features).

### Experiment: audio.cpp + Music Flamingo 2601 (q8_0, 9.3 GB)
- Prebuilt audio.cpp v0.9.6 Metal release; model from
  `audio-cpp/Audio-Flamingo-GGUF` (not gated; NVIDIA non-commercial).
- Runs on Metal (M2 Pro), peak RSS ~11.3 GB; ~30 s model load, then
  ~16 s per track for a short JSON answer, ~35 s for a description
  (whole library ~65-70 h).
- 3-track test: kizomba identified correctly and in detail; the zouk remix
  was called "Melodic Trap" with invented lyrics; Hindi film song roughly
  right. "JSON" answers are Python-style dicts, keys drift, one looped
  until a repetition penalty was added.
- Verdict so far: not reliable for zouk/kizomba sub-style; plausible for
  vocals, language, instruments and mood. Next: 10-20 zouk/kizomba tracks
  with a fixed label list, and Audio Flamingo Next q4_k (half the memory).

### MIK import v2
- `analyze mik`: MIK file tags (cached) + MIK collection (live) incl.
  energy segments; Camelot/standard keys. 300-track check: 98% have MIK
  energy, 181 with segments; collection grew to 10,197 entries.
- `/simplify`: old `MixedInKeyReader` now wraps the new reader (fixes WAV/
  AIFF for `import-mik` and the GUI); shared `files/tag_io`; only tag reads
  cached so collection updates are never stale; NFC path matching with a
  match-rate report; 4 readers and batched cache writes (drive-friendly).
- Full feature run started 01:17 with cool-downs; survived the First Aid
  unmount (waited 30 s, resumed). Under the run's memory load, swap fills
  and the single-process test suite aborts randomly; chunked runs pass.
- Flamingo follow-up experiment deferred by the user.

## Commits

| Commit | Summary |
|--------|---------|
| `3cc0094` | Phase 1: shared audio feature layer (`features:v2`) |
| `8e79fa6` | Phase 1b: online metadata layer (`metadata:v1`) |
| `5cfeed9` | Long-run guards + `/simplify` pass (runner, cache, loudness, metadata batching) |
| `8140994` | Voice/instrumental and vocal-gender heads |
| `e69debc` | Phase 3: threshold-based dance tags + tag version history |
