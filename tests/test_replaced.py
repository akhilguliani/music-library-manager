"""Tests for files/replaced.py and `vdj-manager files replaced`."""

from unittest.mock import patch

import pytest
from click.testing import CliRunner

from vdj_manager import cli as cli_module
from vdj_manager.core.database import VDJDatabase
from vdj_manager.files.replaced import carry_over, find_replacements

XML = """<?xml version="1.0" encoding="UTF-8"?>
<VirtualDJ_Database Version="2024">
 <Song FilePath="D:/Afro/IDVH - SO SICK.mp3" FileSize="1">
  <Tags Author="IDVH" Title="SO SICK" Grouping="5" User2="#groove #MyTag" />
  <Infos SongLength="151.61" FirstSeen="100" FirstPlay="150" LastPlay="150" PlayCount="2" />
 </Song>
 <Song FilePath="D:/Afro/123 - IDVH - SO SICK.flac" FileSize="2">
  <Tags Author="IDVH" Title="SO SICK" Key="Em" />
  <Infos SongLength="151.58" FirstSeen="900" PlayCount="1" LastPlay="950" />
 </Song>
 <Song FilePath="D:/Afro/Other - Song.mp3" FileSize="1">
  <Tags User2="#chill" /><Infos SongLength="200" />
 </Song>
 <Song FilePath="D:/Afro/01 - Other - Song.flac" FileSize="2">
  <Tags User2="#drive" /><Infos SongLength="260" />
 </Song>
 <Song FilePath="D:/Afro/Missing - Only.mp3" FileSize="1"><Infos SongLength="200" /></Song>
 <Song FilePath="D:/Elsewhere/IDVH - SO SICK.flac" FileSize="2"><Infos SongLength="151.6" /></Song>
</VirtualDJ_Database>
"""
ON_DISK = {
    "D:/Afro/123 - IDVH - SO SICK.flac",
    "D:/Afro/01 - Other - Song.flac",
    "D:/Elsewhere/IDVH - SO SICK.flac",
}


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "database.xml"
    path.write_text(XML)
    database = VDJDatabase(path)
    database.load()
    return database


def _local(path):
    return path if path in ON_DISK else None


def test_pairs_same_folder_same_name_same_length(db):
    pairs, unresolved = find_replacements(db.songs.values(), _local)
    assert [(p.old.file_path, p.new.file_path) for p in pairs] == [
        ("D:/Afro/IDVH - SO SICK.mp3", "D:/Afro/123 - IDVH - SO SICK.flac")
    ]
    # A different length is another recording; a file with no twin is just missing.
    assert [s.file_path for s in unresolved] == ["D:/Afro/Other - Song.mp3"]


def test_of_two_candidates_the_one_in_another_format_is_taken(db):
    """A renamed mp3 kept next to the new flac (four tracks, 2026-12-20)."""
    db.add_song("D:/Afro/123 - IDVH - SO SICK.mp3")
    on_disk = ON_DISK | {"D:/Afro/123 - IDVH - SO SICK.mp3"}
    pairs, _ = find_replacements(db.songs.values(), lambda p: p if p in on_disk else None)
    assert [p.new.file_path for p in pairs] == ["D:/Afro/123 - IDVH - SO SICK.flac"]


def test_two_candidates_in_other_formats_are_left_alone(db):
    db.add_song("D:/Afro/IDVH - SO SICK.wav")
    on_disk = ON_DISK | {"D:/Afro/IDVH - SO SICK.wav"}
    pairs, unresolved = find_replacements(db.songs.values(), lambda p: p if p in on_disk else None)
    assert pairs == []
    assert "D:/Afro/IDVH - SO SICK.mp3" in [s.file_path for s in unresolved]


def test_carry_over_moves_tags_and_play_history(db):
    (pair,), _ = find_replacements(db.songs.values(), _local)
    assert set(carry_over(db, pair)) == {"User2", "Grouping", "PlayCount"}
    new = db.get_song("D:/Afro/123 - IDVH - SO SICK.flac")
    assert new.tags.user2 == "#groove #MyTag" and new.tags.grouping == "5"
    assert new.tags.key == "Em"  # what the new entry has stays
    assert db.raw_attributes(new.file_path, "Infos") == {
        "SongLength": "151.58",
        "FirstSeen": "100",
        "PlayCount": "3",
        "LastPlay": "950",
        "FirstPlay": "150",
    }


def test_carry_over_keeps_tags_the_new_entry_already_has(db):
    db.update_song_tags("D:/Afro/123 - IDVH - SO SICK.flac", User2="#mine", Grouping="7")
    (pair,), _ = find_replacements(db.songs.values(), _local)
    carry_over(db, pair)
    new = db.get_song("D:/Afro/123 - IDVH - SO SICK.flac")
    assert (new.tags.user2, new.tags.grouping) == ("#mine", "7")


# -- CLI -----------------------------------------------------------------------


@pytest.fixture
def cli_setup(db, tmp_path):
    from vdj_manager.analysis.tag_history import TagHistory

    history = TagHistory(tmp_path / "tags.db")
    with (
        patch.object(cli_module, "MYNVME_VDJ_DB", db.db_path),
        patch.object(cli_module, "get_database", return_value=db),
        patch(
            "vdj_manager.analysis.track_filter.TrackResolver.local_path",
            side_effect=lambda p: _local(p),
        ),
        patch("vdj_manager.analysis.tag_history.TagHistory", return_value=history),
        # The music drive is not there on CI: without this every D:/ track is "offline".
        patch("vdj_manager.files.validator.FileValidator.is_offline", return_value=False),
        patch("vdj_manager.core.database.prepare_write") as prepare,
    ):
        yield db, history, prepare


def _run(*args):
    return CliRunner().invoke(cli_module.cli, ["files", "replaced", *args])


def test_cli_preview_writes_nothing(cli_setup):
    db, _, prepare = cli_setup
    result = _run()
    assert result.exit_code == 0, result.output
    assert "Replaced files: 1 (unclear, left alone: 1)" in result.output
    assert "Preview only" in result.output
    prepare.assert_not_called()
    assert len(db.songs) == 6


def test_cli_apply_moves_data_and_removes_the_old_entry(cli_setup):
    db, history, prepare = cli_setup
    with patch.object(history, "remap_path") as remap:
        result = _run("--apply")
    assert result.exit_code == 0, result.output
    prepare.assert_called_once()
    remap.assert_called_once_with("D:/Afro/IDVH - SO SICK.mp3", "D:/Afro/123 - IDVH - SO SICK.flac")
    reloaded = VDJDatabase(db.db_path)
    reloaded.load()
    assert "D:/Afro/IDVH - SO SICK.mp3" not in reloaded.songs
    assert reloaded.get_song("D:/Afro/123 - IDVH - SO SICK.flac").tags.user2 == "#groove #MyTag"
    assert "D:/Afro/Other - Song.mp3" in reloaded.songs  # unclear: untouched
    assert "D:/Afro/Missing - Only.mp3" in reloaded.songs


def test_cli_leaves_out_tracks_on_a_drive_that_is_not_connected(cli_setup):
    db, _, _ = cli_setup
    with patch("vdj_manager.files.validator.FileValidator.is_offline", return_value=True):
        result = _run("--apply")
    assert "Replaced files: 0" in result.output
    assert len(db.songs) == 6
