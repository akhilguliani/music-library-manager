# Audio Analysis

VDJ Manager provides AI-powered audio analysis for energy levels, mood classification, and Mixed In Key tag import.

## Shared Feature Layer (`features:v2`)

`analyze features` computes one feature vector per track and caches it in
`~/.vdj_manager/analysis.db` under `analysis_type = "features:v2"`. Energy,
mood and element scoring read from this cache, so audio is decoded and
embedded only once per track. It never modifies `database.xml`.

```bash
vdj-manager analyze features --sample 200          # pilot spread across top-level folders
vdj-manager analyze features                       # whole library (resumes; cached tracks skipped)
vdj-manager analyze features --no-models           # signal features only (no essentia needed)
vdj-manager analyze features --report pilot.json   # per-track features, models and timing
```

**What is sampled:** three 30 s windows at 15%, 50% and 80% of the track
(intro, middle, late). Each per-window feature is stored as a mean *and* a
standard deviation, so builds and drops show up (e.g. `loudness_std`,
`loudness_per_window`).

**Signal features** (librosa + numpy/scipy, soundfile-first decoding):

| Feature | Meaning |
|---------|---------|
| `felt_tempo` | VirtualDJ BPM (cross-checked with librosa) folded by octaves into the dance range (default 58-116 BPM). `tempo_source` is `agree`, `vdj` or `librosa`; `tempo_fold` is 0.5 when a double-time BPM was halved |
| `loudness_integrated`, `loudness_range` | BS.1770 gated loudness (LUFS, mono downmix +3 dB) and EBU-style loudness range (LU) |
| `crest_db` | Peak-to-RMS ratio (dynamic range) |
| `low_ratio_*` | Share of spectral energy below 150 Hz (bass weight) |
| `onset_density_*` | Detected onsets per second |
| `percussive_ratio_*` | Percussive share of energy (HPSS) |
| `flatness_*`, `rolloff_*`, `centroid_*` | Noisiness, high-frequency rolloff, brightness |
| `key`, `mode`, `mode_strength` | Krumhansl key estimate; `mode_strength` > 0 leans major, < 0 minor |

**Model outputs** (Essentia, requires the `mood` extra; skipped otherwise):

| Output | Model |
|--------|-------|
| `danceability`, `mood_happy`, `mood_sad`, `mood_relaxed`, `mood_aggressive`, `mood_party`, `mood_acoustic`, `mood_electronic` | Binary heads on Discogs-EffNet (probability of the positive class) |
| `voice_instrumental`, `gender` | Probability of a lead voice, and that it is female (only meaningful when `voice_instrumental` is high; high male voices can read as female) |
| `approachability`, `engagement` | Regression heads on Discogs-EffNet |
| `mtg_jamendo` | All 56 MTG-Jamendo mood/theme scores |
| `genre` | Discogs-400 styles: top 8 plus styles of interest (Zouk, Compas, Reggaeton, Dancehall, Afrobeat, Contemporary R&B, Neo Soul...) |
| `valence`, `arousal` | emoMusic head on MSD-MusiCNN (1-9 scale; no valence/arousal head exists for Discogs-EffNet) |
| `embedding` | Mean Discogs-EffNet embedding (1280-d, float16, base64) for future custom classifiers |

**Track selection** (shared by all analysis commands that use it): tracks in
the excluded folders (`Mafie Do-Not-Play music`, `Samples`, `Courses`,
`Sets`, `Serato_Rec`, `VDJBackup`), shorter than 2 minutes, longer than 8
minutes, non-audio files (`.zip`, `.vdjsample`, video) and missing files are
skipped. Windows paths (`D:/...`) are resolved through the path mappings to
local files; database entries are never changed.

**Performance:** about 1.2 s wall-clock per track with 4 workers (decode
0.3 s, signal features 1.2 s, models 1.4 s single-threaded). TensorFlow
already uses every core, so more workers add memory (~1-1.7 GB each) without
adding throughput. Workers that crash on an undecodable file are isolated and
the run continues; if the drive disconnects, the run waits for it and retries
the affected tracks. Long runs can add cool-down pauses
(`--cooldown-every 300 --cooldown-seconds 180`) and pause on macOS thermal
pressure (on by default).

## Online Metadata (`metadata:v1`)

`analyze metadata` works out *which recording* each track is, then pulls
open metadata about it into the analysis cache (`analysis_type =
"metadata:v1"`). It never modifies `database.xml` or audio files, and
re-running only fetches what is missing, failed or older than 90 days.

```bash
vdj-manager analyze metadata --sample 200 --report meta.json   # pilot
vdj-manager analyze metadata                                    # whole library (resumable)
vdj-manager analyze metadata --sources deezer,reccobeats        # limit sources
```

**Identity** is established in order of trust:

| Method | How | Trusted for enrichment |
|--------|-----|------------------------|
| `file_isrc` | ISRC embedded in the file's tags (validated format; junk like `WWW.DJMAZA.COM` ignored) | yes |
| `file_mbid` | MusicBrainz recording ID in the file's tags | yes |
| `acoustid` | Chromaprint fingerprint (`fpcalc`) matched on AcoustID, score >= 0.85 | yes |
| `text` | Fuzzy search on Deezer, then MusicBrainz: artist + title similarity x duration agreement >= 0.85 | yes |
| `candidate` | Best text match scored 0.6-0.85, or a title-only match | no (review only) |
| `retry` | A service failed (e.g. MusicBrainz "busy"); tried again next run | no |
| `none` | Nothing found | no |

Search tries several variants: tag artist + cleaned title (version suffixes
like " - Zouk Remix" removed), an original artist embedded in the title
("The Mack - Nevada - Zouk Remix"), swapped artist/title tags, and title
only for DJ edits. Title-only matches never pass the accept threshold. A DJ
edit's audio differs from the original, so many zouk remixes stay
unresolved; that is expected.

**Enrichment sources:**

| Source | Data | Needs |
|--------|------|-------|
| ReccoBeats | Spotify-style audio features by ISRC (energy, valence, danceability, acousticness, instrumentalness, speechiness, liveness, loudness, tempo, key, mode); medians across re-releases | nothing |
| MusicBrainz | Genres, tags, ISRCs | nothing (1 request/s) |
| Last.fm | Listener tags; artist tags (marked `level: artist`) when the track has none | `LASTFM_API_KEY` |
| AcoustID | Fingerprint identity | `ACOUSTID_API_KEY` + `brew install chromaprint` |
| Sonovault | ISRC lookup, genre, BPM, key | `SONOVAULT_API_KEY`; off by default (`METADATA_CONFIG["use_sonovault"]`) because the free tier is 1,000 requests/month |
| Deezer | Search, ISRC, release date | nothing |

Online metadata is secondary evidence: a remix usually matches its original
recording, whose metadata describes the source song rather than the edit.

ReccoBeats is queried after identities are resolved, 40 ISRCs per request.
Re-runs skip tracks whose identity is confirmed and whose sources are fresh,
without reading their tags. MusicBrainz and Last.fm rate limits are shared
with the older online mood/genre lookups.

**Pilot (200 tracks):** 49 file ISRC + 50 text matches confirmed (spot
checks all correct), 15 review candidates, 60 not found (mostly DJ edits),
26 retry while MusicBrainz was overloaded; ReccoBeats features for 74
tracks, Last.fm tags for 127. About 1.5-2 s per track with 4 workers
(MusicBrainz's 1 request/s limit dominates).

## Energy 1-10 learned from Mixed In Key (`energy-v1`)

`analyze energy-scale` learns Mixed In Key's energy from the `features:v2`
cache (run `analyze features` and `analyze mik` first), so every track gets
a value, including those MIK never analysed. It previews by default.

```bash
vdj-manager analyze energy-scale                       # preview: accuracy, histograms, biggest changes
vdj-manager analyze energy-scale --scale mik           # MIK's own (clustered) scale
vdj-manager analyze energy-scale --apply               # fill empty Grouping only
vdj-manager analyze energy-scale --apply --overwrite   # also replace existing values
vdj-manager analyze energy-scale --recalibrate         # refit the model
```

**Model.** A ridge regression from the named features plus the EffNet
embedding to MIK energy, with its strength chosen by 5-fold cross-validation
(about 0.79 rank correlation and 96% within ±1 on this library).

**Scales.**

| Scale | Meaning |
|-------|---------|
| `spread` (default) | Library deciles: 10% of tracks per level, so 1-3 and 8-10 are used |
| `mik` | MIK's value where it exists; others mapped onto MIK's distribution |

For `spread`, a MIK track keeps its MIK order: it moves within its MIK
level by MIK's own energy segments, plus a small audio-model tie-break.

**Writing.** Empty Grouping is filled. Existing energy is replaced only
with `--overwrite`. Grouping text that is not an energy value is never
touched. Legacy `Energy N` values are always rewritten as plain `N` (same
value). Every write backs up first, refuses while VirtualDJ is running, and
is recorded in `tags.db` (family `energy`, scale in the run's params).

## Elements (`elements-v2`)

`analyze elements` tags each track with an element, a tier inside it and,
when two elements are close, a secondary element, written to `Tags/@User2`
as plain hashtags (for example `#earth #roots`, or `#water #river #wind`).
It needs the `features:v2` cache and energy in Grouping (`energy-scale`).

```bash
vdj-manager analyze elements               # preview: CV agreement, element x tier table, 15 examples each
vdj-manager analyze elements --untagged    # only tracks without an element tag
vdj-manager analyze elements --apply       # back up, then write
vdj-manager analyze elements --reseed      # re-read the seed lists and refit
```

| Element | Meaning | Tiers (calm -> intense) |
|---------|---------|-------------------------|
| Earth | rhythm, grounding | soil, roots, quake |
| Water | vocal emotion, intimacy | still-water, river, storm-tide |
| Fire | heat, peak | embers, flame, wildfire |
| Wind | space OR lightness | breath, breeze, gale |

**Model.** A ridge classifier on the EffNet embedding plus named features,
trained on the tier lists of the hand-built `Folders/Elements.subfolders`
(the "Named ..." lists are left out). The seeds are snapshotted to
`~/.vdj_manager/element_seeds.json` on first use, so rebuilding that folder
never feeds back into training; `--reseed` re-reads it. The stated axes in
`config.ELEMENTS` are blended in with a small weight (`ELEMENT_RULES`).

**Decisions.** The weakest 15% of best scores get no element, and so do
tracks unlike every seed (the 12% with the lowest mean cosine similarity
to their 5 nearest seed tracks): the classifier extrapolates badly into
genres the lists never covered. A secondary
element is added when the runner-up is about as close as the closest 20%
of tracks. Tiers are thirds of energy (with an arousal tie-break) among the
tracks of that element, so Embers is the calmest Fire, not low energy.

**Writing.** Same guarantees as dance tags: hand tags are never touched,
the tool replaces only element tags its history says it wrote (family
`elements`), backs up first and refuses while VirtualDJ is running.

## Dance Tags (`dance-v1`)

`analyze dance-tags` writes a dance-oriented mood vocabulary to
`Tags/@User2` as plain hashtags, scored from the `features:v2` cache.

```bash
vdj-manager analyze dance-tags                  # preview (never writes)
vdj-manager analyze dance-tags --strictness 1.5 # fewer tags; <1 = more tags
vdj-manager analyze dance-tags --recalibrate    # rebuild library calibration
vdj-manager analyze dance-tags --apply          # back up, then write
vdj-manager analyze tag-history                 # list runs
vdj-manager analyze tag-history --track "D:/Main/x.mp3"
```

**Vocabulary.** Every track gets one pace tag (`#chill` / `#groove` /
`#drive`, from a single drive score split 25/50/25). Any of these is added
when its score clears its threshold, so the number of tags follows the
evidence:

| Tag | Meaning |
|-----|---------|
| `#crowd-pleaser` / `#deep-cut` | Most / least approachable 20% |
| `#sensual`, `#romantic`, `#melancholic`, `#uplifting`, `#playful`, `#dark`, `#dreamy`, `#epic` | Feel |
| `#acoustic`, `#percussive` | Texture |
| `#instrumental`, `#female-vocal` | Vocals (experimental) |

**Scoring.** Every input (MTG-Jamendo classes, the Essentia mood heads,
valence/arousal, signal features) is converted to its percentile within
the library; a tag score is a weighted mean of those percentiles; a tag is
written when its score reaches the level of the top `share` of the library
(`DANCE_VOCAB` in `config.py`). `--strictness` scales every share. The
calibration is stored and reused until the vocabulary version, the
features version or the model set changes (then it is rebuilt).

**Ownership and history.** `~/.vdj_manager/tags.db` records every run
(vocabulary, features version, models, calibration, strictness) and every
tag added or removed per track with its score. The tool only removes tags
its history says the same vocabulary family wrote; the old mood tooling's
tags (`#energetic`, `#bright`, ... ) are replaced once, on a track's first
run. Hand tags, including hand-typed `#chill`, are never removed.
`files remap` keeps the history in step with renamed paths.

## Style (Phase 6)

`vdj-manager analyze style` gives every track one style tag: `#zouk`,
`#kizomba` (kizomba family: kizomba, urbankiz, tarraxinha, semba) or
`#fusion` (zoukable fusion and everything else).

Your own data decides where it is clear:

| Source | Example | Effect |
|--------|---------|--------|
| Title / file name | "Waves - Zouk Remix", "Despacito Kizomba Remix" | decides |
| Genre field | Zouk, Zouk Remix, Kizomba, Zoukable Chill (→ fusion) | decides |
| Hand tag | `#Kiz` | decides |
| Labeling tab | "Style: review" answers | decides (overrides all) |
| Other Genre | Pop, R&B, Bhangra → fusion | trains the model only |
| Folder name | "ZOUK 2022", "Urban Kiz", "Zoukable songs" | trains the model only |

Genre values with no style information ("Other", "Unknown", "African
Music", "Zouk/Kizomba", download-site names) are ignored. When Genre and
folder disagree (Genre "Pop" in a zouk folder: the original or a remix?)
the track is left out of training and the model decides from the sound.

On the MyNVMe library: 87% agreement with the labels (5-fold CV), AUC
0.93-0.95 per style; about 2,400 tracks have a clear label and the model
tags the other ~12,800. The "Style: review" task in the Labeling tab lists
tracks where the model disagrees with a clear label first, then its
closest calls.

## Personal Tags (Phase 7)

`vdj-manager analyze hashtags` learns the hashtags you write yourself.
Any hand tag with 10+ tracks is a candidate; the tracks you tagged are the
examples (tags this tool wrote never count), and "yes"/"no" answers from
the Labeling tab's `#tag: check` and `#tag: suggestions` queues add
examples and exclusions.

| Column | Meaning |
|--------|---------|
| Your tracks | hand-tagged examples (plus "yes" answers) |
| AUC | how well the model ranks your tracks above the rest (cross-validated) |
| Recall | share of your own tracks that reach the tagging threshold |
| Written | only tags with AUC >= 0.8 are written |
| Model adds | tracks that would get the tag (top 3% of the library at most) |

First run on the library: #ClearBeat, #Mellow, #neo, #rnb, #Traditional
and #Tribal clear the bar; #HighEnergy (0.78), #Desi and the rest need more
examples. Grow one with the `#tag: suggestions` queue, then re-run: new
answers retrain the model. Hand tags are never removed; written tags use
your spelling (`#ClearBeat`) and belong to the `hashtags` family.

## Labeling (fine-tuning the models)

The **Labeling** tab (Ctrl+8) asks you about one track at a time and stores
your answers in `~/.vdj_manager/labels.db`. A task is a question, a set of
answers and a queue of tracks; any kind of label works. Click **New…** and
pick a source:

| Source | What it asks | Answers used for |
|--------|--------------|------------------|
| Elements: review disagreements | tracks in your Elements lists the model disagrees with | element model training (move, keep or "none") |
| Elements: close calls | tracks the model can barely split between two elements (e.g. Water vs Wind) | element model training |
| Style: review | tracks where the style model disagrees with your labels, then its closest calls | style model training |
| Elements: is it really …? | tracks given an element that sound unlike every example of it | element model training ("none" = negative example) |
| Hashtag: yes / no check | half tagged, half untagged tracks, tags hidden | measuring any User 2 tag (ours or yours) |
| Hashtag: suggest more | untagged tracks that sound like your tagged ones | growing a personal tag (e.g. #HighEnergy) |
| Any VirtualDJ list | a `.vdjfolder` list with your own answer options | stored for later models |

Keys: **1–9** answer, **S** skip, **Backspace** back (re-answer), **Space**
play/pause, **J** jump through the track (30% → 60% → 85%). Playback starts
at 30% of the track and uses the local copy of `D:/` tracks. Progress is
saved on every answer, so you can stop and resume any time.

`vdj-manager analyze elements` trains on your Elements lists plus every
Elements answer: an answer overrides the list, and "none" teaches the model
what isn't an element. The model is re-fitted automatically when answers
change. `files remap` carries answers over to the new paths.

## VirtualDJ Folders from Tags (Phase 5)

`vdj-manager export folders` writes a `VDJ Manager Tags` folder to
VirtualDJ's Folders directory (next to the database) with live filter
folders on `User 2`:

| Folder | Contents |
|--------|----------|
| Elements | Earth / Water / Fire / Wind: "All" (incl. secondary) + 3 tiers each |
| Feelings | one folder per dance tag (#sensual, #romantic, ...) |
| Pace | chill / groove / drive |
| Combos | curated pairs, e.g. Sensual Earth (#earth + #sensual) |
| Styles | Zouk / Kizomba / Fusion: "All", then per element and per feeling |
| Play Paths | static ordered lists per style: "warm-up to peak" + one per element |

Filters update as tags change, so re-export only when the tree changes.

### Artist playlists

`vdj-manager export artist-lists` writes a second folder, `French & Afro`,
with ordinary (static) playlists picked by artist: French Afro Love, French
RnB & Pop, French-Caribbean Zouk & Kizomba, Afro Soul and Afrobeats. The artists per
list are in `config.ARTIST_LISTS`; add a name there and re-run to pull that
artist's tracks in. Each list keeps one copy of a song (the one you played
most) and is ordered to flow by energy, tempo and key. Unlike the filter
folders these lists do not update on their own: re-run the command after
adding music.

Play Paths are fixed lists (re-export to refresh them). Each one climbs the
energy levels (Grouping 1-10); within a level each next track is the one
closest in felt BPM (VirtualDJ's BPM folded into 58-116) and Camelot key,
preferring not to slow down. Play one from the top for a warm-up, or jump
in at your current energy. They need style tags, so run
`analyze style --apply` first; until then the preview says "No Play Paths
yet". Weights: `config.PLAY_PATH_WEIGHTS`.
The tool owns only that root: a manifest lists the files it wrote, a root
it didn't create is refused, and folders you add inside are kept. Close
VirtualDJ before `--apply`; the Folders directory is backed up first.

## Energy Analysis

Calculate energy levels (1-10) for tracks using audio features:

```bash
vdj-manager analyze energy              # All tracks
vdj-manager analyze energy --untagged         # Only untagged tracks
```

Energy is calculated from tempo, RMS energy, and spectral centroid, then stored in `Tags/@Grouping` as a plain number (e.g., "7").

## Mood Classification

Multi-label mood classification using AI models:

```bash
vdj-manager analyze mood
```

Moods are stored in `Tags/@User2` as space-separated hashtags (e.g., "#happy #uplifting #summer").

### Available Models

| Model | Description |
|-------|-------------|
| MTG-Jamendo | 56-class multi-label CNN (recommended). Auto-downloads ~80MB model. |
| Heuristic | Legacy audio-feature-based classification. No model download needed. |

### Online Mood Enrichment

When enabled, mood lookup uses a multi-tier fallback chain that never gives up:

1. **Last.fm track tags** (cleaned artist/title metadata)
2. **Last.fm artist tags** (fallback when track has no tags)
3. **MusicBrainz genres**
4. **Primary local model** (MTG-Jamendo or Heuristic)
5. **Fallback local model** (the other model)
6. **"unknown"** (last resort -- analysis never returns "failed")

All online lookups use **exponential backoff retry** (up to 3 retries) for transient network errors, including library-specific exceptions like `musicbrainzngs.NetworkError` and `pylast.NetworkError`.

Setup:

```bash
# Set Last.fm API key
export LASTFM_API_KEY=your_api_key_here
# Or persist to file
echo "your_api_key_here" > ~/.vdj_manager/lastfm_api_key
```

Get a free API key at [last.fm/api/account/create](https://www.last.fm/api/account/create).

## Mixed In Key Import

Import energy and key data from Mixed In Key tags embedded in audio files:

```bash
vdj-manager analyze import-mik --local
```

MIK energy goes to `Tags/@Grouping`, MIK key to `Tags/@Key`.

## Desktop GUI

The **Analysis** tab in the [Desktop Application](Desktop-Application) provides 3 sub-tabs with real-time streaming results:

- **Energy**: Analyze tracks for energy levels
- **MIK Import**: Import Mixed In Key tags
- **Mood**: Multi-label mood classification with model selection

Features:
- **Windows-path support**: Databases with Windows paths (e.g., MyNVMe `D:\...`) are fully supported -- cached results from previous runs are applied, and online mood lookup works for tracks with artist/title metadata
- **Local/remote breakdown**: Info labels show "X tracks (Y local, Z remote)" when the database contains Windows paths
- Format column showing file extension
- Color-coded status (green for success, red for errors)
- Sortable columns
- Pause/Resume/Cancel controls
- Persistent SQLite cache (`~/.vdj_manager/analysis.db`) avoids re-analyzing unchanged files
- **No "failed" status**: Mood analysis always produces a result -- uses multi-tier fallback (online -> primary model -> fallback model -> "unknown")

See [CLI Commands](CLI-Commands) for the full command reference and [Mood Analysis Research](Mood-Analysis-Research) for model comparison details.
