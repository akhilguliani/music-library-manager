"""CLI tests for `vdj-manager analyze metadata`."""

import json
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from vdj_manager import cli as cli_module
from vdj_manager.core.models import Infos, Song
from vdj_manager.metadata.resolver import MetadataClients


@pytest.fixture
def library(tmp_path):
    for folder in ("Main", "NewMusic"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "a.mp3").write_bytes(b"x")
    songs = [
        Song(FilePath="D:/Main/a.mp3", infos=Infos(SongLength=200)),
        Song(FilePath="D:/NewMusic/a.mp3", infos=Infos(SongLength=200)),
        Song(FilePath="D:/Samples/kick.wav", infos=Infos(SongLength=200)),
    ]
    db = MagicMock()
    db.songs = {s.file_path: s for s in songs}
    db_file = tmp_path / "database.xml"
    db_file.write_text("<VirtualDJ_Database/>")
    clients = MetadataClients(
        musicbrainz=None, deezer=MagicMock(), reccobeats=MagicMock(), acoustid=None, lastfm=None
    )
    with (
        patch.object(cli_module, "MYNVME_VDJ_DB", db_file),
        patch.object(cli_module, "get_database", return_value=db),
        patch("vdj_manager.analysis.track_filter.DEFAULT_PATH_MAPPINGS", {"D:/": f"{tmp_path}/"}),
        patch.object(MetadataClients, "from_config", return_value=clients),
        patch("vdj_manager.analysis.analysis_cache.DEFAULT_ANALYSIS_CACHE_PATH", tmp_path / "c.db"),
    ):
        yield tmp_path, db


def test_dry_run_lists_sources_and_missing_keys(library):
    result = CliRunner().invoke(cli_module.cli, ["analyze", "metadata", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "Sources: deezer, reccobeats" in result.output
    assert "acoustid skipped: no API key" in result.output
    assert "Eligible: 2 tracks" in result.output
    assert "Dry run" in result.output


def test_run_summarises_and_reports(library, tmp_path):
    _, db = library

    def fake_resolve(song, local, cache, clients, force=False, skip=frozenset()):
        if "Main" in local:
            return {
                "identity": {"method": "file_isrc", "isrc": "USAAA2400001"},
                "sources": {"reccobeats": {"status": "ok"}},
            }
        raise RuntimeError("boom")

    report = tmp_path / "meta.json"
    with patch("vdj_manager.metadata.resolver.resolve_and_cache", side_effect=fake_resolve):
        result = CliRunner().invoke(
            cli_module.cli, ["analyze", "metadata", "--workers", "1", "--report", str(report)]
        )
    assert result.exit_code == 0, result.output
    assert "file_isrc" in result.output and "error" in result.output
    assert "reccobeats:ok" in result.output
    rows = {r["db_path"]: r for r in json.loads(report.read_text())["results"]}
    assert rows["D:/Main/a.mp3"]["identity"]["method"] == "file_isrc"
    assert rows["D:/NewMusic/a.mp3"]["identity"]["method"] == "error"
    db.save.assert_not_called()


def test_failed_lookup_is_logged_and_stays_an_error_in_the_report(library, tmp_path, caplog):
    """The error text was discarded and the report showed the older cached entry."""
    from vdj_manager.analysis.analysis_cache import AnalysisCache
    from vdj_manager.metadata.resolver import METADATA_ANALYSIS_TYPE

    root, _ = library
    local = str(root / "NewMusic" / "a.mp3")
    old = {"identity": {"method": "none"}, "sources": {"lastfm": {"status": "ok"}}}
    AnalysisCache(db_path=tmp_path / "c.db").put(local, METADATA_ANALYSIS_TYPE, json.dumps(old))

    def fake_resolve(song, local, cache, clients, force=False, skip=frozenset()):
        if "Main" in local:
            return {"identity": {"method": "file_isrc"}, "sources": {}}
        raise RuntimeError("boom")

    report = tmp_path / "meta.json"
    with (
        patch("vdj_manager.metadata.resolver.resolve_and_cache", side_effect=fake_resolve),
        caplog.at_level("WARNING", logger="vdj_manager.cli"),
    ):
        result = CliRunner().invoke(
            cli_module.cli, ["analyze", "metadata", "--workers", "1", "--report", str(report)]
        )
    assert result.exit_code == 0, result.output
    assert "1 lookups failed" in result.output and "RuntimeError: boom" in result.output
    assert any("metadata lookup failed" in r.message for r in caplog.records)
    rows = {r["db_path"]: r for r in json.loads(report.read_text())["results"]}
    failed = rows["D:/NewMusic/a.mp3"]
    assert failed["identity"] == {"method": "error", "error": "RuntimeError: boom"}
    assert failed["cached_identity"] == {"method": "none"}
    assert failed["sources"] == old["sources"]
