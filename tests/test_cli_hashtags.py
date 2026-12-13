"""CLI tests for `vdj-manager analyze hashtags`."""

from collections import Counter
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from vdj_manager import cli as cli_module
from vdj_manager.analysis.dance_vocab import TrackTags
from vdj_manager.analysis.hashtags import HASHTAG_VOCAB, HashtagLabels, HashtagModel
from vdj_manager.analysis.user2_tags import plan_user2
from vdj_manager.analysis.vocab_tagging import TrackPlan, VocabRun
from vdj_manager.core.models import Infos, Song, Tags


@pytest.fixture
def setup(tmp_path):
    (tmp_path / "Main").mkdir()
    songs = []
    for i, user2 in enumerate(["#Tribal", None, "#groove"]):
        (tmp_path / "Main" / f"{i}.mp3").write_bytes(b"x")
        songs.append(
            Song(FilePath=f"D:/Main/{i}.mp3", tags=Tags(User2=user2), infos=Infos(SongLength=200))
        )
    db = MagicMock()
    db.songs = {s.file_path: s for s in songs}
    model = HashtagModel(
        "hashtags-v1",
        "features:v2",
        "fp",
        ["#Tribal", "#Trap"],
        {},
        [0.0, 0.0],
        {
            "tags": {
                "#Tribal": {"auc": 0.83, "positives": 23, "recall": 0.13, "share": 0.03},
                "#Trap": {"auc": 0.64, "positives": 11, "recall": 0.0, "share": 0.03},
            },
        },
        900,
    )
    labels = HashtagLabels(["#Tribal", "#Trap"], {}, {}, Counter({"#tribal": 23, "#psy": 1}))
    db_file = tmp_path / "database.xml"
    db_file.write_text("<VirtualDJ_Database/>")
    seen = []

    def fake_prepare(candidates, scope, history, cache, models, answers, *, only, recalibrate):
        seen.append((only, answers))
        plans = []
        for song, _ in scope:
            tags = TrackTags(["Tribal"], {"#Tribal": 1.0})
            plans.append(TrackPlan(song, tags, plan_user2(song.tags.user2 or "", tags.tags, set())))
        return VocabRun(HASHTAG_VOCAB, [], 1.0, model, 4, True, len(plans), plans), labels

    with (
        patch.object(cli_module, "MYNVME_VDJ_DB", db_file),
        patch.object(cli_module, "get_database", return_value=db),
        patch("vdj_manager.analysis.track_filter.DEFAULT_PATH_MAPPINGS", {"D:/": f"{tmp_path}/"}),
        patch("vdj_manager.analysis.tag_history.TAG_HISTORY_DB", tmp_path / "tags.db"),
        patch("vdj_manager.analysis.hashtags.prepare_hashtags", side_effect=fake_prepare),
        patch("vdj_manager.analysis.model_suite.ModelSuite.required_models", return_value=[]),
    ):
        yield db, seen


def _run(*args):
    return CliRunner().invoke(cli_module.cli, ["analyze", "hashtags", *args])


def test_preview_reports_tags_and_never_writes(setup):
    db, _ = setup
    result = _run()
    assert result.exit_code == 0, result.output
    assert "Fitted on 900 tracks" in result.output
    assert "#Tribal" in result.output and "no (AUC < 0.8)" in result.output
    assert "fewer than 10 examples: #psy" in result.output
    assert "2 of 3 tracks would change" in result.output  # #Tribal already there
    assert "Preview only" in result.output
    db.update_song_tags.assert_not_called()


def test_tag_option_and_answers_are_passed(setup):
    from vdj_manager.analysis.labels import LabelStore, LabelTask, make_options

    store = LabelStore()
    task = LabelTask("t", "?", make_options(["yes", "no"]), {"kind": "hashtag", "tag": "Tribal"})
    store.create_task(task, [])
    store.answer("t", "D:/Main/1.mp3", "yes")
    assert _run("--tag", "Tribal", "--tag", "#Trap").exit_code == 0
    _, seen = setup
    assert seen[-1] == (["Tribal", "#Trap"], {"#tribal": {"D:/Main/1.mp3": True}})


def test_apply_refuses_while_virtualdj_runs(setup):
    with patch("vdj_manager.core.database.virtualdj_running", return_value=True):
        result = _run("--apply")
    assert result.exit_code == 1
    assert "VirtualDJ" in result.output
