# Loudness Normalization

VDJ Manager provides LUFS-based loudness normalization with parallel processing.

## Measuring Loudness

```bash
vdj-manager normalize measure --export loudness.csv
vdj-manager normalize measure -n 100       # Limit to 100 tracks
```

Integrated loudness (LUFS) is measured with ffmpeg over the whole file and cached in `~/.vdj_manager/measurements.db`. A measurement belongs to the file, whatever target it was taken for, so a re-run measures only new or changed files and an interrupted run resumes. `D:/` database paths are read from the local drive. Nothing is written.

## Correcting VirtualDJ's level

VirtualDJ stores how loud each track *is* in `Scan/@Volume` (louder track, larger value; a level of 1.0 is about -11.5 LUFS) and its auto-gain evens tracks out from that. The value is not a gain to apply. VirtualDJ's own reading agrees with LUFS within about 1 dB for most tracks; `normalize apply` repairs the exceptions.

```bash
vdj-manager normalize apply --tolerance 3            # preview
vdj-manager normalize apply --tolerance 3 --apply    # write (VirtualDJ closed; backs up first)
```

A level is written when:

- it is empty, or more than `--tolerance` dB (default 2) away from the measured loudness, **and**
- a second, independent reading is within 2 dB of the measurement: Mixed In Key 11's own LUFS where it has one, otherwise the sampled loudness from `analyze features`. When the two disagree, the file is decoded once more without ffmpeg and measured in true stereo; if that backs the measurement the level is written (the sampled reading is a mono mix and reads classical and piano recordings low). What still disagrees is listed, not written: ffmpeg can misread a damaged file by 8-9 dB.

Left alone: tracks VirtualDJ has not scanned yet (it sets the level when it scans), tracks whose gain you set by hand, and tracks without a usable measurement.

To confirm a result without listening through the library: the preview lists the largest corrections with both readings available, and a re-run after `--apply` reports nothing left to correct. For an ear test, load one of the largest corrections next to a normal track and compare the meters.

### Destructive

Rewrites audio files with ffmpeg to a target LUFS. This is the only mode that touches audio; it asks first.

```bash
vdj-manager normalize apply -14 --destructive --apply
```

## Settings

| Setting | Default | Description |
|---------|---------|-------------|
| Tolerance | 2 dB | How far a level may be off before it is corrected |
| Second reading | 2 dB | How closely the two loudness readings must agree |
| Target LUFS | -14.0 | Destructive mode only |
| Workers | CPU count - 1 | Parallel ffmpeg processes |

## Desktop GUI

The **Normalization** tab in the [Desktop Application](Desktop-Application) offers:

- **LUFS Measurement**: Measure loudness of your entire library
- **Configurable Target**: Set target LUFS (default: -14.0)
- **Batch Processing**: Adjustable batch size for checkpoint frequency
- **Progress Display**: Real-time progress bar with percentage
- **Pause/Resume**: Pause long operations and resume later (even after app restart)
- **Results Table**: View LUFS values and gain adjustments per track
- **Apply Normalization**: measures (from the cache where possible), then shows how many VirtualDJ levels it would correct and what it leaves alone, and writes them after you confirm. Same rules as `normalize apply`: the **Level tolerance** setting, a second agreeing reading, a backup first, VirtualDJ closed. Tracks stored under `D:/` are read from the music drive.
- **Destructive** (ticked): rewrites audio files to the target instead; it asks first and never follows a `D:/` path to the drive.
- **CSV Export**: Export measurement results

## Requirements

ffmpeg must be installed:

```bash
# macOS
brew install ffmpeg
```

See [CLI Commands](CLI-Commands) for the full command reference.
