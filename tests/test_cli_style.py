"""CLI tests for `vdj-manager analyze style`."""

from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from vdj_manager import cli as cli_module
from vdj_manager.analysis.dance_vocab import TrackTags
from vdj_manager.analysis.style import STYLE_VOCAB, StyleModel
from vdj_manager.analysis.user2_tags import plan_user2
from vdj_manager.analysis.vocab_tagging import TrackPlan, VocabRun
from vdj_manager.core.models import Infos, Song, Tags

STYLE_OF = ["zouk", "kizomba", "fusion", "fusion"]
SOURCE_OF = ["title", "model", "model", "genre"]


@pytest.fixture
def setup(tmp_path):
    (tmp_path / "Main").mkdir()
    songs = []
    for i, user2 in enumerate(["#groove", "#chill", None, "#zouk"]):
        (tmp_path / "Main" / f"{i}.mp3").write_bytes(b"x")
        songs.append(
            Song(FilePath=f"D:/Main/{i}.mp3", tags=Tags(User2=user2), infos=Infos(SongLength=200))
        )
    db = MagicMock()
    db.songs = {s.file_path: s for s in songs}
    model = StyleModel("style-v1", "features:v2", "fp", {}, [0, 0, 0], 900, 4)
    model.cv = {
        "accuracy": 0.87,
        "strong_accuracy": 0.81,
        "recall": {"zouk": 0.78, "kizomba": 0.61, "fusion": 0.93},
        "folds": 5,
    }
    db_file = tmp_path / "database.xml"
    db_file.write_text("<VirtualDJ_Database/>")
    seen = []

    def fake_prepare(candidates, scope, history, cache, models, answers, *, recalibrate):
        seen.append(([s.file_path for s, _ in scope], answers, recalibrate))
        plans = []
        for song, _ in scope:
            i = int(song.file_path[-5])
            tags = TrackTags(
                [STYLE_OF[i]], {"zouk": 0.1}, {"source": SOURCE_OF[i], "model": "fusion"}
            )
            plans.append(TrackPlan(song, tags, plan_user2(song.tags.user2 or "", tags.tags, set())))
        return VocabRun(STYLE_VOCAB, [], 1.0, model, 3, True, len(plans), plans)

    with (
        patch.object(cli_module, "MYNVME_VDJ_DB", db_file),
        patch.object(cli_module, "get_database", return_value=db),
        patch("vdj_manager.analysis.track_filter.DEFAULT_PATH_MAPPINGS", {"D:/": f"{tmp_path}/"}),
        patch("vdj_manager.analysis.tag_history.TAG_HISTORY_DB", tmp_path / "tags.db"),
        patch("vdj_manager.analysis.style.prepare_style", side_effect=fake_prepare),
        patch("vdj_manager.analysis.model_suite.ModelSuite.required_models", return_value=[]),
    ):
        yield db, seen


def _run(*args):
    return CliRunner().invoke(cli_module.cli, ["analyze", "style", *args])


def test_preview_reports_and_never_writes(setup):
    db, _ = setup
    result = _run()
    assert result.exit_code == 0, result.output
    assert "Fitted on 900 labeled tracks" in result.output
    assert "87%" in result.output and "clear labels 81%" in result.output
    assert "Model disagrees" in result.output and "Preview only" in result.output
    db.update_song_tags.assert_not_called()


def test_untagged_skips_tracks_with_a_style(setup):
    _, seen = setup
    assert _run("--untagged").exit_code == 0
    assert seen[-1][0] == ["D:/Main/0.mp3", "D:/Main/1.mp3", "D:/Main/2.mp3"]


def test_labeling_answers_are_passed(setup):
    from vdj_manager.analysis.labels import LabelStore, LabelTask, make_options

    store = LabelStore()
    store.create_task(LabelTask("s", "?", make_options(["zouk", "fusion"]), {"kind": "style"}), [])
    store.answer("s", "D:/Main/2.mp3", "zouk")
    result = _run()
    assert "Using 1 style labels" in result.output
    _, seen = setup
    assert seen[-1][1] == {"D:/Main/2.mp3": "zouk"}


def test_apply_refuses_while_virtualdj_runs(setup):
    with patch("vdj_manager.core.database.virtualdj_running", return_value=True):
        result = _run("--apply")
    assert result.exit_code == 1
    assert "VirtualDJ" in result.output
