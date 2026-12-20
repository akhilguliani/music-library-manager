"""Tests for export/split_lists.py and `vdj-manager export split-lists`."""

from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from vdj_manager import cli as cli_module
from vdj_manager.config import SPLIT_LISTS
from vdj_manager.core.models import Infos, Song, Tags
from vdj_manager.export.split_lists import build_split, build_splits

MOODS = {
    "root": "R&B by Mood",
    "select": {
        "genre": r"r\s*&\s*b|soul",
        "folder": r"r&b",
        "hashtags": ["#rnb"],
        "not_folders": ["D:/deezer/Afro-Soul Mix"],
    },
    "every": True,
    "rest": "No clear mood",
    "lists": [
        {"name": "Sensual", "hashtags": ["#sensual"]},
        {"name": "Romantic", "hashtags": ["#romantic"]},
    ],
}
GENRES = {
    "root": "Zouk by Genre",
    "select": {"hashtags": ["#zouk"]},
    "rest": "Other & unknown",
    "lists": [
        {"name": "Remixes", "genre": r"remix", "title": r"remix|bootleg"},
        {"name": "Originals", "genre": r"zouk"},
        {"name": "Pop", "genre": r"pop"},
    ],
}


def _song(path, genre=None, user2=None, title=None, plays=None, artist=None):
    tags = Tags(Author=artist, Title=title, Genre=genre, User2=user2)
    return Song(FilePath=path, tags=tags, infos=Infos(SongLength=200, PlayCount=plays))


def _lists(songs, spec):
    nodes = build_split([(s, f"/local/{s.file_path[3:]}") for s in songs], spec)
    return {n.name: sorted("D:/" + t.path[len("/local/") :] for t in n.songs) for n in nodes}


def test_a_track_is_in_every_mood_list_it_is_tagged_with():
    songs = [
        _song("D:/a.mp3", genre="R&B", user2="#fusion #sensual #romantic"),
        _song("D:/b.mp3", genre="Soul", user2="#Romantic #groove"),
        _song("D:/c.mp3", genre="Pop, R&B", user2="#groove"),
    ]
    assert _lists(songs, MOODS) == {
        "Sensual": ["D:/a.mp3"],
        "Romantic": ["D:/a.mp3", "D:/b.mp3"],
        "No clear mood": ["D:/c.mp3"],
    }


def test_selection_by_genre_folder_or_hashtag_minus_excluded_folders():
    songs = [
        _song("D:/x/genre.mp3", genre="R&B"),
        _song("D:/NewMusic/Zoukable R&B songs/folder.mp3", genre="Pop"),
        _song("D:/x/tag.mp3", genre="Pop", user2="#RnB"),
        _song("D:/x/R&B in the name.mp3", genre="Pop"),  # the file name is not a folder
        _song("D:/deezer/Afro-Soul Mix/own list.mp3", genre="Soul"),
        _song("D:/x/rock.mp3", genre="Rock", user2="#sensual"),
    ]
    assert _lists(songs, MOODS)["No clear mood"] == [
        "D:/NewMusic/Zoukable R&B songs/folder.mp3",
        "D:/x/genre.mp3",
        "D:/x/tag.mp3",
    ]


def test_genre_split_first_list_wins_and_title_speaks_where_genre_is_silent():
    songs = [
        _song("D:/1.mp3", genre="Zouk Remix", user2="#zouk"),  # also matches "zouk"
        _song("D:/2.mp3", genre="Zouk", user2="#zouk", title="Song (DJ X Remix)"),
        _song("D:/3.mp3", genre="Other", user2="#zouk", title="Hit (Zouk Bootleg)"),
        _song("D:/4.mp3", genre=None, user2="#zouk", title="Plain"),
        _song("D:/5.mp3", genre="Pop", user2="#zouk #sensual"),
        _song("D:/6.mp3", genre="Pop", user2="#kizomba"),  # not selected
    ]
    assert _lists(songs, GENRES) == {
        "Remixes": ["D:/1.mp3", "D:/3.mp3"],
        "Originals": ["D:/2.mp3"],  # an explicit Genre beats the title
        "Pop": ["D:/5.mp3"],
        "Other & unknown": ["D:/4.mp3"],
    }


def test_copies_of_a_song_keep_the_most_played():
    songs = [
        _song("D:/a/Song.mp3", "Zouk", "#zouk", "Song", plays=1, artist="X"),
        _song("D:/b/Song.mp3", "Zouk", "#zouk", "Song", plays=9, artist="X"),
    ]
    assert _lists(songs, GENRES)["Originals"] == ["D:/b/Song.mp3"]


def test_configured_splits_build():
    songs = [(_song("D:/a.mp3", genre="R&B", user2="#zouk #dreamy"), "/l/a.mp3")]
    built = build_splits(songs)
    assert list(built) == [spec["root"] for spec in SPLIT_LISTS]
    assert list(built) == ["R&B by Mood", "Zouk by Genre", "Christmas & Nutcracker"]
    assert not any(n.songs for n in built["Christmas & Nutcracker"])
    assert [n.name for n in built["R&B by Mood"] if n.songs] == ["Dreamy"]
    assert [n.name for n in built["Zouk by Genre"] if n.songs] == ["R&B & Soul"]


# -- CLI -----------------------------------------------------------------------


@pytest.fixture
def cli_setup(tmp_path):
    folders = tmp_path / "VirtualDJ" / "Folders"
    folders.mkdir(parents=True)
    songs = [
        _song("D:/m/a.mp3", genre="R&B", user2="#sensual #zouk"),
        _song("D:/m/b.mp3", genre="Zouk Remix", user2="#zouk"),
    ]
    (tmp_path / "m").mkdir()
    for s in songs:
        (tmp_path / "m" / s.file_path.rsplit("/", 1)[1]).write_bytes(b"x")
    db = MagicMock()
    db.songs = {s.file_path: s for s in songs}
    with (
        patch.object(cli_module, "MYNVME_VDJ_DB", tmp_path / "VirtualDJ" / "database.xml"),
        patch.object(cli_module, "get_database", return_value=db),
        patch.object(cli_module, "_mik_bpms", return_value={}),
        patch("vdj_manager.analysis.track_filter.DEFAULT_PATH_MAPPINGS", {"D:/": f"{tmp_path}/"}),
        patch("vdj_manager.config.BACKUP_DIR", tmp_path / "backups"),
        patch("vdj_manager.core.database.virtualdj_running", return_value=False),
    ):
        (tmp_path / "VirtualDJ" / "database.xml").write_text("<VirtualDJ_Database/>")
        yield folders, tmp_path


def _run(*args):
    return CliRunner().invoke(cli_module.cli, ["export", "split-lists", *args])


def test_cli_preview_never_writes(cli_setup):
    folders, _ = cli_setup
    result = _run()
    assert result.exit_code == 0, result.output
    assert "R&B by Mood" in result.output and "Zouk by Genre" in result.output
    assert "Preview only" in result.output
    assert list(folders.iterdir()) == []


def test_cli_apply_writes_both_roots_after_one_backup(cli_setup):
    """One backup of the state before the command, whatever the number of roots."""
    folders, tmp = cli_setup
    result = _run("--apply")
    assert result.exit_code == 0, result.output
    sensual = (folders / "R&B by Mood.subfolders" / "Sensual.vdjfolder").read_text()
    assert f'path="{tmp}/m/a.mp3"' in sensual  # lists hold the readable local file
    remixes = (folders / "Zouk by Genre.subfolders" / "Zouk Remixes.vdjfolder").read_text()
    assert f'path="{tmp}/m/b.mp3"' in remixes
    assert (folders / "Zouk by Genre.subfolders" / ".vdj_manager.json").exists()
    assert len(list((tmp / "backups").iterdir())) == 1
    assert list(next((tmp / "backups").iterdir()).iterdir()) == []


def test_cli_only_one_split_and_unknown_name(cli_setup):
    folders, _ = cli_setup
    assert _run("--apply", "--only", "Zouk by Genre").exit_code == 0
    assert not (folders / "R&B by Mood.vdjfolder").exists()
    assert (folders / "Zouk by Genre.vdjfolder").exists()
    result = _run("--only", "Nope")
    assert result.exit_code != 0 and "no split named" in result.output


def test_cli_apply_refused_while_virtualdj_runs(cli_setup):
    folders, _ = cli_setup
    with patch("vdj_manager.core.database.virtualdj_running", return_value=True):
        result = _run("--apply")
    assert result.exit_code != 0
    assert list(folders.iterdir()) == []


THEME = {
    "root": "Christmas",
    "select": {"text": r"christmas|nutcrack", "not_text": r"mp3 version"},
    "every": True,
    "rest": None,
    "lists": [
        {"name": "All", "all": True},
        {"name": "Nutcracker", "text": r"nutcrack"},
        {
            "name": "Zouk social",
            "hashtags": ["#zouk"],
            "genre": r"zouk",
            "tempo": [60, 98],
            "not_genre": r"classical",
        },
    ],
}


def _timed(path, bpm, **kwargs):
    from vdj_manager.core.models import Scan

    song = _song(path, **kwargs)
    return song.model_copy(update={"scan": Scan(Bpm=60 / bpm)})


def test_a_theme_is_found_by_name_and_divided_by_text_and_tempo():
    songs = [
        _timed("D:/x/Last Christmas (Zouk Edit).mp3", 128, genre="Zouk"),  # by Genre
        _timed("D:/x/Nutcracker Trap Remix.flac", 150, genre="Pop"),  # felt 75
        _timed("D:/x/Nutcracker - March.flac", 71, genre="Classical"),  # ballet: no
        _timed("D:/x/Afro Christmas.mp3", 105, genre="Dance"),  # too fast
        _timed("D:/x/plain.mp3", 80, title="Christmas Time", user2="#zouk"),  # title + tag
        _timed("D:/x/Last Christmas MP3 Version.mp3", 64, genre="Zouk"),  # not_text
        _timed("D:/x/Hello.mp3", 80, genre="Zouk"),  # not seasonal
    ]
    lists = _lists(songs, THEME)
    assert set(lists) == {"All", "Nutcracker", "Zouk social"}  # "rest": None = no list
    assert len(lists["All"]) == 5
    assert lists["Nutcracker"] == [
        "D:/x/Nutcracker - March.flac",
        "D:/x/Nutcracker Trap Remix.flac",
    ]
    assert lists["Zouk social"] == [
        "D:/x/Last Christmas (Zouk Edit).mp3",
        "D:/x/Nutcracker Trap Remix.flac",
        "D:/x/plain.mp3",
    ]


def test_the_album_name_does_not_make_a_song_seasonal():
    song = Song(
        FilePath="D:/x/Hello.mp3",
        tags=Tags(Title="Hello", Album="Christmas Extra"),
        infos=Infos(SongLength=200),
    )
    assert _lists([song], THEME) == {"All": [], "Nutcracker": [], "Zouk social": []}
