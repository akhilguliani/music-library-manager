"""CLI tests for `vdj-manager analyze mik` (cache-only)."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from vdj_manager import cli as cli_module
from vdj_manager.analysis.analysis_cache import AnalysisCache
from vdj_manager.analysis.mik_data import MIK_TAGS_ANALYSIS_TYPE, path_key
from vdj_manager.core.models import Infos, Song


@pytest.fixture
def setup(tmp_path):
    (tmp_path / "Main").mkdir()
    songs = []
    for name in ("a", "b", "c"):
        (tmp_path / "Main" / f"{name}.mp3").write_bytes(b"x")
        songs.append(Song(FilePath=f"D:/Main/{name}.mp3", infos=Infos(SongLength=200)))
    db = MagicMock()
    db.songs = {s.file_path: s for s in songs}
    db_file = tmp_path / "database.xml"
    db_file.write_text("<VirtualDJ_Database/>")
    tags = {f"{tmp_path}/Main/a.mp3": {"energy": 6, "key": "Am"}}
    collection = {path_key(f"{tmp_path}/Main/b.mp3"): {"energy": 4, "key": "11B", "segments": []}}
    cache_path = tmp_path / "c.db"
    with (
        patch.object(cli_module, "MYNVME_VDJ_DB", db_file),
        patch.object(cli_module, "get_database", return_value=db),
        patch("vdj_manager.analysis.track_filter.DEFAULT_PATH_MAPPINGS", {"D:/": f"{tmp_path}/"}),
        patch("vdj_manager.analysis.analysis_cache.DEFAULT_ANALYSIS_CACHE_PATH", cache_path),
        patch(
            "vdj_manager.analysis.mik_data.read_mik_tags", side_effect=lambda p: tags.get(p, {})
        ) as reader,
        patch("vdj_manager.analysis.mik_data.load_collections", return_value=collection),
    ):
        yield db, tmp_path, cache_path, reader


def test_caches_tag_reads_merges_collection_never_writes_db(setup):
    db, tmp_path, cache_path, _ = setup
    result = CliRunner().invoke(cli_module.cli, ["analyze", "mik"])
    assert result.exit_code == 0, result.output
    assert "MIK data for 2 of 3 tracks" in result.output
    assert "1 match eligible tracks" in result.output
    cache = AnalysisCache(db_path=Path(cache_path))
    assert cache.get(f"{tmp_path}/Main/c.mp3", MIK_TAGS_ANALYSIS_TYPE) == "{}"
    db.save.assert_not_called()
    db.update_song_tags.assert_not_called()


def test_rerun_uses_cache_and_force_rereads(setup):
    _, _, _, reader = setup
    CliRunner().invoke(cli_module.cli, ["analyze", "mik"])
    assert reader.call_count == 3
    again = CliRunner().invoke(cli_module.cli, ["analyze", "mik"])
    assert "for 0 tracks (3 cached)" in again.output
    assert reader.call_count == 3
    CliRunner().invoke(cli_module.cli, ["analyze", "mik", "--force"])
    assert reader.call_count == 6


def test_cache_is_asked_once_not_once_per_track(setup):
    """The check ran inside the loop: 15,000 tracks meant 15,000 full cache
    queries, each stat-ing every file (2026-12-15: 14 minutes, not finished)."""
    with patch.object(AnalysisCache, "get_batch", autospec=True, return_value={}) as get_batch:
        result = CliRunner().invoke(cli_module.cli, ["analyze", "mik"])
    assert result.exit_code == 0, result.output
    tag_queries = [c for c in get_batch.call_args_list if c.args[2] == MIK_TAGS_ANALYSIS_TYPE]
    assert len(tag_queries) <= 2  # which to read, then the records to report
