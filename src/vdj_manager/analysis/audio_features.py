"""Audio feature extraction and Mixed In Key tag reader.

Two extraction paths live here:

* :meth:`AudioFeatureExtractor.extract_features` -- the original 6-feature
  summary of the middle 60 s (kept for backward compatibility).
* :meth:`AudioFeatureExtractor.extract_feature_vector` -- the shared
  ``features:v2`` vector used by energy, mood and element scoring. It samples
  intro, middle and late windows, keeps the mean *and* spread of each
  per-window feature, and adds felt tempo, loudness, dynamics, low-end,
  onset density, percussive/harmonic balance and a major/minor estimate.
"""

from __future__ import annotations

import logging
import math
from pathlib import Path
from typing import Any

from ..config import FEATURE_CONFIG

logger = logging.getLogger(__name__)

FEATURES_VERSION = 2
FEATURES_ANALYSIS_TYPE = f"features:v{FEATURES_VERSION}"

# Per-window scalar features summarised as ``<name>_mean`` / ``<name>_std``.
SEGMENT_FEATURES = (
    "loudness",
    "rms",
    "low_ratio",
    "onset_density",
    "percussive_ratio",
    "flatness",
    "rolloff",
    "centroid",
)

# Krumhansl-Kessler key profiles (index 0 = tonic).
_MAJOR_PROFILE = (6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88)
_MINOR_PROFILE = (6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17)
PITCH_CLASSES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")

try:
    import librosa
    import numpy as np

    LIBROSA_AVAILABLE = True
except ImportError:
    LIBROSA_AVAILABLE = False

try:
    from mutagen import File as MutagenFile
    from mutagen.flac import FLAC
    from mutagen.id3 import ID3
    from mutagen.mp4 import MP4

    MUTAGEN_AVAILABLE = True
except ImportError:
    MUTAGEN_AVAILABLE = False


# ---------------------------------------------------------------------------
# Pure helpers for the features:v2 vector (no I/O; unit-testable)
# ---------------------------------------------------------------------------


def fold_tempo(bpm: float, low: float, high: float) -> float:
    """Fold ``bpm`` by octaves (x2 / /2) into ``[low, high)``.

    If the range is narrower than an octave the result may land just outside
    it; callers should configure ``high >= 2 * low``.
    """
    if bpm <= 0:
        raise ValueError("bpm must be positive")
    while bpm >= high:
        bpm /= 2.0
    while bpm < low:
        bpm *= 2.0
    return bpm


def estimate_felt_tempo(
    librosa_bpm: float | None,
    vdj_bpm: float | None,
    dance_range: tuple[float, float] = FEATURE_CONFIG["dance_tempo_range"],
    tolerance: float = FEATURE_CONFIG["tempo_agreement_tolerance"],
) -> tuple[float | None, str]:
    """Return ``(felt_tempo, source)`` with half/double-time correction.

    VirtualDJ's stored BPM (computed over the whole track) is preferred; the
    librosa estimate (from the sampled windows) is used to confirm it, or on
    its own when VirtualDJ has no BPM. Both are folded into ``dance_range``.

    ``source`` is one of ``"agree"`` (both sources match after folding),
    ``"vdj"`` (VirtualDJ only, or the two disagree), ``"librosa"`` or ``"none"``.
    """
    low, high = dance_range
    vdj = fold_tempo(vdj_bpm, low, high) if vdj_bpm and vdj_bpm > 0 else None
    lib = fold_tempo(librosa_bpm, low, high) if librosa_bpm and librosa_bpm > 0 else None
    if vdj is not None and lib is not None:
        return vdj, "agree" if abs(vdj - lib) / vdj <= tolerance else "vdj"
    if vdj is not None:
        return vdj, "vdj"
    if lib is not None:
        return lib, "librosa"
    return None, "none"


def segment_offsets(
    duration: float,
    positions: tuple[float, ...] = FEATURE_CONFIG["segment_positions"],
    seconds: float = FEATURE_CONFIG["segment_seconds"],
) -> list[tuple[float, float]]:
    """Return ``(offset, length)`` windows centred on each fractional position.

    Windows are clamped to the track; a track shorter than one window yields
    a single window covering the whole track.
    """
    if duration <= seconds:
        return [(0.0, max(duration, 0.0))]
    windows = []
    for pos in positions:
        start = min(max(pos * duration - seconds / 2, 0.0), duration - seconds)
        windows.append((round(start, 3), seconds))
    return windows


def _biquad(kind: str, fc: float, q: float, gain_db: float, sr: int):
    """Return normalised (b, a) biquad coefficients (RBJ cookbook)."""
    import numpy as np

    a_lin = 10 ** (gain_db / 40)
    w0 = 2 * math.pi * fc / sr
    cos_w0, alpha = math.cos(w0), math.sin(w0) / (2 * q)
    if kind == "high_shelf":
        sq = 2 * math.sqrt(a_lin) * alpha
        b = [
            a_lin * ((a_lin + 1) + (a_lin - 1) * cos_w0 + sq),
            -2 * a_lin * ((a_lin - 1) + (a_lin + 1) * cos_w0),
            a_lin * ((a_lin + 1) + (a_lin - 1) * cos_w0 - sq),
        ]
        a = [
            (a_lin + 1) - (a_lin - 1) * cos_w0 + sq,
            2 * ((a_lin - 1) - (a_lin + 1) * cos_w0),
            (a_lin + 1) - (a_lin - 1) * cos_w0 - sq,
        ]
    else:  # high_pass
        b = [(1 + cos_w0) / 2, -(1 + cos_w0), (1 + cos_w0) / 2]
        a = [1 + alpha, -2 * cos_w0, 1 - alpha]
    return np.array(b) / a[0], np.array(a) / a[0]


def k_weight(y, sr: int):
    """Apply the ITU-R BS.1770 K-weighting pre-filter to mono samples."""
    from scipy.signal import lfilter

    b1, a1 = _biquad("high_shelf", 1681.9744509555319, 0.7071752369554193, 3.99984385397, sr)
    b2, a2 = _biquad("high_pass", 38.13547087613982, 0.5003270373253953, 0.0, sr)
    return lfilter(b2, a2, lfilter(b1, a1, y))


# Mono downmix of a (correlated) stereo track reads ~3 dB below the stereo
# BS.1770 measurement; add it back so values sit near real LUFS readings.
_STEREO_CORRECTION_DB = 10 * math.log10(2)


def _block_powers(kw, sr: int, block_s: float, hop_s: float):
    """Mean square of K-weighted samples per (overlapping) block.

    Uses a cumulative sum, so it is O(N) with no (blocks x block) matrix.
    """
    import numpy as np

    block, hop = int(block_s * sr), int(hop_s * sr)
    if len(kw) < block:
        return np.array([np.mean(np.square(kw))]) if len(kw) else np.array([])
    csum = np.concatenate(([0.0], np.cumsum(np.square(kw, dtype=np.float64))))
    starts = np.arange(0, len(kw) - block + 1, hop)
    return (csum[starts + block] - csum[starts]) / block


def _lufs(z):
    """Block power(s) -> LUFS (vectorised; includes the stereo correction)."""
    import numpy as np

    return -0.691 + 10 * np.log10(np.maximum(z, 1e-12)) + _STEREO_CORRECTION_DB


def gated_loudness(z) -> float:
    """BS.1770-4 integrated loudness from 400 ms block powers, in LUFS."""
    import numpy as np

    z = np.asarray(z, dtype=float)
    z = z[_lufs(z) > -70.0] if len(z) else z
    if not len(z):
        return -70.0
    gated = z[_lufs(z) > _lufs(z.mean()) - 10.0]
    return round(float(_lufs((gated if len(gated) else z).mean())), 2)


def integrated_loudness(y, sr: int, kw=None) -> float:
    """Gated integrated loudness (BS.1770-4) of mono samples, in LUFS.

    ``kw`` may pass already K-weighted samples to avoid filtering twice.
    Returns -70.0 for silence.
    """
    kw = k_weight(y, sr) if kw is None else kw
    return gated_loudness(_block_powers(kw, sr, 0.4, 0.1))


def loudness_range(segments: list, sr: int, kws: list | None = None) -> float:
    """EBU R128-style loudness range (LU) over short-term (3 s) windows.

    Computed across all sampled windows together so the difference between
    a quiet intro and a loud drop shows up. ``kws`` may pass the windows'
    K-weighted samples.
    """
    import numpy as np

    kws = kws if kws is not None else [k_weight(seg, sr) for seg in segments]
    z = np.concatenate([_block_powers(kw, sr, 3.0, 1.0) for kw in kws]) if kws else np.array([])
    z = z[_lufs(z) > -70.0] if len(z) else z
    if len(z) < 2:
        return 0.0
    st = _lufs(z[_lufs(z) > _lufs(z.mean()) - 20.0])
    if len(st) < 2:
        return 0.0
    return round(float(np.percentile(st, 95) - np.percentile(st, 10)), 2)


def estimate_mode(chroma_sum) -> dict[str, Any]:
    """Krumhansl-Schmuckler key estimate from a 12-bin chroma vector.

    Returns ``{"key": "A", "mode": "minor", "mode_strength": float}`` where
    ``mode_strength`` is (best major r) - (best minor r): positive leans
    major, negative leans minor.
    """
    import numpy as np

    chroma = np.asarray(chroma_sum, dtype=float)
    if chroma.shape != (12,) or not np.any(chroma):
        return {"key": None, "mode": None, "mode_strength": 0.0}
    major = np.array(_MAJOR_PROFILE)
    minor = np.array(_MINOR_PROFILE)
    maj_r = [float(np.corrcoef(chroma, np.roll(major, k))[0, 1]) for k in range(12)]
    min_r = [float(np.corrcoef(chroma, np.roll(minor, k))[0, 1]) for k in range(12)]
    best_maj, best_min = int(np.argmax(maj_r)), int(np.argmax(min_r))
    is_major = maj_r[best_maj] >= min_r[best_min]
    return {
        "key": PITCH_CLASSES[best_maj if is_major else best_min],
        "mode": "major" if is_major else "minor",
        "mode_strength": round(maj_r[best_maj] - min_r[best_min], 4),
    }


def summarize(values: list[float]) -> tuple[float, float]:
    """Return (mean, population std) of per-window values."""
    import numpy as np

    arr = np.asarray(values, dtype=float)
    return float(arr.mean()), float(arr.std())


class AudioFeatureExtractor:
    """Extract audio features using librosa."""

    def __init__(self, sample_rate: int = 22050, duration: float = 60.0):
        """Initialize feature extractor.

        Args:
            sample_rate: Sample rate for audio loading
            duration: Duration in seconds to analyze (from middle of track)
        """
        if not LIBROSA_AVAILABLE:
            raise ImportError("librosa is required for audio feature extraction")

        self.sample_rate = sample_rate
        self.duration = duration

    def load_audio(self, file_path: str, offset: float | None = None) -> tuple:
        """Load audio file.

        Uses soundfile directly when possible to avoid librosa's audioread
        fallback, which spawns ffmpeg subprocesses that leak file descriptors
        in long-running ProcessPoolExecutor workers.

        Args:
            file_path: Path to audio file
            offset: Start position in seconds (None = auto-detect middle)

        Returns:
            Tuple of (audio samples, sample rate)
        """
        import soundfile as sf

        # Try soundfile first (WAV/FLAC/OGG/MP3 via libsndfile) without
        # spawning subprocesses; fall back to librosa for M4A/WMA/etc.
        try:
            with sf.SoundFile(file_path) as f:
                total_duration = f.frames / f.samplerate
                if offset is None:
                    offset = max(0, (total_duration - self.duration) / 2)
                length = min(self.duration, total_duration - offset)
                return self._read_window(f, offset, length, self.sample_rate), self.sample_rate
        except Exception as e:
            logger.debug("soundfile failed for %s, falling back to librosa: %s", file_path, e)

        # Fallback to librosa (uses audioread for MP3, M4A, etc.)
        total_duration = librosa.get_duration(path=file_path)

        if offset is None:
            offset = max(0, (total_duration - self.duration) / 2)

        y, sr = librosa.load(
            file_path,
            sr=self.sample_rate,
            offset=offset,
            duration=min(self.duration, total_duration - offset),
        )
        return y, sr

    @staticmethod
    def _read_window(sound_file, offset: float, length: float, target_sr: int):
        """Read ``length`` s from an open soundfile at ``offset`` as mono ``target_sr``."""
        sound_file.seek(int(offset * sound_file.samplerate))
        data = sound_file.read(int(length * sound_file.samplerate), dtype="float32", always_2d=True)
        mono = data.mean(axis=1)
        if sound_file.samplerate != target_sr:
            mono = librosa.resample(mono, orig_sr=sound_file.samplerate, target_sr=target_sr)
        return mono

    def extract_features(self, file_path: str) -> dict[str, float]:
        """Extract all audio features from a file.

        Args:
            file_path: Path to audio file

        Returns:
            Dict with extracted features
        """
        y, sr = self.load_audio(file_path)

        features = {
            "tempo": self._extract_tempo(y, sr),
            "rms_energy": self._extract_rms(y),
            "spectral_centroid": self._extract_spectral_centroid(y, sr),
            "spectral_bandwidth": self._extract_spectral_bandwidth(y, sr),
            "onset_strength": self._extract_onset_strength(y, sr),
            "zero_crossing_rate": self._extract_zcr(y),
        }

        return features

    # ------------------------------------------------------------------
    # features:v2
    # ------------------------------------------------------------------

    def load_segments(
        self, file_path: str, cfg: dict | None = None
    ) -> tuple[list, int, float, list[tuple[float, float]]]:
        """Decode the intro/middle/late analysis windows of a track.

        soundfile is tried first (seeking per window, no subprocesses);
        other formats fall back to one librosa decode that is then sliced.

        Returns:
            ``(segments, sample_rate, track_duration, windows)``
        """
        import soundfile as sf

        cfg = cfg or FEATURE_CONFIG
        target_sr = int(cfg["sample_rate"])
        try:
            with sf.SoundFile(file_path) as f:
                duration = f.frames / f.samplerate
                windows = segment_offsets(
                    duration, cfg["segment_positions"], cfg["segment_seconds"]
                )
                segments = [self._read_window(f, o, n, target_sr) for o, n in windows]
            return segments, target_sr, duration, windows
        except Exception as e:
            logger.debug("soundfile failed for %s, falling back to librosa: %s", file_path, e)

        y, _ = librosa.load(file_path, sr=target_sr, mono=True)
        duration = len(y) / target_sr
        windows = segment_offsets(duration, cfg["segment_positions"], cfg["segment_seconds"])
        segments = [y[int(o * target_sr) : int((o + n) * target_sr)] for o, n in windows]
        return segments, target_sr, duration, windows

    def segment_features(self, y, sr: int, cfg: dict | None = None, kw=None) -> dict[str, Any]:
        """Compute per-window features from one decoded window.

        A single STFT is shared by the spectral, low-end, HPSS, onset and
        chroma computations.

        Returns per-window scalars plus ``tempo``, ``peak`` and a 12-bin
        ``chroma`` sum used for the track-level summary. ``kw`` may pass the
        window's K-weighted samples (computed once per window by the caller).
        """
        cfg = cfg or FEATURE_CONFIG
        seconds = max(len(y) / sr, 1e-6)
        stft = librosa.stft(y, n_fft=2048, hop_length=512)
        power = np.abs(stft) ** 2
        freqs = librosa.fft_frequencies(sr=sr, n_fft=2048)
        total = float(power.sum()) or 1e-12

        # HPSS on a reduced grid (every other frame, bins below 8 kHz, smaller
        # median kernel): ~5x faster than full-resolution HPSS. The ratio
        # reads a few points higher but preserves ordering between tracks,
        # which is all the percentile-calibrated scorers need.
        mag = np.sqrt(power)
        harmonic, percussive = librosa.decompose.hpss(mag[freqs < 8000][:, ::2], kernel_size=17)
        h_pow = float((harmonic**2).sum())
        p_pow = float((percussive**2).sum())

        mel = librosa.feature.melspectrogram(S=power, sr=sr)
        onset_env = librosa.onset.onset_strength(S=librosa.power_to_db(mel), sr=sr)
        onsets = librosa.onset.onset_detect(onset_envelope=onset_env, sr=sr)
        tempo = librosa.feature.tempo(onset_envelope=onset_env, sr=sr)

        return {
            "loudness": integrated_loudness(y, sr, kw),
            "rms": float(np.sqrt(np.mean(y**2))) if len(y) else 0.0,
            "low_ratio": float(power[freqs < cfg["low_freq_cutoff_hz"]].sum()) / total,
            "onset_density": len(onsets) / seconds,
            "percussive_ratio": p_pow / ((h_pow + p_pow) or 1e-12),
            "flatness": float(np.mean(librosa.feature.spectral_flatness(S=mag))),
            "rolloff": float(np.mean(librosa.feature.spectral_rolloff(S=mag, sr=sr))),
            "centroid": float(np.mean(librosa.feature.spectral_centroid(S=mag, sr=sr))),
            "tempo": float(np.atleast_1d(tempo)[0]),
            "peak": float(np.max(np.abs(y))) if len(y) else 0.0,
            "chroma": librosa.feature.chroma_stft(S=power, sr=sr).sum(axis=1),
        }

    def extract_feature_vector(
        self,
        file_path: str,
        vdj_bpm: float | None = None,
        config: dict | None = None,
        segments: tuple[list, int, float, list[tuple[float, float]]] | None = None,
    ) -> dict[str, Any]:
        """Extract the shared ``features:v2`` vector for one track.

        Args:
            file_path: Local path to the audio file.
            vdj_bpm: BPM VirtualDJ stored in ``Scan`` (actual BPM, not
                seconds-per-beat), used for half/double-time correction.
            config: Overrides for :data:`FEATURE_CONFIG`.
            segments: Pre-decoded output of :meth:`load_segments` (lets the
                caller reuse the same audio for model inference).

        Returns:
            JSON-serialisable dict; see :data:`SEGMENT_FEATURES` for the
            ``<name>_mean`` / ``<name>_std`` keys.
        """
        cfg = {**FEATURE_CONFIG, **(config or {})}
        segs, sr, duration, windows = segments or self.load_segments(file_path, cfg)
        segs = [seg for seg in segs if len(seg)]
        if not segs:
            raise ValueError(f"No decodable audio in {file_path}")
        # K-weight each window once; reused for window, integrated and range
        # loudness (integrated is gated over the windows' 400 ms blocks, so
        # no block straddles the joins between windows).
        kws = [k_weight(seg, sr) for seg in segs]
        per_window = [self.segment_features(seg, sr, cfg, kw) for seg, kw in zip(segs, kws)]

        vector: dict[str, Any] = {
            "version": FEATURES_VERSION,
            "duration": round(duration, 2),
            "windows": [[o, n] for o, n in windows],
        }
        for name in SEGMENT_FEATURES:
            mean, std = summarize([w[name] for w in per_window])
            vector[f"{name}_mean"] = round(mean, 5)
            vector[f"{name}_std"] = round(std, 5)
        vector["loudness_per_window"] = [w["loudness"] for w in per_window]

        whole = np.concatenate(segs)
        vector["loudness_integrated"] = gated_loudness(
            np.concatenate([_block_powers(kw, sr, 0.4, 0.1) for kw in kws])
        )
        vector["loudness_range"] = loudness_range(segs, sr, kws)
        rms = float(np.sqrt(np.mean(whole**2))) or 1e-12
        vector["crest_db"] = round(20 * math.log10(max(w["peak"] for w in per_window) / rms), 2)

        librosa_bpm = float(np.median([w["tempo"] for w in per_window]))
        felt, source = estimate_felt_tempo(
            librosa_bpm, vdj_bpm, cfg["dance_tempo_range"], cfg["tempo_agreement_tolerance"]
        )
        base = vdj_bpm if source in ("agree", "vdj") else librosa_bpm
        vector.update(
            {
                "tempo_librosa": round(librosa_bpm, 2),
                "tempo_vdj": round(vdj_bpm, 2) if vdj_bpm else None,
                "felt_tempo": round(felt, 2) if felt else None,
                "tempo_source": source,
                "tempo_fold": round(felt / base, 3) if felt and base else None,
            }
        )
        vector.update(estimate_mode(np.sum([w["chroma"] for w in per_window], axis=0)))
        return vector

    def _extract_tempo(self, y: np.ndarray, sr: int) -> float:
        """Extract tempo (BPM)."""
        tempo, _ = librosa.beat.beat_track(y=y, sr=sr)
        return float(tempo)

    def _extract_rms(self, y: np.ndarray) -> float:
        """Extract RMS energy."""
        rms = librosa.feature.rms(y=y)
        return float(np.mean(rms))

    def _extract_spectral_centroid(self, y: np.ndarray, sr: int) -> float:
        """Extract spectral centroid (brightness)."""
        centroid = librosa.feature.spectral_centroid(y=y, sr=sr)
        return float(np.mean(centroid))

    def _extract_spectral_bandwidth(self, y: np.ndarray, sr: int) -> float:
        """Extract spectral bandwidth."""
        bandwidth = librosa.feature.spectral_bandwidth(y=y, sr=sr)
        return float(np.mean(bandwidth))

    def _extract_onset_strength(self, y: np.ndarray, sr: int) -> float:
        """Extract onset strength (percussiveness)."""
        onset_env = librosa.onset.onset_strength(y=y, sr=sr)
        return float(np.mean(onset_env))

    def _extract_zcr(self, y: np.ndarray) -> float:
        """Extract zero-crossing rate."""
        zcr = librosa.feature.zero_crossing_rate(y)
        return float(np.mean(zcr))


class MixedInKeyReader:
    """Read Mixed In Key tags from audio files."""

    # Mixed In Key tag names
    MIK_TAGS = {
        "energy": ["ENERGYLEVEL", "ENERGY LEVEL", "MIK_ENERGY", "TRAKTOR4.ENERGY"],
        "key": ["INITIALKEY", "KEY", "MIK_KEY"],
        "bpm": ["BPM", "TBPM"],
    }

    def __init__(self):
        if not MUTAGEN_AVAILABLE:
            raise ImportError("mutagen is required for reading audio tags")

    def read_tags(self, file_path: str) -> dict[str, Any]:
        """Read Mixed In Key tags from an audio file.

        Args:
            file_path: Path to audio file

        Returns:
            Dict with MIK data (energy, key, bpm)
        """
        result: dict[str, Any] = {
            "energy": None,
            "key": None,
            "bpm": None,
            "raw_tags": {},
        }

        path = Path(file_path)
        ext = path.suffix.lower()

        try:
            if ext == ".mp3":
                result = self._read_mp3_tags(file_path)
            elif ext in (".m4a", ".aac", ".mp4"):
                result = self._read_mp4_tags(file_path)
            elif ext == ".flac":
                result = self._read_flac_tags(file_path)
            else:
                # Try generic mutagen
                result = self._read_generic_tags(file_path)
        except Exception as e:
            logger.warning("Failed to read tags from %s: %s", file_path, e)

        return result

    def _read_mp3_tags(self, file_path: str) -> dict[str, Any]:
        """Read tags from MP3 file."""
        result: dict[str, Any] = {"energy": None, "key": None, "bpm": None, "raw_tags": {}}

        try:
            audio = ID3(file_path)

            # Check TXXX frames (custom tags where MIK stores data)
            for frame in audio.values():
                frame_id = getattr(frame, "FrameID", "")

                if frame_id == "TXXX":
                    desc = getattr(frame, "desc", "").upper()
                    text = str(frame.text[0]) if frame.text else ""

                    result["raw_tags"][desc] = text

                    # Check for energy
                    for tag_name in self.MIK_TAGS["energy"]:
                        if tag_name in desc:
                            try:
                                result["energy"] = int(text)
                            except ValueError:
                                pass

                    # Check for key
                    for tag_name in self.MIK_TAGS["key"]:
                        if tag_name in desc:
                            result["key"] = text

                elif frame_id == "TKEY":
                    result["key"] = str(frame.text[0]) if frame.text else None

                elif frame_id == "TBPM":
                    try:
                        result["bpm"] = float(frame.text[0]) if frame.text else None
                    except ValueError:
                        pass

        except Exception as e:
            logger.warning("Failed to read MP3 tags from %s: %s", file_path, e)

        return result

    def _read_mp4_tags(self, file_path: str) -> dict[str, Any]:
        """Read tags from M4A/AAC file."""
        result: dict[str, Any] = {"energy": None, "key": None, "bpm": None, "raw_tags": {}}

        try:
            audio = MP4(file_path)

            for key, value in audio.tags.items():  # type: ignore[attr-defined]
                result["raw_tags"][key] = str(value[0]) if value else ""

                key_upper = key.upper()

                # Check for energy
                for tag_name in self.MIK_TAGS["energy"]:
                    if tag_name in key_upper:
                        try:
                            result["energy"] = int(value[0])
                        except (ValueError, IndexError):
                            pass

                # Check for key (often stored as "----:com.apple.iTunes:initialkey")
                if "INITIALKEY" in key_upper or "KEY" in key_upper:
                    result["key"] = str(value[0]) if value else None

                # BPM
                if key == "tmpo":
                    try:
                        result["bpm"] = float(value[0])
                    except (ValueError, IndexError):
                        pass

        except Exception as e:
            logger.warning("Failed to read MP4 tags from %s: %s", file_path, e)

        return result

    def _read_flac_tags(self, file_path: str) -> dict[str, Any]:
        """Read tags from FLAC file."""
        result: dict[str, Any] = {"energy": None, "key": None, "bpm": None, "raw_tags": {}}

        try:
            audio = FLAC(file_path)

            for key, value in audio.tags:  # type: ignore[union-attr]
                result["raw_tags"][key.upper()] = value

                key_upper = key.upper()

                for tag_name in self.MIK_TAGS["energy"]:
                    if tag_name in key_upper:
                        try:
                            result["energy"] = int(value)
                        except ValueError:
                            pass

                for tag_name in self.MIK_TAGS["key"]:
                    if tag_name in key_upper:
                        result["key"] = value

                if key_upper == "BPM":
                    try:
                        result["bpm"] = float(value)
                    except ValueError:
                        pass

        except Exception as e:
            logger.warning("Failed to read FLAC tags from %s: %s", file_path, e)

        return result

    def _read_generic_tags(self, file_path: str) -> dict[str, Any]:
        """Read tags using generic mutagen interface."""
        result: dict[str, Any] = {"energy": None, "key": None, "bpm": None, "raw_tags": {}}

        try:
            audio = MutagenFile(file_path, easy=True)
            if audio is None:
                return result

            for key, value in audio.items():
                result["raw_tags"][key] = str(value[0]) if value else ""

        except Exception as e:
            logger.warning("Failed to read tags from %s: %s", file_path, e)

        return result

    def has_mik_data(self, file_path: str) -> bool:
        """Check if file has any Mixed In Key data."""
        tags = self.read_tags(file_path)
        return tags["energy"] is not None or tags["key"] is not None
