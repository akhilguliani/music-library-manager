"""Tests for export/vdj_folders.py (Phase 5 filter-folder export)."""

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from vdj_manager import cli as cli_module
from vdj_manager.core.models import Infos, Scan, Song, Tags
from vdj_manager.export.vdj_folders import (
    MANIFEST,
    FolderNode,
    FolderOwnershipError,
    apply_export,
    backup_folders,
    build_tree,
    count_matches,
    filter_expr,
    plan_export,
    play_paths_tree,
    render,
)

TREE = [
    FolderNode("Elements", children=[FolderNode("All Earth", ("earth",))]),
    FolderNode("Sensual Earth", ("earth", "sensual")),
]


def test_filter_expr_uses_user_2_field():
    assert filter_expr(("earth", "sensual")) == (
        'exists = 1 and user 2 contains "#earth" and user 2 contains "#sensual"'
    )


def test_render_matches_virtualdj_format(tmp_path):
    files = render(TREE, tmp_path)
    leaf = files[tmp_path / "Sensual Earth.vdjfolder"]
    assert leaf == (
        '<?xml version="1.0" encoding="UTF-8"?>\r\n'
        '<FilterFolder filter="exists = 1 and user 2 contains &quot;#earth&quot; and '
        'user 2 contains &quot;#sensual&quot;" scope="database" />\r\n'
    )
    assert files[tmp_path / "Elements.vdjfolder"].endswith("<VirtualFolder />\r\n")
    assert files[tmp_path / "order"] == "Elements\r\nSensual Earth\r\n"
    assert files[tmp_path / "Elements.subfolders" / "order"] == "All Earth\r\n"


def test_default_tree_covers_elements_tiers_and_vocab():
    tree = {n.name: n for n in build_tree()}
    assert list(tree) == ["Elements", "Feelings", "Pace", "Combos", "Styles"]
    zouk = {c.name: c for c in tree["Styles"].children[0].children}
    assert zouk["All Zouk"].tags == ("zouk",)
    assert ("zouk", "water") in [c.tags for c in zouk["Elements"].children]
    assert ("zouk", "sensual") in [c.tags for c in zouk["Feelings"].children]
    earth = {c.name: c.tags for c in tree["Elements"].children[0].children}
    assert earth == {
        "All Earth": ("earth",),
        "Soil": ("soil",),
        "Roots": ("roots",),
        "Quake": ("quake",),
    }
    assert ("still-water",) in [c.tags for c in tree["Elements"].children[1].children]
    assert [c.name for c in tree["Pace"].children] == ["Chill", "Groove", "Drive"]


def test_first_export_then_idempotent_rerun(tmp_path):
    plan = plan_export(tmp_path, "Tags", TREE)
    assert plan.blocked == [] and plan.remove == []
    apply_export(plan)
    assert (tmp_path / "Tags.vdjfolder").exists()
    assert (tmp_path / "Tags.subfolders" / "Elements.subfolders" / "All Earth.vdjfolder").exists()
    manifest = json.loads((tmp_path / "Tags.subfolders" / MANIFEST).read_text())
    assert "Tags.subfolders/Sensual Earth.vdjfolder" in manifest["files"]
    again = plan_export(tmp_path, "Tags", TREE)
    assert again.write == [] and len(again.unchanged) == len(again.files)


def test_rerun_removes_dropped_folders_but_keeps_user_files(tmp_path):
    apply_export(plan_export(tmp_path, "Tags", TREE))
    mine = tmp_path / "Tags.subfolders" / "My own list.vdjfolder"
    mine.write_text("<VirtualFolder />")
    plan = plan_export(tmp_path, "Tags", TREE[:1])
    assert plan.remove == [Path("Tags.subfolders/Sensual Earth.vdjfolder")]
    apply_export(plan)
    assert not (tmp_path / "Tags.subfolders" / "Sensual Earth.vdjfolder").exists()
    assert mine.exists()


def test_user_file_at_a_target_path_is_left_alone(tmp_path):
    apply_export(plan_export(tmp_path, "Tags", TREE[:1]))
    clash = tmp_path / "Tags.subfolders" / "Sensual Earth.vdjfolder"
    clash.write_text("mine")
    plan = plan_export(tmp_path, "Tags", TREE)
    assert plan.blocked == [Path("Tags.subfolders/Sensual Earth.vdjfolder")]
    apply_export(plan)
    assert clash.read_text() == "mine"


def test_existing_root_not_created_by_us_is_refused(tmp_path):
    (tmp_path / "Tags.vdjfolder").write_text("<VirtualFolder />")
    with pytest.raises(FolderOwnershipError, match="not created by vdj-manager"):
        plan_export(tmp_path, "Tags", TREE)


def test_count_matches_needs_every_tag_any_case():
    counts = count_matches(TREE, ["#Earth #sensual", "#earth", "#groove", ""])
    assert counts == {"Elements/All Earth": 2, "Sensual Earth": 1}


def test_backup_copies_folders_without_appledouble(tmp_path):
    folders = tmp_path / "VirtualDJ" / "Folders"
    folders.mkdir(parents=True)
    (folders / "A.vdjfolder").write_text("x")
    (folders / "._A.vdjfolder").write_text("junk")
    target = backup_folders(folders, tmp_path / "backups", "mynvme")
    assert target.name.startswith("folders_mynvme_")
    assert (target / "A.vdjfolder").exists() and not (target / "._A.vdjfolder").exists()


def _track(name, user2, energy, bpm, key):
    return (
        Song(
            FilePath=f"D:/m/{name}.mp3",
            tags=Tags(Title=name, User2=user2, Grouping=str(energy), Key=key),
            infos=Infos(SongLength=200.0),
            scan=Scan(Bpm=60.0 / bpm),
        ),
        f"/Volumes/MyNVMe/m/{name}.mp3",
    )


def test_play_paths_are_static_ordered_lists_per_style():
    tracks = [
        _track("hot", "#zouk #fire", 8, 90, "8A"),
        _track("calm", "#zouk #water", 2, 70, "8A"),
        _track("mid", "#zouk #water", 5, 76, "9A"),
        _track("kiz", "#kizomba #earth", 4, 100, "1B"),
        _track("untagged", "#fire", 6, 80, "8A"),
    ]
    (root,) = play_paths_tree(tracks)
    paths = {n.name: n for n in root.children}
    assert list(paths) == ["Zouk", "Kizomba"]  # no fusion tracks -> no fusion lists
    zouk = {c.name: c.songs for c in paths["Zouk"].children}
    assert [t.title for t in zouk["Zouk - warm-up to peak"]] == ["calm", "mid", "hot"]
    assert [t.title for t in zouk["Zouk Water"]] == ["calm", "mid"]
    assert "Zouk Earth" not in zouk  # empty lists are left out
    files = render(root.children, Path("P"))
    text = files[Path("P/Zouk.subfolders/Zouk Water.vdjfolder")]
    assert text.startswith('<?xml version="1.0" encoding="UTF-8"?>\r\n<VirtualFolder>\r\n\t<song ')
    assert 'path="/Volumes/MyNVMe/m/calm.mp3"' in text and 'idx="1"' in text
    counts = count_matches(root.children, [])
    assert counts["Zouk/Zouk - warm-up to peak"] == 3


def test_no_play_paths_without_style_tags():
    assert play_paths_tree([_track("a", "#fire", 5, 80, "8A")]) == []


# -- CLI -----------------------------------------------------------------------


@pytest.fixture
def cli_setup(tmp_path):
    folders = tmp_path / "VirtualDJ" / "Folders"
    folders.mkdir(parents=True)
    db = MagicMock()
    songs = [
        Song(FilePath="D:/a.mp3", tags=Tags(User2="#earth #soil #sensual")),
        Song(FilePath="D:/b.mp3"),
    ]
    db.songs = {s.file_path: s for s in songs}
    with (
        patch.object(cli_module, "MYNVME_VDJ_DB", tmp_path / "VirtualDJ" / "database.xml"),
        patch.object(cli_module, "get_database", return_value=db),
        patch("vdj_manager.config.BACKUP_DIR", tmp_path / "backups"),
        patch("vdj_manager.core.database.virtualdj_running", return_value=False),
    ):
        (tmp_path / "VirtualDJ" / "database.xml").write_text("<VirtualDJ_Database/>")
        yield folders, tmp_path


def _run(*args):
    return CliRunner().invoke(cli_module.cli, ["export", "folders", *args])


def test_cli_preview_counts_and_never_writes(cli_setup):
    folders, _ = cli_setup
    result = _run()
    assert result.exit_code == 0, result.output
    assert "Sensual Earth" in result.output and "Preview only" in result.output
    assert "No Play Paths yet" in result.output
    assert list(folders.iterdir()) == []


def test_cli_apply_backs_up_and_writes(cli_setup):
    folders, tmp = cli_setup
    result = _run("--apply")
    assert result.exit_code == 0, result.output
    assert (folders / "VDJ Manager Tags.vdjfolder").exists()
    assert any((tmp / "backups").iterdir())


def test_cli_second_apply_is_a_no_op(cli_setup):
    folders, tmp = cli_setup
    assert _run("--apply").exit_code == 0
    backups = list((tmp / "backups").iterdir())
    result = _run("--apply")
    assert "already up to date" in result.output
    assert list((tmp / "backups").iterdir()) == backups


def test_cli_apply_refused_while_virtualdj_runs(cli_setup):
    folders, _ = cli_setup
    with patch("vdj_manager.core.database.virtualdj_running", return_value=True):
        result = _run("--apply")
    assert result.exit_code == 1
    assert list(folders.iterdir()) == []
