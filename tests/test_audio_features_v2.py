"""Tests for the shared features:v2 vector in analysis/audio_features.py."""

from unittest.mock import patch

import numpy as np
import pytest
import soundfile as sf

from vdj_manager.analysis import audio_features as af
from vdj_manager.analysis.audio_features import (
    FEATURES_ANALYSIS_TYPE,
    SEGMENT_FEATURES,
    AudioFeatureExtractor,
    estimate_felt_tempo,
    estimate_mode,
    fold_tempo,
    integrated_loudness,
    loudness_range,
    segment_offsets,
)

SR = 22050


def _sine(freq: float, seconds: float, amp: float = 1.0, sr: int = SR) -> np.ndarray:
    t = np.arange(int(seconds * sr)) / sr
    return (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def _clicks(rate_hz: float, seconds: float, sr: int = SR) -> np.ndarray:
    """Short noise bursts at a fixed rate (a percussive pulse)."""
    y = np.zeros(int(seconds * sr), dtype=np.float32)
    burst = np.random.default_rng(0).uniform(-1, 1, int(0.01 * sr)).astype(np.float32)
    for start in np.arange(0, seconds, 1 / rate_hz):
        i = int(start * sr)
        y[i : i + len(burst)] += burst[: len(y) - i]
    return y


class TestVersioning:
    def test_analysis_type_is_versioned(self):
        assert FEATURES_ANALYSIS_TYPE == "features:v2"


class TestFoldTempo:
    @pytest.mark.parametrize(
        "bpm,expected",
        [(140.0, 70.0), (50.0, 100.0), (116.0, 58.0), (90.0, 90.0), (240.0, 60.0)],
    )
    def test_folds_into_range(self, bpm, expected):
        assert fold_tempo(bpm, 58.0, 116.0) == pytest.approx(expected)

    def test_rejects_non_positive(self):
        with pytest.raises(ValueError):
            fold_tempo(0.0, 58.0, 116.0)


class TestFeltTempo:
    def test_agreement_after_octave_correction(self):
        felt, source = estimate_felt_tempo(143.6, 72.0, (58.0, 116.0), 0.04)
        assert source == "agree"
        assert felt == pytest.approx(72.0)

    def test_disagreement_prefers_vdj(self):
        felt, source = estimate_felt_tempo(100.0, 72.0, (58.0, 116.0), 0.04)
        assert source == "vdj"
        assert felt == pytest.approx(72.0)

    def test_vdj_only_is_folded(self):
        felt, source = estimate_felt_tempo(None, 180.0, (58.0, 116.0), 0.04)
        assert (felt, source) == (pytest.approx(90.0), "vdj")

    def test_librosa_only(self):
        felt, source = estimate_felt_tempo(130.0, None, (58.0, 116.0), 0.04)
        assert (felt, source) == (pytest.approx(65.0), "librosa")

    def test_no_tempo(self):
        assert estimate_felt_tempo(None, 0.0) == (None, "none")


class TestSegmentOffsets:
    def test_three_windows_for_normal_track(self):
        windows = segment_offsets(200.0, (0.15, 0.5, 0.8), 30.0)
        assert windows == [(15.0, 30.0), (85.0, 30.0), (145.0, 30.0)]

    def test_windows_clamped_to_track(self):
        windows = segment_offsets(70.0, (0.15, 0.5, 0.8), 30.0)
        assert windows[0] == (0.0, 30.0)
        assert windows[-1] == (40.0, 30.0)

    def test_short_track_single_window(self):
        assert segment_offsets(20.0, (0.15, 0.5, 0.8), 30.0) == [(0.0, 20.0)]


class TestLoudness:
    def test_full_scale_1khz_sine_reads_near_zero_lufs(self):
        # BS.1770: 997 Hz full-scale sine on one channel = -3.01 LUFS; the
        # mono-to-stereo correction brings it to ~0 LUFS.
        assert integrated_loudness(_sine(997, 5.0), SR) == pytest.approx(0.0, abs=0.3)

    def test_halving_amplitude_drops_6db(self):
        loud = integrated_loudness(_sine(997, 5.0, 1.0), SR)
        quiet = integrated_loudness(_sine(997, 5.0, 0.5), SR)
        assert loud - quiet == pytest.approx(6.02, abs=0.1)

    def test_block_powers_match_naive_windows(self):
        y = np.random.default_rng(1).normal(size=SR * 3).astype(np.float32)
        block, hop = int(0.4 * SR), int(0.1 * SR)
        naive = [np.mean(y[i : i + block] ** 2) for i in range(0, len(y) - block + 1, hop)]
        assert np.allclose(af._block_powers(y, SR, 0.4, 0.1), naive, rtol=1e-6)

    def test_precomputed_k_weighting_matches(self):
        y = _sine(440, 5.0, 0.3)
        assert integrated_loudness(y, SR, af.k_weight(y, SR)) == integrated_loudness(y, SR)

    def test_silence(self):
        assert integrated_loudness(np.zeros(SR * 2, dtype=np.float32), SR) == -70.0

    def test_loudness_range_constant_vs_dynamic(self):
        steady = [_sine(440, 20.0, 0.5) for _ in range(3)]
        dynamic = [_sine(440, 20.0, 0.15), _sine(440, 20.0, 0.5), _sine(440, 20.0, 0.9)]
        assert loudness_range(steady, SR) == pytest.approx(0.0, abs=0.1)
        assert loudness_range(dynamic, SR) > 10.0

    def test_loudness_range_relative_gate_drops_near_silence(self):
        # A window >20 LU below the mean is gated out (EBU R128), so a very
        # quiet intro does not inflate the range.
        gated = [_sine(440, 20.0, 0.05), _sine(440, 20.0, 0.5), _sine(440, 20.0, 0.9)]
        assert loudness_range(gated, SR) < 6.0


class TestMode:
    def test_c_major_profile(self):
        result = estimate_mode(np.array(af._MAJOR_PROFILE))
        assert result["key"] == "C"
        assert result["mode"] == "major"
        assert result["mode_strength"] > 0

    def test_a_minor_profile(self):
        result = estimate_mode(np.roll(np.array(af._MINOR_PROFILE), 9))
        assert result["key"] == "A"
        assert result["mode"] == "minor"
        assert result["mode_strength"] < 0

    def test_empty_chroma(self):
        assert estimate_mode(np.zeros(12))["mode"] is None


class TestSegmentFeatures:
    @pytest.fixture(scope="class")
    def extractor(self):
        return AudioFeatureExtractor()

    def test_low_ratio_bass_vs_treble(self, extractor):
        bass = extractor.segment_features(_sine(60, 10.0, 0.5), SR)
        treble = extractor.segment_features(_sine(3000, 10.0, 0.5), SR)
        assert bass["low_ratio"] > 0.9
        assert treble["low_ratio"] < 0.05

    def test_onsets_and_percussive_ratio(self, extractor):
        pulse = extractor.segment_features(_clicks(4.0, 10.0), SR)
        tone = extractor.segment_features(_sine(440, 10.0, 0.5), SR)
        assert pulse["onset_density"] == pytest.approx(4.0, abs=0.6)
        assert pulse["percussive_ratio"] > tone["percussive_ratio"]
        assert tone["percussive_ratio"] < 0.2

    def test_brightness_orders_correctly(self, extractor):
        dark = extractor.segment_features(_sine(200, 5.0, 0.5), SR)
        bright = extractor.segment_features(_sine(5000, 5.0, 0.5), SR)
        assert bright["centroid"] > dark["centroid"]
        assert bright["rolloff"] > dark["rolloff"]


class TestFeatureVector:
    def test_vector_from_wav_file(self, tmp_path):
        # 100 s: quiet intro, loud late section, 2 Hz pulse (120 BPM).
        quiet = _sine(220, 40.0, 0.05) + 0.05 * _clicks(2.0, 40.0)
        loud = _sine(220, 60.0, 0.5) + 0.5 * _clicks(2.0, 60.0)
        path = tmp_path / "track.wav"
        sf.write(path, np.concatenate([quiet, loud]), SR)

        vec = AudioFeatureExtractor().extract_feature_vector(str(path), vdj_bpm=120.0)

        assert vec["version"] == 2
        assert vec["duration"] == pytest.approx(100.0, abs=0.1)
        assert len(vec["windows"]) == 3
        for name in SEGMENT_FEATURES:
            assert f"{name}_mean" in vec and f"{name}_std" in vec
        # Quiet intro vs loud late window shows up as spread and range.
        assert vec["loudness_per_window"][0] < vec["loudness_per_window"][-1] - 10
        assert vec["loudness_std"] > 4
        assert vec["loudness_range"] > 10
        # 120 BPM folds to a 60 BPM felt tempo in the default 58-116 range.
        assert vec["felt_tempo"] == pytest.approx(60.0)
        assert vec["tempo_source"] in ("agree", "vdj")
        assert vec["tempo_fold"] == pytest.approx(0.5)

    def test_falls_back_to_librosa_when_soundfile_fails(self, tmp_path):
        y = _sine(440, 70.0, 0.3)
        with (
            patch("soundfile.SoundFile", side_effect=RuntimeError("unsupported")),
            patch.object(af.librosa, "load", return_value=(y, SR)) as load,
        ):
            segs, sr, duration, windows = AudioFeatureExtractor().load_segments("x.wma")
        load.assert_called_once()
        assert sr == SR
        assert duration == pytest.approx(70.0)
        assert len(segs) == 3 and all(len(s) == 30 * SR for s in segs)

    def test_no_audio_raises(self):
        empty = ([np.zeros(0, dtype=np.float32)], SR, 0.0, [(0.0, 0.0)])
        with pytest.raises(ValueError):
            AudioFeatureExtractor().extract_feature_vector("x.wav", segments=empty)

    def test_all_silent_windows_raise_clear_error(self):
        # Regression: damaged WAV rips decode as digital silence and used to
        # fail with "math domain error" from log10(0) in crest_db.
        silent = ([np.zeros(30 * SR, dtype=np.float32)] * 3, SR, 180.0, [(0.0, 30.0)] * 3)
        with pytest.raises(ValueError, match="Silent audio"):
            AudioFeatureExtractor().extract_feature_vector("x.wav", segments=silent)

    def test_truncated_audio_raises_clear_error(self):
        # Regression: a corrupt MP3 decoded to 0.7 s and crashed the model
        # suite with "'list' object has no attribute 'mean'".
        tone = np.sin(np.arange(SR) * 0.1).astype(np.float32)
        short = ([tone, np.zeros(0, dtype=np.float32)], SR, 400.0, [(45.0, 30.0)] * 2)
        with pytest.raises(ValueError, match="decodable audio"):
            AudioFeatureExtractor().extract_feature_vector("x.mp3", segments=short)
