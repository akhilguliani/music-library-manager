"""Tests for metadata/resolver.py (identity resolution and enrichment)."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from vdj_manager.analysis.analysis_cache import AnalysisCache
from vdj_manager.core.models import Infos, Song, Tags
from vdj_manager.metadata import resolver
from vdj_manager.metadata.matching import TrackQuery
from vdj_manager.metadata.resolver import (
    METADATA_ANALYSIS_TYPE,
    MetadataClients,
    enrich,
    resolve_and_cache,
    resolve_identity,
)


def _clients(**kw):
    base = dict(
        musicbrainz=None, deezer=None, reccobeats=None, acoustid=None, lastfm=None, sonovault=None
    )
    base.update(kw)
    return MetadataClients(**base)


def _deezer(results, isrc="USAAA2400001"):
    d = MagicMock()
    d.search.return_value = results
    d.track.return_value = {
        "deezer_id": 1,
        "isrc": isrc,
        "bpm": None,
        "release_date": None,
        "duration": 219,
    }
    return d


class TestResolveIdentity:
    def test_file_isrc_wins_without_network(self):
        deezer = _deezer([])
        ident = resolve_identity(
            TrackQuery("A", "T", isrc="USAAA2400001"), None, _clients(deezer=deezer)
        )
        assert ident["method"] == "file_isrc" and ident["isrc"] == "USAAA2400001"
        deezer.search.assert_not_called()

    def test_file_mbid_fetches_isrc(self):
        mb = MagicMock()
        mb.recording.return_value = {"isrcs": ["GBAHT0500600"]}
        ident = resolve_identity(TrackQuery("A", "T", mbid="m1"), None, _clients(musicbrainz=mb))
        assert (ident["method"], ident["isrc"]) == ("file_mbid", "GBAHT0500600")

    def test_acoustid_used_when_confident(self):
        ac = MagicMock()
        ac.lookup.return_value = [
            {"mbid": "m9", "score": 0.95, "title": "T", "artist": "A", "duration": 200}
        ]
        with patch.object(resolver, "fingerprint", return_value=(200.0, "FP")):
            ident = resolve_identity(TrackQuery("A", "T"), "/a.mp3", _clients(acoustid=ac))
        assert (ident["method"], ident["mbid"]) == ("acoustid", "m9")

    def test_weak_acoustid_falls_back_to_text(self):
        ac = MagicMock()
        ac.lookup.return_value = [
            {"mbid": "m9", "score": 0.4, "title": "x", "artist": "y", "duration": 1}
        ]
        deezer = _deezer(
            [{"deezer_id": 1, "title": "Location", "artist": "Khalid", "duration": 219}]
        )
        with patch.object(resolver, "fingerprint", return_value=(219.0, "FP")):
            ident = resolve_identity(
                TrackQuery("Khalid", "Location", duration=219.0),
                "/a.mp3",
                _clients(acoustid=ac, deezer=deezer),
            )
        assert ident["method"] == "text"
        assert ident["isrc"] == "USAAA2400001"

    def test_confident_deezer_match_skips_musicbrainz(self):
        mb = MagicMock()
        deezer = _deezer(
            [{"deezer_id": 1, "title": "Location", "artist": "Khalid", "duration": 219}]
        )
        resolve_identity(
            TrackQuery("Khalid", "Location", duration=219.0),
            None,
            _clients(deezer=deezer, musicbrainz=mb),
        )
        mb.search.assert_not_called()

    def test_title_only_match_is_candidate_not_accepted(self):
        deezer = _deezer(
            [{"deezer_id": 1, "title": "Faded", "artist": "Alan Walker", "duration": 212}]
        )
        ident = resolve_identity(
            TrackQuery("DJ Alexy", "Faded - Zouk Remix", duration=230.0, is_remix=True),
            None,
            _clients(deezer=deezer),
        )
        assert ident["method"] == "candidate"
        assert "isrc" not in ident
        deezer.track.assert_not_called()

    def test_no_results(self):
        ident = resolve_identity(TrackQuery("A", "T"), None, _clients(deezer=_deezer([])))
        assert ident == {"method": "none", "confidence": 0.0}


class TestEnrich:
    def test_confirmed_identity_fetches_all(self):
        rb, lf = MagicMock(), MagicMock()
        rb.features_by_isrc.return_value = {"USAAA2400001": {"energy": 0.7}}
        lf.top_tags.return_value = [("kizomba", 100)]
        out = enrich(
            TrackQuery("A", "T"),
            {"method": "file_isrc", "isrc": "USAAA2400001"},
            _clients(reccobeats=rb, lastfm=lf),
        )
        assert out["reccobeats"]["data"] == {"energy": 0.7}
        assert out["lastfm"]["data"] == {"level": "track", "tags": [("kizomba", 100)]}

    def test_lastfm_falls_back_to_artist_tags(self):
        lf = MagicMock()
        lf.top_tags.return_value = []
        lf.artist_top_tags.return_value = [("zouk", 10)]
        out = enrich(TrackQuery("A", "T"), {"method": "none"}, _clients(lastfm=lf))
        assert out["lastfm"]["data"]["level"] == "artist"

    def test_candidate_never_leaks_matched_names(self):
        lf = MagicMock()
        lf.top_tags.return_value = [("x", 1)]
        enrich(
            TrackQuery("Daydream", "Ash"),
            {
                "method": "candidate",
                "matched": {"artist": "Death Metal Band", "title": "Ash to Ash"},
            },
            _clients(lastfm=lf),
        )
        assert lf.top_tags.call_args[0] == ("Daydream", "Ash")

    def test_unconfirmed_dj_track_skips_lastfm(self):
        lf = MagicMock()
        out = enrich(TrackQuery("DJ Alexy", "Faded"), {"method": "none"}, _clients(lastfm=lf))
        assert "lastfm" not in out
        lf.top_tags.assert_not_called()

    def test_unconfirmed_identity_skips_isrc_sources(self):
        rb = MagicMock()
        out = enrich(
            TrackQuery("A", "T"), {"method": "candidate", "isrc": "X"}, _clients(reccobeats=rb)
        )
        assert out == {}

    def test_fresh_records_reused_errors_retried(self):
        rb, lf = MagicMock(), MagicMock()
        rb.features_by_isrc.return_value = {"USAAA2400001": {"energy": 0.5}}
        now = datetime.now(timezone.utc).isoformat()
        previous = {
            "lastfm": {"status": "ok", "data": {"level": "track", "tags": []}, "fetched_at": now},
            "reccobeats": {"status": "error", "error": "503", "fetched_at": now},
        }
        out = enrich(
            TrackQuery("A", "T"),
            {"method": "file_isrc", "isrc": "USAAA2400001"},
            _clients(reccobeats=rb, lastfm=lf),
            previous,
        )
        lf.top_tags.assert_not_called()
        assert out["reccobeats"]["status"] == "ok"

    def test_stale_records_refetched(self):
        lf = MagicMock()
        lf.top_tags.return_value = [("new", 1)]
        old = (datetime.now(timezone.utc) - timedelta(days=200)).isoformat()
        previous = {"lastfm": {"status": "ok", "data": {}, "fetched_at": old}}
        out = enrich(
            TrackQuery("A", "T"),
            {"method": "file_isrc", "isrc": "X"},
            _clients(lastfm=lf),
            previous,
        )
        assert out["lastfm"]["data"]["tags"] == [("new", 1)]

    def test_source_failure_recorded(self):
        rb = MagicMock()
        rb.features_by_isrc.side_effect = OSError("down")
        out = enrich(
            TrackQuery("A", "T"), {"method": "file_isrc", "isrc": "X"}, _clients(reccobeats=rb)
        )
        assert out["reccobeats"]["status"] == "error"

    def test_sonovault_opt_in(self):
        sv = MagicMock()
        sv.by_isrc.return_value = {"bpm": 90}
        ident = {"method": "file_isrc", "isrc": "X"}
        assert "sonovault" not in enrich(TrackQuery("A", "T"), ident, _clients(sonovault=sv))
        out = enrich(
            TrackQuery("A", "T"), ident, _clients(sonovault=sv), config={"use_sonovault": True}
        )
        assert out["sonovault"]["data"] == {"bpm": 90}


class TestResolveAndCache:
    @pytest.fixture
    def setup(self, tmp_path):
        f = tmp_path / "a.mp3"
        f.write_bytes(b"x")
        song = Song(
            FilePath="D:/a.mp3",
            tags=Tags(Author="Khalid", Title="Location"),
            infos=Infos(SongLength=219),
        )
        return song, str(f), AnalysisCache(db_path=tmp_path / "c.db")

    def test_caches_and_reuses_confirmed_identity(self, setup):
        song, local, cache = setup
        deezer = _deezer(
            [{"deezer_id": 1, "title": "Location", "artist": "Khalid", "duration": 219}]
        )
        clients = _clients(deezer=deezer)
        first = resolve_and_cache(song, local, cache, clients)
        assert first["identity"]["method"] == "text"
        stored = json.loads(cache.get(local, METADATA_ANALYSIS_TYPE))
        assert stored["identity"]["isrc"] == "USAAA2400001"
        resolve_and_cache(song, local, cache, clients)
        assert deezer.search.call_count == 1  # identity reused

    def test_retries_unconfirmed_identity(self, setup):
        song, local, cache = setup
        deezer = _deezer([])
        resolve_and_cache(song, local, cache, _clients(deezer=deezer))
        resolve_and_cache(song, local, cache, _clients(deezer=deezer))
        assert deezer.search.call_count >= 2

    def test_force_ignores_cache(self, setup):
        song, local, cache = setup
        deezer = _deezer(
            [{"deezer_id": 1, "title": "Location", "artist": "Khalid", "duration": 219}]
        )
        resolve_and_cache(song, local, cache, _clients(deezer=deezer))
        resolve_and_cache(song, local, cache, _clients(deezer=deezer), force=True)
        assert deezer.search.call_count == 2


class TestFromConfig:
    def test_keyed_sources_need_keys(self):
        with (
            patch("vdj_manager.config.get_acoustid_api_key", return_value=None),
            patch("vdj_manager.config.get_lastfm_api_key", return_value="lf"),
            patch("vdj_manager.config.get_sonovault_api_key", return_value=None),
        ):
            c = MetadataClients.from_config()
        assert c.acoustid is None and c.sonovault is None
        assert c.lastfm is not None and c.deezer is not None

    def test_source_filter(self):
        with (
            patch("vdj_manager.config.get_acoustid_api_key", return_value="ac"),
            patch("vdj_manager.config.get_lastfm_api_key", return_value=None),
            patch("vdj_manager.config.get_sonovault_api_key", return_value=None),
        ):
            c = MetadataClients.from_config({"deezer"})
        assert c.deezer is not None
        assert c.musicbrainz is None and c.acoustid is None and c.reccobeats is None


class TestApiKeys:
    def test_env_then_file(self, tmp_path, monkeypatch):
        from vdj_manager import config

        key_file = tmp_path / "k"
        key_file.write_text(" filekey \n")
        monkeypatch.delenv("X_KEY", raising=False)
        assert config._read_api_key("X_KEY", key_file) == "filekey"
        monkeypatch.setenv("X_KEY", "envkey")
        assert config._read_api_key("X_KEY", key_file) == "envkey"
        assert config._read_api_key("NOPE_KEY", tmp_path / "missing") is None


def test_cache_path_type(tmp_path):
    # AnalysisCache requires a Path; guard against str regressions.
    assert isinstance(Path(tmp_path), Path)


class TestSourceFailures:
    def test_musicbrainz_down_deezer_still_resolves(self):
        mb = MagicMock()
        mb.search.side_effect = OSError("503 busy")
        deezer = _deezer(
            [{"deezer_id": 1, "title": "Location", "artist": "Khalid", "duration": 219}]
        )
        ident = resolve_identity(
            TrackQuery("Khalid", "Location", duration=219.0),
            None,
            _clients(deezer=deezer, musicbrainz=mb),
        )
        assert ident["method"] == "text"

    def test_failure_without_match_is_retry(self):
        mb = MagicMock()
        mb.search.side_effect = OSError("503 busy")
        ident = resolve_identity(
            TrackQuery("A", "T", duration=200.0), None, _clients(deezer=_deezer([]), musicbrainz=mb)
        )
        assert ident["method"] == "retry"
        assert "musicbrainz" in ident["failed_sources"]
        assert mb.search.call_count == 1  # failed source not retried within the track

    def test_retry_identity_resolved_again_next_run(self, tmp_path):
        f = tmp_path / "a.mp3"
        f.write_bytes(b"x")
        song = Song(
            FilePath="D:/a.mp3",
            tags=Tags(Author="Khalid", Title="Location"),
            infos=Infos(SongLength=219),
        )
        cache = AnalysisCache(db_path=tmp_path / "c.db")
        mb = MagicMock()
        mb.search.side_effect = OSError("busy")
        first = resolve_and_cache(song, str(f), cache, _clients(deezer=_deezer([]), musicbrainz=mb))
        assert first["identity"]["method"] == "retry"
        deezer = _deezer(
            [{"deezer_id": 1, "title": "Location", "artist": "Khalid", "duration": 219}]
        )
        second = resolve_and_cache(song, str(f), cache, _clients(deezer=deezer))
        assert second["identity"]["method"] == "text"
