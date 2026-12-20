# Adding New Music

The repeatable routine for taking newly bought or downloaded tracks from "files on the drive" to "tagged, levelled and in the right playlists". Every step is safe to re-run: analysis steps skip what is already cached, and tagging steps only touch tracks that need it.

Two programs do work this tool cannot do for them, and you run those by hand: **VirtualDJ** (adds the files to its database, beat grid, level) and **Mixed In Key** (key, energy, loudness). Our own code never modifies audio files.

## Before you start

- Laptop on its own charger (a phone charger cannot keep up with the analysis; the battery drains).
- Music drive connected with a reliable cable.
- VirtualDJ **closed** for every step marked *writes*. Each write backs up first and refuses while VirtualDJ runs.

## The routine

### 1. VirtualDJ: add and scan (by hand)

1. Copy the files to the drive. Never rename or move them afterwards.
2. In VirtualDJ, browse to the folder, select the new tracks and run **Batch → Analyze for BPM etc.** This gives each track a `Scan` (BPM, beat grid, level) and its duration.
3. Quit VirtualDJ so it saves database.xml.

Scan *before* the tagging steps. A track without a scan has no duration, so the 2–8 minute rule cannot judge it, and its tempo would come from Mixed In Key as a stand-in. When VirtualDJ scanned 265 tracks after they had been tagged (2026-12-16), 27 got a different tempo and had to be re-analysed.

### 2. Mixed In Key: analyse (by hand)

Drop the new folder on Mixed In Key 11 and let it finish. It writes key and energy into the files' tags and keeps key, energy segments and LUFS in its own collection.

### 3. Read what the two programs produced (cache only)

```bash
vdj-manager analyze mik --mynvme            # Mixed In Key tags + collection (seconds)
vdj-manager analyze features --mynvme       # audio features, only the new tracks
vdj-manager normalize measure --mynvme      # loudness, only new or changed files
vdj-manager analyze metadata --mynvme --sources musicbrainz,deezer,reccobeats,acoustid
```

`analyze metadata` is optional and slow (online lookups); the others take minutes for a few hundred tracks. None of them writes database.xml.

### 4. Tag (writes; preview first)

Run each command without `--apply` to see the preview, then with it.

```bash
vdj-manager analyze import-mik --mynvme --apply     # Key, empty ones only
vdj-manager analyze energy-scale --mynvme --apply   # energy 1-10, empty ones only
vdj-manager analyze dance-tags --mynvme --apply     # pace + feel tags
vdj-manager analyze elements --mynvme --apply       # element / tier
vdj-manager analyze style --mynvme --untagged --apply   # zouk / kizomba / fusion
vdj-manager analyze hashtags --mynvme --apply       # your own hashtags
```

Use `--untagged` for style. A full style run re-decides tracks across the whole library (195 on 2026-12-16); do that only on purpose.

### 5. Level check (writes; preview first)

```bash
vdj-manager normalize apply --mynvme --tolerance 3          # preview
vdj-manager normalize apply --mynvme --tolerance 3 --apply
```

Corrects VirtualDJ's level only where it is clearly off and a second loudness reading agrees. See [Loudness Normalization](Loudness-Normalization).

### 6. Playlists (writes folders)

```bash
vdj-manager export folders --mynvme --apply        # filter folders + Play Paths
vdj-manager export artist-lists --mynvme --apply   # French & Afro lists
vdj-manager export split-lists --mynvme --apply    # R&B by Mood, Zouk by Genre, Christmas & Nutcracker
```

A new folder that deserves its own list (as "Afro Soul" did) is one entry in `config.ARTIST_LISTS`. Lists you made yourself in VirtualDJ (for example the House lists) are never changed by these commands.

### 7. Check

Each tagging command, run again without `--apply`, should report nothing left to change for the new tracks. Open VirtualDJ and look at one new track: key, energy number, hashtags in User 2, and its place in the lists.

## If the order was different

- **Tagged before VirtualDJ scanned:** after the scan, run step 3's `analyze features` again for the affected tracks (their cached tempo came from Mixed In Key), then step 4 and step 6. Previews show exactly which tracks change.
- **A track shows up with no energy or tags:** it was probably skipped for having no duration before the scan. Steps 3–6 pick it up.
- **A file was swapped for another format (mp3 → flac):** let VirtualDJ and Mixed In Key scan the new files, then run `vdj-manager files replaced --mynvme` (preview) and again with `--apply`. It moves the hashtags, energy and play history from the old entry to the new file and removes the old entry. Then run steps 3–6: the new files need their own features and loudness, and the static lists must point at the new files.
- **VirtualDJ re-read the file tags ("Reload tags", or a rescan of old folders):** it blanks the energy number (`Grouping`) on tracks whose file has no grouping tag and resets it to Mixed In Key's `Energy N` where it has one; hashtags survive. On 2026-12-20 this hit 2,763 existing tracks. The sign is an `analyze energy-scale` preview that wants to fill thousands of tracks instead of just the new ones. Restore `Grouping` from the newest backup made before the VirtualDJ session (ask Claude Code; there is no command for it yet) *before* step 4, and scan only the new folder to avoid it.
- **Mixed In Key was run later:** `analyze mik`, then `import-mik`; MIK rewrites the files' tags, so `normalize measure` re-measures those files on its next run.

## What is left alone

Tracks under 2 or over 8 minutes; the folders Mafie Do-Not-Play music, Samples, Courses, Sets, Serato_Rec and VDJBackup; hashtags you typed yourself; levels of tracks whose gain you set by hand; audio files.
