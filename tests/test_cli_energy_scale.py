"""CLI tests for `vdj-manager analyze energy-scale`."""

from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from vdj_manager import cli as cli_module
from vdj_manager.analysis.energy_scale import EnergyModel, EnergyRun, EnergyScore
from vdj_manager.core.models import Infos, Song, Tags


@pytest.fixture
def setup(tmp_path):
    (tmp_path / "Main").mkdir()
    songs, scores = [], {}
    for i, grouping in enumerate([None, "5", "Energy 6", "Wedding"]):
        f = tmp_path / "Main" / f"{i}.mp3"
        f.write_bytes(b"x")
        songs.append(
            Song(
                FilePath=f"D:/Main/{i}.mp3",
                tags=Tags(Grouping=grouping),
                infos=Infos(SongLength=200),
            )
        )
        scores[str(f)] = EnergyScore(6.0, 6.2, spread=9, mik_scale=6, source="mik")
    db = MagicMock()
    db.songs = {s.file_path: s for s in songs}
    model = EnergyModel("energy-v1", "features:v2", "fp", [], 0, [], [], [], 0.0, 1.0, 40)
    model.cv = {"spearman": 0.8, "within1": 0.96, "exact": 0.5}
    run = EnergyRun(model, 3, True, scores)
    db_file = tmp_path / "database.xml"
    db_file.write_text("<VirtualDJ_Database/>")
    with (
        patch.object(cli_module, "MYNVME_VDJ_DB", db_file),
        patch.object(cli_module, "get_database", return_value=db),
        patch("vdj_manager.analysis.track_filter.DEFAULT_PATH_MAPPINGS", {"D:/": f"{tmp_path}/"}),
        patch("vdj_manager.analysis.tag_history.TAG_HISTORY_DB", tmp_path / "tags.db"),
        patch("vdj_manager.analysis.energy_scale.prepare_energy", return_value=run),
        patch("vdj_manager.analysis.model_suite.ModelSuite.required_models", return_value=[]),
    ):
        yield db, db_file


def _run(*args):
    return CliRunner().invoke(cli_module.cli, ["analyze", "energy-scale", *args])


def test_preview_never_writes(setup):
    db, _ = setup
    result = _run()
    assert result.exit_code == 0, result.output
    assert "Fitted model #3" in result.output
    assert "fill empty" in result.output and "normalise 'Energy N' to N" in result.output
    assert "Preview only" in result.output
    db.update_song_tags.assert_not_called()
    db.save.assert_not_called()


def test_apply_fills_and_normalises_only(setup):
    db, db_file = setup
    with patch("vdj_manager.analysis.energy_scale.apply_energy", return_value=5) as apply:
        result = _run("--apply")
    assert result.exit_code == 0, result.output
    changes = apply.call_args.args[3]
    assert {(c.song.file_path, c.new) for c in changes} == {
        ("D:/Main/0.mp3", 9),  # empty -> spread value
        ("D:/Main/2.mp3", 6),  # "Energy 6" -> "6", value kept
    }
    assert apply.call_args.args[1] == db_file
    assert "run #5" in result.output


def test_apply_reports_refusal(setup):
    with patch(
        "vdj_manager.analysis.energy_scale.apply_energy",
        side_effect=RuntimeError("VirtualDJ is running: close it first"),
    ):
        result = _run("--apply", "--scale", "mik")
    assert result.exit_code == 1
    assert "VirtualDJ is running" in result.output


def test_missing_data_message(setup):
    with patch(
        "vdj_manager.analysis.energy_scale.prepare_energy",
        side_effect=ValueError("Need at least 10 tracks with MIK energy, got 0"),
    ):
        result = _run()
    assert result.exit_code == 0
    assert "analyze mik" in result.output
