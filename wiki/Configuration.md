# Configuration

VDJ Manager uses sensible defaults but can be configured for your setup.

## Database Paths

Default database locations:

| Database | Default Path |
|----------|--------------|
| Local | `~/Library/Application Support/VirtualDJ/database.xml` |
| MyNVMe | `/Volumes/MyNVMe/VirtualDJ/database.xml` |

Most commands accept `--local` or `--mynvme` flags to select which database to use.

## Backup Directory

Backups are stored in `~/.vdj_manager/backups/`.

## Path Mappings

Default Windows-to-macOS path mappings:

```python
DEFAULT_PATH_MAPPINGS = {
    "D:/Main/": "/Volumes/MyNVMe/Main/",
    "D:/NewMusic/": "/Volumes/MyNVMe/NewMusic/",
    "D:/deezer/": "/Volumes/MyNVMe/deezer/",
    "D:/All December 2022/": "/Volumes/MyNVMe/All December 2022/",
    "D:/Zoukables/": "/Volumes/MyNVMe/Zoukables/",
    "E:/Main/": "/Volumes/MyNVMe/Main/",
    "E:/": "/Volumes/MyNVMe/",
}
```

Analysis commands additionally resolve any other `D:/...` path to
`/Volumes/MyNVMe/...` (`ANALYSIS_PATH_FALLBACKS`) when the file exists. This
fallback is only used to read audio; `files remap` does not apply it to
database paths.

Add custom mappings using the CLI:

```bash
vdj-manager files remap "D:/CustomFolder/" "/Volumes/MyNVMe/CustomFolder/"
```

## Audio Extensions

Files with these extensions are recognized as audio:

```
.mp3, .m4a, .aac, .flac, .wav, .aiff, .aif, .ogg, .opus, .wma, .alac
```

## Non-Audio Extensions

These extensions are flagged for cleanup:

```
.zip, .rar, .7z, .tar, .gz, .mp4, .mkv, .avi, .mov, .wmv,
.jpg, .jpeg, .png, .gif, .bmp, .pdf, .doc, .docx, .txt,
.exe, .dmg, .pkg, .app, .db, .xml, .json, .nfo
```

## Normalization Settings

| Setting | Default | Description |
|---------|---------|-------------|
| Target LUFS | -14.0 | Streaming standard loudness |
| Workers | CPU count - 1 | Parallel processing threads |

Override via CLI:

```bash
vdj-manager normalize apply -16 --workers 4
```

## Persistent Caches

VDJ Manager uses SQLite caches to avoid redundant work across sessions:

| Cache | Location | Purpose |
|-------|----------|---------|
| Measurement Cache | `~/.vdj_manager/measurements.db` | LUFS loudness measurements |
| Analysis Cache | `~/.vdj_manager/analysis.db` | Energy, mood, MIK analysis results |
| Waveform Cache | `~/.vdj_manager/waveforms.db` | Waveform peak data for player |

All caches use file mtime + size for invalidation. If a file is modified, its cached results are automatically discarded.

## Tag Storage Format

| Tag | VDJ Field | Format | Example |
|-----|-----------|--------|---------|
| Energy | `Tags/@Grouping` | Plain number (1-10) | `"7"` |
| Mood | `Tags/@User2` | Hashtags | `"#happy #uplifting #summer"` |
| Key | `Tags/@Key` | Musical key notation | `"Am"` |

The energy parser also supports the legacy `"Energy 7"` format for backward compatibility with older databases.

## Last.fm API Key (Online Mood Enrichment)

To enable online mood lookup via Last.fm, set your API key:

```bash
# Option 1: Environment variable
export LASTFM_API_KEY=your_api_key_here

# Option 2: File (persists across sessions)
echo "your_api_key_here" > ~/.vdj_manager/lastfm_api_key
```

Get a free API key at [last.fm/api/account/create](https://www.last.fm/api/account/create).

Online mood uses a tiered lookup: Last.fm track tags -> Last.fm artist tags -> MusicBrainz genres -> local model fallback. All online lookups use exponential backoff retry for transient network errors.

## Log Files

VDJ Manager writes structured logs to `~/.vdj_manager/logs/`:

| File | Size Limit | Backups |
|------|-----------|---------|
| `vdj_manager.log` | 5 MB | 3 rotated backups |

Enable verbose console output:

```bash
# CLI
vdj-manager --verbose db status

# GUI (via environment variable)
VDJ_VERBOSE=1 vdj-manager-gui
```

The file handler always captures DEBUG-level logs regardless of the verbose flag.

## Model Downloads

AI mood analysis models are auto-downloaded to `~/.vdj_manager/models/` on first use:

| Model | Size | Description |
|-------|------|-------------|
| Discogs-EffNet | ~18 MB | Embedding model shared by all EffNet heads |
| MTG-Jamendo | ~3 MB | 56-class mood/theme head (recommended) |
| Discogs-400 | ~2 MB | Genre/style head (400 styles) |
| Binary/regression heads | ~0.5 MB each | Danceability, happy, sad, relaxed, aggressive, party, acoustic, electronic, approachability, engagement |
| MSD-MusiCNN + emoMusic | ~3 MB | Embedding + valence/arousal head |

Each head's metadata JSON is stored next to its `.pb` file; class order and
input/output names are read from it.

Models are downloaded from Essentia's model repository and cached locally.

## Analysis Track Selection

Shared skip rules for analysis commands (`config.py`):

```python
ANALYSIS_SKIP_FOLDERS = {"mafie do-not-play music", "samples", "courses",
                         "sets", "serato_rec", "vdjbackup"}   # any path component, case-insensitive
ANALYSIS_MIN_DURATION_S = 120.0   # skip tracks under 2 minutes
ANALYSIS_MAX_DURATION_S = 480.0   # skip tracks over 8 minutes
```

## Feature Layer Settings

```python
FEATURE_CONFIG = {
    "dance_tempo_range": (58.0, 116.0),       # felt-tempo folding range; keep high >= 2 * low
    "segment_positions": (0.15, 0.5, 0.8),    # intro / middle / late window centres
    "segment_seconds": 30.0,
    "sample_rate": 22050,
    "low_freq_cutoff_hz": 150.0,              # "low end" band for low_ratio
    "tempo_agreement_tolerance": 0.04,        # librosa vs VirtualDJ BPM agreement
}
```

## Online Metadata Settings

```python
METADATA_CONFIG = {
    "text_accept_score": 0.85,   # artist/title similarity x duration agreement to accept a match
    "text_review_score": 0.6,    # lower matches kept as review-only candidates
    "acoustid_min_score": 0.85,
    "refresh_days": 90,          # re-fetch sources after this long (errors always retried)
    "use_sonovault": False,      # free tier is 1,000 requests/month
}
```

API keys are read from an environment variable or a file:

| Service | Environment variable | File |
|---------|----------------------|------|
| AcoustID | `ACOUSTID_API_KEY` | `~/.vdj_manager/acoustid_api_key` |
| Last.fm | `LASTFM_API_KEY` | `~/.vdj_manager/lastfm_api_key` |
| Sonovault | `SONOVAULT_API_KEY` | `~/.vdj_manager/sonovault_api_key` |

AcoustID fingerprinting also needs Chromaprint: `brew install chromaprint`.

## Dance Vocabulary

`DANCE_VOCAB_VERSION`, `DANCE_PACE` and `DANCE_VOCAB` in `config.py` define
the dance tags. Each tag has a target `share` of the library, the
MTG-Jamendo classes it draws on (`mtg`), weighted signals (`+name` = higher
is more, `-name` = lower is more) and optional `requires`. Bump
`DANCE_VOCAB_VERSION` whenever the mapping changes: the version is stored
with every run and tag in `~/.vdj_manager/tags.db` (`TAG_HISTORY_DB`).

## Energy Analysis Weights

Energy level calculation uses weighted audio features:

```python
ENERGY_WEIGHTS = {
    "tempo": 0.35,      # BPM contribution
    "rms": 0.35,        # Loudness contribution
    "spectral": 0.30,   # Brightness contribution
}
```
