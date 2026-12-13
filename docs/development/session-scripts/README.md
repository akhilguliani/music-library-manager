# Session scripts (one-off, 2026-11-29)

Throwaway scripts from the dance-tagging session, kept so the work can be
reproduced. They are not part of the package and have no tests. Phases 4-6
replace them with proper commands. Run from the repo root with the
package installed (`pip install -e .`).

| Script | What it did |
|--------|-------------|
| `energy_explore.py` | Phase 2 exploration: how well features predict MIK energy |
| `validate.py` | Dance tags + energy vs Last.fm tags and ReccoBeats features |
| `rb_signal.py` | Tempo-verified ReccoBeats subset; energy check; ReccoBeats-as-input test |
| `validate_elements.py` | Integrity + fit check of the Elements VDJ folder |
| `meta_elements.py` | Metadata (Last.fm/Deezer/ReccoBeats) for the Elements tracks |
| `pre_phase4.py` | Element profiles + separability from the user's tier lists |
| `elements_proto.py` | Phase 4 prototype: element + tier for 1,000 tracks, timed |
| `build_lists.py OUT` | Gig-day starter playlists (`VDJ Manager` folder) |
| `build_house.py OUT` | House folder split by type |
| `model_analysis.py` | Model analysis report data (`model_analysis.json`, `element_seed_disagreements.json`), 2026-12-10 |
| `fix_mojibake.py ROOT [--apply]` | Repair UTF-8-as-cp1252 text in `.vdjfolder` attributes |

The `build_*` scripts write into `OUT`. Copy the result into
`/Volumes/MyNVMe/VirtualDJ/Folders/` only with VirtualDJ closed and after
backing up that folder.
