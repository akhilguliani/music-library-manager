# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

VDJ Manager is a CLI and desktop GUI application for managing VirtualDJ music libraries. It handles database operations, file management, audio analysis, loudness normalization, and format conversion (e.g., Serato export).

## Build & Development Commands

```bash
# Installation
pip install -e .                    # Standard install
pip install -e '.[dev]'             # With dev dependencies (pytest, black, ruff, mypy)
pip install -e '.[mood]'            # Optional: AI mood analysis (essentia-tensorflow)
pip install -e '.[online]'          # Optional: Online mood lookup (pylast, musicbrainzngs)
pip install -e '.[serato]'          # Optional: Serato export support
pip install -e '.[player]'          # Optional: VLC-based audio playback

# Testing
pytest tests/ -v                    # Run all tests (1726 tests)
pytest tests/ -k "pattern"          # Run tests matching pattern
pytest tests/ --cov=src/vdj_manager # With coverage

# Linting & Formatting
black src/ tests/                   # Format (100-char line length)
ruff check src/ tests/              # Lint
mypy src/                           # Type check (strict mode)
# black, ruff and mypy are pinned to a release line in pyproject.toml ([dev]); CI installs the same.
# Raise the pins on purpose, and run all three before pushing.

# Documentation
mkdocs serve                        # Local preview at http://127.0.0.1:8000
mkdocs build                        # Build static site
```

## Architecture

### Entry Points
- **CLI:** `vdj-manager` → `src/vdj_manager/cli.py:cli()` (Click-based)
- **GUI:** `vdj-manager-gui` → `src/vdj_manager/ui/app.py:main()` (PySide6/Qt)

### Module Structure
```
vdj_manager/
├── cli.py              # Click CLI with command groups: db, files, analyze, normalize, tag, export
├── config.py           # Configuration, paths, constants
├── core/               # VDJ database operations
│   ├── database.py     # VDJDatabase - lxml-based XML parser/writer
│   ├── models.py       # Pydantic models (Song, Tags, Infos, Scan, Poi)
│   └── backup.py       # Backup management
├── files/              # File operations (scanner, validator, path_remapper, duplicates, tag_io, replaced)
├── analysis/           # Audio analysis (energy, mood models, online mood via Last.fm/MusicBrainz)
│   ├── audio_features.py  # AudioFeatureExtractor incl. features:v2 vector (felt tempo, LUFS, HPSS, mode)
│   ├── model_suite.py     # Essentia EffNet/MusiCNN embeddings + all heads, graphs loaded once per process
│   ├── feature_store.py   # analyze_features_single(): compute/cache features:v2 (picklable worker fn)
│   ├── track_filter.py    # Shared skip rules (choose_tracks/narrow_tracks), D:/ resolution, sampling
│   ├── batch_runner.py    # run_tracks(): sliding-window pool, crash isolation, dropout retry, guards
│   ├── run_guards.py      # Cool-down scheduler, macOS thermal pressure, wait-for-volume
│   ├── stderr.py          # suppress_stderr() for C-level decoder noise (used by CLI + GUI workers)
│   ├── mik_data.py        # MIK tags + MIK collection DB (bookmark paths, energy segments), Camelot keys
│   ├── dance_vocab.py     # Vocabulary/Calibration/Scorer: percentile-calibrated tags (DANCE instance)
│   ├── vocab_tagging.py   # prepare_run/apply_run: shared preview+apply workflow for tag vocabularies
│   ├── user2_tags.py      # plan_user2(): hand-tag-safe User2 merge (owned + first-run legacy)
│   ├── energy_scale.py    # Phase 2: ridge model features→MIK energy; spread/mik 1-10 scales; plan/apply Grouping
│   ├── elements.py        # Phase 4: seed-trained ridge classifier + axes → element/tier/secondary User2 tags
│   └── tag_history.py     # TagHistory: ~/.vdj_manager/tags.db (calibrations, runs, events, owned)
│   ├── linear_model.py    # The only ridge code: TrackInput, design_matrix, ridge_oof, standardised_design, LinearModel/fit_linear, share_offsets, auc
│   ├── hashtags.py        # Phase 7: models of the user's own hand hashtags (per-tag alpha, AUC gate) → family hashtags
│   ├── style.py           # Phase 6: style labels (title/genre/hand strong; genre/folder weak) + classifier → #zouk/#kizomba/#fusion
│   ├── labels.py          # LabelStore: ~/.vdj_manager/labels.db (generic label tasks, queues, answers)
│   ├── label_queues.py    # Queue builders (BUILDERS registry): element review/close calls/outliers, hashtag check/suggest, any VDJ list
│   └── model_downloader.py # MODEL_REGISTRY + ensure_models() (graph + metadata JSON)
├── metadata/           # Online metadata layer (metadata:v1): identity + enrichment
│   ├── matching.py     # TrackQuery, search variants (remix-aware), fuzzy score w/ duration, ISRC validation
│   ├── sources.py      # AcoustID, MusicBrainz, ReccoBeats, Deezer, Last.fm, Sonovault clients
│   ├── text.py         # clean_artist/clean_title (shared with analysis/online_mood.py)
│   ├── http.py         # JsonClient (429/5xx backoff, Retry-After) + shared RateLimiter per service
│   └── resolver.py     # resolve_identity → enrich → resolve_and_cache (per-source freshness)
├── normalize/          # LUFS loudness normalization via ffmpeg
├── export/             # Serato format conversion; vdj_folders.py = Phase 5 VDJ filter-folder export; play_paths.py = ordered static lists; artist_lists.py = curated artist playlists; split_lists.py = a group of tracks divided by mood or genre
├── player/             # Audio playback (API-ready architecture)
│   ├── engine.py       # PlaybackEngine (pure Python, no Qt) - VLC control, queue, history
│   ├── bridge.py       # PlaybackBridge (Qt Signal adapter for engine callbacks)
│   ├── waveform.py     # Waveform peak generation + SQLite cache
│   └── album_art.py    # Album art extraction via mutagen
└── ui/                 # PySide6 desktop application
    ├── workers/        # QThread-based workers with pause/resume
    │   ├── base_worker.py         # PauseControl, PausableWorker, SimpleWorker
    │   ├── normalization_worker.py # Measure & apply loudness normalization
    │   ├── database_worker.py     # Load, backup, validate, clean workers
    │   ├── file_workers.py        # Scan, import, remove, remap, duplicate workers
    │   ├── analysis_workers.py    # Energy, mood, MIK import workers
    │   ├── export_workers.py      # Serato export & crate workers
    │   └── player_workers.py      # WaveformWorker (background peak generation)
    ├── state/          # Checkpoint persistence for task recovery
    └── widgets/        # Qt widgets
        ├── main_window.py         # MainWindow with tab widget + mini player
        ├── database_panel.py      # DB load, stats, track browser, operation log; applies the tag editor's edits
        ├── tag_editor.py          # TagEditor: Common/Extended/File Tags for one track (table-driven fields)
        ├── normalization_panel.py # Measure, apply, CSV export, limit
        ├── files_panel.py         # 5 sub-tabs: scan, import, remove, remap, duplicates
        ├── analysis_panel.py      # 3 sub-tabs: energy, MIK import, mood
        ├── export_panel.py        # Serato export, playlist/crate browser
        ├── player_panel.py        # Full player: waveform, queue, history, ratings, speed
        ├── mini_player.py         # Always-visible 60px bottom bar with transport controls
        ├── labeling_panel.py      # Labeling tab: generic label tasks, option keys, playback at 30%
        ├── waveform_widget.py     # QPainter waveform with playhead + cue markers
        └── star_rating_widget.py  # Interactive 5-star rating widget
```

### Key Patterns

**VDJ Database Format:**
- XML with lxml parsing; BPM stored as seconds-per-beat (0.5 = 120 BPM)
- Energy stored in `Tags/@Grouping` as plain number (e.g., "7"); parser also handles legacy "Energy 7" format
- Mood stored in `Tags/@User2` as space-separated hashtags (e.g., "#happy #uplifting #summer") — multi-label
- MIK key imported to `Tags/@Key`, MIK energy to `Tags/@Grouping`
- Use lxml's default output format (single quotes in XML declaration, LF line endings)
- `_filepath_to_elem` dict provides O(1) XML element lookups (built during `load()`)
- Atomic save via temp file + `os.replace()` prevents database corruption on crash
- `save()` = `snapshot()` (serialise the tree, main thread) + `write_snapshot()` (format, `_verify_output` re-parse + song count, atomic replace; thread-safe, under `_WRITE_LOCK`) + `mark_saved()`; `dirty` is a generation counter, so edits made during a background write stay dirty
- Every write of `db_path` refuses while VirtualDJ is running (`require_virtualdj_closed()` inside `write_snapshot`, `VirtualDJRunningError`), since VDJ rewrites database.xml on quit; exports to another path are allowed
- GUI writes go through `ui/saving.py`: `ready_to_write()` (VDJ check + backup via `prepare_write`) before an operation, `save_database()` (Retry dialog) after it, which writes the file via `run_off_thread()` (worker thread + event loop without user input, so the window keeps painting; `database.save(write=...)`); the debounced main-window save uses `DatabaseSaveWorker(snapshot)`; `closeEvent` confirms, cancels workers, waits, then saves if `dirty`
- GUI analyses ask before replacing existing values: `saving.tracks_to_overwrite()` (Energy and Genre, Analysis and Workflow tabs: replace / keep existing / cancel) and `confirm_mood_tags()`; tests that start those with tagged tracks must patch `QMessageBox.question`
- `FileValidator.is_offline()`: a path on an unmounted `/Volumes/<name>` is offline, never "missing" (`split_missing`, category `audio_offline`); `volume_root` lives in `files/validator.py`
- Backups: `BackupManager.plan_prune()`/`prune()` follow `config.BACKUP_RETENTION` (per database: newest 10, newest per day for 30 days, newest per month before that); `db prune-backups` previews, `--apply` deletes; `auto` is on: every `create_backup` prunes afterwards
- The local VDJ database can carry trailing bytes after `</VirtualDJ_Database>` written by VirtualDJ itself (seen 2026-11-28); never "repair" it without the user

**Shared Feature Layer (`features:v2`):**
- `vdj-manager analyze features` caches one JSON vector per track in AnalysisCache (`analysis_type="features:v2"`): `{"features": {...}, "models": {...}|null}`; never writes database.xml
- Cache keyed by the *local* path (`/Volumes/MyNVMe/...`), resolved from `D:/...` via `TrackResolver` (AnalysisCache stats the key path, so Windows keys never hit)
- Three 30 s windows (15/50/80% of track), mean + std per feature; one STFT per window shared by all spectral features; HPSS on a reduced grid (~5x faster, ordering preserved)
- Felt tempo: VDJ `Scan` BPM preferred, librosa cross-check, octave-folded into `FEATURE_CONFIG["dance_tempo_range"]` (58-116)
- Model class order / input / output names come from each head's metadata JSON, never hard-coded indices
- No valence/arousal head exists for Discogs-EffNet; V/A uses MSD-MusiCNN + emoMusic
- `track_filter.skip_reason()` is the single source of skip rules (folders, 2-8 min, non-audio, netsearch)
- CLI pre-downloads models in the main process (workers would race on temp files); default 4 workers (TF already multithreads)
- `find_uncached()` filters cached tracks in the parent with one `get_batch` query; workers reuse one AnalysisCache per process; pass `with_models=False` when essentia is missing so entries count as complete
- `batch_runner.run_tracks()` is the shared long-run loop (sliding window, workers recycled every 500 tasks on 3.11+, BrokenProcessPool → re-run unfinished tracks one by one, outage epochs so errors during a drive dropout are retried, cool-down + thermal guard); `RunControl` adds pause (no new submissions, running tracks still reported) and cancel; `is_error`/`crashed` adapt it to a job's status words. The GUI analysis workers run through it via `PausableAnalysisWorker._run_tracks` (drive guard always, thermal guard for energy and local mood, `notice` signal for run messages; jobs get `media_path()` local files and cache by them, results carry the database path again); `tensorflow_workers()` is the shared worker cap (CLI features, GUI MTG-Jamendo mood). The loudness workers (`ui/workers/normalization_worker.py`, `_LoudnessWorker`) run through it too: one pool per run, checkpoint every `batch_size` results, pool jobs return `result_dict()` dicts; their tests patch `batch_runner.new_pool` as well. Both worker families get pause/resume/cancel, `_sleep`, `_notice` and `_run_control()` from `base_worker.PauseControl` (mixed in before QThread; each worker class declares `status_changed` and `notice` itself); files already in the measurement cache are reported from one `get_batch` in the worker thread, without a pool job or a per-batch checkpoint. `files/validator.music_volume()` picks the drive to guard
- K-weight each window once; block powers via cumulative sum (no blocks×block matrix); integrated loudness gated over the windows' 400 ms blocks
- `ANALYSIS_PATH_FALLBACKS` ("D:/" catch-all) is resolver-only; never add catch-alls to `DEFAULT_PATH_MAPPINGS` (used by `files remap --apply` to rewrite database paths)

**Online Metadata Layer (`metadata:v1`):**
- `vdj-manager analyze metadata` caches `{"query","identity","sources","updated_at"}` per local path; never writes database.xml or audio files
- Identity trust order: file ISRC → file MBID → AcoustID (≥0.85) → text (Deezer first, MusicBrainz only when artist known and Deezer not confident); only CONFIRMED_METHODS (`file_isrc`,`file_mbid`,`acoustid`,`text`) feed ISRC/MBID enrichment
- `candidate`/`none`/`retry` identities are re-resolved on the next run; a failing source marks `retry` without sinking the track
- Unconfirmed candidates never leak their names into Last.fm lookups; unconfirmed DJ-artist tracks skip Last.fm
- ReccoBeats accepts ISRCs directly (no key) and returns many re-releases per ISRC → aggregate by median
- MusicBrainz returns 503 when overloaded even for single requests; that is server-side, not our rate limit; a 503 while fetching the ISRC of an AcoustID/file-MBID match returns `retry` (`_retry_later`), never an identity without its ISRC
- `analyze metadata` resolves identities with `skip={"reccobeats"}`, then `fill_reccobeats()` batches 40 ISRCs per request; `_up_to_date()` returns cached entries without reading tags when identity is confirmed and applicable sources are fresh
- `MusicBrainzClient.recording()` is memoised per client (identity and enrichment share the fetch); Sonovault is enabled only via `METADATA_CONFIG["use_sonovault"]` in `MetadataClients.from_config`
- `enrich()` carries over the previous record of any source without a client this run (`--sources` without lastfm must not drop cached Last.fm tags; it did on 2026-12-14); a failed track is logged with its traceback, stays `error` in the report (`cached_identity` = the older entry) and the summary lists the top reasons
- API keys: `config.API_KEY_SOURCES` / `get_api_key(service)` (env var, then ~/.vdj_manager file)

**Dance Tags / Tag History (Phase 3):**
- `analyze dance-tags` previews by default; `--apply` backs up, records history, writes User2, saves
- Tags: one exclusive pace tag + threshold tags (no cap); thresholds = top `share` of the library (`DANCE_VOCAB`), scaled by `--strictness`
- Calibrations keyed on (vocab version, features version, models fingerprint): a model change forces recalibration
- Ownership is per vocabulary family in `tags.db`: a family only removes tags it wrote; `MOOD_TOOL_HASHTAGS` (legacy MTG + #bright/#unknown) are stripped only on a track's first run for the family; hand tags never removed
- `files remap` calls `TagHistory.remap_path`; old `analyze mood` uses `MOOD_TOOL_HASHTAGS` and prints a supersession note

**Energy 1-10 (Phase 2):**
- `analyze energy-scale` previews by default: ridge regression from features:v2 (named features + EffNet embedding) to MIK energy, cross-validated alpha; stored as a calibration keyed (`ENERGY_SCALE_VERSION`, features, models)
- Combined score = MIK level + bounded nudges (segments mean, small model tie-break; total < 0.5) so MIK order is preserved; `spread` = library deciles, `mik` = MIK value or model mapped onto MIK's distribution
- `--apply` fills empty Grouping only; `--overwrite` replaces existing energy; non-energy Grouping text never touched; legacy `Energy N` always rewritten as `N`
- `core.database.prepare_write()` (VDJ-running guard + backup) starts every tag/energy write; runs record family settings in `runs.params` (e.g. `{"scale": "spread"}`)

**Elements (Phase 4):**
- `analyze elements` = ridge one-vs-rest on features:v2 (named + embedding) trained on the user's Elements tier lists, blended with `config.ELEMENTS` axes (`ELEMENT_RULES["axes_weight"]`); scores standardised over the library
- Seeds snapshotted to `~/.vdj_manager/element_seeds.json` (the folder will be rebuilt from our output; never retrain on it); `--reseed` re-reads; model key includes a seeds fingerprint
- Tags `#<element> #<tier> [#<secondary>]`; weakest `none_share` and least seed-like `unfamiliar_share` (kNN cosine to seed embeddings stored in the model) get no element; tiers = energy thirds within the element; family `elements`, written via `vocab_tagging.plan_tracks`/`apply_run`

**Style (Phase 6):**
- `analyze style` previews by default; one exclusive tag per track from `config.STYLES` (zouk / kizomba / fusion), family `style`
- `style.song_label()` reads `config.STYLE_RULES`: strong labels (title/file-name cue, explicit Genre, `#Kiz`, Labeling answers kind `style`) decide the tag; weak labels (other Genre → fusion, folder keywords) only train; Genre vs folder conflicts are left out of training
- CV folds keep copies of a recording together: `linear_model.duplicate_groups` (embedding cosine >= 0.999) feeds `ridge_oof(groups=...)` in every model (style, hashtags, elements, energy); never report a metric from ungrouped folds
- Classifier = `linear_model.fit_linear` one-hot ridge + `share_offsets` (per-class bias so predicted shares match label shares; ridge under-predicts kizomba); `StyleModel` only predicts, `style.tag_tracks` applies "strong label wins" and records `TrackTags.notes` (source, model)
- Label-trained models share `vocab_tagging.labeled_model_key` (labels fingerprint in the key) and `cached_model_with_inputs` (stored-or-fit via `cached_calibration`; a stored model loads only the scope's inputs); `VocabRun.calibration` is the `Calibrated` protocol (`key()`, `to_dict()`, `n_tracks`), commands narrow with isinstance
- Genre "Pop" inside zouk folders is usually the original song (zoukable), not a remix; remixes say so in the title

**Personal hashtags (Phase 7):**
- `analyze hashtags` previews by default; learnable = hand tags with `HASHTAG_RULES["min_positives"]`+ tracks, excluding `hashtags.tool_words()` (other vocabularies, legacy mood, `exclude`)
- Positives = hand tags not owned by family `hashtags` (never train on our output) + Labeling "yes" (tasks with `source.kind == "hashtag"`, `source.tag`); "no" = never tagged; everything else is a negative while training (positive-unlabeled)
- `linear_model.fit_linear_per_output`: one gram, best alpha per tag by OOF AUC averaged over `cv_repeats` fold assignments (a 10-track tag's AUC moves +-0.1 between seeds; search up to 1e5: few positives want strong shrinkage); written only if that AUC >= `min_auc`
- Share of the library per tag = share reaching the OOF score at `recall` of your tracks, at most `max_share` and `max_per_example` x your examples (an 11-track tag passing the gate otherwise spread to 450 tracks, mostly wrong); the threshold is that quantile of the *final* model's scores (an OOF threshold on in-sample scores broke the cap); rule values are in the model key and in `cv["rules"]`
- "Hashtag: suggest more" (`load_hashtag_inputs`) excludes tags the `hashtags` family wrote from its positives (`LabelContext.tool_hashtags`)
- Written in the user's most common spelling (`#ClearBeat`); `plan_user2` compares case-insensitively, so a hand-tagged track never gets a duplicate
- Answers come from `LabelStore.answers_by_tag("hashtag")` (one query, tags via `labels.norm_tag`); `--untagged` = tracks without a tag this family owns

**Labeling (fine-tuning):**
- `LabelStore` keeps any task: `LabelTask(name, question, options, source)` + queue + answers (keyed by database path); `source["kind"]` says how answers are used (`elements`, `hashtag`, `custom`); `"skip"` is reserved
- `label_queues.BUILDERS` registers builders (`fn(ctx: LabelContext, **params)`, `params` defaults, `choices`, `prepare(ctx, store)` loader for model/inputs/labels); the GUI dialog is generated from it
- Elements trains on `training_labels(seeds, answers_by_source("elements"), candidates)`: answers override seed lists, `"none"` = negative for every element; model key includes `labels_fingerprint`, so new answers force a refit
- `LabelStore` and `TagHistory` share `tag_history.sqlite_connection()` / `open_store()`
- Never register a key the main window already owns (Space): duplicate QShortcuts are ambiguous and Qt runs neither; the main window routes Space to `labeling_panel.toggle_play()`
- conftest redirects `labels.LABELS_DB` to tmp for every test; `files remap` calls `LabelStore().remap_path`

**VDJ folder export (Phase 5):**
- `export folders` writes filter folders (`<FilterFolder filter="exists = 1 and user 2 contains &quot;#tag&quot;" scope="database" />`) under `VDJ_FOLDERS_ROOT`; field is spelled `user 2` (verified in VDJ; `user2` matches nothing)
- VDJ's own format: CRLF, container = `Name.vdjfolder` (`<VirtualFolder />`) + `Name.subfolders/`, display order from an `order` file (names, CRLF)
- Play Paths: `FolderNode.songs` = static list (`render_list`: `<VirtualFolder>` + tab-indented `<song path=... idx=.../>`, CRLF, `'`→`&apos;`, VDJ's native format); `play_paths.order_path` climbs energy levels, greedy felt-BPM + Camelot within a level (`PLAY_PATH_WEIGHTS`); `play_paths_tree()` is separate from the data-free `build_tree()`; built from database fields only (no feature cache); empty until style tags are applied
- `export artist-lists` (`export/artist_lists.py`): static lists by artist from `config.ARTIST_LISTS` (first matching list wins; whole-name match on `fold()`ed artist credit with optional hyphen/apostrophe/space inside a name (`_name_pattern`), file name when untagged, `in_title` for remixes; optional `genres`/`folders`), copies (same artist + title via `query_from_song`) reduced to the most-played, ordered with `order_path`, own root `ARTIST_LISTS_ROOT` with its own manifest; shares `_folders_dir`/`_export_tree` with `export folders`
- `export split-lists` (`export/split_lists.py`): one root per `config.SPLIT_LISTS` entry (`R&B by Mood`, `Zouk by Genre`, `Christmas & Nutcracker`); themed splits select by `text` (artist/title/file name, never the album) with `not_text`, and lists may use `all`, `text`, `tempo` (felt BPM range), `not_genre`, `rest: None`; `select` (genre/folder regex, hashtags, `not_folders`) picks the tracks, `lists` divide them by hashtag (`every`: a track joins every list it fits) or by Genre regex (first list wins; `title` regex only where the Genre says nothing, `_NO_GENRE`), `rest` takes what fits none; select and lists are the same `_Rule`; hashtags via `elements.user2_words`; lists built by `artist_lists.ordered_list` (copies dropped, `order_path`); `cli._export_trees` plans every root first, backs up Folders once, then writes (`_export_tree` = one root)
- Static lists hold the readable local path (`PathTrack.path`), not the `D:/` database path
- Manifest `.vdj_manager.json` in the root's subfolders = files we own; root without manifest refused; user files never touched; Folders backed up (`folders_<db>_<stamp>`)

**VirtualDJ level (`normalize apply`):**
- `Scan/@Volume` is the track's measured level (linear; louder track = larger value; level 1.0 is about -11.5 LUFS, correlation with LUFS 0.93 over 15,000 tracks), never a gain to apply; `Infos/@Gain` is the DJ's hand-set gain
- `normalize/vdj_level.py`: `reference_lufs()` derives the LUFS of level 1.0 from the database (median, `VDJ_LEVEL` fallback), `plan_levels()` fills missing levels and corrects those beyond `tolerance_db`; unscanned tracks (no `Scan`), hand-gained tracks and impossible readings are kept
- A level is written only when a second reading agrees within `VDJ_LEVEL["agree_db"]`: `plan_levels()` then `confirm_levels(plan, second_readings(paths of the would-be changes))`; `second_opinion()` = Mixed In Key 11's `ZSONG.ZVOLUMELUFS` (`mik_data.mik_lufs`, its own small query; 0.0 = not measured; matches ffmpeg to 0.1 dB) else features:v2 `loudness_integrated` + `sampled_offset_db`; ffmpeg read two damaged files 8-9 dB too loud
- `settle_doubtful(plan)` gives disagreeing tracks a third reading, `full_file_lufs()` (libsndfile decode, `audio_features.stereo_integrated_loudness`, matches ffmpeg to 0.2 dB): features:v2 loudness is a mono mix and reads wide-stereo recordings (classical, piano) 1-5 dB low, so it wrongly disputed 24 good measurements; damaged files stay doubtful. `checked_plan()` is the whole sequence (plan, confirm, settle) and `write_levels(db, plan)` the write: the CLI and the GUI both call them, the GUI through `run_off_thread`
- `normalize/loudness.run_ffmpeg()` is the one ffmpeg call (undecodable tag bytes replaced); `_parse_ffmpeg_json` takes the last JSON block (ffmpeg echoes tag values first and some contain `{`); non-finite or positive LUFS is not a reading (`vdj_level.valid_lufs`)
- `cli._prepare_write_or_exit(db, label)` = `prepare_write` + exit while VirtualDJ runs (import-mik, normalize apply)
- GUI: `NormalizationPanel._audio_tracks()` resolves `D:/` with `media_path()` (the worker gets local files); non-destructive Apply = measuring run, then `_apply_levels()` (`checked_plan` over `_apply_tracks`, resolved once on the Apply click, tracks without a `skip_reason`, confirm dialog, `ready_to_write`/`save_database`, `levels_applied` signal); destructive uses `_get_audio_paths(on_disk_only=True)` and never follows `D:/` to the drive
- `MeasurementCache` is target-agnostic: one measurement per file serves any target (`gain_db` computed on read; `put` deletes the file's other rows; the `target_lufs` column/key is legacy, newest valid row wins)
- Adding new music is a documented routine: `docs/user-guide/new-music.md` (VirtualDJ scan first, then Mixed In Key, cache steps, tagging with `style --untagged`, level check, exports)
- `normalize measure` / `apply` use `choose_tracks` (so `D:/` works) and `cli._measure_loudness` (MeasurementCache first, `measure_batch_parallel(cache_db_path=...)` for the rest: resumable); `apply` previews by default and writes through `prepare_write`; `--destructive` is the only path that touches audio

**Replaced files (`files replaced`):**
- `files/replaced.py`: `find_replacements(songs, local_path)` pairs an entry whose file is gone with the one entry in the same folder with the same name (`_name`: no track number, no extension, NFC) and length within 2 s; of several candidates only the one in another format counts (a renamed mp3 next to the new flac); `carry_over()` moves User2/Grouping/Rating/Color where the new entry has none, adds play counts, keeps the earlier FirstSeen; the command remaps `TagHistory`/`LabelStore`, removes the old entry, and leaves out offline volumes
- `TagHistory.remap_path` / `LabelStore.remap_path` merge into a target that already has rows (`UPDATE OR IGNORE` + delete: the target's own owned tag / answer stays); a plain UPDATE hit the UNIQUE key when both entries had been tagged
- `VDJDatabase.raw_attributes(path, child)` reads XML attributes the models do not carry (`FirstPlay`); `TrackResolver.candidate_path()` = the local path whether or not it exists
- VirtualDJ re-reading file tags wipes `Grouping` where the file has no grouping tag and resets it to MIK's `Energy N` where it has one (2,763 tracks on 2026-12-20, restored from backup); User2 survives. An energy-scale preview filling thousands of tracks is the sign: restore before tagging
- Caches are keyed by the local file, so a replaced file needs features, loudness and MIK data again; static lists hold file paths, so re-export after a swap (250 tracks swapped 2026-12-20)

**Mixed In Key data:**
- `analyze mik` caches only file-tag reads (`mik-tags:v1`) and merges MIK's collection (`Collection10` then `Collection11`, immutable read-only) fresh every run via `load_mik_records()`; collection paths come from macOS bookmarks and are matched with `path_key()` (NFC)
- `read_mik_tags()` is the single MIK tag reader (skips GEOB/APIC/PRIV, so WAV/AIFF work); `MixedInKeyReader` is a thin wrapper kept for `import-mik` and the GUI worker
- `files/tag_io.open_tags()` / `frame_text()` are the shared tag-opening helpers (MP3 falls back to ID3 when mutagen can't parse the stream)
- `analyze import-mik` = `mik_data.plan_keys()` over cached MIK records: fills empty `Tags/@Key` (standard notation, `--overwrite` replaces differing keys, `--folder` scopes), never energy; preview by default, `prepare_write` on `--apply` (the old version skipped every `D:/` path and wrote without the guard)
- `mik_data.mik_bpms(cache, paths)`: MIK's whole-track BPM stands in where VirtualDJ has no `Scan` BPM yet (`cli._mik_bpms`: `analyze features` felt tempo, Play Paths and artist-list order via `PathTrack.from_song(..., bpm)`); VirtualDJ's BPM wins when present; needs `analyze mik` first
- Precedence for later phases: MIK key/mode/energy win over the audio estimates in features:v2
- `AnalysisCache.put_batch()` for bulk writes (one transaction)
- While a full `analyze features` run is going, swap fills up and the single-process test suite can abort at random points; run tests in chunks or after the run

**Pydantic Models:**
- Use `alias` for XML attribute names, `populate_by_name=True`
- `computed_field` for derived values like `energy_level`

**Player Architecture (3-layer, API-ready):**
- `PlaybackEngine` (pure Python, no Qt) → `PlaybackBridge` (Qt signals) → UI widgets
- Engine uses callbacks/observer pattern, bridge converts to Qt Signals for thread safety
- VLC graceful degradation: `engine.initialize()` returns False if VLC not found
- `TrackInfo.from_song()` bridges Song model to player-specific dataclass; `file_path` stays the database path (play counts, ratings, cues), `player/paths.media_path()` resolves `D:/` to the local file (engine, album art, waveform worker); `TrackInfo.start_s` opens VLC at a position (`:start-time`)
- Play count + last played updated on `track_finished` signal via `update_song_infos()`
- Debounced save: `QTimer.singleShot(5000)` batches rapid changes during playback
- WaveformCache (SQLite at `~/.vdj_manager/waveforms.db`) caches peak data as `waveform.PEAK_DTYPE` (float64) whatever the decoder returned; a blob of another size is a miss

**GUI Architecture (8 panels):**
- Database, Normalization, Files, Analysis, Export, Player, Workflow, Labeling (Ctrl+1..8)
- `PausableWorker` = task state + signals + `PauseControl` (pause/resume/cancel via QMutex/QWaitCondition); it has no run loop, the subclass writes `run()` (only the loudness workers use it)
- `PausableAnalysisWorker` for analysis workers with pause/resume/cancel and ProcessPoolExecutor batching
- `SimpleWorker` for quick operations (backup, clean)
- Analysis workers stream results via `result_ready = Signal(dict)` for real-time GUI updates
- Every panel's pause/resume/cancel goes through `ProgressWidget.follow(worker)`: the buttons are connected once in the widget and reach the latest worker only (never connect them per run); `connect_worker()` = `follow()` + results log, completion and `notice` messages (Normalization)
- Analysis and Workflow panels start every worker through `_launch(kind, ...)` and share `ui/widgets/analysis_run.AnalysisRunMixin` (`_apply_result_to_db`; `_save_if_needed`, so tests patch `analysis_run.save_database`)
- `TagEditor` never touches the database: it emits `tags_edited(path, updates, done_text)`, `DatabasePanel._on_tags_edited` writes and reports, and `_refresh_single_track` hands the stored song back with `set_stored()` (typed fields untouched)
- Mood analysis: model selector (MTG-Jamendo 56-class CNN or heuristic), threshold, max tags controls
- Online mood enrichment: Last.fm → MusicBrainz → local model fallback chain
- `MoodBackend` protocol allows pluggable model backends (MTG-Jamendo, heuristic, future Music2Emo)
- Checkpoint system saves state at batch boundaries for task recovery (the start-up resume dialog reads them); `CheckpointManager.save` writes a temp file and replaces, compact JSON
- Results tables (`results_table._follow_new_rows`): content-sized columns measure visible rows only and the scroll to the newest row is one timer per burst; a per-row `scrollToBottom` with Qt's defaults made 10,000 rows cost 110 s
- `batch_runner.cpu_workers()` is the default worker count (cores - 1) everywhere; `tensorflow_workers()` for TF jobs
- All destructive operations auto-backup the database first
- Qt signals require event loop pumping in tests: `QCoreApplication.processEvents()`
- Colours live in `ui/theme.py` only (`ThemeColors`; `status_qcolor()` for table cells, `readable_on()` for text on a coloured fill); `tests/test_theme.py::TestContrast` enforces 4.5:1 for text/status colours and 3:1 for the focus outline, so check `contrast_ratio()` before changing a colour
- Keyboard focus: QSS `:focus` rules use `border_focus`; custom-painted widgets draw their own outline in `paintEvent` when `hasFocus()` (star rating: arrows/0-5/Delete; waveform: Left/Right 5 s, Shift 30 s, Home); icon-only buttons need `setAccessibleName`

## Configuration Paths

```
~/.vdj_manager/
├── backups/            # Timestamped database backups
├── checkpoints/        # JSON task checkpoints for pause/resume
├── models/             # Auto-downloaded Essentia models + metadata JSON (~32MB)
├── measurements.db     # SQLite cache for loudness measurements
├── analysis.db         # SQLite cache for energy/mood/MIK results + features:v2 vectors
├── tags.db             # Tag version history (calibrations, runs, events, owned tags) — not a cache
├── labels.db           # Labeling tasks + your answers (training data) — not a cache
├── waveforms.db        # SQLite cache for waveform peak data
├── logs/               # Rotating log files (vdj_manager.log, 5MB max, 3 backups)
└── lastfm_api_key      # Optional: Last.fm API key (alternative to LASTFM_API_KEY env var)

~/Library/Application Support/VirtualDJ/database.xml  # Primary database (macOS)
/Volumes/MyNVMe/VirtualDJ/database.xml                # Secondary database (external drive)
```

## Testing Notes

- `tests/conftest.py` has shared fixtures: `pytest_configure` (sets `multiprocessing.set_start_method("spawn")` on macOS) and `_qt_cleanup` (autouse fixture running `processEvents()` + `gc.collect()` after each test)
- Module-scoped `qapp` fixture in individual test files for Qt tests
- Qt tests need explicit event loop pumping between signal emissions
- Analysis workers stream results — tests must simulate streaming via `result_ready` before calling `_on_*_finished`
- conftest stubs `batch_runner.wait_for_thermals` (no pmset, no waiting on a hot machine); worker tests patch `vdj_manager.analysis.batch_runner.new_pool` with `side_effect=ThreadPoolExecutor`
- conftest redirects `config.LOG_DIR` to a temp folder for the session (CLI tests call `setup_logging()`)
- conftest stubs `core.database.virtualdj_running` to False (override the `_virtualdj_closed` fixture to test the real check) and answers Yes to any QMessageBox at session teardown; a test that leaves a main window with a dirty, unsavable database must clear `window._database`, or closing it opens a modal dialog and hangs
- Workers with lazy imports need patching at the source module (e.g., `vdj_manager.analysis.energy.EnergyAnalyzer`)
- Each bug fix should have a corresponding test case
- CLI tests use `click.testing.CliRunner` with `get_database` patched and an inline executor in place of ProcessPoolExecutor (`tests/test_cli_analyze_features.py`); pass `--no-models` unless the test patches `ensure_models`, or the real downloader runs
