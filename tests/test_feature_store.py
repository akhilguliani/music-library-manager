"""Tests for analysis/feature_store.py (features:v2 caching worker)."""

import json
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from vdj_manager.analysis import feature_store
from vdj_manager.analysis.analysis_cache import AnalysisCache
from vdj_manager.analysis.audio_features import FEATURES_ANALYSIS_TYPE
from vdj_manager.analysis.feature_store import analyze_features_single, load_cached_features
from vdj_manager.analysis.model_suite import model_output_keys

SEGMENTS = ([np.zeros(10, dtype=np.float32)], 22050, 200.0, [(0.0, 30.0)])
FEATURES = {"version": 2, "felt_tempo": 72.0}
MODELS = {k: 0.5 for k in model_output_keys()}


@pytest.fixture
def track(tmp_path):
    f = tmp_path / "a.mp3"
    f.write_bytes(b"audio")
    return str(f)


@pytest.fixture
def cache_path(tmp_path):
    return str(tmp_path / "analysis.db")


@pytest.fixture(autouse=True)
def _fresh_process_cache():
    feature_store._PROCESS_CACHES.clear()
    yield
    feature_store._PROCESS_CACHES.clear()


@pytest.fixture
def mocks():
    with (
        patch(
            "vdj_manager.analysis.audio_features.AudioFeatureExtractor.load_segments",
            return_value=SEGMENTS,
        ) as load,
        patch(
            "vdj_manager.analysis.audio_features.AudioFeatureExtractor.extract_feature_vector",
            return_value=FEATURES,
        ) as extract,
        patch.object(feature_store, "_run_models", return_value=MODELS) as models,
    ):
        yield load, extract, models


class TestAnalyzeFeaturesSingle:
    def test_computes_and_caches(self, track, cache_path, mocks):
        load, extract, models = mocks
        res = analyze_features_single(track, 144.0, cache_path)

        assert res["status"] == "ok"
        assert res["entry"] == {"features": FEATURES, "models": MODELS}
        assert set(res["timing"]) == {"decode", "features", "models"}
        load.assert_called_once()
        assert extract.call_args.kwargs["vdj_bpm"] == 144.0
        assert extract.call_args.kwargs["segments"] == SEGMENTS
        models.assert_called_once_with(SEGMENTS[0], SEGMENTS[1])
        stored = json.loads(AnalysisCache(Path(cache_path)).get(track, FEATURES_ANALYSIS_TYPE))
        assert stored == {"features": FEATURES, "models": MODELS}

    def test_second_call_is_cached(self, track, cache_path, mocks):
        load, extract, _ = mocks
        analyze_features_single(track, None, cache_path)
        res = analyze_features_single(track, None, cache_path)
        assert res["status"] == "cached"
        assert load.call_count == 1 and extract.call_count == 1

    def test_missing_models_reuses_cached_features(self, track, cache_path, mocks):
        load, extract, models = mocks
        analyze_features_single(track, None, cache_path, with_models=False)
        assert models.call_count == 0

        res = analyze_features_single(track, None, cache_path, with_models=True)
        assert res["status"] == "ok"
        assert extract.call_count == 1  # signal features reused from cache
        assert models.call_count == 1
        assert res["entry"]["models"] == MODELS

    def test_no_models_request_accepts_featureless_model_entry(self, track, cache_path, mocks):
        analyze_features_single(track, None, cache_path, with_models=False)
        res = analyze_features_single(track, None, cache_path, with_models=False)
        assert res["status"] == "cached"

    def test_force_recomputes(self, track, cache_path, mocks):
        _, extract, _ = mocks
        analyze_features_single(track, None, cache_path)
        res = analyze_features_single(track, None, cache_path, force=True)
        assert res["status"] == "ok"
        assert extract.call_count == 2

    def test_empty_exception_message_uses_type_name(self, track, cache_path):
        class NoBackendError(Exception):
            pass

        with patch(
            "vdj_manager.analysis.audio_features.AudioFeatureExtractor.load_segments",
            side_effect=NoBackendError(),
        ):
            res = analyze_features_single(track, None, cache_path)
        assert res["status"] == "error" and res["error"] == "NoBackendError"

    def test_error_is_reported_not_raised(self, track, cache_path):
        with patch(
            "vdj_manager.analysis.audio_features.AudioFeatureExtractor.load_segments",
            side_effect=RuntimeError("decode failed"),
        ):
            res = analyze_features_single(track, None, cache_path)
        assert res["status"] == "error"
        assert "decode failed" in res["error"]
        assert AnalysisCache(Path(cache_path)).get(track, FEATURES_ANALYSIS_TYPE) is None


class TestLoadCachedFeatures:
    def test_corrupt_entry_returns_none(self, track, cache_path):
        cache = AnalysisCache(Path(cache_path))
        cache.put(track, FEATURES_ANALYSIS_TYPE, "{not json")
        assert load_cached_features(cache, track) is None

    def test_entry_without_features_returns_none(self, track, cache_path):
        cache = AnalysisCache(Path(cache_path))
        cache.put(track, FEATURES_ANALYSIS_TYPE, json.dumps({"models": {}}))
        assert load_cached_features(cache, track) is None


class TestRunModels:
    def test_unavailable_suite_returns_none(self):
        class Unavailable:
            is_available = False

        with patch(
            "vdj_manager.analysis.model_suite.get_process_suite", return_value=Unavailable()
        ):
            assert feature_store._run_models(SEGMENTS[0], SEGMENTS[1]) is None

    def test_resamples_to_16k_and_concatenates(self):
        seen = {}

        class Suite:
            is_available = True

            def predict(self, audio):
                seen["len"] = len(audio)
                return MODELS

        segs = [np.zeros(22050, dtype=np.float32)] * 2
        with patch("vdj_manager.analysis.model_suite.get_process_suite", return_value=Suite()):
            assert feature_store._run_models(segs, 22050) == MODELS
        assert seen["len"] == pytest.approx(32000, abs=10)


class TestFindUncached:
    def test_filters_complete_entries(self, tmp_path):
        files = []
        for name in ("done.mp3", "nomodels.mp3", "new.mp3"):
            f = tmp_path / name
            f.write_bytes(b"x")
            files.append(str(f))
        cache = AnalysisCache(Path(tmp_path / "c.db"))
        cache.put(files[0], FEATURES_ANALYSIS_TYPE, json.dumps({"features": {}, "models": MODELS}))
        cache.put(files[1], FEATURES_ANALYSIS_TYPE, json.dumps({"features": {}, "models": None}))
        assert feature_store.find_uncached(cache, files, with_models=True) == files[1:]
        assert feature_store.find_uncached(cache, files, with_models=False) == files[2:]

    def test_entry_missing_a_newer_head_is_recomputed(self, tmp_path):
        # Entries cached before the voice/gender heads existed must re-run.
        f = tmp_path / "old.mp3"
        f.write_bytes(b"x")
        cache = AnalysisCache(Path(tmp_path / "c.db"))
        old = {k: v for k, v in MODELS.items() if k not in ("voice_instrumental", "gender")}
        cache.put(str(f), FEATURES_ANALYSIS_TYPE, json.dumps({"features": {}, "models": old}))
        assert feature_store.find_uncached(cache, [str(f)], with_models=True) == [str(f)]
        assert feature_store.find_uncached(cache, [str(f)], with_models=False) == []


class TestProcessCache:
    def test_one_cache_per_process_and_path(self, tmp_path):
        a = feature_store._process_cache(str(tmp_path / "a.db"))
        assert feature_store._process_cache(str(tmp_path / "a.db")) is a
        assert feature_store._process_cache(str(tmp_path / "b.db")) is not a
