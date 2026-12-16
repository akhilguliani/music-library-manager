"""Tests for export/artist_lists.py and `vdj-manager export artist-lists`."""

from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from vdj_manager import cli as cli_module
from vdj_manager.config import ARTIST_LISTS, ARTIST_LISTS_ROOT
from vdj_manager.core.models import Infos, Song, Tags
from vdj_manager.export.artist_lists import ArtistList, build_lists, fold

SPECS = [
    {"name": "Love", "artists": ["Joé Dwèt Filé", "Tayc"], "in_title": True},
    {"name": "Zouk", "artists": ["Kaysha", "Kim"]},
    {"name": "Afro", "artists": ["Rema"], "genres": ["Afrobeats"], "folders": ["D:/deezer/Afro"]},
]


def _song(path, artist=None, title=None, genre=None, plays=None, energy=None, length=200):
    tags = Tags(Author=artist, Title=title, Genre=genre, Grouping=energy)
    return Song(FilePath=path, tags=tags, infos=Infos(SongLength=length, PlayCount=plays))


def _lists(songs, specs=SPECS):
    nodes = build_lists([(s, f"/local/{s.file_path[3:]}") for s in songs], specs)
    return {n.name: [t.path for t in n.songs] for n in nodes}


def test_fold_ignores_accents_and_case():
    assert fold("Joé Dwèt Filé") == "joe dwet file"
    assert fold(None) == ""


def test_artist_matches_as_a_whole_name_only():
    rule = ArtistList.from_config(SPECS[2])
    assert rule.matches(_song("D:/x/a.mp3", "Burna Boy, Rema"))
    assert rule.matches(_song("D:/x/a.mp3", "REMA feat. Selena Gomez"))
    assert not rule.matches(_song("D:/x/a.mp3", "Kremal"))
    assert not rule.matches(_song("D:/x/a.mp3", "Rema2"))


def test_one_spelling_of_a_name_finds_the_others():
    specs = [{"name": "A", "artists": ["P-Square", "Shy'm", "Jean-Michel Rotin"]}]
    found = ["P Square", "PSquare", "p-square", "Shym", "Jean Michel Rotin feat. X"]
    out = _lists([_song(f"D:/x/{i}.mp3", a) for i, a in enumerate(found + ["Squarepusher"])], specs)
    assert len(out["A"]) == len(found)


def test_accents_in_the_library_or_the_config_do_not_matter():
    out = _lists([_song("D:/x/a.mp3", "Joe Dwet File"), _song("D:/x/b.mp3", "JOÉ DWÈT FILÉ")])
    assert len(out["Love"]) == 2


def test_title_is_searched_only_when_the_list_asks_for_it():
    remix = _song("D:/x/a.mp3", "DJ Alexy", "Vous deux - Tayc - Zouk Remix")
    zouk_in_title = _song("D:/x/b.mp3", "DJ Alexy", "Kaysha tribute")
    out = _lists([remix, zouk_in_title])
    assert out["Love"] == ["/local/x/a.mp3"]
    assert out["Zouk"] == []


def test_untagged_file_is_matched_on_its_file_name():
    out = _lists([_song("D:/x/Kaysha - Something.mp3"), _song("D:\\x\\Kim - Song.mp3")])
    assert len(out["Zouk"]) == 2


def test_file_name_is_ignored_when_the_artist_is_tagged():
    out = _lists([_song("D:/x/Kaysha - Something.mp3", "Someone Else")])
    assert out["Zouk"] == []


def test_genre_and_folder_rules():
    out = _lists(
        [
            _song("D:/x/a.mp3", "Unknown", genre="afrobeats "),
            _song("D:/x/b.mp3", "Unknown", genre="Afrobeats House"),
            _song("D:/Deezer/Afro/c.mp3", "Unknown"),
            _song("D:/deezer/Afro House/d.mp3", "Unknown"),
        ]
    )
    assert sorted(out["Afro"]) == ["/local/Deezer/Afro/c.mp3", "/local/x/a.mp3"]


def test_track_joins_the_first_list_it_matches():
    """A zouk artist with Genre "Afrobeats" belongs with the zouk (Ali Angel, 2026-12-15)."""
    out = _lists([_song("D:/x/a.mp3", "Kaysha", genre="Afrobeats")])
    assert out["Zouk"] == ["/local/x/a.mp3"] and out["Afro"] == []


def test_copies_reduced_to_the_one_played_most():
    out = _lists(
        [
            _song("D:/Main/a.mp3", "Tayc", "Vous deux", plays=1),
            _song("D:/NewMusic/a.flac", "TAYC", "Vous Deux!", plays=7),
            _song("D:/Zip/a.mp3", "Tayc", "Vous deux"),
            _song("D:/Main/b.mp3", "Tayc", "Les larmes"),
        ]
    )
    assert sorted(out["Love"]) == ["/local/Main/b.mp3", "/local/NewMusic/a.flac"]


def test_untagged_copy_is_the_same_song_as_the_tagged_one():
    out = _lists(
        [
            _song("D:/Download/03 - Tayc - Lova.mp3"),
            _song("D:/Main/lova.mp3", "Tayc", "Lova", plays=2),
        ]
    )
    assert out["Love"] == ["/local/Main/lova.mp3"]


def test_lists_are_in_play_order_and_empty_lists_are_kept():
    out = _lists(
        [
            _song("D:/x/high.mp3", "Tayc", "High", energy="8"),
            _song("D:/x/low.mp3", "Tayc", "Low", energy="2"),
            _song("D:/x/mid.mp3", "Tayc", "Mid", energy="5"),
        ]
    )
    assert out["Love"] == ["/local/x/low.mp3", "/local/x/mid.mp3", "/local/x/high.mp3"]
    assert out["Zouk"] == [] and list(out) == ["Love", "Zouk", "Afro"]


def test_configured_lists_compile_and_have_unique_names():
    rules = [ArtistList.from_config(s) for s in ARTIST_LISTS]
    assert len({r.name for r in rules}) == len(rules) >= 4
    assert all(r.artists or r.genres or r.folders for r in rules)
    love = rules[0]
    assert love.matches(_song("D:/x/a.mp3", "Ya Levis, Franglish"))
    assert not love.matches(_song("D:/x/a.mp3", "Arijit Singh", "Phir Le Aya Dil"))


# -- CLI -----------------------------------------------------------------------


@pytest.fixture
def cli_setup(tmp_path):
    folders = tmp_path / "VirtualDJ" / "Folders"
    folders.mkdir(parents=True)
    (tmp_path / "Main").mkdir()
    for name in ("a.mp3", "b.mp3", "c.mp3"):
        (tmp_path / "Main" / name).write_bytes(b"x")
    songs = [
        _song("D:/Main/a.mp3", "Tayc", "Vous deux"),
        _song("D:/Main/b.mp3", "Burna Boy", "Last Last"),
        _song("D:/Main/c.mp3", "Tayc", "Too short", length=60),
    ]
    db = MagicMock()
    db.songs = {s.file_path: s for s in songs}
    with (
        patch.object(cli_module, "MYNVME_VDJ_DB", tmp_path / "VirtualDJ" / "database.xml"),
        patch.object(cli_module, "get_database", return_value=db),
        patch("vdj_manager.analysis.track_filter.DEFAULT_PATH_MAPPINGS", {"D:/": f"{tmp_path}/"}),
        patch("vdj_manager.config.BACKUP_DIR", tmp_path / "backups"),
        patch("vdj_manager.core.database.virtualdj_running", return_value=False),
    ):
        (tmp_path / "VirtualDJ" / "database.xml").write_text("<VirtualDJ_Database/>")
        yield folders, tmp_path


def _run(*args):
    return CliRunner().invoke(cli_module.cli, ["export", "artist-lists", *args])


def test_cli_preview_counts_and_never_writes(cli_setup):
    folders, _ = cli_setup
    result = _run()
    assert result.exit_code == 0, result.output
    assert "French Afro Love" in result.output and "Preview only" in result.output
    assert list(folders.iterdir()) == []


def test_cli_apply_writes_static_lists_under_their_own_root(cli_setup):
    folders, tmp = cli_setup
    result = _run("--apply")
    assert result.exit_code == 0, result.output
    love = (folders / f"{ARTIST_LISTS_ROOT}.subfolders" / "French Afro Love.vdjfolder").read_text()
    assert love.count("<song ") == 1  # the 60 s track is skipped
    assert f'path="{tmp}/Main/a.mp3"' in love
    afro = (folders / f"{ARTIST_LISTS_ROOT}.subfolders" / "Afrobeats.vdjfolder").read_text()
    assert "b.mp3" in afro
    assert not (folders / "VDJ Manager Tags.vdjfolder").exists()
    assert any((tmp / "backups").iterdir())
    assert "already up to date" in _run("--apply").output


def test_cli_leaves_the_tag_folders_alone(cli_setup):
    folders, tmp = cli_setup
    assert CliRunner().invoke(cli_module.cli, ["export", "folders", "--apply"]).exit_code == 0
    before = {p: p.read_bytes() for p in folders.rglob("*") if p.is_file()}
    # Backups are named to the second: give the second export its own folder.
    with patch("vdj_manager.config.BACKUP_DIR", tmp / "backups2"):
        assert _run("--apply").exit_code == 0
    assert all(p.read_bytes() == data for p, data in before.items())


def test_cli_apply_refused_while_virtualdj_runs(cli_setup):
    folders, _ = cli_setup
    with patch("vdj_manager.core.database.virtualdj_running", return_value=True):
        result = _run("--apply")
    assert result.exit_code == 1
    assert list(folders.iterdir()) == []


def test_mik_bpm_orders_tracks_virtualdj_has_not_scanned():
    """New music (2026-12-16): MIK had a BPM, VirtualDJ had not scanned yet."""
    from vdj_manager.export.play_paths import PathTrack

    song = _song("D:/x/a.mp3", "Tayc", "A")
    assert PathTrack.from_song(song, "/local/x/a.mp3").bpm is None
    assert PathTrack.from_song(song, "/local/x/a.mp3", 140.0).bpm == 70.0
    nodes = build_lists([(song, "/local/x/a.mp3")], SPECS, bpms={"/local/x/a.mp3": 140.0})
    assert nodes[0].songs[0].bpm == 70.0


def test_virtualdj_bpm_wins_over_mik_bpm():
    from vdj_manager.core.models import Scan
    from vdj_manager.export.play_paths import PathTrack

    song = _song("D:/x/a.mp3", "Tayc", "A")
    song.scan = Scan(Bpm=0.6)  # 100 BPM
    assert PathTrack.from_song(song, "/local/x/a.mp3", 80.0).bpm == 100.0


def test_mik_bpms_reads_cached_records(tmp_path):
    import json

    from vdj_manager.analysis.analysis_cache import AnalysisCache
    from vdj_manager.analysis.mik_data import MIK_TAGS_ANALYSIS_TYPE, mik_bpms

    files = [tmp_path / n for n in ("a.mp3", "b.mp3", "c.mp3")]
    for f in files:
        f.write_bytes(b"x")
    cache = AnalysisCache(db_path=tmp_path / "c.db")
    cache.put(str(files[0]), MIK_TAGS_ANALYSIS_TYPE, json.dumps({"key": "8A", "bpm": 92.0}))
    cache.put(str(files[1]), MIK_TAGS_ANALYSIS_TYPE, json.dumps({"key": "8A"}))
    with patch("vdj_manager.analysis.mik_data.load_collections", return_value={}):
        assert mik_bpms(cache, [str(f) for f in files]) == {str(files[0]): 92.0}
        assert mik_bpms(cache, []) == {}
