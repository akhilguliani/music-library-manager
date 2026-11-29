"""Clients for open music metadata services.

Every client returns plain dicts and never raises on "not found" (it returns
``None`` / ``[]``); network failures surface as exceptions so the caller can
record the source as failed and retry it on a later run.

=================  ======================================  =================
Source             Used for                                Access
=================  ======================================  =================
AcoustID           audio fingerprint -> MusicBrainz IDs    free API key
MusicBrainz        recording search, ISRCs, genres, tags   free, 1 req/s
ReccoBeats         Spotify-style audio features by ISRC    free, no key
Deezer             search, ISRC, release date              free, no key
Last.fm            listener tags (genre / mood / dance)    free API key
Sonovault          ISRC/text lookup, genre, BPM, key       API key, quota
=================  ======================================  =================
"""

from __future__ import annotations

import json
import logging
import shutil
import statistics
import subprocess
from typing import Any

from .http import HttpError, JsonClient

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# AcoustID (fingerprint identity)
# ---------------------------------------------------------------------------


def fingerprint(local_path: str, fpcalc: str | None = None) -> tuple[float, str] | None:
    """Return ``(duration, chromaprint)`` for a file via ``fpcalc``, or None."""
    exe = fpcalc or shutil.which("fpcalc")
    if not exe:
        return None
    try:
        out = subprocess.run(
            [exe, "-json", local_path], capture_output=True, text=True, timeout=120, check=True
        ).stdout
        data = json.loads(out)
        return float(data["duration"]), str(data["fingerprint"])
    except (subprocess.SubprocessError, ValueError, KeyError, OSError) as e:
        logger.debug("fpcalc failed for %s: %s", local_path, e)
        return None


class AcoustIDClient:
    def __init__(self, api_key: str, client: JsonClient | None = None) -> None:
        self.api_key = api_key
        self.http = client or JsonClient("https://api.acoustid.org/v2", rate=3.0)

    def lookup(self, duration: float, fp: str) -> list[dict[str, Any]]:
        """Return ``[{"mbid", "score", "title", "artist", "duration"}]`` best first."""
        data = self.http.post_form(
            "/lookup",
            {
                "client": self.api_key,
                "duration": int(round(duration)),
                "fingerprint": fp,
                "meta": "recordings",
            },
        )
        out = []
        for res in (data or {}).get("results", []):
            for rec in res.get("recordings", []) or []:
                artists = ", ".join(a.get("name", "") for a in rec.get("artists", []) or [])
                out.append(
                    {
                        "mbid": rec.get("id"),
                        "score": float(res.get("score", 0.0)),
                        "title": rec.get("title", ""),
                        "artist": artists,
                        "duration": rec.get("duration"),
                    }
                )
        return sorted(out, key=lambda r: r["score"], reverse=True)


# ---------------------------------------------------------------------------
# MusicBrainz
# ---------------------------------------------------------------------------


class MusicBrainzClient:
    def __init__(self, client: JsonClient | None = None) -> None:
        self.http = client or JsonClient("https://musicbrainz.org/ws/2", rate=1.0)

    def search(self, artist: str, title: str, limit: int = 5) -> list[dict[str, Any]]:
        """Fuzzy recording search; returns candidates with duration in seconds."""

        def esc(s: str) -> str:
            return s.replace('"', " ")

        query = f'recording:"{esc(title)}"' + (f' AND artist:"{esc(artist)}"' if artist else "")
        data = self.http.get("/recording", {"query": query, "fmt": "json", "limit": limit})
        return [_mb_recording(r) for r in (data or {}).get("recordings", [])]

    def recording(self, mbid: str) -> dict[str, Any] | None:
        try:
            data = self.http.get(
                f"/recording/{mbid}", {"fmt": "json", "inc": "isrcs+genres+tags+artist-credits"}
            )
        except HttpError as e:
            if e.status == 404:
                return None
            raise
        return _mb_recording(data) if data else None

    def by_isrc(self, isrc: str) -> list[dict[str, Any]]:
        try:
            data = self.http.get(f"/isrc/{isrc}", {"fmt": "json", "inc": "artist-credits"})
        except HttpError as e:
            if e.status == 404:
                return []
            raise
        return [_mb_recording(r) for r in (data or {}).get("recordings", [])]


def _mb_recording(r: dict[str, Any]) -> dict[str, Any]:
    credit = r.get("artist-credit") or []
    artist = "".join(f"{c.get('name', '')}{c.get('joinphrase', '')}" for c in credit)
    length = r.get("length")
    return {
        "mbid": r.get("id"),
        "title": r.get("title", ""),
        "artist": artist,
        "duration": length / 1000 if length else None,
        "search_score": r.get("score"),
        "isrcs": r.get("isrcs", []),
        "genres": [g["name"] for g in r.get("genres", []) or []],
        "tags": [
            t["name"] for t in sorted(r.get("tags", []) or [], key=lambda t: -t.get("count", 0))
        ],
    }


# ---------------------------------------------------------------------------
# ReccoBeats (audio features by ISRC)
# ---------------------------------------------------------------------------

RECCOBEATS_FEATURES = (
    "acousticness",
    "danceability",
    "energy",
    "instrumentalness",
    "liveness",
    "loudness",
    "speechiness",
    "tempo",
    "valence",
)


class ReccoBeatsClient:
    def __init__(self, client: JsonClient | None = None) -> None:
        self.http = client or JsonClient("https://api.reccobeats.com/v1", rate=2.0)

    def features_by_isrc(self, isrcs: list[str]) -> dict[str, dict[str, Any]]:
        """Return ``{isrc: features}`` for up to 40 ISRCs.

        One ISRC can map to many catalog entries (re-releases); numeric
        features are aggregated by median and ``versions`` records how many.
        """
        if not isrcs:
            return {}
        data = self.http.get("/audio-features", {"ids": ",".join(isrcs[:40])})
        rows: dict[str, list[dict]] = {}
        for item in (data or {}).get("content", []):
            if item.get("isrc"):
                rows.setdefault(item["isrc"].upper(), []).append(item)
        out = {}
        for isrc, items in rows.items():
            agg: dict[str, Any] = {
                f: round(statistics.median(i[f] for i in items if i.get(f) is not None), 4)
                for f in RECCOBEATS_FEATURES
                if any(i.get(f) is not None for i in items)
            }
            modes = [i["mode"] for i in items if i.get("mode") is not None]
            keys = [i["key"] for i in items if i.get("key") is not None]
            agg["mode"] = statistics.mode(modes) if modes else None
            agg["key"] = statistics.mode(keys) if keys else None
            agg["versions"] = len(items)
            out[isrc] = agg
        return out


# ---------------------------------------------------------------------------
# Deezer
# ---------------------------------------------------------------------------


class DeezerClient:
    def __init__(self, client: JsonClient | None = None) -> None:
        # Deezer allows 50 requests / 5 s per IP.
        self.http = client or JsonClient("https://api.deezer.com", rate=8.0)

    def search(self, artist: str, title: str, limit: int = 5) -> list[dict[str, Any]]:
        q = f'track:"{title}"' + (f' artist:"{artist}"' if artist else "")
        data = self.http.get("/search", {"q": q, "limit": limit})
        if isinstance(data, dict) and data.get("error"):
            raise HttpError(429 if "Quota" in str(data["error"]) else 400, str(data["error"]))
        return [
            {
                "deezer_id": t.get("id"),
                "title": t.get("title", ""),
                "artist": (t.get("artist") or {}).get("name", ""),
                "duration": t.get("duration"),
            }
            for t in (data or {}).get("data", [])
        ]

    def track(self, deezer_id: int) -> dict[str, Any] | None:
        data = self.http.get(f"/track/{deezer_id}")
        if not data or (isinstance(data, dict) and data.get("error")):
            return None
        return {
            "deezer_id": data.get("id"),
            "isrc": (data.get("isrc") or "").upper() or None,
            "bpm": data.get("bpm") or None,  # often 0 -> None
            "release_date": data.get("release_date"),
            "duration": data.get("duration"),
        }


# ---------------------------------------------------------------------------
# Last.fm (listener tags)
# ---------------------------------------------------------------------------


class LastFmTagsClient:
    def __init__(self, api_key: str, client: JsonClient | None = None) -> None:
        self.api_key = api_key
        self.http = client or JsonClient("https://ws.audioscrobbler.com/2.0", rate=4.0)

    def top_tags(self, artist: str, title: str, limit: int = 15) -> list[tuple[str, int]]:
        data = self.http.get(
            "/",
            {
                "method": "track.gettoptags",
                "artist": artist,
                "track": title,
                "autocorrect": 1,
                "api_key": self.api_key,
                "format": "json",
            },
        )
        return _lastfm_tags(data, limit)

    def artist_top_tags(self, artist: str, limit: int = 10) -> list[tuple[str, int]]:
        data = self.http.get(
            "/",
            {
                "method": "artist.gettoptags",
                "artist": artist,
                "autocorrect": 1,
                "api_key": self.api_key,
                "format": "json",
            },
        )
        return _lastfm_tags(data, limit)


def _lastfm_tags(data: Any, limit: int) -> list[tuple[str, int]]:
    if not isinstance(data, dict) or data.get("error"):
        return []
    tags = (data.get("toptags") or {}).get("tag", []) or []
    return [(t["name"].lower(), int(t.get("count", 0))) for t in tags[:limit] if t.get("name")]


# ---------------------------------------------------------------------------
# Sonovault (fallback; free tier is 1,000 requests / month)
# ---------------------------------------------------------------------------


class SonovaultClient:
    def __init__(self, api_key: str, client: JsonClient | None = None) -> None:
        self.http = client or JsonClient(
            "https://api.sonovault.now/v1", rate=0.3, headers={"x-api-key": api_key}
        )

    def by_isrc(self, isrc: str) -> dict[str, Any] | None:
        try:
            return _sonovault_track(self.http.get(f"/tracks/isrc/{isrc}"))
        except HttpError as e:
            if e.status == 404:
                return None
            raise

    def search(self, artist: str, title: str) -> list[dict[str, Any]]:
        data = self.http.get("/tracks/search", {"artist": artist, "title": title})
        items = data.get("data", data.get("results", [])) if isinstance(data, dict) else data
        return [t for t in (_sonovault_track(i) for i in items or []) if t]


def _sonovault_track(t: Any) -> dict[str, Any] | None:
    if not isinstance(t, dict):
        return None
    artists = t.get("artists") or []
    return {
        "sonovault_id": t.get("id"),
        "title": t.get("title", ""),
        "artist": ", ".join(a.get("name", "") if isinstance(a, dict) else str(a) for a in artists),
        "duration": t.get("duration"),
        "isrc": t.get("isrc"),
        "bpm": t.get("bpm"),
        "key": t.get("key_alphanumeric") or t.get("key_musical"),
        "genre": t.get("genre") or [],
        "subgenre": t.get("subgenre") or [],
    }
