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
| 2 | Energy learned from MIK, two calibrations, compare mode | Applied: spread + overwrite (run #2) |
| 3 | Dance mood vocabulary, per-class thresholds | Applied (run #1) |
| 4 | Elements (`analyze elements`) + GUI sub-tab | Applied (run #3, `elements-v2`); GUI sub-tab pending |
| 5 | VirtualDJ nested folder export | Filter folders applied (`export folders`); ordered play lists + style split after Phase 6 |
| — | Labeling tab (generic label tasks; Elements trains on answers) | Done |
| 6 | Label-trained classifiers on cached EffNet embeddings (style, set moment, valence/speech, personal tags) | Style built (`analyze style`, preview); personal tags in progress; set moment / valence later |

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

### Phase 5 design decision (VDJ folders)
- User chose **parallel views + filter folders**: three top-level views
  over the same tags (Elements / Feelings / Set Moments, each split by
  Zouk / Kizomba family / Fusion & other) plus a small curated Combos/
  folder from config, instead of one combinatorial nested tree.
- Filter folders (dynamic, self-updating) for browsing and combos; static
  ordered lists (felt BPM, then Camelot) for ready-to-play paths.
- Format confirmed from the user's own files: filter folder =
  `<FilterFolder filter="..." scope="database" />`; static list =
  `<VirtualFolder><song path=... /></VirtualFolder>`; nesting =
  `Name.subfolders/` with child `.vdjfolder` files and an `order` file.
  User filters already use contains / or / and / parentheses.
- To verify first (VDJ closed, backups taken): the exact User 2 field name
  (`User 2 contains '#tag'` per forum examples) with one test filter.
- Flamingo role: tie-break feeling and set moment only.

### Flamingo 20-track fixed-choice test (both models)
- 20 tracks (7 zouk, 5 kizomba family, 8 other) x 4 fixed-choice questions
  (style / vocals+language / feeling / set moment), one session per model.
- Format: 100% of answers used an allowed word for both models, so the
  fixed-choice approach does fix parsing.
- Content:
  - Zouk: Next 0/7 (calls it tarraxinha/bachata); Music Flamingo 1/7.
  - Kizomba family: 4/5 for both, almost always "tarraxinha".
  - Other styles: Music Flamingo good (country, R&B, reggaeton, Bollywood,
    afrobeats); Next weaker.
  - Feeling mostly "romantic"/"joyful"; moment "peak" for 17-20 of 20.
  - Vocals "none" on sung tracks; languages invented (Norwegian, Cebuano).
- Cost: Next ~13.4 s/request at 9.5 GB RSS; Music Flamingo ~12.1 s at
  12.6 GB. The q4 model is neither faster nor half the memory in practice.
- Verdict: **parked**. Neither fills gaps or breaks ties. Feeling folders
  come from the audio dance tags. Zouk vs kizomba is planned as a personal
  classifier on cached EffNet embeddings trained on the user's own folders
  and genres.
- audio.cpp binaries and models moved to `~/.vdj_manager/audiocpp/`.

### Full feature run (complete)
- 13,466 computed + 1,729 cached in 6 h 03 m (4 workers, 44 cool-downs of
  180 s every 300 tracks); one drive blip (01:21, 10 s), survived.
- 9 failures:
  - 4 damaged WAV rips that decode as digital silence after the intro
    (ffmpeg agrees). These now fail with a clear "Silent audio" error
    instead of a log10(0) "math domain error".
  - 3 MP3s with no decodable audio, 1 empty error, and 1 transient decode
    error ("list has no mean") that succeeds on re-run.
- Full single-process test suite: 1442 passed once the run finished.
- Follow-up: 226 entries cached before the vocal heads existed are now
  detected as stale (`model_output_keys`) and upgraded on a plain resume.
  The remaining two failures were also damaged files: one MP3 decodes for
  only 0.7 s (now rejected below `MIN_DECODED_SECONDS` = 10), and one is a
  broken MP4/DASH fragment named `.mp3` (the error now shows
  `NoBackendError` instead of a blank message). Final: 15,195 tracks with
  complete features, 9 damaged files listed for replacement.

### Phase 3 checkpoint and database safety
- Full recalibration (15,195 tracks, calibration #2). 30-track sample
  (zouk / kizomba family / other) reviewed with the user. Hand tags kept,
  legacy tool tags removed. `#female-vocal` (Bruno Mars) and
  `#instrumental` (vocal remix) misfired, so both were tightened to 6%.
- The local database.xml (written by VirtualDJ on 2026-11-28) has ~144
  lines of an older file after `</VirtualDJ_Database>`. Our save is atomic
  (temp file + `os.replace`) and the last local backup we made is from Feb,
  so the tool did not write it. Left untouched at the user's request; the
  user may validate VDJ's own behaviour later.
- MyNVMe database: load + save is byte-identical (22.9 MB, 16,191 songs).
  A rehearsal apply on a copy changed only `User2` attributes (15,195
  lines, zero other differences), and the result kept CRLF line endings,
  the declaration and the ending.
- New safeguards: `save()` verifies its output parses with the same song
  count before replacing the file, and `--apply` refuses while VirtualDJ
  is running.
- Applied (run #1, calibration #3): 41,829 tags added, 21,925 legacy tags
  removed, no hand tags removed; written file checked against the
  automatic backup (only `User2` differs).
- The user opened and closed VirtualDJ: no repair prompt, and the tags
  are visible. VDJ's save on quit was **byte-identical** to our output.
  VDJ also re-saved the local database unchanged, tail included, which
  doesn't settle whether the tail is intentional.

### Phase 2 build (energy)
- Exploration on 14,793 tracks with MIK energy and features. Rank
  correlation (5-fold): hand-crafted features 0.77, embedding 0.79, both
  0.81. MIK segment mean vs track energy: 0.93. Current Grouping agrees
  with MIK on only 3,682 of 12,148 tracks (it mostly comes from the old
  energy tool).
- `analyze energy-scale`: numpy ridge (no new dependency), CV alpha
  (1000), stored as a calibration. First spread attempt clipped nudges at
  ±0.49, so ties piled up and the deciles split unevenly (529 vs 2,511).
  Smooth tanh nudges plus a small model term fixed it: 1,516-1,522 per
  level, no MIK level violated.
- User request: normalise legacy `Energy N` Grouping text to `N` (119
  eligible tracks; 7 more are in skipped folders). `Tags.energy_level` now
  range-checks the legacy form too.
- `/simplify` (4 reviewers): vectorised design matrix; fold Gram matrices
  derived from the full one; scaling folded into the weights; dance_vocab
  quantile helpers reused; guard and backup moved to
  `core.database.prepare_write`; scale stored in a new `runs.params`
  column (migrated automatically) instead of the version string; simpler
  `plan_energy`. Skipped: a generic load-or-fit helper (Phase 4 reuses
  `prepare_run`), CLI path duplication (predates this work), double
  predict (under 1 s). Preview now runs in 6 s.

### External validation (Last.fm + ReccoBeats)
- ReccoBeats was filled early by calling `fill_reccobeats` on the cached
  confirmed identities while the metadata run continued (690 ISRCs, 12 s):
  625 tracks with features (71 unknown to ReccoBeats).
- Energy rank correlation with ReccoBeats energy (n=625): model prediction
  0.71, spread 0.67, MIK scale 0.63, **current Grouping 0.38**.
- Dance tags vs ReccoBeats (median with the tag vs without):
  - `#acoustic`: acousticness 0.65 vs 0.13
  - `#instrumental`: instrumentalness 0.81 vs 0.00
  - `#uplifting`: valence 0.75 vs 0.48
  - `#melancholic`: valence 0.26 vs 0.57
  - `#drive`: danceability 0.73 vs 0.61
- Dance tags vs Last.fm (835 tracks), lift over the base rate:
  `#instrumental` x11.9, `#female-vocal` x4.1 (recall ~33%), `#acoustic`
  x2.5, `#drive` x1.6, `#chill` x1.5. Too few Last.fm mood tags to check
  the feel tags.

### Phase 6 plan: classifiers trained on labels we already have
Same recipe as energy: labels from a trusted source, a small model on the
cached EffNet embedding plus features (no audio decoding), 5-fold CV and a
checkpoint before any tags change, history recorded per family. Every
track has an embedding, so each classifier covers the whole library, not
just the labelled part.

Label inventory (15,204 eligible tracks):

| Label source | Size | Classifier it enables | Priority |
|---|---|---|---|
| VDJ Genre field (Zouk 1,057, Zouk Remix 208, Zoukable Chill 262, African Music 358, ...), path keywords (kiz 582, kizomba 178, urban 349, ghetto 29, tarraxa 25), remixer folders (DJ Alexy, Dj Bandido, Allan Z), hand tags (#Kiz 11, #Tribal 23) | ~3,000 style labels, noisy | **Style**: zouk / kizomba family (kizomba, urbankiz, tarraxinha) / zoukable fusion / other; feeds the Phase 5 split | 1 |
| VDJ play history: 243 sessions, 5,471 plays, 149 sessions with 15+ tracks (2022-2026) | ~5,000 positioned plays | **Set moment** from position in real sets (warm-up / build / peak / closing), plus "plays well after" pairs to order static lists | 2 |
| ReccoBeats, tempo-verified (1,613 now, ~4,000 after the fast pass) | 1.6k-4k | **Valence** (ours agrees only 0.46 with ReccoBeats; happy mood 0.59) for `#uplifting`/`#melancholic`; **speechiness**, a new `#rap-vocal` (~9%) | 3 |
| Hand tags: #ClearBeat 100, #Emotional 83, #Mellow 43, #HighEnergy 34, #neo 34, #rnb 29, #experimental 25 | 25-100 each | **Personal tags**: suggest the user's own tags on similar tracks (review list, never auto-written) | 4 |
| Genre Bhangra / Punjabi / Bollywood / songs.pk (~1,100) | ~1,100 | **#desi** / regional | 5 |
| Last.fm "female vocalists" (127, growing) | small | Better `#female-vocal` recall (now ~33%) | 5 |
| PlayCount > 0 (2,475) | 2,475 | "proven" / crowd-tested flag for playlists | 5 |

Not usable: ratings, colours and comments are empty in this library. The
Remix field is filled on 1,549 tracks: useful metadata, not a label.

### Fast ReccoBeats pass, energy applied, gig-day playlists (2026-11-29)
- Metadata fast pass (`--sources deezer,reccobeats`) finished in ~45 min:
  4,093 file ISRCs, 1,817 Deezer text matches, 770 AcoustID; ReccoBeats
  for **5,399 tracks (36%)**. AcoustID was left out on purpose: its ISRC
  comes via MusicBrainz, so a pass without MusicBrainz would cache
  ISRC-less confirmed identities that would never be refreshed.
- Tempo check: 4,961 of 5,399 agree (octave-folded, ±4%). Energy vs
  ReccoBeats: model 0.71, spread 0.68, MIK 0.62, previous Grouping 0.41.
  Adding ReccoBeats as model inputs: CV unchanged (0.792 → 0.793), so it
  stays a validation and label source, not an input.
- **Energy applied** (run #2, model #5): spread scale with `--overwrite`,
  13,886 tracks. Checked against the automatic backup: only `Grouping`
  differs, format intact. Levels 1-10 hold 1,518-1,777 tracks each. 7
  `Energy N` values on tracks in skipped folders were normalised
  separately.
- MyNVMe `VirtualDJ/Folders` (backups in `~/.vdj_manager/backups/
  folders_mynvme_*`):
  - `dot_clean` removed 47 AppleDouble files.
  - The 11 `UK *` lists moved into `UrbanKiz.vdjfolder` +
    `UrbanKiz.subfolders/`.
  - 19 garbled titles repaired in the Elements lists (UTF-8 read as
    cp1252).
  - Broken paths: 2 fixed in UK 07 (`&amp;#x27;`), 2 fixed in Zoukland
    July (mp3 → flac); 7 files are genuinely missing (Spotify Zouk 6,
    Queen 1).
- Elements folder (built earlier with Claude on the web) validated: all
  paths resolve. Fit varies: Breath, Still Water and Wildfire are strong;
  Embers, Breeze and Gale were picked by title words. The user approved
  rebuilding it from our analysis in Phase 4.
- Gig-day starter playlists in `Folders/VDJ Manager.subfolders/`: 7
  static lists of 70 tracks each (zouk warm-up / sensual / build / peak,
  kizomba family sensual, fusion crowd-pleasers, cool-down). Picked by
  dance tags + spread energy; style comes from the Genre field and paths;
  ordered by rising energy, then the nearest Camelot step. A one-off
  script; Phase 5 replaces it.

### Pre-Phase 4: what the user's Elements lists say (2026-11-29)
- Metadata for the 907 Elements tracks: the full-source run stalled on
  MusicBrainz 503s (19 tracks in 11 min), so it was rerun with Last.fm,
  Deezer and ReccoBeats in 6 min; 439 confirmed identities.
- Profiles from the 12 tier lists (600 tracks):
  - **Earth**: median spread energy 6, felt 87 BPM, groove/deep-cut,
    percussive; Last.fm kizomba, zouk, dancehall, reggae, cabo verde,
    angola.
  - **Fire**: energy 8, 94 BPM, groove/crowd-pleaser/drive; dance,
    latin, reggaeton, house; ReccoBeats energy 0.74, acousticness 0.09.
  - **Water**: energy 3, 72 BPM, chill/melancholic/sensual/romantic,
    vocal (voice 0.90); soul, singer-songwriter, rnb; valence 0.32.
  - **Wind**: energy 3, 70 BPM, chill/dreamy/acoustic, less vocal (0.80),
    more MTG space/soundscape/dream/travel/inspiring/epic; folk,
    ambient, chillout; acousticness 0.72, lowest danceability.
- Separability (embedding + features, logistic regression, 5-fold CV):
  65% on all tier lists, 74% on the strong lists (chance 25%). Earth and
  Fire separate well. Water and Wind are the main confusion (45 + 50
  swaps), split mostly by vocal intimacy (Water) vs space and atmosphere
  (Wind).
- Phase 4 direction: explicit element axes (rhythm/grounding, heat/peak,
  vocal emotion, space/air) scored from features, with the user's strong
  lists as seeds and checks; tiers by energy within each element.

### House folder (2026-11-29, user request)
- `Folders/House.subfolders/`: 820 tracks in 9 type lists (Afro House
  103, Amapiano 43, Deep 116, Tech 19, Progressive/Melodic 71,
  Electro/EDM 41, Tropical 70, UK Garage & Bass 34, classic/vocal 323),
  sorted by BPM then Camelot.
- A track counts as house when its Genre field says so, it sits in a
  house/amapiano folder, or its top Discogs style is house (p >= 0.35) at
  a house tempo (108-135 BPM). Anything with zouk/kiz in the file name or
  folder is excluded (Discogs "Tropical House" catches smooth zouk).
  Type: Genre field / path first, then the top Discogs house style. A
  one-off script; Phase 5's exporter will replace it.

### Phase 4: `analyze elements` built (2026-12-10)
- Post-gig check: VDJ re-saved the MyNVMe database after the gig; dance
  tags (15,781 tracks) and spread energy (1-10, ~1,500-1,800 each) intact,
  CRLF footer intact.
- Approaches compared on the user's tier lists: hand-written axes alone
  agree 54% on the strong lists (49% on all tier lists); a ridge classifier
  on embedding + features 74% / 67%; blending the axes in at 0.25 costs
  ~1 point but keeps the stated definitions (Wind = space OR lightness) in
  play where the seeds are thin. Shipped: classifier + axes 0.25.
- Model #6: 600 seeds (150 per element, tier lists only), alpha 3000, CV
  68% (earth 79, water 53, fire 74, wind 67). Library: earth 3,448, water
  3,234, fire 3,177, wind 3,056, no element 2,280 (15%); 1,033 with a
  secondary element (mostly water/wind and earth/fire). Tiers are thirds
  of energy + arousal within each element (Fire: embers <= 7.2 < flame
  <= 9.3 < wildfire).
- Tags: `#<element> #<tier> [#<secondary>]`, no collisions with existing
  hashtags. Seeds snapshotted to `~/.vdj_manager/element_seeds.json`.
- Full library: fit + tag in ~5 s. Spot check: kizomba/zouk lands in
  Earth, R&B ballads in Still Water, pop/bhangra peaks in Fire, chill
  covers in Breath; misses include rock (Rob Zombie, Linkin Park) in Gale.
- Gale's strongest tracks were country and rock. Fix (`elements-v2`, model
  #8): tracks unlike every seed (lowest 12% of mean cosine similarity to
  the 5 nearest seeds) get no element. Rob Zombie, The Police, Berlin and
  Linkin Park drop out; Wind falls 3,056 → 2,058, no element 3,634 (24%).
  Country still tops Gale because the Gale seed list is acoustic covers
  and singer-songwriter songs; without negative examples the model can't
  separate them. First item for the labeling round.
- **Applied** (run #3, model #8, user-approved 2026-12-10): 11,561 tracks.
  Checked against `database_mynvme_pre_elements_tags_20261210_204159.xml`:
  only `User2` differs, CRLF/declaration/footer intact. Element hashtags
  incl. secondaries: earth 3,579, water 3,449, fire 3,165, wind 2,333.
- User feedback (2026-12-10): House folder good ("well worth it"); gig-day
  lists missed much of the library and classifications seemed off (one-off
  script; Phase 5 replaces it). Next after Phase 4/5: analyse the
  classification models and decide what to label.

### Phase 5: filter-folder export (2026-12-10)
- Field name test in VDJ: `user 2 contains "#earth"` works, `user2`
  matches nothing (genre control works). VDJ's own folder files use CRLF,
  `<VirtualFolder />` containers and an `order` file for display order.
- `export folders` applied to MyNVMe Folders (backup
  `folders_mynvme_20261210_205214`): `VDJ Manager Tags` with Elements (16),
  Feelings (14), Pace (3), Combos (12) = 45 live filters, 63 files. Test
  folder removed.
- Not yet: style split (zouk / kizomba / other) needs the Phase 6 style
  classifier written as a tag; ordered play-path lists (felt BPM, Camelot)
  come with it. The gig-day static lists stay until then.

### Model analysis (2026-12-10)
- Full report: [model-analysis-2026-12.md](model-analysis-2026-12.md).
- Energy and pace are solid; female-vocal/instrumental/acoustic/dreamy
  verified by Last.fm (AUC 0.81-0.93); sensual/romantic/epic have no
  external check. Elements 68% CV, limited mainly by label noise in
  title-picked lists (Storm Tide 36%) and Water↔Wind. Style from the
  Genre field is very learnable (zouk 0.91, kizomba 0.95): build it next.
- The user's `#HighEnergy`/`#Tribal` don't match our drive/percussive but
  are learnable from sound (0.69/0.83) → personal-tag models pay off.

### Labeling tab (2026-12-10)
- User choice: a Labeling tab, generic for any label we fine-tune on.
- `LabelStore` (`~/.vdj_manager/labels.db`): tasks (question + options +
  source), queues, answers. Queue builders: Elements review (CV
  disagreements: 191 on the real seeds), close calls (Water/Wind), outliers
  ("is it really Wind?": surfaces old Bollywood songs), hashtag yes/no check
  (tags hidden), hashtag suggestions (embedding ridge), any VDJ list.
  Building any queue on the real library takes < 3 s.
- Elements now trains on seeds + answers; "none" answers are negatives.
- Bugs found by rendering the real panel: old option buttons stayed on
  screen after switching tasks; list progress didn't update when a task
  was opened directly. Both fixed with tests.
- `/simplify` found that playback had a deeper bug: the player never
  resolved `D:/` paths, so MyNVMe tracks couldn't play anywhere in the app.
  The engine now resolves the local file at load (the track keeps its
  database path for play counts and ratings) and takes a start position,
  replacing a seek timer in the panel.
- Refactor check: `analyze elements` preview after the change: 0 of 15,195
  tracks would change.
- First real use: once a track played to the end with nothing queued, play
  and seek did nothing (engine stayed PLAYING while VLC sat in Ended). The
  engine now stops when nothing follows; play reloads, seek reloads at the
  position. Affected every tab, not only Labeling.
- Space did nothing in the Labeling tab: it was registered by both the main
  window and the panel, so Qt treated it as ambiguous and ran neither. The
  main window's Space now calls the panel's `toggle_play()` while Labeling
  is shown; option buttons take no keyboard focus.
- "Tracks don't load" after a relaunch: the app starts on the Local source,
  which fails to parse (VirtualDJ's trailing bytes, left alone), so the
  Labeling tab had no database. The Database tab now selects the source
  loaded last (QSettings), new tasks record their database, and the card
  says which database to load instead of showing a bare path.

### Phase 6: style (2026-12-10)
- `analyze style`: `#zouk` / `#kizomba` / `#fusion`. Strong labels decide
  (title cue 1,548, Genre 838, `#Kiz` 6); weak labels train only (Genre
  "Pop" etc. → fusion 6,674, folder keywords 1,261); 1,984 Genre-vs-folder
  conflicts left out (mostly Genre "Pop" in zouk folders = originals).
- Fit on 10,323 labeled tracks: CV 87% (clear labels 81%), AUC zouk 0.93,
  kizomba 0.93, fusion 0.95; recall kizomba 61% after the share-matching
  offsets. Preview: fusion 10,763, zouk 3,562, kizomba 870; the model
  disagrees with 329 clear labels → "Style: review" queue in the Labeling
  tab. Not applied yet.
- Possible v2 rule: "Zoukable Remix" in a title (DJ Kakah) is a zouk remix.
- `/simplify`: ridge code now lives only in `linear_model.py` (energy scale
  and elements import it; the elements refit is bit-identical: same
  coefficients, 0 of 15,195 tags differ); `vocab_tagging.cached_calibration`
  and `labeled_model_key` shared by elements and style (elements' key is
  unchanged); scoped runs read only the scope (1.9 s vs 5.6 s); queue
  builders carry their own context loader (`Builder.prepare`).

## Play paths + style folders (2026-12-11)

- `export folders` gains **Styles/** (Zouk / Kizomba / Fusion: All, × element,
  × feeling, live filters) and **Play Paths/**: static VirtualDJ lists per
  style ("warm-up to peak" + one per element). Format copied from a list
  VirtualDJ wrote itself (`Allan Z.vdjfolder`: CRLF, tab, `&apos;`, `idx`).
- Order: energy levels rise (Grouping); inside a level, greedy nearest by
  felt BPM (VDJ BPM folded 58-116, same as features:v2) + Camelot steps,
  small penalty for slowing down. First try (one global greedy) drifted
  *down* in energy over the list (decile means 7.8 → 1.5); banding by level
  fixed it.
- Simulated on predicted styles: Zouk Water 739 tracks, median |ΔBPM| 1.0,
  75% harmonic transitions; Fusion warm-up 10,763 tracks built in 0.7 s.
- Lists need applied style tags; until then the preview says so. Not written.
- `/simplify`: rendering lives in `vdj_folders` (one escape map), PathTrack
  built once per song, `play_paths_tree` separate from `build_tree`, only
  style-tagged songs are path-resolved. Skipped: a numeric pair from
  `normalize_key` (outside the diff), one tag index shared with
  `count_matches` (minor).

## Phase 7: personal hashtags (2026-12-11)

- `analyze hashtags` learns the user's own User 2 tags. Learnable = hand
  tags with 10+ tracks (12 today), minus every tool vocabulary, legacy mood
  tags and `#kiz` (style uses it). Tags the family wrote are never examples.
- Positive-unlabeled: your tracks vs everything else. One shared alpha
  (chosen by mean AUC) picked 10000 and hurt most tags; a per-tag alpha
  search up to 1e5 (`fit_linear_per_output`, one gram, 0.7 s) lifted Mellow
  0.81 → 0.85, rnb 0.76 → 0.83, Tribal 0.81 → 0.83, HighEnergy 0.72 → 0.78.
- Threshold: the score half your own tracks reach, capped at the top 3%
  (10% first: ~1,500 tracks per tag, far too broad for 20-40 examples).
- Result (preview): #ClearBeat 472, #Mellow 554, #neo 496, #rnb 471,
  #Traditional 349, #Tribal 503 written; #HighEnergy (0.78), #Desi (0.78)
  and the rest need more examples → `#tag: suggestions` queue. Not applied.
- `/simplify`: shared `cached_model_with_inputs` (style + hashtags),
  `Calibrated` protocol instead of a growing union, `_cv_design` /
  `_linear_model` shared by both fitters (alpha stays a float),
  `LabelStore.answers_by_tag` (one query), `norm_tag`, CLI `_sample_tables`
  and `--untagged` before the run. Skipped: elements' sample table (own
  layout), deriving `HashtagLabels.counts` (it includes unlearnable tags).

## Resume checkpoint (2026-12-11)

**State:** branch `feature/dance-tagging-elements`, all work pushed.
Applied to MyNVMe: dance tags (run #1), energy spread (run #2), Elements v2
(run #3), filter folders `VDJ Manager Tags` (63 files). The Labeling tab
works with playback (D:/ paths resolve; Space, end-of-track, last database
source all fixed).

**Applied 2026-12-11 (VDJ closed, backups taken):**
- Style tags, run #4: zouk 3,562 / kizomba 870 / fusion 10,763.
- `export folders`: 101 files written (Styles/ + Play Paths/), 62 unchanged;
  Folders backup `folders_mynvme_20261211_005935`.
- Personal hashtags, run #5: 2,228 tracks; #ClearBeat 574, #Mellow 597,
  #neo 531, #rnb 500, #Traditional 359, #Tribal 529 (totals incl. hand tags).
- Next: #HighEnergy / #Desi need more examples ("#tag: suggestions"); no
  filter folders for personal tags yet; "Style: review" queue for the 329
  disagreements. Re-export folders after style changes to refresh Play Paths.

**Parked: (1) the user's labeling**
- Start with "Elements: review disagreements" (191 tracks, the 12-10 task
  already exists in `~/.vdj_manager/labels.db`, a few answered), then
  "Elements: Water or Wind close calls", then "is it really Wind?".
- After a session: `vdj-manager analyze elements --mynvme` (preview shows
  the effect of the answers; the model refits because the labels
  fingerprint changed) → `--apply` with VDJ closed → `export folders
  --apply` only if the tree changed (filters update by themselves).
- Measure: CV accuracy in the report (68% before labeling; Storm Tide 36%,
  Water 53%).

**Parked: (5) smaller items**
- Elements sub-tab in the Analysis panel (GUI for `analyze elements`).
- Local database (`~/Library/Application Support/VirtualDJ/database.xml`)
  does not parse: trailing bytes after `</VirtualDJ_Database>` written by
  VirtualDJ. User decision needed; never repair without asking. The app now
  remembers MyNVMe as the last source.
- Slow metadata run: `vdj-manager analyze metadata`, only while the user
  isn't playing (MusicBrainz 503s are server-side).
- Tests write to the real `~/.vdj_manager/logs/vdj_manager.log` (noise in
  the app log); isolate logging in conftest.
- GUI remap doesn't call `TagHistory`/`LabelStore.remap_path` yet (CLI does).

**Rules:** VDJ closed for every database or folder write; back up first;
stage explicit file paths only (untracked drafts: `Screenshots/`,
`docs/development/ui-ux-research.md`, `presentation*.html`,
`wiki/UI-UX-Research.md`, `.claude/settings.local.json`); `/simplify` + dev
log + push per piece.

## Audit P0 fixes (2026-12-11)

A full-codebase audit (architecture, ML pipeline, performance, GUI) ranked
13 P0 items; all are fixed. Tests: 1,621 passing.

**GUI data safety (`dcdaae1`)**
- File Tags tab wrote track A's tags into track B ("Save to File" after a
  selection change). Fields now belong to one file (`_file_tags_path`).
- An unplugged `/Volumes` drive made Clean/Remove offer to delete all its
  tracks. `FileValidator.is_offline` / `split_missing`: offline is not missing.
- `VDJDatabase.save()` itself refuses while VirtualDJ runs (was tag CLI only);
  GUI operations use `ui/saving.py` (`ready_to_write`, `save_database` with
  Retry) so a failed save no longer leaves a panel stuck.
- `VDJDatabase.dirty`: quitting confirms, stops workers and saves their
  results; loading another database saves the current one first.

**Player / online (`a9e46ac`)**: waveform loading never blocks (one decode,
latest request wins); VLC errors reported (`engine.on_error`); MusicBrainz
searches get a socket timeout.

**Background save (`33d0e5e`)**: `save()` = `snapshot()` + `write_snapshot()`
+ `mark_saved()`; the debounced rating/cue/play-count save writes in
`DatabaseSaveWorker` (was ~0.7 s on the main thread per edit).

**ML integrity**
- Folds keep duplicates together (`linear_model.duplicate_groups`, cosine
  >= 0.999 on the embedding): 3,155 of 15,195 tracks are copies and 1,184
  clusters straddled folds. Versions bumped (`style-v2`, `elements-v3`,
  `energy-v2`, `hashtags-v2`), so every model refits on its next run.
- Hashtag gate: AUC averaged over `cv_repeats` = 5 fold assignments
  (`#Traditional`, 10 examples, was 0.834 on seed 0 and 0.70 on average; run
  #5 wrote it to 349 tracks). Now 0.80 -> not written.
- Hashtag cap: share from out-of-fold scores, threshold read off the final
  model's scores, so `max_share` holds (run #5: `#Mellow` 554 adds vs 456).
- `HASHTAG_RULES` values are part of the model key and stored in `cv.rules`.
- "Hashtag: suggest more" no longer trains on tags the tool wrote
  (`LabelContext.tool_hashtags`); those tracks are now asked about.
- Real-library preview after the change (not applied): written tags
  #Cineamatic 0.83, #ClearBeat 0.81, #Desi 0.81, #Mellow 0.84, #neo 0.87,
  #rnb 0.81, #Tribal 0.85; style CV 87% (clear labels 80%, kizomba recall
  57%); elements seed agreement 72%; energy rank corr 0.786.

**Open decisions for the user**
- Run #5 hashtags are still in the database under the old rules; a new
  `analyze hashtags --apply` would remove `#Traditional` (349) and trim the
  others to the cap. Not run.
- Tiny tags still spread wide: `#Cineamatic` (11 examples) would add 445
  tracks. The AUC gate does not bound precision; consider capping additions
  relative to the number of examples.

## Audit P1 + hashtag re-apply (2026-12-12)

**P1 (dead code).** Removed three unused modules with their tests
(`ui/widgets/operation_panel.py`, `player/color_extract.py`,
`ui/constants.py`), four unused classes, `LIGHT_THEME`, 16 unused methods,
the `construct` dependency, and the `--all` flag on `analyze energy`,
`analyze mood`, `normalize measure` and `export serato` (accepted but
ignored; `analyze genre --all` is real and stays). About 500 lines of source
gone; 1,584 tests.

Kept: `BackupManager.restore_backup` (unused, but the only restore path) and
`wiki/UI-UX-Research.md` (identical to the docs copy, but `wiki/` mirrors
`docs/` by design).

**Hashtag cap per example.** `HASHTAG_RULES["max_per_example"] = 5`: a tag
reaches at most five tracks per hand-tagged track. Before, an 11-track tag
that passed the AUC gate spread to the 3% cap (about 450 tracks) and the
random examples were mostly wrong (`#Desi` on Maluma, Rosalia). With the
cap, 4 of 8 random `#Desi` examples were Indian tracks.

**Run #6 (MyNVMe, hashtags-v2).** Backup
`database_mynvme_pre_hashtags_tags_20261212_005749.xml`. 1,769 tracks changed:

| Tag | Added | Removed | Now in database (hand + tool) |
|---|---|---|---|
| #Cineamatic | 47 | 0 | 59 |
| #ClearBeat | 37 | 100 | 511 |
| #Desi | 55 | 0 | 68 |
| #Mellow | 0 | 360 | 237 |
| #neo | 0 | 343 | 188 |
| #rnb | 0 | 337 | 163 |
| #Tribal | 0 | 401 | 128 |
| #Traditional | 0 | 349 | 10 (hand only; AUC 0.80 is below the gate) |

The Recall column now reads 0-22%: with the caps, most of a tag's reach is
the model's best guesses, not a recovery of held-out hand tags. The Labeling
tab's suggestion queue is the way to grow a tag.

## Backup retention + refit previews (2026-12-12)

**Retention.** `BackupManager.plan_prune()` / `prune()` and
`vdj-manager db prune-backups [--apply]`. Per database: newest 10, newest of
each day for 30 days, newest of each month before that
(`config.BACKUP_RETENTION`). `auto` is off: nothing is deleted unless the
command runs with `--apply`. Preview on the real folder: 109 of 132 database
backups (1.9 GB) would go, 62 of them `pre_remap`; every pre-tagging backup
since 2026-11-29 stays. Folder backups are not touched.

**Refit previews (nothing applied).**

| Model | Would change | What changes |
|---|---|---|
| style-v2 | 273 (1.8%) | model-decided tracks only; no label-decided track moves |
| energy-v2 (spread, overwrite) | 589 (3.9%) | 586 by one level, 3 by two |
| elements-v3 | 3,100 (20%) | 2,038 primary element, 736 secondary, 326 tier |

Elements: refitting *without* the 62 Labeling answers changes 0 tracks, so
grouped folds do not move the output; the whole diff is the answers (26 wind,
16 fire, 10 earth, 9 water, 1 none). Seed agreement 68% -> 72% (wind 65 -> 77,
water 53 -> 46). 62 answers on 600 seeds move a fifth of the library.

**Applied (MyNVMe, 2026-12-12).** Run #7 energy-v2 spread, overwrite: 589
tracks. Run #8 elements-v3: 3,166 tracks (66 more than the preview: tiers
follow the new energy levels). Run #9 style-v2: 273 tracks. Database
re-reads with 16,191 songs. Backups pruned: 111 deleted (1.9 GB), 24 kept
(326 MB with the folder backups); `BACKUP_RETENTION["auto"]` is now on. The
exported Play Paths lists predate these runs; re-run `export folders` to
refresh them.

## GUI analysis on the shared runner (2026-12-12)

The four GUI analysis workers (energy, MIK import, mood, genre) had their
own loop: batches of 25 on a bare `ProcessPoolExecutor`. One decoder crash
broke the pool and failed every remaining track; an unplugged drive failed
(or, for mood, cached `unknown` for) every track; nothing watched thermals.
They now run through `batch_runner.run_tracks`, like `analyze features`.

- `RunControl` (pause, cancel, interruptible sleep), `is_error` and
  `crashed` hooks on `run_tracks`; `run_isolated` stops on cancel.
- Pause stops new submissions but still reports tracks already running;
  cancel returns within about a second (measured 0.24 s) instead of after
  the batch.
- Thermal check is time-based (every 30 s) instead of every 25 tracks, and
  only for energy and local mood. Waits show in the tab's status line.
- Mood with the MTG-Jamendo model is capped at `tensorflow_workers()` (4),
  as in the CLI.
- Mood no longer caches `unknown` for a file on an unmounted drive, and a
  track that found nothing while the drive dropped out is run again.

`D:/` paths (follow-up commit): `_run_tracks` resolves each database path
with `player.paths.media_path()`, the job reads and caches by the local
file, and results carry the database path again. Checked on four real `D:/`
tracks of the MyNVMe database (energy and MIK import, no writes). Side
effect to know: the Energy tab's "Analyze all" now really overwrites
Grouping on `D:/` tracks with the old heuristic energy, where it used to
fail; the 1-10 spread scale comes from `analyze energy-scale`.

Not done: normalization workers keep their own pools.

## End-of-operation save off the main thread (2026-12-12)

`save_database()` (the save after Clean, Import, Remove, Remap, an analysis
run, a workflow, quitting, switching database) wrote the file on the main
thread: 0.78 s frozen on the 24 MB library. It now takes the snapshot on the
main thread and writes through `saving.run_off_thread()`: a worker thread
plus a local event loop that excludes user input, so the window repaints and
worker signals keep flowing while nothing new can be started. Measured on a
temp copy of the real library: longest main-thread stall 0.09 s (the
snapshot), total still 0.78 s.

The backup copy stays on the main thread: 0.03 s for the same file, and the
VirtualDJ check 0.02 s.

## Overwrite guard, accessibility and theme (2026-12-12)

**Overwrite guard.** Energy and Genre in the Analysis and Workflow tabs ask
before replacing existing values (replace / keep existing and analyse only
the rest / cancel); Mood asks before adding its legacy hashtags next to
existing ones.

**Theme and accessibility.**

- Contrast (WCAG): `text_tertiary` 4.3 -> 5.7:1 and `text_muted` 2.7 -> 5.0:1
  on the input background; error/info/success text raised to 4.5:1+; accent
  buttons use a darker fill (white text 3.6 -> 4.6:1); cue badges pick black
  or white text per colour (white on yellow was 1.2:1). A test enforces the
  ratios.
- Focus: outline colour `border_focus` (3:1 on every background) on buttons,
  tabs, tables/lists, checkboxes, radios and sliders; star rating and
  waveform paint their own. Checked on offscreen renders.
- Keyboard: star rating (arrows, 0-5, Delete), waveform (Left/Right 5 s,
  Shift 30 s, Home).
- Names for assistive tech: transport buttons, sliders, cue delete buttons,
  rating ("3 of 5 stars"), waveform.
- No colour literals left outside `ui/theme.py` (star, cue markers, table
  status colours, named colours like "green").

## Panel refactors (2026-12-12)

No new features; less repeated code and four defects found on the way.

| File | Lines before | after |
|---|---|---|
| `analysis_panel.py` | 1,271 | 964 |
| `database_panel.py` | 1,483 | 902 (+ `tag_editor.py`, 480) |
| `workflow_panel.py` | 809 | 705 |

- Analysis and Workflow panels: one `_launch()` per panel replaces the
  per-operation copies of button locking, signal wiring and progress setup.
- Tag editor is its own widget with a field table (label, widget, XML
  attribute, model field) instead of parallel populate/compare code. It
  emits edits; the Database panel is the only writer.

Defects fixed:

- Pause/Cancel were connected again on every run, so they also called every
  earlier worker of that tab. Now connected once and routed to the current
  worker.
- A Mood run left "Re-analyze" buttons enabled; a run now locks every button
  of its tab.
- Tag editor compared against the track as it was before the last save:
  changing a value back (A -> B -> A) was treated as "no change" and not
  written.
- Progress log box was unstyled (white box, light text in the dark theme).
- Analysis status line now says when the final save failed.
- Review pass: the two panels share `AnalysisRunMixin`; "VDJ -> File",
  "File -> VDJ" and "Save to File" say so when the file is missing; an inline
  table edit no longer resets what is typed in the editor.

## Hands-on check and loudness workers (2026-12-12/13)

First run of the GUI by hand after the audit work. Found and fixed:

- Tag editor showed the previously selected track (`currentRowChanged` fires
  before the selection model updates; the handler read `selectedRows()`).
- Tab never left the track table (Qt tables move Tab cell to cell).
- Waveform missing on every replay: the cache stored float32 peaks and read
  them as float64. Old entries are treated as a miss.
- Test runs wrote into the real `~/.vdj_manager/logs`; conftest redirects.

Play Paths re-exported to MyNVMe after runs #7-#9 (15 lists rewritten).

Loudness workers (measure, apply) now run through `batch_runner.run_tracks`:
one pool per run instead of one per batch, crash isolation, drive-dropout
retry, thermal guard, run messages in the progress widget. Checked on six
real files with real worker processes.

### Cleanup pass (2026-12-13)

Four reviewers (reuse, simplification, efficiency, altitude) over the seven commits above.

- `base_worker.PauseControl`: one copy of pause/resume/cancel, `_sleep`, `_notice` and the `RunControl` construction; `PausableWorker` and `PausableAnalysisWorker` both mix it in. `notice` is declared on every pausable worker, so `ProgressWidget.connect_worker` connects it without `hasattr`.
- Loudness workers: the cache pre-pass moved to the shared base, so a repeat Measure run reports cached files from one query instead of one pool job each. The `checkpoint` flag on `_record` became `_record_and_checkpoint`; `batch_complete` bookkeeping (no listener) removed.
- `MeasurementCache.get_batch` chunks its own `IN` list (was done by the caller).
- `generate_waveform_peaks` returns `PEAK_DTYPE` itself, so a fresh and a cached waveform have the same dtype.
- The Tab-key test walks every item view in the real main window instead of a hand-written list of four tables.

Left alone: `PausableWorker.run` and its abstract methods are only reached by tests (older than this work); checkpoint JSON is rewritten whole with `indent=2` and `TaskState` uses list membership (about 2 MB per save and O(n²) at 10,000 tracks, both older); Analysis/Workflow still route buttons through `AnalysisRunMixin` rather than `ProgressWidget.connect_worker`.

### Dead code removed (2026-12-13)

- `PausableWorker.run`, its abstract `process_item`/`get_result_dict` and the `batch_complete` signal: no worker had used that loop since both loudness workers overrode `run`. The tests that drove it through mock workers went with it; status order and cancel-before-start are now tested on the real loudness worker.
- Unused methods (no caller in `src/`): `NormalizationProcessor.calculate_gain`, `.process_batch` and `.measurer`, `TrackTableModel.get_track_at_index`, `MixedInKeyReader.has_mik_data`.
- Kept, though nothing in `src/` calls them: backup helpers (`restore_backup`, `get_latest_backup`, `get_backup_info`), player-engine queue/state methods (the engine is meant as an API), `CheckpointManager.list_resumable`/`cleanup_completed`/`iter_checkpoints` (resume was never wired into the GUI), `VDJDatabase.merge_from`, `SeratoExporter.list_crates`, `PathRemapper.remove_mapping`, `FileValidator.validate_song`/`find_missing_files`, `models_available`, `get_mood_tag`, `mean_auc`, `StarRatingWidget.set_read_only`.

### Follow-ups on branch `feature/worker-followups` (2026-12-13)

The four items the cleanup pass had left, on a branch on top of PR #5.

- **Checkpoints.** `CheckpointManager.save` wrote the file in place: quitting mid-save left half a file, which loads as no checkpoint. Now temp file + `os.replace`. JSON is compact. `TaskState.mark_completed` looks paths up in a set kept beside the list (0.39 s to 0.02 s over 10,000 tracks; the file format is unchanged). Saving 1,000 times over a 10,000-track run costs about 6 s in total, so no throttling was added.
- **Results tables.** Measured before building a batched signal: adding 10,000 rows took 110 s of main-thread time, for any run, not only cached files. Cause: columns set to `ResizeToContents` re-measure up to 1,000 rows on every `scrollToBottom`, and that was called per row. `_follow_new_rows` sets `setResizeContentsPrecision(0)` (visible rows) and scrolls once per burst through a zero-interval timer: 0.14 s. No batched signal needed.
- **Button routing.** `ProgressWidget.follow(worker)` is the one place that points Pause/Resume/Cancel at the running worker; `AnalysisRunMixin._route_controls` is gone.
- **`cpu_workers()`** in `batch_runner`, replacing nine copies of `max(1, cpu_count() - 1)`.
- Correction to an earlier note: checkpoints are read back. `ui/app.py` shows the resume dialog at start-up (`list_incomplete`) and `NormalizationPanel.resume_task` continues the run. Only `list_resumable`, `cleanup_completed` and `iter_checkpoints` are unused.

## Commits

| Commit | Summary |
|--------|---------|
| `3cc0094` | Phase 1: shared audio feature layer (`features:v2`) |
| `8e79fa6` | Phase 1b: online metadata layer (`metadata:v1`) |
| `5cfeed9` | Long-run guards + `/simplify` pass (runner, cache, loudness, metadata batching) |
| `8140994` | Voice/instrumental and vocal-gender heads |
| `e69debc` | Phase 3: threshold-based dance tags + tag version history |
| `fadbda1` | MIK import v2 (tags cached, collection merged live) |
| `52267f8` | Docs: Audio/Music Flamingo experiment setup |
| `dcdaae1` | Audit P0: GUI data safety (file tags, offline drives, VirtualDJ guard, dirty flag) |
| `a9e46ac` | Audit P0: non-blocking waveform, playback errors reported, MusicBrainz timeout |
| `33d0e5e` | Audit P0: debounced database save in a worker thread |
| `3f22022` | Audit P0: grouped CV folds, hashtag gate and cap, suggestion queue |
| `07fac7b` | `/simplify` pass on the audit P0 fixes |
| `d408495` | Audit P1: dead code and ignored `--all` flags removed |
| `112973f` | Hashtags: `max_per_example` cap |
| `c6ae8dc` | Backup retention: `plan_prune`/`prune`, `db prune-backups` |
| `08da3de` | Backups pruned automatically after every backup |
| `decc23f` | GUI analysis workers run through the shared batch runner |
| `aed08cf` | GUI analysis reads `D:/` tracks from the local drive |
| `95adb3e` | End-of-operation save writes the file off the main thread |
| `8546c72` | GUI analyses ask before replacing energy/genre or adding mood tags |
| `24efe37` | Accessibility and theme: contrast, focus outlines, keyboard control |
| `2d9aa91` | Analysis panel: shared worker launch/finish |
| `b730121` | Tag editor widget, shared Workflow launch, themed text boxes |
| `45175e3` | Review pass on the panel refactors (`AnalysisRunMixin`) |
| `7098d4b` | Tests log to a temp folder |
| `087d2f3` | Tag editor shows the row just selected |
| `e7674e8` | Tab key leaves tables |
| `d254261` | Waveform cache dtype |
| `eba26fb` | Metadata: switched-off sources keep their cached records; failed lookups logged and reported (overnight run 2026-12-14: confirmed identities 44% to 64%) |
| `abf66ee` | `export artist-lists`: curated artist playlists (French Afro Love, French RnB & Pop, French-Caribbean Zouk & Kizomba, Afrobeats) as ordered static lists under `French & Afro`; first written by hand 2026-12-15 (backup `folders_mynvme_20261215_214224`) |
| `710a6ac` | Mixed In Key's BPM stands in where VirtualDJ has not scanned a track (features, Play Paths, artist lists) |
| `dc0a48f` | `analyze mik`: cache asked once, not once per track (was quadratic) |
| `561d715` | `import-mik` rewritten: fills empty keys from the MIK cache, works on `D:/` tracks, preview by default |
| `d072e48` | Artist lists: Afro Soul as its own list; first new-music pass 2026-12-15: 255 tracks (deezer Afro-Soul Mix, Afro Love, Deep House, 3 singles) through MIK read, features, energy (run #10), dance tags (#11), elements (#12), style `--untagged` (#13), hashtags (#14), keys for 252, `export folders` + `export artist-lists` applied |
| `49abffc` | Metadata: MusicBrainz busy after a fingerprint match marks the track `retry`; `import-mik --apply` filled 4,217 empty keys; folders and artist lists re-exported with keys |
| `e92ed77` | `normalize apply`/`measure`: VirtualDJ level written in the right sense (level, not gain), `D:/` tracks, cache-resumable, preview by default; House lists: 42 model-picked tracks appended by hand (backup `folders_mynvme_20261215_233102`) |
| `aa7e265`, `733dea5` | Loudness parser takes the last JSON block (534 files unmeasured: a tag value held a `{`); `normalize apply` writes a level only when a second reading agrees (Mixed In Key 11 `ZVOLUMELUFS`, else sampled loudness). Applied at 3 dB on 2026-12-16: 89 corrected, 8 filled, 3 left (readings disagree); backup `database_mynvme_pre_levels_20261216_033536.xml` |
| (data, 2026-12-16) | After VirtualDJ scanned 265 tracks: features recomputed for 27 new tracks whose VirtualDJ BPM differs from the Mixed In Key stand-in, plus `KiDi - Say Cheese` (missed in the first pass); runs #15-#19 wrote energy 1, dance 1, elements 5, style 1 (`--untagged`), hashtags 2, key 1; Play Paths (14 files) and artist lists (2 files) re-exported |
| `349111b`, next | `/simplify` on the normalization commits; `docs/user-guide/new-music.md`; GUI Apply writes confirmed level corrections (and reads `D:/` tracks); measurement cache serves any target |
| (data, 2026-12-16) | `normalize apply --tolerance 1.5 --apply`: 1,623 levels corrected, 26 left (readings disagree); backup `database_mynvme_pre_levels_20261216_041802.xml` |
| next | `settle_doubtful`: third, true-stereo full-file reading for tracks whose readings disagree (the sampled reading is a mono mix). Applied at 1.5 dB: 24 more levels (classical, piano), 2 damaged files left; backup `database_mynvme_pre_levels_20261216_042500.xml` |
| `b4204b1` | `export split-lists`: `R&B by Mood` (8 lists) and `Zouk by Genre` (11 lists) written 2026-12-16; backups `folders_mynvme_20261216_045515`/`_045516` |
| (next) | `/simplify` on `1265c2f`, `8e9f759`, `b4204b1`: `checked_plan`/`write_levels` shared by CLI and GUI (GUI plan off the main thread, drive looked at once per Apply), one Folders backup per export command, one `_Rule` type and shared `ordered_list` for split lists, cache `get` via `get_batch`. Skipped: schema migration of measurements.db, caching/streaming the third reading, shared junk-genre list with style (would refit the style model), destructive-only Apply worker |
| (next) | 2026-12-20 library update: `files replaced` (new command) moved tags/energy/plays of 250 swapped mp3s to their flac entries and removed the old entries (backup `database_mynvme_pre_replaced_20261220_025447.xml`). VirtualDJ had re-read file tags and wiped Grouping on 2,636 tracks (127 more reset to MIK `Energy N`): restored from `database_mynvme_pre_levels_20261216_042500.xml`. 695 files analysed (features, loudness); runs #20-#24 (energy 452, dance 485, elements 384, style 452 untagged, hashtags 64); 100 levels at 1.5 dB; folders, artist lists and split lists re-exported (39 static lists, 35,106 entries, 0 missing). `/simplify` not run on this commit |
| (next) | Review of `084424f` for reuse/simplification (inline, small diff): one line in `carry_over`. Guide, wiki and CLAUDE.md now describe VirtualDJ's tag re-read wiping energy. Metadata run 2026-12-20: 703 tracks checked; MusicBrainz busy (503) for much of it, 1,873 identities left as `retry` |
| (next) | CI fix: `test_replaced` CLI tests patched `is_offline` (they needed the music drive). `remap_path` (tag history, labels) now merges into a path that already has rows: `files replaced --apply` failed on 4 mp3 copies whose flac twins were already tagged (nothing was written; transaction rolled back). Applied afterwards: 4 old entries removed, Afro Soul list 194 flac; backup `pre_replaced` 2026-12-20 |
| (next) | `export split-lists`: themed split `Christmas & Nutcracker` (All Christmas 31, Nutcracker 9, Zouk social 23), selected by words in artist/title/file name; new rule keys `text`, `not_text`, `all`, `tempo`, `not_genre`, `rest: None`. Album names are not used ("Christmas Extra" = ordinary DJ Kakah remixes) |
