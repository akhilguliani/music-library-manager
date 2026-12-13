"""Compute and cache the shared ``features:v2`` vector per track.

The vector is stored as JSON in :class:`AnalysisCache` under
``analysis_type = "features:v2"``::

    {"features": {...signal features...}, "models": {...} | null}

Energy, mood and element scoring read from this cache so no classifier has to
decode audio again. Cache entries are keyed by the *local* file path (the one
that exists on disk), matching the rest of the analysis cache.

The caller filters out already-cached tracks with :func:`find_uncached` (one
batched query) and submits only the rest to
:func:`analyze_features_single`, a picklable top-level function for
``ProcessPoolExecutor``.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any

from .audio_features import FEATURES_ANALYSIS_TYPE

logger = logging.getLogger(__name__)

# Per-process AnalysisCache (one schema check per worker, not per track).
_PROCESS_CACHES: dict[str, Any] = {}


def _process_cache(cache_db_path: str | None):
    from .analysis_cache import AnalysisCache

    key = cache_db_path or ""
    if key not in _PROCESS_CACHES:
        _PROCESS_CACHES[key] = (
            AnalysisCache(db_path=Path(cache_db_path)) if cache_db_path else AnalysisCache()
        )
    return _PROCESS_CACHES[key]


def _parse(raw: str | None) -> dict[str, Any] | None:
    if raw is None:
        return None
    try:
        entry = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return entry if isinstance(entry, dict) and "features" in entry else None


def _complete(entry: dict[str, Any] | None, with_models: bool) -> bool:
    """Usable by readers: cached, with model outputs when models are wanted."""
    return entry is not None and (bool(entry.get("models")) or not with_models)


def _up_to_date(entry: dict[str, Any] | None, with_models: bool) -> bool:
    """Nothing left to compute: like :func:`_complete`, but entries cached
    before a model head was added count as stale (their signal features are
    reused when recomputing)."""
    if not _complete(entry, with_models):
        return False
    if not with_models:
        return True
    from .model_suite import model_output_keys

    return model_output_keys() <= (entry or {}).get("models", {}).keys()


def load_cached_features(cache, local_path: str) -> dict[str, Any] | None:
    """Return the cached ``{"features", "models"}`` entry, or None."""
    raw = cache.get(local_path, FEATURES_ANALYSIS_TYPE)
    entry = _parse(raw)
    if entry is None and raw is not None:
        logger.warning("Corrupt features cache entry for %s", local_path)
    return entry


def load_cached_batch(
    cache, local_paths: list[str], with_models: bool = True
) -> dict[str, dict[str, Any]]:
    """Complete cached entries for many tracks (one batched query); corrupt
    or incomplete rows are skipped."""
    hits = cache.get_batch(local_paths, FEATURES_ANALYSIS_TYPE)
    out: dict[str, dict[str, Any]] = {}
    for path, raw in hits.items():
        entry = _parse(raw)
        if entry is not None and _complete(entry, with_models):
            out[path] = entry
    return out


def find_uncached(cache, local_paths: list[str], with_models: bool) -> list[str]:
    """Return the paths that still need computing (one batched cache query)."""
    hits = cache.get_batch(local_paths, FEATURES_ANALYSIS_TYPE)
    return [p for p in local_paths if not _up_to_date(_parse(hits.get(p)), with_models)]


def analyze_features_single(
    local_path: str,
    vdj_bpm: float | None = None,
    cache_db_path: str | None = None,
    with_models: bool = True,
    force: bool = False,
) -> dict[str, Any]:
    """Compute (or fetch) the features:v2 entry for one track.

    Audio is decoded once and shared by the signal features and the model
    suite. If only the model outputs are missing from a cached entry, the
    cached signal features are reused. Pass ``with_models=False`` when the
    model suite is unavailable so such entries count as complete.

    Returns:
        ``{"file_path", "status": "cached"|"ok"|"error", "entry", "timing",
        "error"}`` where ``timing`` has decode/features/models seconds.
    """
    from .stderr import suppress_stderr

    result: dict[str, Any] = {"file_path": local_path, "status": "error", "timing": {}}
    cache = _process_cache(cache_db_path)

    cached = None if force else load_cached_features(cache, local_path)
    if _up_to_date(cached, with_models):
        result.update(status="cached", entry=cached)
        return result

    try:
        from .audio_features import AudioFeatureExtractor

        extractor = AudioFeatureExtractor()
        t0 = time.perf_counter()
        with suppress_stderr():  # mpg123 writes decoder warnings to fd 2
            segs, sr, duration, windows = extractor.load_segments(local_path)
        t1 = time.perf_counter()
        features = (cached or {}).get("features") or extractor.extract_feature_vector(
            local_path, vdj_bpm=vdj_bpm, segments=(segs, sr, duration, windows)
        )
        t2 = time.perf_counter()
        models = _run_models(segs, sr) if with_models else None
        t3 = time.perf_counter()

        entry = {"features": features, "models": models}
        cache.put(local_path, FEATURES_ANALYSIS_TYPE, json.dumps(entry, separators=(",", ":")))
        result.update(
            status="ok",
            entry=entry,
            timing={
                "decode": round(t1 - t0, 3),
                "features": round(t2 - t1, 3),
                "models": round(t3 - t2, 3),
            },
        )
    except Exception as e:
        error = str(e) or type(e).__name__  # e.g. audioread's NoBackendError
        logger.warning("Feature extraction failed for %s: %s", local_path, error)
        result["error"] = error
    return result


def _run_models(segs: list, sr: int) -> dict[str, Any] | None:
    """Run the per-process model suite on the decoded windows (16 kHz)."""
    import librosa
    import numpy as np

    from .model_suite import MODEL_SAMPLE_RATE, get_process_suite

    suite = get_process_suite()
    if not suite.is_available:
        return None
    audio = np.concatenate([s for s in segs if len(s)])
    if sr != MODEL_SAMPLE_RATE:
        audio = librosa.resample(audio, orig_sr=sr, target_sr=MODEL_SAMPLE_RATE)
    return suite.predict(audio)
