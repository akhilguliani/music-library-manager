"""Tests for analysis/track_filter.py (skip rules, path resolution, sampling)."""

from collections import Counter
from unittest.mock import patch

import pytest

from vdj_manager.analysis.track_filter import (
    TrackResolver,
    path_folders,
    select_tracks,
    skip_reason,
    stratified_sample,
    top_level_folder,
)
from vdj_manager.core.models import Infos, Song


def _song(path: str, length: float | None = 200.0) -> Song:
    return Song(FilePath=path, infos=Infos(SongLength=length) if length is not None else None)


class TestPathFolders:
    def test_windows_forward_slashes(self):
        assert path_folders("D:/Main/Zouk/a.mp3") == ["Main", "Zouk"]

    def test_windows_backslashes(self):
        assert path_folders("D:\\Main\\Zouk\\a.mp3") == ["Main", "Zouk"]

    def test_posix(self):
        assert path_folders("/Volumes/MyNVMe/Main/a.mp3") == ["Volumes", "MyNVMe", "Main"]

    @pytest.mark.parametrize(
        "path,expected",
        [
            ("D:/Main/Zouk/a.mp3", "Main"),
            ("/Volumes/MyNVMe/NewMusic/x/a.mp3", "NewMusic"),
            ("D:/a.mp3", "(root)"),
        ],
    )
    def test_top_level_folder(self, path, expected):
        assert top_level_folder(path) == expected


class TestSkipReason:
    @pytest.mark.parametrize(
        "path",
        [
            "D:/Samples/kick.wav",
            "D:/Main/sets/live.mp3",
            "D:/Mafie Do-Not-Play music/a.mp3",
            "D:/VDJBackup/x.mp3",
            "D:/Serato_Rec/x.mp3",
            "D:/Courses/lesson.mp3",
        ],
    )
    def test_excluded_folders_case_insensitive(self, path):
        assert skip_reason(_song(path)).startswith("folder:")

    def test_folder_name_must_match_whole_component(self):
        assert skip_reason(_song("D:/Main/Sunsets/a.mp3")) is None

    def test_duration_bounds(self):
        assert skip_reason(_song("D:/Main/a.mp3", 119.0)) == "under min duration"
        assert skip_reason(_song("D:/Main/a.mp3", 481.0)) == "over max duration"
        assert skip_reason(_song("D:/Main/a.mp3", 120.0)) is None
        assert skip_reason(_song("D:/Main/a.mp3", 480.0)) is None

    def test_missing_duration(self):
        assert skip_reason(_song("D:/Main/a.mp3", None)) == "no duration"

    @pytest.mark.parametrize(
        "path", ["D:/archives/All December 2022.zip", "D:/Main/fx.vdjsample", "D:/Main/a.mkv"]
    )
    def test_non_audio_files_skipped(self, path):
        assert skip_reason(_song(path)) == "not audio"

    def test_audio_extension_case_insensitive(self):
        assert skip_reason(_song("D:/Main/A.FLAC")) is None

    def test_netsearch(self):
        assert skip_reason(_song("netsearch://deezer/123")) == "netsearch"


class TestResolver:
    def test_maps_drive_path_to_existing_file(self, tmp_path):
        (tmp_path / "Main").mkdir()
        (tmp_path / "Main" / "a.mp3").write_bytes(b"x")
        resolver = TrackResolver({"D:/": f"{tmp_path}/"})
        assert resolver.local_path("D:/Main/a.mp3") == f"{tmp_path}/Main/a.mp3"
        assert resolver.local_path("D:\\Main\\a.mp3") == f"{tmp_path}/Main/a.mp3"

    def test_missing_file_returns_none(self, tmp_path):
        resolver = TrackResolver({"D:/": f"{tmp_path}/"})
        assert resolver.local_path("D:/Main/none.mp3") is None

    def test_unmapped_drive_returns_none(self, tmp_path):
        assert TrackResolver({}).local_path("Z:/a.mp3") is None

    def test_posix_path_passes_through(self, tmp_path):
        f = tmp_path / "a.mp3"
        f.write_bytes(b"x")
        assert TrackResolver({}).local_path(str(f)) == str(f)

    def test_analysis_fallback_covers_whole_mynvme_drive(self):
        from vdj_manager.config import ANALYSIS_PATH_FALLBACKS, DEFAULT_PATH_MAPPINGS

        assert ANALYSIS_PATH_FALLBACKS["D:/"] == "/Volumes/MyNVMe/"
        # `files remap` uses DEFAULT_PATH_MAPPINGS to rewrite database paths;
        # the catch-all must not widen what it rewrites.
        assert "D:/" not in DEFAULT_PATH_MAPPINGS

    def test_default_resolver_uses_fallback(self, tmp_path):
        with patch(
            "vdj_manager.analysis.track_filter.ANALYSIS_PATH_FALLBACKS", {"D:/": f"{tmp_path}/"}
        ):
            (tmp_path / "Other").mkdir()
            (tmp_path / "Other" / "a.mp3").write_bytes(b"x")
            assert TrackResolver().local_path("D:/Other/a.mp3") == f"{tmp_path}/Other/a.mp3"


class TestSelectTracks:
    def test_reasons(self, tmp_path):
        (tmp_path / "Main").mkdir()
        (tmp_path / "Main" / "ok.mp3").write_bytes(b"x")
        songs = [
            _song("D:/Main/ok.mp3"),
            _song("D:/Main/gone.mp3"),
            _song("D:/Samples/s.wav"),
        ]
        rows = list(select_tracks(songs, TrackResolver({"D:/": f"{tmp_path}/"})))
        assert rows[0][1:] == (f"{tmp_path}/Main/ok.mp3", None)
        assert rows[1][1:] == (None, "file missing")
        assert rows[2][1] is None and rows[2][2].startswith("folder:")


class TestStratifiedSample:
    ITEMS = [("big", i) for i in range(90)] + [("mid", i) for i in range(9)] + [("tiny", 0)]

    def test_size_and_coverage(self):
        sample = stratified_sample(self.ITEMS, key=lambda x: x[0], n=20, seed=1)
        assert len(sample) == 20
        groups = Counter(g for g, _ in sample)
        assert set(groups) == {"big", "mid", "tiny"}
        assert groups["big"] > groups["mid"] > groups["tiny"]

    def test_deterministic_per_seed(self):
        a = stratified_sample(self.ITEMS, key=lambda x: x[0], n=20, seed=3)
        b = stratified_sample(self.ITEMS, key=lambda x: x[0], n=20, seed=3)
        assert a == b

    def test_n_at_least_population_returns_all(self):
        assert len(stratified_sample(self.ITEMS, key=lambda x: x[0], n=500)) == 100

    def test_more_groups_than_budget(self):
        items = [(f"g{i}", 0) for i in range(10)]
        assert len(stratified_sample(items, key=lambda x: x[0], n=4)) == 4

    def test_no_duplicates(self):
        sample = stratified_sample(self.ITEMS, key=lambda x: x[0], n=60, seed=2)
        assert len(set(sample)) == len(sample)


class TestChooseTracks:
    def test_counts_skips_and_samples(self, tmp_path):
        (tmp_path / "Main").mkdir()
        (tmp_path / "Main" / "a.mp3").write_bytes(b"x")
        (tmp_path / "Main" / "b.mp3").write_bytes(b"x")
        songs = [
            _song("D:/Main/a.mp3"),
            _song("D:/Main/b.mp3"),
            _song("D:/Samples/s.wav"),
            _song("D:/Main/gone.mp3"),
            _song("D:/Main/short.mp3", 30),
        ]
        from vdj_manager.analysis.track_filter import choose_tracks

        resolver = TrackResolver({"D:/": f"{tmp_path}/"})
        cands, skipped = choose_tracks(songs, resolver=resolver)
        assert [s.file_path for s, _ in cands] == ["D:/Main/a.mp3", "D:/Main/b.mp3"]
        assert skipped == Counter(
            {"folder (excluded)": 1, "file missing": 1, "under min duration": 1}
        )
        from vdj_manager.analysis.track_filter import narrow_tracks

        assert len(narrow_tracks(cands, limit=1)) == 1
        assert len(narrow_tracks(cands, sample=1, seed=3)) == 1
        assert narrow_tracks(cands) == cands
