"""Essentia model suite for the shared ``features:v2`` vector.

Runs two embedding models once per track and every classification head on
top of the cached embeddings, so a track is decoded and embedded only once:

* Discogs-EffNet -> MTG-Jamendo mood/theme (56), Discogs-400 genre/style,
  danceability, happy / sad / relaxed / aggressive / party / acoustic /
  electronic, voice vs instrumental, vocal gender, approachability,
  engagement.
* MSD-MusiCNN -> emoMusic valence / arousal (1-9 scale).

TensorFlow graphs are built lazily, once per process, and reused across
tracks (graph construction dominates per-file cost otherwise). Requires
``essentia-tensorflow`` (the ``mood`` extra); :attr:`ModelSuite.is_available`
is False without it and callers should skip model outputs.

Input, output and class names are read from each head's metadata JSON so the
code does not depend on hard-coded output indices.
"""

from __future__ import annotations

import base64
import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# Binary heads: registry name -> class whose probability is reported.
BINARY_HEADS = {
    "danceability": "danceable",
    "mood_happy": "happy",
    "mood_sad": "sad",
    "mood_relaxed": "relaxed",
    "mood_aggressive": "aggressive",
    "mood_party": "party",
    "mood_acoustic": "acoustic",
    "mood_electronic": "electronic",
    # Vocals: probability the track has a lead voice, and (if so) that it
    # is female. Gender is only meaningful when ``voice`` is high.
    "voice_instrumental": "voice",
    "gender": "female",
}
REGRESSION_HEADS = ("approachability", "engagement")
EFFNET_HEADS = (*BINARY_HEADS, *REGRESSION_HEADS, "mtg_jamendo", "genre_discogs400")

# Discogs-400 styles always kept (others only when in the top N).
GENRE_STYLES_OF_INTEREST = (
    "Folk, World, & Country---Zouk",
    "Latin---Compas",
    "Latin---Reggaeton",
    "Reggae---Dancehall",
    "Funk / Soul---Afrobeat",
    "Funk / Soul---Contemporary R&B",
    "Funk / Soul---Neo Soul",
    "Electronic---Latin",
    "Latin---Samba",
    "Latin---Bossanova",
)
GENRE_TOP_N = 8

MODEL_SAMPLE_RATE = 16000


def model_output_keys(
    heads: tuple[str, ...] = EFFNET_HEADS, valence_arousal: bool = True
) -> frozenset[str]:
    """Top-level keys :meth:`ModelSuite.predict` writes for this head set.

    Cached entries missing any of them predate a head and are recomputed.
    """
    keys = {"embedding", *("genre" if h == "genre_discogs400" else h for h in heads)}
    if valence_arousal:
        keys |= {"valence", "arousal"}
    return frozenset(keys)


def _short_class(name: str) -> str:
    """``"mood/theme---happy"`` -> ``"happy"``; ``"Latin---Compas"`` kept as-is."""
    return name.replace("mood/theme---", "")


def encode_embedding(vector) -> str:
    """Pack a float vector as base64 float16 (compact cache storage)."""
    import numpy as np

    return base64.b64encode(np.asarray(vector, dtype=np.float16).tobytes()).decode("ascii")


def decode_embedding(text: str):
    """Inverse of :func:`encode_embedding` (returns float32 numpy array)."""
    import numpy as np

    return np.frombuffer(base64.b64decode(text), dtype=np.float16).astype(np.float32)


def _schema(meta_path: Path | None) -> tuple[str | None, str | None, list[str]]:
    """Return ``(input_name, predictions_output_name, classes)`` from metadata."""
    if meta_path is None:
        return None, None, []
    meta = json.loads(meta_path.read_text())
    schema = meta.get("schema", {})
    inputs = schema.get("inputs", [])
    outputs = schema.get("outputs", [])
    pred = next((o["name"] for o in outputs if o.get("output_purpose") == "predictions"), None)
    return (inputs[0]["name"] if inputs else None), pred, list(meta.get("classes", []))


class ModelSuite:
    """Lazily-loaded Essentia embedding models and classification heads."""

    def __init__(
        self,
        heads: tuple[str, ...] | None = None,
        valence_arousal: bool = True,
        es_module: Any = None,
    ):
        import importlib.util

        self.heads = tuple(heads) if heads is not None else EFFNET_HEADS
        self.valence_arousal = valence_arousal
        # essentia (TensorFlow) is only imported when models are first used;
        # availability is checked without paying that import.
        self._es: Any = es_module
        self._available = es_module is not None or importlib.util.find_spec("essentia") is not None
        self._effnet: Any = None
        self._musicnn: Any = None
        # name -> (algorithm, classes, index of the reported class)
        self._head_algos: dict[str, tuple[Any, list[str], int]] = {}
        self._emomusic: Any = None

    @property
    def is_available(self) -> bool:
        return self._available

    def required_models(self) -> list[str]:
        """Registry names of every model this suite will load."""
        names = ["effnet", *self.heads]
        if self.valence_arousal:
            names += ["musicnn", "emomusic"]
        return names

    def _load(self) -> None:
        if self._effnet is not None:
            return
        from .model_downloader import ensure_models

        if self._es is None:
            import essentia.standard as es_module

            self._es = es_module
        paths = ensure_models(self.required_models())
        es = self._es

        self._effnet = es.TensorflowPredictEffnetDiscogs(
            graphFilename=str(paths["effnet"][0]), output="PartitionedCall:1"
        )
        for name in self.heads:
            graph, meta = paths[name]
            input_name, output_name, classes = _schema(meta)
            kwargs = {"graphFilename": str(graph)}
            if input_name:
                kwargs["input"] = input_name
            if output_name:
                kwargs["output"] = output_name
            positive = BINARY_HEADS.get(name)
            idx = classes.index(positive) if positive in classes else 0
            self._head_algos[name] = (es.TensorflowPredict2D(**kwargs), classes, idx)
        if self.valence_arousal:
            self._musicnn = es.TensorflowPredictMusiCNN(
                graphFilename=str(paths["musicnn"][0]), output="model/dense/BiasAdd"
            )
            graph, meta = paths["emomusic"]
            _, output_name, _ = _schema(meta)
            self._emomusic = es.TensorflowPredict2D(
                graphFilename=str(graph), output=output_name or "model/Identity"
            )

    def predict(self, audio_16k) -> dict[str, Any]:
        """Run all models on mono float32 audio sampled at 16 kHz.

        Returns a JSON-serialisable dict (frame predictions averaged).
        """
        import numpy as np

        if not self.is_available:
            raise RuntimeError("essentia-tensorflow is not installed")
        self._load()
        audio = np.ascontiguousarray(audio_16k, dtype=np.float32)

        emb = self._effnet(audio)
        out: dict[str, Any] = {"embedding": encode_embedding(emb.mean(axis=0))}
        for name, (algo, classes, idx) in self._head_algos.items():
            preds = np.asarray(algo(emb)).mean(axis=0)
            if name in BINARY_HEADS or name in REGRESSION_HEADS:
                out[name] = round(float(preds[idx]), 4)
            elif name == "mtg_jamendo":
                out["mtg_jamendo"] = {
                    _short_class(c): round(float(p), 4) for c, p in zip(classes, preds)
                }
            elif name == "genre_discogs400":
                scores = dict(zip(classes, preds.tolist()))
                top = sorted(scores, key=scores.__getitem__, reverse=True)[:GENRE_TOP_N]
                keep = dict.fromkeys([*top, *GENRE_STYLES_OF_INTEREST])
                out["genre"] = {s: round(float(scores[s]), 4) for s in keep if s in scores}

        if self.valence_arousal:
            va = np.asarray(self._emomusic(self._musicnn(audio))).mean(axis=0)
            out["valence"], out["arousal"] = round(float(va[0]), 3), round(float(va[1]), 3)
        return out


_PROCESS_SUITE: ModelSuite | None = None


def get_process_suite() -> ModelSuite:
    """Return a per-process singleton so worker processes load graphs once."""
    global _PROCESS_SUITE
    if _PROCESS_SUITE is None:
        _PROCESS_SUITE = ModelSuite()
    return _PROCESS_SUITE
