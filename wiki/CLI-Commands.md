# CLI Commands Reference

## Global Options

```bash
vdj-manager --version         # Show version
vdj-manager --help            # Show help
vdj-manager --verbose/-v ...  # Enable debug logging to console and log file
```

The `--verbose` flag can also be set via the `VDJ_VERBOSE` environment variable. Log files are written to `~/.vdj_manager/logs/vdj_manager.log` regardless of the verbose flag (file handler always captures DEBUG).

## Database Commands (`db`)

### `db status`

Show library statistics.

```bash
vdj-manager db status [OPTIONS]

Options:
  --local       Use local database only
  --mynvme      Use MyNVMe database only
  --both        Show both databases (default)
  --check-files Check if files exist (slower)
```

**Example:**
```bash
vdj-manager db status --both --check-files
```

### `db backup`

Create a backup of the database.

```bash
vdj-manager db backup [OPTIONS]

Options:
  --local       Backup local database
  --mynvme      Backup MyNVMe database
  --both        Backup both (default)
  -l, --label   Optional label for backup
```

**Example:**
```bash
vdj-manager db backup --both -l "before_cleanup"
```

### `db prune-backups`

Delete old database backups. Previews by default.

```bash
vdj-manager db prune-backups [OPTIONS]

Options:
  --apply       Delete the listed backups
```

Per database it keeps the newest 10 backups, the newest of each day for the
last 30 days, and the newest of each month before that
(`config.BACKUP_RETENTION`). Folder backups are not touched. The same
pruning runs after every backup (`BACKUP_RETENTION["auto"]`).

### `db validate`

Check file existence and validate entries.

```bash
vdj-manager db validate [OPTIONS]

Options:
  --local       Validate local database
  --mynvme      Validate MyNVMe database
  -v, --verbose Show detailed output
```

### `db clean`

Remove invalid entries from the database.

```bash
vdj-manager db clean [OPTIONS]

Options:
  --non-audio   Remove non-audio entries (zip, mp4, etc.)
  --missing     Remove entries with missing files
  --dry-run     Preview without making changes
  --local       Clean local database
  --mynvme      Clean MyNVMe database
```

**Example:**
```bash
# Preview cleanup
vdj-manager db clean --non-audio --missing --dry-run --local

# Execute cleanup
vdj-manager db clean --non-audio --missing --local
```

---

## File Commands (`files`)

### `files scan`

Preview new files in a directory.

```bash
vdj-manager files scan DIRECTORY [OPTIONS]

Options:
  --recursive/--no-recursive  Scan subdirectories (default: recursive)
```

### `files import`

Add new files to the database.

```bash
vdj-manager files import DIRECTORY [OPTIONS]

Options:
  --recursive/--no-recursive
  --dry-run     Preview without importing
  --local       Import to local database
  --mynvme      Import to MyNVMe database
```

### `files remove`

Remove entries from the database.

```bash
vdj-manager files remove [OPTIONS]

Options:
  --missing     Remove entries with missing files
  --dry-run     Preview without removing
  --local       Remove from local database
  --mynvme      Remove from MyNVMe database
```

### `files remap`

Remap Windows paths to macOS paths.

```bash
vdj-manager files remap [WINDOWS_PREFIX] [MAC_PREFIX] [OPTIONS]

Options:
  --detect      Show all Windows paths grouped by prefix
  --interactive Interactive mapping mode
  --apply       Apply configured mappings
  --dry-run     Preview remapping
  --local       Remap in local database
  --mynvme      Remap in MyNVMe database
```

**Examples:**
```bash
# Detect Windows paths
vdj-manager files remap --detect --mynvme

# Add custom mapping
vdj-manager files remap "D:/MyMusic/" "/Volumes/External/MyMusic/"

# Apply all mappings
vdj-manager files remap --apply --mynvme
```

### `files replaced`

Move a track's data to the file that replaced it, for example after swapping an mp3 for a flac. VirtualDJ adds the new file as a new track; the old entry, whose file is gone, still holds the hashtags, energy and play history.

Each entry whose file is gone is paired with the one entry in the same folder that has the same name (leading track number and extension aside) and the same length. Hashtags, energy, rating and colour move over where the new entry has none, play counts add up, the track is renamed in the tag history and the labels, and the old entry is removed. Where a renamed copy in the old format sits next to the new format, the new format is taken. Anything unclear is listed and left alone, and tracks on a drive that is not connected are never treated as gone. No file is touched.

```bash
vdj-manager files replaced [OPTIONS]

Options:
  --apply            Write (VirtualDJ closed; database backed up first)
  --show INTEGER     Pairs to list in the preview
  --local / --mynvme
```

### `files duplicates`

Find duplicate entries.

```bash
vdj-manager files duplicates [OPTIONS]

Options:
  --by-hash     Find exact duplicates by file hash (slow)
  --local       Check local database
  --mynvme      Check MyNVMe database
```

---

## Analysis Commands (`analyze`)

### `analyze features`

Compute and cache the shared audio feature vector (`features:v2`) used by energy, mood and element scoring. Writes only to the analysis cache, never to `database.xml`; re-running resumes where it left off (cached tracks are filtered out before any worker starts). If the music drive disconnects, the run waits for it and retries the affected tracks instead of failing them.

Recommended for a full-library run on an external drive:

```bash
vdj-manager analyze features --cooldown-every 300 --cooldown-seconds 180
```

```bash
vdj-manager analyze features [OPTIONS]

Options:
  --sample N            Analyze N tracks spread across top-level folders
  --seed N              Random seed for --sample (default 0)
  --limit N             Analyze at most N tracks
  --models/--no-models  Also run the Essentia model suite (default: on)
  --force               Recompute even if cached
  --workers N           Worker processes (default 4)
  --report PATH         Write per-track features, model outputs and timing as JSON
  --cooldown-every N    Pause after every N tracks so the machine/drive can cool (0 = off)
  --cooldown-seconds S  Length of each cool-down pause (default 180)
  --thermal-guard/--no-thermal-guard
                        Pause while macOS reports thermal pressure (default on)
  --dry-run             Show eligible tracks and skip reasons only
  --local               Use local database
  --mynvme              Use MyNVMe database (default)
```

### `analyze metadata`

Resolve each track's identity (file ISRC/MBID, AcoustID fingerprint, fuzzy text search with duration check) and fetch open metadata (ReccoBeats, MusicBrainz, Last.fm, Sonovault) into the analysis cache. Never modifies `database.xml` or audio files; re-running only fetches missing, failed or stale data.

```bash
vdj-manager analyze metadata [OPTIONS]

Options:
  --sample N        Look up N tracks spread across top-level folders
  --seed N          Random seed for --sample (default 0)
  --limit N         Look up at most N tracks
  --sources LIST    Comma-separated: musicbrainz,deezer,reccobeats,acoustid,lastfm,sonovault
  --force           Ignore cached identities and source records
  --workers N       Concurrent lookups (default 4)
  --report PATH     Write per-track identity and enrichment as JSON
  --dry-run         Show eligible tracks and configured sources only
  --local / --mynvme
```

### `analyze dance-tags`

Write the dance mood vocabulary (pace + threshold-based feel, crowd, texture and vocal tags) to `Tags/@User2` from the `features:v2` cache. Previews by default; `--apply` backs up and writes. Every applied change is recorded in `~/.vdj_manager/tags.db`; hand tags are never removed.

```bash
vdj-manager analyze dance-tags [OPTIONS]

Options:
  --apply             Write tags to database.xml (default: preview)
  --recalibrate       Rebuild the calibration from all cached feature vectors
  --strictness X      >1 fewer tags, <1 more tags (default 1.0)
  --sample N / --seed N / --limit N
                      Narrow which tracks are previewed/written
  --show N            Preview rows to print (default 30)
  --report PATH       Per-track before/after tags and scores as JSON
  --local / --mynvme
```

### `analyze energy-scale`

Energy 1-10 learned from Mixed In Key (Phase 2). Previews model accuracy, current-vs-new histograms and the largest differences; `--apply` backs up and writes `Tags/@Grouping`.

```bash
vdj-manager analyze energy-scale [OPTIONS]

Options:
  --apply          Write Grouping (default: preview)
  --scale S        spread (10% of the library per level, default) | mik
  --overwrite      Also replace existing energy values (default: fill empty)
  --recalibrate    Refit the model on all cached tracks
  --show N         Largest differences to list (default 20)
  --report PATH    Per-track current/new energy and scores as JSON
  --local / --mynvme
```

### `analyze elements`

Element (Earth/Water/Fire/Wind) + tier + optional secondary element (Phase 4), written to `Tags/@User2`. Previews seed-list agreement, an element x tier table and random examples per element.

```bash
vdj-manager analyze elements [OPTIONS]

Options:
  --apply          Write element tags (default: preview)
  --untagged       Only tracks without an element tag yet
  --recalibrate    Refit from the seed snapshot and all cached tracks
  --reseed         Re-read the Elements folder seed lists (implies --recalibrate)
  --sample N / --seed N / --limit N
  --examples N     Random examples per element (default 15)
  --report PATH    Per-track before/after tags and scores as JSON
  --local / --mynvme
```

### `analyze style`

One style tag per track, `#zouk`, `#kizomba` or `#fusion` (Phase 6), written to `Tags/@User2`. Clear labels you already wrote decide; a classifier trained on them plus Genre and folder names tags the rest. Previews label agreement, a style table (from your labels / from the model / model disagrees) and random model-tagged examples.

```bash
vdj-manager analyze style [OPTIONS]

Options:
  --apply          Write style tags (default: preview)
  --untagged       Only tracks without a style tag yet
  --recalibrate    Refit the style model
  --sample N / --seed N / --limit N
  --examples N     Random model-tagged examples per style (default 10)
  --report PATH    Per-track before/after tags and scores as JSON
  --local / --mynvme
```

### `analyze hashtags`

Learns your own User 2 hashtags (Phase 7): every hand tag with at least 10 examples (`#ClearBeat`, `#Tribal`, `#Mellow`, ...) gets a model trained on the tracks you tagged plus yes/no answers from the Labeling tab's hashtag queues. A tag is written only when its cross-validated AUC is at least 0.8, to the top 3% of the library at most, in your spelling. Your hand tags are never removed, and tags this tool wrote never count as examples. Settings: `config.HASHTAG_RULES`.

```bash
vdj-manager analyze hashtags [OPTIONS]

Options:
  --tag TAG        Only learn this hand tag (repeatable)
  --apply          Write personal tags (default: preview)
  --untagged       Only tracks without personal tags from this tool yet
  --recalibrate    Refit the models
  --sample N / --seed N / --limit N
  --examples N     Random model-tagged examples per tag (default 8)
  --report PATH    Per-track before/after tags and scores as JSON
  --local / --mynvme
```

### `analyze tag-history`

List tagging runs (vocabulary, features version, models, calibration, strictness, database), or every tag change for one track with `--track PATH`.

### `analyze energy`

Analyze tracks for energy levels.

```bash
vdj-manager analyze energy [OPTIONS]

Options:
  --untagged    Only tracks without energy tags
  --dry-run     Preview without tagging
  --local       Use local database
  --mynvme      Use MyNVMe database
```

### `analyze mood`

Tag tracks with mood/emotion using multi-label classification. Supports MTG-Jamendo (56-class CNN) or heuristic backend, with online fallback via Last.fm/MusicBrainz.

```bash
vdj-manager analyze mood [OPTIONS]

Options:
  --untagged        Only tracks without mood tags
  --update-unknown  Re-analyze tracks with #unknown mood
  --online/--no-online  Enable online mood lookup (default: on)
  --lastfm-key KEY  Last.fm API key (overrides env var)
  --model MODEL     Mood model: mtg-jamendo (default) or heuristic
  --threshold FLOAT Min confidence for mood tags (default: 0.1)
  --max-tags INT    Max mood tags per track (default: 5)
  --dry-run         Preview without tagging
  --local           Use local database
  --mynvme          Use MyNVMe database
```

**Examples:**
```bash
# Analyze all tracks with MTG-Jamendo (default)
vdj-manager analyze mood

# Use heuristic backend with lower threshold
vdj-manager analyze mood --model heuristic --threshold 0.05

# Re-analyze unknown tracks with online lookup
vdj-manager analyze mood --update-unknown --online
```

### `analyze mik`

Cache Mixed In Key data for energy calibration: reads MIK's file tags (cached per file) and merges MIK's own collection database (`~/Library/Application Support/Mixedinkey/Collection*.mikdb`, read-only, fresh every run) including MIK's energy-over-time segments. Keys are normalised to Camelot and standard notation. Never modifies `database.xml` or audio files (use `analyze import-mik` to copy MIK values into the database).

```bash
vdj-manager analyze mik [--sample N] [--limit N] [--force] [--workers 4] [--local|--mynvme]
```

### `analyze import-mik`

Copy Mixed In Key's key into the database Key field, from the data cached by `analyze mik` (run that first). Fills empty Key fields only; `--overwrite` also replaces keys that differ from MIK's. Energy is not touched (`analyze energy-scale` owns it). Works for `D:/` tracks resolved to the local drive. Previews by default; `--apply` refuses while VirtualDJ runs and backs up the database.

```bash
vdj-manager analyze import-mik [OPTIONS]

Options:
  --apply         Write keys to database.xml (default: preview)
  --overwrite     Also replace keys that differ from MIK's
  --folder TEXT   Only tracks under this database folder (repeatable)
  --local / --mynvme
```

New music, in order: VirtualDJ adds the files, Mixed In Key analyses them, then `analyze mik`, `analyze import-mik --apply`, `analyze features`, `analyze energy-scale --apply`, `analyze dance-tags --apply`, `analyze elements --apply`, `analyze style --untagged --apply`, `analyze hashtags --apply`, `export folders --apply`, `export artist-lists --apply`. A VirtualDJ batch analysis is not needed first: MIK's BPM stands in until VirtualDJ scans a track.

---

## Tag Commands (`tag`)

### `tag set`

Set a tag value manually.

```bash
vdj-manager tag set FILE_PATH TAG_TYPE VALUE [OPTIONS]

Arguments:
  FILE_PATH   Path to the file in database
  TAG_TYPE    Type: energy, mood, or key
  VALUE       Tag value

Options:
  --local     Use local database
  --mynvme    Use MyNVMe database
```

**Example:**
```bash
vdj-manager tag set "/path/to/track.mp3" energy 7
```

---

## Normalize Commands (`normalize`)

### `normalize measure`

Measure integrated loudness (LUFS) of every eligible track with ffmpeg. Results are cached in `~/.vdj_manager/measurements.db`, so a re-run measures only new or changed files and an interrupted run resumes. `D:/` database paths are read from the local drive. Nothing is written to database.xml or audio files. The summary also reports which LUFS corresponds to VirtualDJ's level 1.0 in this database.

```bash
vdj-manager normalize measure [OPTIONS]

Options:
  --export PATH         Export results to CSV (path, artist, title, LUFS, VirtualDJ level in dB)
  -w, --workers INT     Number of parallel workers
  -n, --limit INT       Limit number of tracks
  --local / --mynvme
```

### `normalize apply`

Correct VirtualDJ's per-track level (`Scan/@Volume`) from measured loudness. VirtualDJ stores how loud a track *is* (louder track, larger value) and its auto-gain evens tracks out; the value is not a gain to apply. The command fills missing levels and corrects those more than `--tolerance` dB away from the measured LUFS. Left alone: tracks VirtualDJ has not scanned yet (it sets the level itself when it scans), tracks with a hand-set gain (`Infos/@Gain`), tracks without a usable measurement, and tracks whose loudness is not confirmed by a second reading within 2 dB (Mixed In Key 11's own LUFS where it has one, otherwise the sampled loudness from `analyze features`); a disagreement is settled by a third, true-stereo reading of the whole file, and what still disagrees is listed, not written. Previews by default; `--apply` refuses while VirtualDJ runs and backs up the database.

```bash
vdj-manager normalize apply [TARGET] [OPTIONS]

Options:
  --apply              Write levels to database.xml (default: preview)
  --tolerance FLOAT    Correct levels further than this many dB off (default: 2)
  --show INT           Largest corrections to list (default: 15)
  --destructive        Rewrite audio files to TARGET LUFS instead (local-path tracks; asks first)
  -w, --workers INT    Number of parallel workers
  -n, --limit INT      Limit number of tracks
  --local / --mynvme
```

---

## Export Commands (`export`)

### `export folders`

VirtualDJ filter folders that browse the library by our tags (Phase 5): Elements (each element + tiers), Feelings, Pace, curated Combos (`config.VDJ_FOLDER_COMBOS`) and Styles (zouk/kizomba/fusion × element/feeling), as live `user 2 contains "#tag"` filters under one root (`VDJ Manager Tags`), plus Play Paths: static lists per style ordered warm-up → peak by energy, then felt BPM and Camelot key (needs style tags). Previews the tree with current track counts; `--apply` refuses while VirtualDJ runs, backs up the Folders directory, and only replaces files listed in its manifest.

```bash
vdj-manager export folders [OPTIONS]

Options:
  --apply          Write the folders (default: preview)
  --root NAME      Root folder name (default: VDJ Manager Tags)
  --folders PATH   VirtualDJ Folders directory (default: next to the database)
  --local / --mynvme
```

### `export artist-lists`

Curated artist playlists as static VirtualDJ lists under their own root folder (`French & Afro`, separate from `VDJ Manager Tags`). One list per entry in `config.ARTIST_LISTS`: artist names (whole names, accents and case ignored; an untagged file is matched on its file name), optional Genre values and database folders. A track joins the first list it matches, copies of a song are reduced to the one played most, and each list is ordered like a Play Path (energy, then felt BPM and Camelot key). The usual skip rules apply. Static lists do not update by themselves: re-run after adding tracks or editing the config. Previews by default; `--apply` refuses while VirtualDJ runs, backs up the Folders directory, and only replaces files listed in its manifest.

```bash
vdj-manager export artist-lists [OPTIONS]

Options:
  --apply          Write the lists (default: preview)
  --root NAME      Root folder name (default: French & Afro)
  --folders PATH   VirtualDJ Folders directory (default: next to the database)
  --local / --mynvme
```

### `export split-lists`

Divide a group of tracks into ordered static lists, one root folder per entry in `config.SPLIT_LISTS`:

- **R&B by Mood**: tracks with Genre R&B or Soul, in an R&B folder, or carrying your `#rnb` tag (the Afro-Soul folder is left out; it has its own list). A track is in every mood list it is tagged with (Sensual, Romantic, Melancholic, Uplifting, Playful, Dark, Dreamy); tracks without a mood tag go to "No clear mood".
- **Zouk by Genre**: every track tagged `#zouk`, grouped by the Genre field (Zouk Remixes, Zouk Originals, Kizomba & African, R&B & Soul, Hip-Hop, Latin & Brazilian, Electronic, Pop, Rock & Alternative, World & Other styles). Where the Genre field is empty or "Other", a title that says remix, edit or bootleg puts the track in Zouk Remixes; the rest go to "Other & unknown".
- **Christmas & Nutcracker**: tracks whose artist, title or file name says so (Christmas, Nutcracker, Sugar Plum, Jingle Bells, Winter Wonderland, New Year and similar; the album name is not used), plus the "Christmas Crystals" folder. Lists: "All Christmas", "Nutcracker", and "Zouk social" (tagged `#zouk` or `#kizomba`, a zouk Genre, or a felt tempo of 60–98 BPM; classical recordings are left out). The words and the tempo range are in `config.SPLIT_LISTS`.

Copies of a song are reduced to the one played most, and each list flows by energy, felt BPM and key. Re-run after tagging new tracks. Previews by default.

```bash
vdj-manager export split-lists [OPTIONS]

Options:
  --apply              Write the lists (VirtualDJ closed; Folders backed up first)
  --only TEXT          Only the split with this root folder name
  --folders DIRECTORY  VirtualDJ Folders directory
  --local / --mynvme
```

### `export serato`

Export library to Serato format.

```bash
vdj-manager export serato [OPTIONS]

Options:
  --playlist NAME   Export specific playlist
  --cues-only       Only export cue points/beatgrid
  --dry-run         Preview without exporting
  --local           Use local database
  --mynvme          Use MyNVMe database
```

**Examples:**
```bash
# Export all tracks
vdj-manager export serato

# Export specific playlist
vdj-manager export serato --playlist "Zoukland May"

# Preview only
vdj-manager export serato --dry-run
```
