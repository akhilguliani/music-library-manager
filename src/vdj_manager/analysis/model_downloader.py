"""Auto-download Essentia model files to ~/.vdj_manager/models/ on first use.

Two embedding models feed every classifier head:

* Discogs-EffNet -- MTG-Jamendo mood/theme, Discogs-400 genre/style, and the
  binary mood / danceability / approachability / engagement heads.
* MSD-MusiCNN -- the emoMusic valence/arousal regression head (no
  valence/arousal head is published for Discogs-EffNet).

Each head's metadata JSON is downloaded next to its ``.pb`` file so class
order is read from the model rather than hard-coded.
"""

from __future__ import annotations

import hashlib
import logging
import urllib.request
from pathlib import Path

logger = logging.getLogger(__name__)

MODELS_DIR = Path.home() / ".vdj_manager" / "models"

# Essentia model URLs (official UPF repository)
_BASE_URL = "https://essentia.upf.edu/models"

EMBEDDING_MODEL = {
    "filename": "discogs-effnet-bs64-1.pb",
    "url": f"{_BASE_URL}/feature-extractors/discogs-effnet/discogs-effnet-bs64-1.pb",
    "sha256": None,  # Skip hash check — file may be updated upstream
}


def _head(folder: str, name: str) -> dict:
    """Registry entry for a classification head (graph + metadata JSON)."""
    stem = f"{_BASE_URL}/classification-heads/{folder}/{name}"
    return {"filename": f"{name}.pb", "url": f"{stem}.pb", "meta_url": f"{stem}.json"}


# Every model the features:v2 suite can use, keyed by short name.
MODEL_REGISTRY: dict[str, dict] = {
    "effnet": EMBEDDING_MODEL,
    "musicnn": {
        "filename": "msd-musicnn-1.pb",
        "url": f"{_BASE_URL}/feature-extractors/musicnn/msd-musicnn-1.pb",
    },
    "mtg_jamendo": _head("mtg_jamendo_moodtheme", "mtg_jamendo_moodtheme-discogs-effnet-1"),
    "genre_discogs400": _head("genre_discogs400", "genre_discogs400-discogs-effnet-1"),
    "danceability": _head("danceability", "danceability-discogs-effnet-1"),
    "mood_happy": _head("mood_happy", "mood_happy-discogs-effnet-1"),
    "mood_sad": _head("mood_sad", "mood_sad-discogs-effnet-1"),
    "mood_relaxed": _head("mood_relaxed", "mood_relaxed-discogs-effnet-1"),
    "mood_aggressive": _head("mood_aggressive", "mood_aggressive-discogs-effnet-1"),
    "mood_party": _head("mood_party", "mood_party-discogs-effnet-1"),
    "mood_acoustic": _head("mood_acoustic", "mood_acoustic-discogs-effnet-1"),
    "mood_electronic": _head("mood_electronic", "mood_electronic-discogs-effnet-1"),
    "approachability": _head("approachability", "approachability_regression-discogs-effnet-1"),
    "engagement": _head("engagement", "engagement_regression-discogs-effnet-1"),
    "voice_instrumental": _head("voice_instrumental", "voice_instrumental-discogs-effnet-1"),
    "gender": _head("gender", "gender-discogs-effnet-1"),
    "emomusic": _head("emomusic", "emomusic-msd-musicnn-2"),
}


CLASSIFIER_MODEL = MODEL_REGISTRY["mtg_jamendo"]


def ensure_models(names: list[str]) -> dict[str, tuple[Path, Path | None]]:
    """Download the named registry models (and metadata JSON) if missing.

    Returns:
        ``{name: (graph_path, metadata_path_or_None)}``

    Raises:
        KeyError: Unknown model name.
        OSError: If a download fails.
    """
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    paths: dict[str, tuple[Path, Path | None]] = {}
    for name in names:
        info = MODEL_REGISTRY[name]
        graph = _ensure_single_model(info)
        meta = None
        if info.get("meta_url"):
            meta = _ensure_single_model(
                {"filename": info["filename"].replace(".pb", ".json"), "url": info["meta_url"]}
            )
        paths[name] = (graph, meta)
    return paths


def models_available() -> bool:
    """Check if model files already exist locally (no network call)."""
    assert EMBEDDING_MODEL["filename"] is not None
    assert CLASSIFIER_MODEL["filename"] is not None
    embedding_path = MODELS_DIR / EMBEDDING_MODEL["filename"]
    classifier_path = MODELS_DIR / CLASSIFIER_MODEL["filename"]
    return embedding_path.exists() and classifier_path.exists()


def ensure_model_files() -> tuple[Path, Path]:
    """Download the EffNet embedding and MTG-Jamendo head if missing.

    Returns:
        Tuple of (embedding_model_path, classifier_model_path).

    Raises:
        OSError: If download fails.
    """
    # Graphs only: the legacy MTG backend hard-codes its class list, so it
    # does not need the metadata JSON that ensure_models() also fetches.
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    return _ensure_single_model(EMBEDDING_MODEL), _ensure_single_model(CLASSIFIER_MODEL)


def _ensure_single_model(model_info: dict) -> Path:
    """Download a single model file if it doesn't exist."""
    dest = MODELS_DIR / model_info["filename"]
    if dest.exists():
        logger.debug("Model already exists: %s", dest)
        return dest

    url = model_info["url"]
    logger.info("Downloading model: %s", url)

    # Download to temp file, then rename (atomic-ish)
    tmp_path = dest.with_suffix(".tmp")
    try:
        # 5-minute timeout prevents hanging on stalled connections
        with urllib.request.urlopen(url, timeout=300) as response:
            with open(tmp_path, "wb") as out:
                while True:
                    chunk = response.read(65536)
                    if not chunk:
                        break
                    out.write(chunk)

        # Verify hash if provided
        expected_hash = model_info.get("sha256")
        if expected_hash:
            actual_hash = _sha256(tmp_path)
            if actual_hash != expected_hash:
                tmp_path.unlink(missing_ok=True)
                raise OSError(
                    f"Hash mismatch for {model_info['filename']}: "
                    f"expected {expected_hash}, got {actual_hash}"
                )

        tmp_path.rename(dest)
        logger.info("Downloaded model to: %s", dest)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    return dest


def _sha256(path: Path) -> str:
    """Compute SHA-256 hash of a file."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()
