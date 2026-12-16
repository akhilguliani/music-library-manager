"""Tests for normalize/vdj_level.py and `vdj-manager normalize apply|measure`."""

import math
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from vdj_manager import cli as cli_module
from vdj_manager.core.models import Infos, Scan, Song
from vdj_manager.normalize.vdj_level import level_db, plan_levels, reference_lufs, volume_for

REF = -11.5


def _song(path, volume=None, scanned=True, gain=None):
    scan = Scan(Bpm=0.5, Volume=volume) if scanned else None
    return Song(FilePath=path, scan=scan, infos=Infos(SongLength=200, Gain=gain))


def test_level_rises_with_loudness():
    """The old code wrote the gain to reach -14 LUFS: larger for QUIET tracks,
    which VirtualDJ reads as "loud" and turns down further (2026-12-15)."""
    quiet, loud = volume_for(-20.0, REF), volume_for(-6.0, REF)
    assert quiet < 1.0 < loud
    assert volume_for(REF, REF) == 1.0
    assert level_db(volume_for(-17.5, REF)) == pytest.approx(-6.0, abs=1e-4)


def test_reference_comes_from_the_database_when_it_has_enough_tracks():
    tracks = [
        (_song(f"D:/{i}.mp3", volume_for(-10.0 - i % 5, -12.0)), f"/l/{i}.mp3") for i in range(250)
    ]
    lufs = {local: -10.0 - i % 5 for i, (_, local) in enumerate(tracks)}
    assert reference_lufs(tracks, lufs) == (-12.0, 250)
    assert reference_lufs(tracks[:50], lufs) == (REF, 50)  # too few: configured value


def test_plan_corrects_only_levels_that_are_clearly_off():
    tracks = [
        (_song("D:/ok.mp3", volume_for(-10.0, REF)), "/l/ok.mp3"),
        (_song("D:/near.mp3", volume_for(-11.0, REF)), "/l/near.mp3"),  # 1 dB off
        (_song("D:/loud.mp3", volume_for(-15.0, REF)), "/l/loud.mp3"),  # level 5 dB too low
        (_song("D:/empty.mp3"), "/l/empty.mp3"),
        (_song("D:/new.mp3", scanned=False), "/l/new.mp3"),
        (_song("D:/trim.mp3", volume_for(-20.0, REF), gain=0.7), "/l/trim.mp3"),
        (_song("D:/broken.mp3", 1.0), "/l/broken.mp3"),
        (_song("D:/unmeasured.mp3", 1.0), "/l/unmeasured.mp3"),
    ]
    lufs = {f"/l/{n}.mp3": -10.0 for n in ("ok", "near", "loud", "empty", "new", "trim")}
    lufs["/l/broken.mp3"] = 17.4  # impossible reading
    plan = plan_levels(tracks, lufs, tolerance=2.0)
    assert plan.reference == REF
    changes = {c.db_path: c for c in plan.changes}
    assert set(changes) == {"D:/loud.mp3", "D:/empty.mp3"}
    assert changes["D:/loud.mp3"].off_db == pytest.approx(5.0, abs=1e-3)  # plays 5 dB too loud
    assert changes["D:/loud.mp3"].new == volume_for(-10.0, REF)
    assert changes["D:/empty.mp3"].current is None and changes["D:/empty.mp3"].off_db is None
    assert plan.kept == {
        "within tolerance": 2,
        "not scanned by VirtualDJ yet": 1,
        "hand-set gain": 1,
        "not measured": 2,
    }


# -- CLI -----------------------------------------------------------------------


@pytest.fixture
def cli_setup(tmp_path):
    (tmp_path / "Main").mkdir()
    songs = [
        _song("D:/Main/ok.mp3", volume_for(-10.0, REF)),
        _song("D:/Main/loud.mp3", volume_for(-16.0, REF)),
        _song("D:/Main/new.mp3", scanned=False),
    ]
    for s in songs:
        (tmp_path / "Main" / s.file_path.rsplit("/", 1)[1]).write_bytes(b"x")
    db = MagicMock()
    db.songs = {s.file_path: s for s in songs}
    db.db_path = tmp_path / "database.xml"
    db.db_path.write_text("<VirtualDJ_Database/>")
    measured = []

    def fake_measure(self, paths, callback=None, cache_db_path=None):
        from vdj_manager.normalize.processor import NormalizationResult

        measured.extend(paths)
        assert cache_db_path  # resumable: results go to the cache
        for p in paths:
            callback(NormalizationResult(file_path=p, success=True, current_lufs=-10.0))
        return []

    with (
        patch.object(cli_module, "MYNVME_VDJ_DB", db.db_path),
        patch.object(cli_module, "get_database", return_value=db),
        patch("vdj_manager.analysis.track_filter.DEFAULT_PATH_MAPPINGS", {"D:/": f"{tmp_path}/"}),
        patch("vdj_manager.normalize.measurement_cache.DEFAULT_CACHE_PATH", tmp_path / "m.db"),
        patch(
            "vdj_manager.normalize.processor.NormalizationProcessor.measure_batch_parallel",
            fake_measure,
        ),
        patch("vdj_manager.core.database.prepare_write") as prepare,
    ):
        yield db, prepare, measured


def test_apply_previews_windows_path_tracks_and_writes_nothing(cli_setup):
    """The old command skipped every D:/ path and wrote by default."""
    db, prepare, measured = cli_setup
    result = CliRunner().invoke(cli_module.cli, ["normalize", "apply"])
    assert result.exit_code == 0, result.output
    assert len(measured) == 3
    assert "correct 1, fill empty 0" in result.output
    assert "not scanned by VirtualDJ yet" in result.output
    assert "loud.mp3" in result.output and "+6.0 dB" in result.output
    assert "Preview only" in result.output
    prepare.assert_not_called()
    db.update_song_scan.assert_not_called()
    db.save.assert_not_called()


def test_apply_writes_the_level_in_virtualdj_sense(cli_setup):
    db, prepare, _ = cli_setup
    result = CliRunner().invoke(cli_module.cli, ["normalize", "apply", "--apply"])
    assert result.exit_code == 0, result.output
    prepare.assert_called_once()
    (call,) = db.update_song_scan.call_args_list
    assert call.args == ("D:/Main/loud.mp3",)
    written = float(call.kwargs["Volume"])
    assert written == pytest.approx(volume_for(-10.0, REF))
    assert written > volume_for(-16.0, REF)  # the track is louder than VirtualDJ thought
    assert math.isclose(level_db(written), 1.5, abs_tol=1e-3)
    db.save.assert_called_once()


def test_apply_refused_while_virtualdj_runs(cli_setup):
    from vdj_manager.core.database import VirtualDJRunningError

    db, prepare, _ = cli_setup
    prepare.side_effect = VirtualDJRunningError()
    result = CliRunner().invoke(cli_module.cli, ["normalize", "apply", "--apply"])
    assert result.exit_code == 1
    db.save.assert_not_called()


def test_measure_reads_windows_path_tracks_and_writes_nothing(cli_setup, tmp_path):
    db, prepare, measured = cli_setup
    out = tmp_path / "loud.csv"
    result = CliRunner().invoke(cli_module.cli, ["normalize", "measure", "--export", str(out)])
    assert result.exit_code == 0, result.output
    assert "Measured: 3 tracks" in result.output and "Median: -10.0 LUFS" in result.output
    assert "D:/Main/loud.mp3" in out.read_text()
    db.save.assert_not_called()
    prepare.assert_not_called()


def test_database_reads_hand_set_gain(tmp_path):
    from vdj_manager.core.database import VDJDatabase

    path = tmp_path / "database.xml"
    path.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\r\n<VirtualDJ_Database Version="8.5">\r\n'
        ' <Song FilePath="D:/a.mp3" FileSize="1">\r\n  <Infos SongLength="200" Gain="0.693537" />\r\n'
        " </Song>\r\n</VirtualDJ_Database>\r\n"
    )
    db = VDJDatabase(path)
    db.load()
    assert db.songs["D:/a.mp3"].infos.gain == pytest.approx(0.693537)


def test_measure_survives_binary_tag_data_in_ffmpeg_output(tmp_path):
    """534 files failed on 2026-12-16: ffmpeg echoes binary tag frames on
    stderr. A brace in one (``AverageLevel: {+``) was taken for the start of
    loudnorm's JSON; undecodable bytes raised in a few more."""
    from vdj_manager.normalize.loudness import LoudnessMeasurer

    fake = tmp_path / "ffmpeg"
    fake.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "-version" ]; then echo ffmpeg; exit 0; fi\n'
        "printf '    id3v2_priv.AverageLevel: {+\\n' >&2\n"
        "printf '    id3v2_priv.WM/MediaClassPrimaryID: \\\\274}\\\\304\\\\321\\n' >&2\n"
        'printf \'[Parsed_loudnorm_0 @ 0x1]\\n{\\n\\t"input_i" : "-10.84",\\n'
        '\\t"input_tp" : "1.19",\\n\\t"input_lra" : "9.20",\\n\\t"input_thresh" : "-21.53"\\n}\\n\' >&2\n'
    )
    fake.chmod(0o755)
    audio = tmp_path / "a.mp3"
    audio.write_bytes(b"x")
    assert LoudnessMeasurer(str(fake)).measure(str(audio)) == pytest.approx(-10.84)
