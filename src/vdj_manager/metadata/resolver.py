"""Resolve a track's identity and enrich it from open metadata services.

Identity is established in order of trust:

1. ISRC embedded in the file's tags (``file_isrc``)
2. MusicBrainz recording ID embedded in the file (``file_mbid``)
3. AcoustID audio fingerprint (``acoustid``; needs ``fpcalc`` + API key)
4. Fuzzy text search on Deezer and MusicBrainz, accepted only when artist,
   title *and* duration agree (``text``)

Weaker text matches are kept as ``candidate`` for review but are never used
for enrichment. Results are cached per track in :class:`AnalysisCache` under
``analysis_type = "metadata:v1"``, with a timestamp per source so later runs
only fetch what is missing, failed or stale.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from ..config import METADATA_CONFIG
from .matching import _DJ_ARTIST_RE, TrackQuery, score_candidate
from .sources import (
    AcoustIDClient,
    DeezerClient,
    LastFmTagsClient,
    MusicBrainzClient,
    ReccoBeatsClient,
    SonovaultClient,
    fingerprint,
)

logger = logging.getLogger(__name__)

METADATA_ANALYSIS_TYPE = "metadata:v1"
ENRICHMENT_SOURCES = ("reccobeats", "musicbrainz", "lastfm", "sonovault")


@dataclass
class MetadataClients:
    """Configured service clients; a ``None`` client is simply skipped."""

    musicbrainz: MusicBrainzClient | None = field(default_factory=MusicBrainzClient)
    deezer: DeezerClient | None = field(default_factory=DeezerClient)
    reccobeats: ReccoBeatsClient | None = field(default_factory=ReccoBeatsClient)
    acoustid: AcoustIDClient | None = None
    lastfm: LastFmTagsClient | None = None
    sonovault: SonovaultClient | None = None

    @classmethod
    def from_config(cls, sources: set[str] | None = None) -> MetadataClients:
        """Build clients from stored API keys, limited to ``sources`` if given."""
        from ..config import get_acoustid_api_key, get_lastfm_api_key, get_sonovault_api_key

        def want(name: str) -> bool:
            return sources is None or name in sources

        acoustid_key, lastfm_key = get_acoustid_api_key(), get_lastfm_api_key()
        sonovault_key = get_sonovault_api_key()
        return cls(
            musicbrainz=MusicBrainzClient() if want("musicbrainz") else None,
            deezer=DeezerClient() if want("deezer") else None,
            reccobeats=ReccoBeatsClient() if want("reccobeats") else None,
            acoustid=AcoustIDClient(acoustid_key) if acoustid_key and want("acoustid") else None,
            lastfm=LastFmTagsClient(lastfm_key) if lastfm_key and want("lastfm") else None,
            sonovault=(
                SonovaultClient(sonovault_key) if sonovault_key and want("sonovault") else None
            ),
        )


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _fresh(record: dict | None, refresh_days: float) -> bool:
    """True if a source record succeeded (or found nothing) recently enough."""
    if not record or record.get("status") == "error":
        return False
    try:
        fetched = datetime.fromisoformat(record["fetched_at"])
    except (KeyError, ValueError):
        return False
    return datetime.now(timezone.utc) - fetched < timedelta(days=refresh_days)


def resolve_identity(
    query: TrackQuery,
    local_path: str | None,
    clients: MetadataClients,
    config: dict | None = None,
) -> dict[str, Any]:
    """Return an identity record (see module docstring for ``method`` values)."""
    cfg = {**METADATA_CONFIG, **(config or {})}
    if query.isrc:
        return {"method": "file_isrc", "confidence": 1.0, "isrc": query.isrc, "mbid": query.mbid}
    if query.mbid:
        identity = {"method": "file_mbid", "confidence": 1.0, "isrc": None, "mbid": query.mbid}
        if clients.musicbrainz:
            rec = clients.musicbrainz.recording(query.mbid)
            if rec and rec["isrcs"]:
                identity["isrc"] = rec["isrcs"][0]
        return identity

    if clients.acoustid and local_path:
        fp = fingerprint(local_path)
        if fp:
            matches = clients.acoustid.lookup(*fp)
            if matches and matches[0]["score"] >= cfg["acoustid_min_score"]:
                best = matches[0]
                identity = {
                    "method": "acoustid",
                    "confidence": round(best["score"], 3),
                    "mbid": best["mbid"],
                    "isrc": None,
                    "matched": {k: best[k] for k in ("artist", "title", "duration")},
                }
                if clients.musicbrainz and best["mbid"]:
                    rec = clients.musicbrainz.recording(best["mbid"])
                    if rec and rec["isrcs"]:
                        identity["isrc"] = rec["isrcs"][0]
                return identity

    return _resolve_by_text(query, clients, cfg)


def _resolve_by_text(query: TrackQuery, clients: MetadataClients, cfg: dict) -> dict[str, Any]:
    """Try each search variant until one yields an accepted match.

    A failing source (e.g. MusicBrainz "server busy") is skipped for the
    rest of this track; if nothing is accepted and a source failed, the
    identity is ``retry`` so the next run tries again.
    """
    best_overall: tuple[float, str, dict, bool] | None = None
    failed: dict[str, str] = {}

    def search(name: str, client, v_artist: str, v_title: str) -> list[tuple[float, str, dict]]:
        if client is None or name in failed:
            return []
        try:
            results = client.search(v_artist, v_title)
        except Exception as e:
            logger.warning("%s search failed for %s - %s: %s", name, v_artist, v_title, e)
            failed[name] = str(e)[:200]
            return []
        return [
            (
                score_candidate(
                    query, c["artist"], c["title"], c["duration"], query_artist=v_artist
                ),
                name,
                c,
            )
            for c in results
        ]

    for v_artist, v_title, artist_known in query.search_variants():
        scored = search("deezer", clients.deezer, v_artist, v_title)
        deezer_best = max((x[0] for x in scored), default=0.0)
        # MusicBrainz allows 1 request/s: only ask it when the artist is known
        # and Deezer had no confident answer.
        if artist_known and deezer_best < cfg["text_accept_score"]:
            scored += search("musicbrainz", clients.musicbrainz, v_artist, v_title)
        if not scored:
            continue
        scored.sort(key=lambda x: x[0], reverse=True)
        if best_overall is None or scored[0][0] > best_overall[0]:
            best_overall = (*scored[0], artist_known)
        if scored[0][0] >= cfg["text_accept_score"] and artist_known:
            return _accept_text_match(scored, clients, cfg)

    if best_overall is None:
        result: dict[str, Any] = {"method": "none", "confidence": 0.0}
    else:
        score, source, best, _ = best_overall
        result = {
            "method": "candidate" if score >= cfg["text_review_score"] else "none",
            "confidence": score,
            "source": source,
            "matched": {k: best.get(k) for k in ("artist", "title", "duration")},
        }
    if failed:
        result["method"] = "retry"
        result["failed_sources"] = failed
    return result


def _accept_text_match(
    scored: list[tuple[float, str, dict]], clients: MetadataClients, cfg: dict
) -> dict[str, Any]:
    score, source, best = scored[0]
    identity: dict[str, Any] = {
        "method": "text",
        "confidence": score,
        "source": source,
        "matched": {k: best.get(k) for k in ("artist", "title", "duration")},
        "isrc": None,
        "mbid": None,
    }
    if source == "deezer" and clients.deezer:
        detail = clients.deezer.track(best["deezer_id"])
        identity["isrc"] = detail["isrc"] if detail else None
        identity["deezer"] = detail
    else:
        identity["mbid"] = best["mbid"]
        identity["isrc"] = (best.get("isrcs") or [None])[0]
    # Pick up a MusicBrainz ID from the other source if it also matched.
    mb = next(
        (c for s, src, c in scored if src == "musicbrainz" and s >= cfg["text_accept_score"]), None
    )
    if mb and not identity.get("mbid"):
        identity["mbid"] = mb["mbid"]
    return identity


CONFIRMED_METHODS = ("file_isrc", "file_mbid", "acoustid", "text")


def _identity_names(query: TrackQuery, identity: dict) -> tuple[str, str]:
    """Names to use for name-based lookups (Last.fm).

    Matched names are used only for confirmed identities; unconfirmed
    candidates fall back to the track's own tags so a wrong candidate never
    leaks its metadata into the track.
    """
    confirmed = identity.get("method") in CONFIRMED_METHODS
    m = (identity.get("matched") or {}) if confirmed else {}
    return (m.get("artist") or query.search_artist, m.get("title") or query.search_title)


def enrich(
    query: TrackQuery,
    identity: dict[str, Any],
    clients: MetadataClients,
    previous: dict[str, dict] | None = None,
    config: dict | None = None,
) -> dict[str, dict]:
    """Fetch enrichment per source, reusing fresh records from ``previous``."""
    cfg = {**METADATA_CONFIG, **(config or {})}
    previous = previous or {}
    out: dict[str, dict] = {}
    confirmed = identity.get("method") in CONFIRMED_METHODS
    artist, title = _identity_names(query, identity)

    def run(name: str, fn) -> None:
        if _fresh(previous.get(name), cfg["refresh_days"]):
            out[name] = previous[name]
            return
        try:
            data = fn()
            out[name] = {"status": "ok" if data else "none", "data": data, "fetched_at": _now()}
        except Exception as e:
            logger.warning("%s lookup failed for %s - %s: %s", name, artist, title, e)
            out[name] = {"status": "error", "error": str(e), "fetched_at": _now()}

    isrc, mbid = identity.get("isrc"), identity.get("mbid")
    if clients.reccobeats and confirmed and isrc:
        run("reccobeats", lambda: clients.reccobeats.features_by_isrc([isrc]).get(isrc.upper()))
    if clients.musicbrainz and confirmed and mbid:
        run("musicbrainz", lambda: clients.musicbrainz.recording(mbid))
    # A DJ artist with an unconfirmed identity would only fetch the DJ's tags.
    dj_unconfirmed = not confirmed and bool(_DJ_ARTIST_RE.match(query.artist or ""))
    if clients.lastfm and artist and title and not dj_unconfirmed:
        lastfm = clients.lastfm

        def lastfm_tags() -> dict | None:
            # Track tags first; artist tags (weaker evidence) when absent.
            tags = lastfm.top_tags(artist, title)
            if tags:
                return {"level": "track", "tags": tags}
            tags = lastfm.artist_top_tags(artist)
            return {"level": "artist", "tags": tags} if tags else None

        run("lastfm", lastfm_tags)
    if clients.sonovault and confirmed and isrc and cfg["use_sonovault"]:
        run("sonovault", lambda: clients.sonovault.by_isrc(isrc))
    return out


def resolve_and_cache(
    db_song,
    local_path: str,
    cache,
    clients: MetadataClients,
    force: bool = False,
    config: dict | None = None,
) -> dict[str, Any]:
    """Resolve + enrich one track and store the ``metadata:v1`` entry.

    A cached identity is reused unless ``force`` is set or it was not
    confirmed (``candidate`` / ``none`` / ``retry`` are retried, e.g. after
    adding an AcoustID key or when a service was down).
    """
    from .matching import query_from_song

    cached = None
    raw = None if force else cache.get(local_path, METADATA_ANALYSIS_TYPE)
    if raw:
        try:
            cached = json.loads(raw)
        except ValueError:
            cached = None

    query = query_from_song(db_song, local_path)
    identity = (cached or {}).get("identity")
    if not identity or identity.get("method") not in CONFIRMED_METHODS:
        identity = resolve_identity(query, local_path, clients, config)
    sources = enrich(query, identity, clients, (cached or {}).get("sources"), config)
    entry = {
        "query": {
            "artist": query.artist,
            "title": query.title,
            "duration": query.duration,
            "is_remix": query.is_remix,
        },
        "identity": identity,
        "sources": sources,
        "updated_at": _now(),
    }
    cache.put(local_path, METADATA_ANALYSIS_TYPE, json.dumps(entry, separators=(",", ":")))
    return entry
