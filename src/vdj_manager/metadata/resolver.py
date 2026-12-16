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
from .matching import TrackQuery, score_candidate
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
            # Sonovault's free tier is 1,000 requests/month: opt-in only.
            sonovault=(
                SonovaultClient(sonovault_key)
                if sonovault_key and want("sonovault") and METADATA_CONFIG["use_sonovault"]
                else None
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


def _matched(candidate: dict) -> dict[str, Any]:
    return {k: candidate.get(k) for k in ("artist", "title", "duration")}


def _mb_isrc(clients: MetadataClients, mbid: str | None) -> str | None:
    """First ISRC of a MusicBrainz recording (the record is memoised)."""
    if not (clients.musicbrainz and mbid):
        return None
    rec = clients.musicbrainz.recording(mbid)
    return rec["isrcs"][0] if rec and rec["isrcs"] else None


def _retry_later(query: TrackQuery, source: str, error: Exception) -> dict[str, Any]:
    """The match is known but ``source`` failed while fetching its ISRC
    (MusicBrainz "server busy"): resolve the whole track again next run,
    rather than keep an identity without the ISRC that enrichment needs."""
    logger.warning("%s lookup failed for %s - %s: %s", source, query.artist, query.title, error)
    return {"method": "retry", "confidence": 0.0, "failed_sources": {source: str(error)[:200]}}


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
        try:
            isrc = _mb_isrc(clients, query.mbid)
        except Exception as e:
            return _retry_later(query, "musicbrainz", e)
        return {"method": "file_mbid", "confidence": 1.0, "isrc": isrc, "mbid": query.mbid}

    if clients.acoustid and local_path:
        fp = fingerprint(local_path)
        if fp:
            matches = clients.acoustid.lookup(*fp)
            if matches and matches[0]["score"] >= cfg["acoustid_min_score"]:
                best = matches[0]
                try:
                    isrc = _mb_isrc(clients, best["mbid"])
                except Exception as e:
                    return _retry_later(query, "musicbrainz", e)
                return {
                    "method": "acoustid",
                    "confidence": round(best["score"], 3),
                    "mbid": best["mbid"],
                    "isrc": isrc,
                    "matched": _matched(best),
                }

    return _resolve_by_text(query, clients, cfg)


def _resolve_by_text(query: TrackQuery, clients: MetadataClients, cfg: dict) -> dict[str, Any]:
    """Try each search variant until one yields an accepted match.

    A failing source (e.g. MusicBrainz "server busy") is skipped for the
    rest of this track; if nothing is accepted and a source failed, the
    identity is ``retry`` so the next run tries again.
    """
    best_overall: tuple[float, str, dict] | None = None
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
            best_overall = scored[0]
        if scored[0][0] >= cfg["text_accept_score"] and artist_known:
            return _accept_text_match(scored, clients, cfg)

    if best_overall is None:
        result: dict[str, Any] = {"method": "none", "confidence": 0.0}
    else:
        score, source, best = best_overall
        result = {
            "method": "candidate" if score >= cfg["text_review_score"] else "none",
            "confidence": score,
            "source": source,
            "matched": _matched(best),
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
        "matched": _matched(best),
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


def _lastfm_tags(client: LastFmTagsClient, artist: str, title: str) -> dict | None:
    """Track tags first; artist tags (weaker evidence) when the track has none."""
    tags = client.top_tags(artist, title)
    if tags:
        return {"level": "track", "tags": tags}
    tags = client.artist_top_tags(artist)
    return {"level": "artist", "tags": tags} if tags else None


def enrich(
    query: TrackQuery,
    identity: dict[str, Any],
    clients: MetadataClients,
    previous: dict[str, dict] | None = None,
    config: dict | None = None,
    skip: frozenset[str] = frozenset(),
) -> dict[str, dict]:
    """Fetch enrichment per source, reusing fresh records from ``previous``.

    ``skip`` names sources handled elsewhere (e.g. ReccoBeats, batched by
    :func:`fill_reccobeats`); their previous records are carried over. So are
    the records of sources that are switched off for this run (no client):
    a run without Last.fm must not drop the Last.fm tags fetched earlier.
    """
    cfg = {**METADATA_CONFIG, **(config or {})}
    previous = previous or {}
    out: dict[str, dict] = {
        name: record
        for name, record in previous.items()
        if name in skip or getattr(clients, name, None) is None
    }
    confirmed = identity.get("method") in CONFIRMED_METHODS
    # Matched names only for confirmed identities, so a wrong candidate never
    # leaks its metadata into the track.
    matched = (identity.get("matched") or {}) if confirmed else {}
    artist = matched.get("artist") or query.search_artist
    title = matched.get("title") or query.search_title

    def run(name: str, fn) -> None:
        if name in skip:
            return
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
    if confirmed and isrc:
        if clients.reccobeats:
            rb = clients.reccobeats
            run("reccobeats", lambda: rb.features_by_isrc([isrc]).get(isrc.upper()))
        if clients.sonovault:
            sv = clients.sonovault
            run("sonovault", lambda: sv.by_isrc(isrc))
    if clients.musicbrainz and confirmed and mbid:
        mb = clients.musicbrainz
        run("musicbrainz", lambda: mb.recording(mbid))
    # A DJ artist with an unconfirmed identity would only fetch the DJ's tags.
    if clients.lastfm and artist and title and (confirmed or not query.is_dj_artist):
        lf = clients.lastfm
        run("lastfm", lambda: _lastfm_tags(lf, artist, title))
    return out


def _applicable_sources(identity: dict, clients: MetadataClients) -> set[str]:
    confirmed = identity.get("method") in CONFIRMED_METHODS
    names = set()
    if confirmed and identity.get("isrc"):
        names |= {n for n in ("reccobeats", "sonovault") if getattr(clients, n)}
    if confirmed and identity.get("mbid") and clients.musicbrainz:
        names.add("musicbrainz")
    if clients.lastfm:
        names.add("lastfm")
    return names


def _up_to_date(entry: dict | None, clients: MetadataClients, refresh_days: float) -> bool:
    """Confirmed identity and every applicable source fresh: nothing to do."""
    if not entry:
        return False
    identity = entry.get("identity") or {}
    if identity.get("method") not in CONFIRMED_METHODS:
        return False
    sources = entry.get("sources") or {}
    return all(_fresh(sources.get(n), refresh_days) for n in _applicable_sources(identity, clients))


def _load_entry(cache, local_path: str) -> dict | None:
    raw = cache.get(local_path, METADATA_ANALYSIS_TYPE)
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def resolve_and_cache(
    db_song,
    local_path: str,
    cache,
    clients: MetadataClients,
    force: bool = False,
    skip: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Resolve + enrich one track and store the ``metadata:v1`` entry.

    A cached identity is reused unless ``force`` is set or it was not
    confirmed (``candidate`` / ``none`` / ``retry`` are retried, e.g. after
    adding an AcoustID key or when a service was down). When the identity is
    confirmed and every source is fresh, the cached entry is returned without
    reading the file's tags or writing the cache.
    """
    from .matching import query_from_song

    cached = None if force else _load_entry(cache, local_path)
    if _up_to_date(cached, clients, METADATA_CONFIG["refresh_days"]):
        return cached  # type: ignore[return-value]

    query = query_from_song(db_song, local_path)
    identity = (cached or {}).get("identity")
    if not identity or identity.get("method") not in CONFIRMED_METHODS:
        identity = resolve_identity(query, local_path, clients)
    sources = enrich(query, identity, clients, (cached or {}).get("sources"), skip=skip)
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


def fill_reccobeats(
    cache, local_paths: list[str], client: ReccoBeatsClient, batch_size: int = 40
) -> int:
    """Fetch ReccoBeats features for cached confirmed identities, 40 ISRCs per call.

    Run after identities are resolved (with ``skip={"reccobeats"}``). Only
    tracks without a fresh ReccoBeats record are requested. Returns the
    number of tracks updated.
    """
    pending: dict[str, list[tuple[str, dict]]] = {}
    for path in local_paths:
        entry = _load_entry(cache, path)
        identity = (entry or {}).get("identity") or {}
        isrc = identity.get("isrc")
        if not entry or identity.get("method") not in CONFIRMED_METHODS or not isrc:
            continue
        if _fresh((entry.get("sources") or {}).get("reccobeats"), METADATA_CONFIG["refresh_days"]):
            continue
        pending.setdefault(isrc.upper(), []).append((path, entry))

    isrcs = list(pending)
    updated = 0
    for i in range(0, len(isrcs), batch_size):
        chunk = isrcs[i : i + batch_size]
        try:
            found = client.features_by_isrc(chunk)
            records = {
                isrc: {
                    "status": "ok" if found.get(isrc) else "none",
                    "data": found.get(isrc),
                    "fetched_at": _now(),
                }
                for isrc in chunk
            }
        except Exception as e:
            logger.warning("ReccoBeats batch failed: %s", e)
            records = {
                isrc: {"status": "error", "error": str(e), "fetched_at": _now()} for isrc in chunk
            }
        for isrc in chunk:
            for path, entry in pending[isrc]:
                entry.setdefault("sources", {})["reccobeats"] = records[isrc]
                cache.put(path, METADATA_ANALYSIS_TYPE, json.dumps(entry, separators=(",", ":")))
                updated += 1
    return updated
