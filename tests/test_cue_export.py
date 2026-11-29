"""Tests for the pure-Python cue export module."""

import json

import pytest

from vdj_manager.player import cue_export

CUES = [
    {"pos": 90.0, "name": "Drop", "num": 2},
    {"pos": 10.5, "name": "Intro", "num": 1},
]

TRACK = {
    "file_path": "/music/Artist - Song.mp3",
    "title": "Song",
    "artist": "Artist",
    "bpm": 128.4,
    "key": "Am",
    "duration_s": 240.0,
}


class TestFormatPosition:
    def test_matches_cue_table_format(self):
        assert cue_export.format_cue_position(0.0) == "0:00.000"
        assert cue_export.format_cue_position(10.5) == "0:10.500"
        assert cue_export.format_cue_position(62.123) == "1:02.123"
        assert cue_export.format_cue_position(125.0) == "2:05.000"


class TestCsv:
    def test_header_and_rows(self):
        text = cue_export.cues_to_csv(CUES)
        lines = text.strip().splitlines()
        assert lines[0] == "Cue,Name,Position,Seconds"
        assert len(lines) == 3

    def test_sorted_by_position(self):
        """Cues are ordered by position ascending regardless of input order."""
        lines = cue_export.cues_to_csv(CUES).strip().splitlines()
        assert lines[1] == "1,Intro,0:10.500,10.500"
        assert lines[2] == "2,Drop,1:30.000,90.000"

    def test_empty_cues_header_only(self):
        lines = cue_export.cues_to_csv([]).strip().splitlines()
        assert lines == ["Cue,Name,Position,Seconds"]

    def test_name_with_comma_is_quoted(self):
        text = cue_export.cues_to_csv([{"pos": 1.0, "name": "Verse, part 2", "num": 1}])
        assert '"Verse, part 2"' in text

    def test_missing_num_falls_back_to_ordinal(self):
        cues = [{"pos": 5.0, "name": "A"}, {"pos": 1.0, "name": "B"}]
        lines = cue_export.cues_to_csv(cues).strip().splitlines()
        # Sorted: B (pos 1) -> ordinal 1, A (pos 5) -> ordinal 2
        assert lines[1].startswith("1,B,")
        assert lines[2].startswith("2,A,")


class TestJson:
    def test_cues_without_track(self):
        data = json.loads(cue_export.cues_to_json(CUES))
        assert "track" not in data
        assert [c["name"] for c in data["cues"]] == ["Intro", "Drop"]
        assert data["cues"][0] == {
            "num": 1,
            "name": "Intro",
            "position": "0:10.500",
            "seconds": 10.5,
        }

    def test_cues_with_track_metadata(self):
        data = json.loads(cue_export.cues_to_json(CUES, TRACK))
        assert data["track"]["title"] == "Song"
        assert data["track"]["artist"] == "Artist"
        assert data["track"]["key"] == "Am"

    def test_track_summary_drops_empty_values(self):
        track = {"file_path": "/x.mp3", "title": "", "artist": None, "key": "C"}
        data = json.loads(cue_export.cues_to_json(CUES, track))
        assert "title" not in data["track"]
        assert "artist" not in data["track"]
        assert data["track"]["key"] == "C"


class TestText:
    def test_listing_without_track(self):
        lines = cue_export.cues_to_text(CUES).strip().splitlines()
        assert lines[0].split() == ["1", "0:10.500", "Intro"]
        assert lines[1].split() == ["2", "1:30.000", "Drop"]

    def test_header_with_track(self):
        text = cue_export.cues_to_text(CUES, TRACK)
        assert "# Cue points — Artist - Song" in text
        assert "# File: /music/Artist - Song.mp3" in text
        assert "BPM: 128" in text
        assert "Key: Am" in text


class TestFormatsTable:
    def test_dialog_filter_derived_from_formats(self):
        assert cue_export.FILE_DIALOG_FILTER == (
            "CSV Files (*.csv);;JSON Files (*.json);;Text Files (*.txt)"
        )
        assert cue_export.SUPPORTED_EXTENSIONS == {".csv", ".json", ".txt"}


class TestEnsureExtension:
    @pytest.mark.parametrize(
        "path,selected,expected",
        [
            ("cues", "JSON Files (*.json)", "cues.json"),
            ("cues", "Text Files (*.txt)", "cues.txt"),
            ("cues", "CSV Files (*.csv)", "cues.csv"),
            ("cues", "", "cues.csv"),
            ("cues.TXT", "JSON Files (*.json)", "cues.TXT"),
            ("cues.json", "CSV Files (*.csv)", "cues.json"),
            ("my.cues", "JSON Files (*.json)", "my.cues.json"),
        ],
    )
    def test_ensure_extension(self, path, selected, expected):
        assert cue_export.ensure_extension(path, selected) == expected


class TestExportCues:
    def test_writes_csv_and_returns_count(self, tmp_path):
        out = tmp_path / "out.csv"
        count = cue_export.export_cues(out, CUES)
        assert count == 2
        assert out.read_text().splitlines()[0] == "Cue,Name,Position,Seconds"

    def test_writes_json_by_extension(self, tmp_path):
        out = tmp_path / "out.json"
        cue_export.export_cues(out, CUES, track=TRACK)
        data = json.loads(out.read_text())
        assert data["track"]["title"] == "Song"
        assert len(data["cues"]) == 2

    def test_writes_text_by_extension(self, tmp_path):
        out = tmp_path / "out.txt"
        cue_export.export_cues(out, CUES, track=TRACK)
        assert "# Cue points — Artist - Song" in out.read_text()

    def test_unknown_extension_defaults_to_csv(self, tmp_path):
        out = tmp_path / "out.dat"
        cue_export.export_cues(out, CUES)
        assert out.read_text().splitlines()[0] == "Cue,Name,Position,Seconds"

    def test_empty_cues_writes_and_returns_zero(self, tmp_path):
        out = tmp_path / "empty.csv"
        assert cue_export.export_cues(out, []) == 0
        assert out.exists()


class TestCueNumbering:
    """Regression tests for cue-number assignment with mixed num/None cues."""

    def test_mixed_num_and_none_no_duplicates(self):
        """An un-numbered cue must not collide with an explicit cue number."""
        cues = [
            {"pos": 0.0, "name": "Main", "num": None},
            {"pos": 10.0, "name": "Hot1", "num": 1},
            {"pos": 20.0, "name": "Hot2", "num": 2},
        ]
        nums = [
            line.split(",")[0] for line in cue_export.cues_to_csv(cues).strip().splitlines()[1:]
        ]
        assert len(nums) == len(set(nums)), f"duplicate cue numbers: {nums}"
        # Main (un-numbered) takes 3, the smallest number not already used.
        assert nums == ["3", "1", "2"]

    def test_all_unnumbered_get_sequential(self):
        """All un-numbered cues get sequential numbers in position order."""
        cues = [{"pos": 5.0, "name": "A"}, {"pos": 1.0, "name": "B"}]
        nums = [
            line.split(",")[0] for line in cue_export.cues_to_csv(cues).strip().splitlines()[1:]
        ]
        assert nums == ["1", "2"]  # sorted by pos: B -> 1, A -> 2

    def test_json_and_text_share_numbering(self):
        """CSV/JSON/text agree on the assigned numbers for mixed cues."""
        cues = [
            {"pos": 0.0, "name": "Main", "num": None},
            {"pos": 10.0, "name": "Hot1", "num": 1},
        ]
        data = json.loads(cue_export.cues_to_json(cues))
        assert [c["num"] for c in data["cues"]] == [2, 1]
        text_nums = [line.split()[0] for line in cue_export.cues_to_text(cues).strip().splitlines()]
        assert text_nums == ["2", "1"]


class TestTrackFilenameStem:
    def test_posix_path(self):
        assert cue_export.track_filename_stem("/music/My Track.mp3") == "My Track"

    def test_windows_path(self):
        assert cue_export.track_filename_stem("D:\\Music\\My Song.mp3") == "My Song"

    def test_bare_filename(self):
        assert cue_export.track_filename_stem("song.flac") == "song"
