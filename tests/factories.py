"""Shared synthetic data for vocabulary/tagging tests."""

import random

from vdj_manager.config import DANCE_PACE, DANCE_VOCAB


def feature_entry(rng: random.Random, **override) -> dict:
    """A synthetic features:v2 entry with random dance-relevant inputs."""
    models = {
        k: rng.random()
        for k in (
            "mood_relaxed",
            "mood_happy",
            "mood_sad",
            "mood_aggressive",
            "mood_party",
            "mood_acoustic",
            "approachability",
            "voice_instrumental",
            "gender",
        )
    }
    models["arousal"] = rng.uniform(3, 7)
    models["valence"] = rng.uniform(3, 7)
    classes = {c for spec in DANCE_VOCAB.values() for c in spec.get("mtg", [])}
    models["mtg_jamendo"] = {c: rng.random() * 0.2 for c in classes | set(DANCE_PACE["mtg"])}
    models["embedding"] = "AAAA"
    features = {
        "onset_density_mean": rng.uniform(2, 7),
        "percussive_ratio_mean": rng.random(),
        "low_ratio_mean": rng.random(),
        "centroid_mean": rng.uniform(1000, 3500),
        "loudness_range": rng.uniform(1, 12),
        "mode": "minor",
    }
    for key, value in override.items():
        (models if key in models else features)[key] = value
    return {"features": features, "models": models}
