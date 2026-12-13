"""Tests for analysis/model_suite.py using a fake essentia module."""

import json
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest

from vdj_manager.analysis import model_suite
from vdj_manager.analysis.model_suite import (
    ModelSuite,
    _schema,
    decode_embedding,
    encode_embedding,
)


def _meta(path, classes, output="model/Softmax", input_name="model/Placeholder"):
    path.write_text(
        json.dumps(
            {
                "classes": classes,
                "schema": {
                    "inputs": [{"name": input_name}],
                    "outputs": [
                        {"name": output, "output_purpose": "predictions"},
                        {"name": "model/dense/BiasAdd", "output_purpose": ""},
                    ],
                },
            }
        )
    )
    return path


class FakeAlgo:
    """Callable standing in for an essentia algorithm; records its kwargs."""

    def __init__(self, result, **kwargs):
        self.result = np.asarray(result, dtype=np.float32)
        self.kwargs = kwargs
        self.calls = 0

    def __call__(self, _x):
        self.calls += 1
        return self.result


@pytest.fixture
def fake_env(tmp_path):
    """Fake model files + an essentia namespace with predictable outputs."""
    paths = {}
    heads = {
        "danceability": (["danceable", "not_danceable"], [[0.8, 0.2], [0.6, 0.4]]),
        "mood_relaxed": (["non_relaxed", "relaxed"], [[0.3, 0.7], [0.1, 0.9]]),
        "approachability": (["approachability"], [[0.4], [0.6]]),
        "mtg_jamendo": (["mood/theme---happy", "mood/theme---film"], [[0.5, 0.1], [0.3, 0.1]]),
        "genre_discogs400": (
            ["Pop---Ballad", "Folk, World, & Country---Zouk", "Rock---Punk"],
            [[0.1, 0.7, 0.05], [0.1, 0.5, 0.05]],
        ),
    }
    created = {}
    for name, (classes, preds) in heads.items():
        out = "PartitionedCall:0" if name == "genre_discogs400" else "model/Softmax"
        meta = _meta(tmp_path / f"{name}.json", classes, output=out)
        paths[name] = (tmp_path / f"{name}.pb", meta)
        created[name] = preds
    paths["effnet"] = (tmp_path / "effnet.pb", None)
    paths["musicnn"] = (tmp_path / "musicnn.pb", None)
    paths["emomusic"] = (
        tmp_path / "emomusic.pb",
        _meta(tmp_path / "emomusic.json", ["valence", "arousal"], output="model/Identity"),
    )

    built: list[FakeAlgo] = []

    def predict2d(graphFilename, **kwargs):
        name = graphFilename.rsplit("/", 1)[-1].removesuffix(".pb")
        result = [[4.0, 6.5], [5.0, 7.5]] if name == "emomusic" else created[name]
        algo = FakeAlgo(result, graphFilename=graphFilename, **kwargs)
        built.append(algo)
        return algo

    es = SimpleNamespace(
        TensorflowPredictEffnetDiscogs=lambda **kw: FakeAlgo(np.ones((2, 4)), **kw),
        TensorflowPredictMusiCNN=lambda **kw: FakeAlgo(np.ones((2, 3)), **kw),
        TensorflowPredict2D=predict2d,
    )
    return SimpleNamespace(paths=paths, es=es, built=built, heads=tuple(heads))


def _suite(env, **kwargs):
    return ModelSuite(heads=env.heads, es_module=env.es, **kwargs)


class TestEmbeddingCodec:
    def test_roundtrip_float16(self):
        vec = np.linspace(-1, 1, 1280)
        out = decode_embedding(encode_embedding(vec))
        assert out.shape == (1280,)
        assert np.allclose(out, vec, atol=1e-3)


class TestSchema:
    def test_reads_names_and_classes(self, tmp_path):
        meta = _meta(tmp_path / "m.json", ["a", "b"], output="out:0", input_name="in")
        assert _schema(meta) == ("in", "out:0", ["a", "b"])

    def test_none_path(self):
        assert _schema(None) == (None, None, [])


class TestModelSuite:
    def test_unavailable_without_essentia(self):
        with patch("importlib.util.find_spec", return_value=None):
            suite = ModelSuite()
        assert not suite.is_available
        with pytest.raises(RuntimeError):
            suite.predict(np.zeros(16000))

    def test_predict_outputs(self, fake_env):
        with patch(
            "vdj_manager.analysis.model_downloader.ensure_models", return_value=fake_env.paths
        ):
            out = _suite(fake_env).predict(np.zeros(16000))

        assert out["danceability"] == pytest.approx(0.7)  # mean of 'danceable' column
        assert out["mood_relaxed"] == pytest.approx(0.8)  # positive class is index 1
        assert out["approachability"] == pytest.approx(0.5)
        assert out["mtg_jamendo"] == {"happy": pytest.approx(0.4), "film": pytest.approx(0.1)}
        assert out["genre"]["Folk, World, & Country---Zouk"] == pytest.approx(0.6)
        assert (out["valence"], out["arousal"]) == (pytest.approx(4.5), pytest.approx(7.0))
        assert decode_embedding(out["embedding"]).shape == (4,)

    def test_input_output_names_come_from_metadata(self, fake_env):
        with patch(
            "vdj_manager.analysis.model_downloader.ensure_models", return_value=fake_env.paths
        ):
            _suite(fake_env).predict(np.zeros(16000))
        genre = next(a for a in fake_env.built if "genre" in a.kwargs["graphFilename"])
        assert genre.kwargs["output"] == "PartitionedCall:0"
        assert genre.kwargs["input"] == "model/Placeholder"

    def test_graphs_built_once_across_tracks(self, fake_env):
        with patch(
            "vdj_manager.analysis.model_downloader.ensure_models", return_value=fake_env.paths
        ) as ensure:
            suite = _suite(fake_env)
            suite.predict(np.zeros(16000))
            built_after_first = len(fake_env.built)
            suite.predict(np.zeros(16000))
        assert ensure.call_count == 1
        assert len(fake_env.built) == built_after_first

    def test_valence_arousal_optional(self, fake_env):
        with patch(
            "vdj_manager.analysis.model_downloader.ensure_models", return_value=fake_env.paths
        ) as ensure:
            out = _suite(fake_env, valence_arousal=False).predict(np.zeros(16000))
        assert "valence" not in out
        assert "musicnn" not in ensure.call_args[0][0]

    def test_genre_keeps_top_and_styles_of_interest(self, fake_env):
        with (
            patch(
                "vdj_manager.analysis.model_downloader.ensure_models",
                return_value=fake_env.paths,
            ),
            patch.object(model_suite, "GENRE_TOP_N", 1),
        ):
            out = _suite(fake_env).predict(np.zeros(16000))
        assert set(out["genre"]) == {"Folk, World, & Country---Zouk"}

    def test_process_singleton(self):
        with patch.object(model_suite, "_PROCESS_SUITE", None):
            assert model_suite.get_process_suite() is model_suite.get_process_suite()


class TestRequiredModels:
    def test_includes_embeddings_and_heads(self):
        names = ModelSuite(heads=("mood_happy",)).required_models()
        assert names == ["effnet", "mood_happy", "musicnn", "emomusic"]

    def test_without_valence_arousal(self):
        names = ModelSuite(heads=("mood_happy",), valence_arousal=False).required_models()
        assert names == ["effnet", "mood_happy"]


def test_model_output_keys_match_predict_layout():
    from vdj_manager.analysis.model_suite import model_output_keys

    keys = model_output_keys()
    assert {"embedding", "genre", "mtg_jamendo", "voice_instrumental", "gender"} <= keys
    assert {"valence", "arousal"} <= keys and "genre_discogs400" not in keys
    assert model_output_keys(("danceability",), valence_arousal=False) == {
        "embedding",
        "danceability",
    }
