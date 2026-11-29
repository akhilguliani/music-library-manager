"""Compute and cache the shared ``features:v2`` vector per track.

The vector is stored as JSON in :class:`AnalysisCache` under
``analysis_type = "features:v2"``::

    {"features": {...signal features...}, "models": {...} | null}

Energy, mood and element scoring read from this cache so no classifier has to
decode audio again. Cache entries are keyed by the *local* file path (the one
that exists on disk), matching the rest of the analysis cache.

:func:`analyze_features_single` is a top-level function so it can be pickled
for ``ProcessPoolExecutor``.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from .audio_features import FEATURES_ANALYSIS_TYPE

logger = logging.getLogger(__name__)


def load_cached_features(cache, local_path: str) -> dict[str, Any] | None:
    """Return the cached ``{"features", "models"}`` entry, or None."""
    raw = cache.get(local_path, FEATURES_ANALYSIS_TYPE)
    if raw is None:
        return None
    try:
        entry = json.loads(raw)
    except (TypeError, ValueError):
        logger.warning("Corrupt features cache entry for %s", local_path)
        return None
    return entry if isinstance(entry, dict) and "features" in entry else None


def analyze_features_single(
    local_path: str,
    vdj_bpm: float | None = None,
    cache_db_path: str | None = None,
    with_models: bool = True,
    force: bool = False,
    config: dict | None = None,
) -> dict[str, Any]:
    """Compute (or fetch) the features:v2 entry for one track.

    Audio is decoded once and shared by the signal features and the model
    suite. If only the model outputs are missing from a cached entry, the
    cached signal features are reused.

    Returns:
        ``{"file_path", "status": "cached"|"ok"|"error", "entry", "timing",
        "error"}`` where ``timing`` has decode/features/models seconds.
    """
    from pathlib import Path

    from .analysis_cache import AnalysisCache

    result: dict[str, Any] = {"file_path": local_path, "status": "error", "timing": {}}
    cache = AnalysisCache(db_path=Path(cache_db_path)) if cache_db_path else AnalysisCache()

    cached = None if force else load_cached_features(cache, local_path)
    if cached is not None and (cached.get("models") or not with_models):
        result.update(status="cached", entry=cached)
        return result

    try:
        from .audio_features import AudioFeatureExtractor

        extractor = AudioFeatureExtractor()
        t0 = time.perf_counter()
        segments = extractor.load_segments(local_path, config)
        t1 = time.perf_counter()
        features = (cached or {}).get("features") or extractor.extract_feature_vector(
            local_path, vdj_bpm=vdj_bpm, config=config, segments=segments
        )
        t2 = time.perf_counter()
        models = None
        if with_models:
            models = _run_models(segments)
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
        logger.warning("Feature extraction failed for %s: %s", local_path, e)
        result["error"] = str(e)
    return result


def _run_models(segments: tuple) -> dict[str, Any] | None:
    """Run the per-process model suite on the decoded windows (16 kHz)."""
    import librosa
    import numpy as np

    from .model_suite import MODEL_SAMPLE_RATE, get_process_suite

    suite = get_process_suite()
    if not suite.is_available:
        return None
    segs, sr = segments[0], segments[1]
    audio = np.concatenate([s for s in segs if len(s)])
    if sr != MODEL_SAMPLE_RATE:
        audio = librosa.resample(audio, orig_sr=sr, target_sr=MODEL_SAMPLE_RATE)
    return suite.predict(audio)
