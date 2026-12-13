"""CLI tests for `vdj-manager analyze elements`."""

from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from vdj_manager import cli as cli_module
from vdj_manager.analysis.dance_vocab import TrackTags
from vdj_manager.analysis.elements import ELEMENTS_VOCAB, ElementModel
from vdj_manager.analysis.user2_tags import plan_user2
from vdj_manager.analysis.vocab_tagging import TrackPlan, VocabRun
from vdj_manager.core.models import Infos, Song, Tags

TAGS = [["earth", "roots"], ["water", "river", "wind"], [], ["fire", "flame"]]


@pytest.fixture
def setup(tmp_path):
    (tmp_path / "Main").mkdir()
    songs = []
    for i, user2 in enumerate(["#groove", "#chill #water", None, "#Kiz"]):
        (tmp_path / "Main" / f"{i}.mp3").write_bytes(b"x")
        songs.append(
            Song(
                FilePath=f"D:/Main/{i}.mp3",
                tags=Tags(User2=user2, Grouping="5"),
                infos=Infos(SongLength=200),
            )
        )
    db = MagicMock()
    db.songs = {s.file_path: s for s in songs}
    model = ElementModel(
        "elements-v1", "features:v2", "fp", [], 0, [], [], [], [], 1000.0, 600, 0.25
    )
    model.n_tracks = 4
    model.cv = {
        "accuracy": 0.68,
        "recall": {"earth": 0.79, "water": 0.53, "fire": 0.74, "wind": 0.67},
    }
    db_file = tmp_path / "database.xml"
    db_file.write_text("<VirtualDJ_Database/>")
    seen_scopes = []

    def fake_prepare(candidates, scope, history, cache, models, labels, *, recalibrate):
        seen_scopes.append(([s.file_path for s, _ in scope], recalibrate))
        plans = [
            TrackPlan(
                song,
                TrackTags(TAGS[int(song.file_path[-5])], {"earth": 0.5, "tier_value": 5.0}),
                plan_user2(song.tags.user2 or "", TAGS[int(song.file_path[-5])], set()),
            )
            for song, _ in scope
        ]
        return VocabRun(ELEMENTS_VOCAB, [], 1.0, model, 7, True, len(plans), plans)

    with (
        patch.object(cli_module, "MYNVME_VDJ_DB", db_file),
        patch.object(cli_module, "get_database", return_value=db),
        patch("vdj_manager.analysis.track_filter.DEFAULT_PATH_MAPPINGS", {"D:/": f"{tmp_path}/"}),
        patch("vdj_manager.analysis.tag_history.TAG_HISTORY_DB", tmp_path / "tags.db"),
        patch("vdj_manager.analysis.elements.load_seeds", return_value={}) as seeds,
        patch("vdj_manager.analysis.elements.prepare_elements", side_effect=fake_prepare),
        patch("vdj_manager.analysis.model_suite.ModelSuite.required_models", return_value=[]),
    ):
        yield db, seen_scopes, seeds


def _run(*args):
    return CliRunner().invoke(cli_module.cli, ["analyze", "elements", *args])


def test_preview_never_writes(setup):
    db, _, _ = setup
    result = _run()
    assert result.exit_code == 0, result.output
    assert "Fitted on 600 seed tracks" in result.output
    assert "68%" in result.output and "no element" in result.output
    assert "Preview only" in result.output
    db.update_song_tags.assert_not_called()
    db.save.assert_not_called()


def test_untagged_skips_tracks_with_an_element(setup):
    _, scopes, _ = setup
    result = _run("--untagged")
    assert result.exit_code == 0, result.output
    assert "D:/Main/1.mp3" not in scopes[-1][0]  # already has #water
    assert len(scopes[-1][0]) == 3


def test_reseed_rereads_and_refits(setup):
    _, scopes, seeds = setup
    assert _run("--reseed").exit_code == 0
    assert seeds.call_args.kwargs == {"reseed": True}
    assert scopes[-1][1] is True


def test_apply_writes_user2(setup):
    db, _, _ = setup
    with patch("vdj_manager.analysis.vocab_tagging.apply_run", return_value=9) as apply:
        result = _run("--apply")
    assert result.exit_code == 0, result.output
    assert "Wrote element tags to 3 tracks (run #9)" in result.output
    run = apply.call_args.args[2]
    assert {p.song.file_path: p.plan.after for p in run.changed} == {
        "D:/Main/0.mp3": "#groove #earth #roots",
        "D:/Main/1.mp3": "#chill #water #river #wind",
        "D:/Main/3.mp3": "#Kiz #fire #flame",
    }


def test_apply_refused_while_virtualdj_runs(setup):
    with patch("vdj_manager.core.database.virtualdj_running", return_value=True):
        result = _run("--apply")
    assert result.exit_code == 1
    assert "VirtualDJ" in result.output
