"""Tests for metadata/http.py and metadata/sources.py with faked HTTP."""

import io
import json
import urllib.error
from unittest.mock import MagicMock, patch

import pytest

from vdj_manager.metadata import sources
from vdj_manager.metadata.http import HttpError, JsonClient
from vdj_manager.metadata.sources import (
    AcoustIDClient,
    DeezerClient,
    LastFmTagsClient,
    MusicBrainzClient,
    ReccoBeatsClient,
    SonovaultClient,
    fingerprint,
)


class FakeHttp:
    """Stands in for JsonClient: maps path -> response (or exception)."""

    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def _answer(self, path, params):
        self.calls.append((path, params))
        value = self.responses[path]
        if isinstance(value, Exception):
            raise value
        return value(params) if callable(value) else value

    def get(self, path, params=None):
        return self._answer(path, params)

    def post_form(self, path, data):
        return self._answer(path, data)


def _http_error(code, headers=None):
    return urllib.error.HTTPError("u", code, "x", headers or {}, io.BytesIO(b"busy"))


class TestJsonClient:
    def test_retries_503_honouring_retry_after(self):
        ok = MagicMock()
        ok.__enter__.return_value.read.return_value = b'{"ok": 1}'
        with (
            patch(
                "urllib.request.urlopen", side_effect=[_http_error(503, {"Retry-After": "0"}), ok]
            ),
            patch("vdj_manager.metadata.http.time.sleep") as sleep,
        ):
            assert JsonClient("https://x", rate=1000).get("/a") == {"ok": 1}
        # Backoff honoured Retry-After: 0 (the rate limiter may also sleep).
        assert any(c.args == (0.0,) for c in sleep.call_args_list)

    def test_404_not_retried(self):
        with patch("urllib.request.urlopen", side_effect=_http_error(404)) as urlopen:
            with pytest.raises(HttpError) as exc:
                JsonClient("https://x", rate=1000).get("/a")
        assert exc.value.status == 404
        assert urlopen.call_count == 1

    def test_gives_up_after_max_retries(self):
        with (
            patch("urllib.request.urlopen", side_effect=_http_error(429)),
            patch("vdj_manager.metadata.http.time.sleep"),
        ):
            with pytest.raises(HttpError):
                JsonClient("https://x", rate=1000, max_retries=2).get("/a")

    def test_sends_user_agent_and_headers(self):
        ok = MagicMock()
        ok.__enter__.return_value.read.return_value = b"[]"
        with patch("urllib.request.urlopen", return_value=ok) as urlopen:
            JsonClient("https://x", rate=1000, headers={"x-api-key": "k"}).get("/a", {"q": "a b"})
        req = urlopen.call_args[0][0]
        assert req.full_url == "https://x/a?q=a+b"
        assert req.get_header("X-api-key") == "k"
        assert "VDJManager" in req.get_header("User-agent")


class TestReccoBeats:
    def test_aggregates_versions_by_median(self):
        rows = [
            {
                "isrc": "USIR20400274",
                "energy": 0.9,
                "valence": 0.2,
                "tempo": 148.0,
                "mode": 1,
                "key": 1,
            },
            {
                "isrc": "USIR20400274",
                "energy": 0.8,
                "valence": 0.3,
                "tempo": 148.2,
                "mode": 1,
                "key": 1,
            },
            {
                "isrc": "USIR20400274",
                "energy": 0.7,
                "valence": 0.4,
                "tempo": 148.1,
                "mode": 0,
                "key": 1,
            },
        ]
        http = FakeHttp({"/audio-features": {"content": rows}})
        out = ReccoBeatsClient(http).features_by_isrc(["USIR20400274"])
        f = out["USIR20400274"]
        assert f["energy"] == pytest.approx(0.8)
        assert f["valence"] == pytest.approx(0.3)
        assert f["mode"] == 1 and f["versions"] == 3
        assert http.calls[0][1] == {"ids": "USIR20400274"}

    def test_empty_input(self):
        assert ReccoBeatsClient(FakeHttp({})).features_by_isrc([]) == {}

    def test_caps_at_40_ids(self):
        http = FakeHttp({"/audio-features": {"content": []}})
        ReccoBeatsClient(http).features_by_isrc([f"X{i}" for i in range(50)])
        assert len(http.calls[0][1]["ids"].split(",")) == 40


class TestMusicBrainz:
    REC = {
        "id": "mbid-1",
        "title": "Location",
        "length": 219000,
        "score": 100,
        "isrcs": ["TCACO1662934"],
        "artist-credit": [{"name": "Khalid", "joinphrase": ""}],
        "genres": [{"name": "r&b"}],
        "tags": [{"name": "chill", "count": 1}, {"name": "soul", "count": 5}],
    }

    def test_search_parses_candidates(self):
        http = FakeHttp({"/recording": {"recordings": [self.REC]}})
        c = MusicBrainzClient(http).search("Khalid", 'Loc"ation')[0]
        assert (c["mbid"], c["artist"], c["duration"]) == ("mbid-1", "Khalid", 219.0)
        assert c["tags"] == ["soul", "chill"]
        assert '"' not in http.calls[0][1]["query"].replace('recording:"', "").replace(
            '" AND artist:"', ""
        ).rstrip('"')

    def test_recording_404_is_none(self):
        http = FakeHttp({"/recording/x": HttpError(404)})
        assert MusicBrainzClient(http).recording("x") is None

    def test_recording_other_error_raises(self):
        http = FakeHttp({"/recording/x": HttpError(503)})
        with pytest.raises(HttpError):
            MusicBrainzClient(http).recording("x")


class TestDeezer:
    def test_search_and_track(self):
        http = FakeHttp(
            {
                "/search": {
                    "data": [
                        {
                            "id": 7,
                            "title": "Buga",
                            "artist": {"name": "Kizz Daniel"},
                            "duration": 183,
                        }
                    ]
                },
                "/track/7": {
                    "id": 7,
                    "isrc": "ngabc2200001",
                    "bpm": 0,
                    "release_date": "2022-05-05",
                    "duration": 183,
                },
            }
        )
        client = DeezerClient(http)
        assert client.search("Kizz Daniel", "Buga")[0]["deezer_id"] == 7
        detail = client.track(7)
        assert detail["isrc"] == "NGABC2200001"
        assert detail["bpm"] is None  # Deezer's 0 means unknown

    def test_quota_error_raises_retryable(self):
        http = FakeHttp(
            {"/search": {"error": {"type": "Exception", "message": "Quota limit exceeded"}}}
        )
        with pytest.raises(HttpError) as exc:
            DeezerClient(http).search("a", "b")
        assert exc.value.status == 429


class TestLastFm:
    def test_track_and_artist_tags(self):
        tags = {
            "toptags": {
                "tag": [{"name": "Kizomba", "count": 100}, {"name": "Sensual", "count": 40}]
            }
        }
        http = FakeHttp({"/": tags})
        client = LastFmTagsClient("key", http)
        assert client.top_tags("A", "T") == [("kizomba", 100), ("sensual", 40)]
        assert client.artist_top_tags("A") == [("kizomba", 100), ("sensual", 40)]
        assert http.calls[1][1]["method"] == "artist.gettoptags"

    def test_error_payload_is_empty(self):
        http = FakeHttp({"/": {"error": 6, "message": "Track not found"}})
        assert LastFmTagsClient("key", http).top_tags("A", "T") == []


class TestSonovault:
    def test_isrc_lookup_parses(self):
        http = FakeHttp(
            {
                "/tracks/isrc/X": {
                    "id": "s1",
                    "title": "T",
                    "artists": [{"name": "A"}],
                    "bpm": 92,
                    "key_alphanumeric": "8A",
                    "genre": ["Latin"],
                }
            }
        )
        t = SonovaultClient("k", http).by_isrc("X")
        assert (t["artist"], t["bpm"], t["key"], t["genre"]) == ("A", 92, "8A", ["Latin"])

    def test_isrc_404(self):
        assert (
            SonovaultClient("k", FakeHttp({"/tracks/isrc/X": HttpError(404)})).by_isrc("X") is None
        )


class TestAcoustID:
    def test_lookup_sorted_by_score(self):
        data = {
            "results": [
                {
                    "score": 0.5,
                    "recordings": [{"id": "low", "title": "x", "artists": [{"name": "a"}]}],
                },
                {
                    "score": 0.97,
                    "recordings": [
                        {"id": "high", "title": "y", "artists": [{"name": "b"}], "duration": 200}
                    ],
                },
            ]
        }
        http = FakeHttp({"/lookup": data})
        out = AcoustIDClient("key", http).lookup(200.4, "FP")
        assert [r["mbid"] for r in out] == ["high", "low"]
        assert http.calls[0][1]["duration"] == 200
        assert http.calls[0][1]["client"] == "key"

    def test_fingerprint_parses_fpcalc_json(self):
        done = MagicMock(stdout=json.dumps({"duration": 201.5, "fingerprint": "AQAA"}))
        with patch.object(sources.subprocess, "run", return_value=done) as run:
            assert fingerprint("/a.mp3", fpcalc="/bin/fpcalc") == (201.5, "AQAA")
        assert run.call_args[0][0] == ["/bin/fpcalc", "-json", "/a.mp3"]

    def test_fingerprint_without_fpcalc(self):
        with patch.object(sources.shutil, "which", return_value=None):
            assert fingerprint("/a.mp3") is None

    def test_fingerprint_failure(self):
        with patch.object(
            sources.subprocess, "run", side_effect=sources.subprocess.SubprocessError
        ):
            assert fingerprint("/a.mp3", fpcalc="/bin/fpcalc") is None
