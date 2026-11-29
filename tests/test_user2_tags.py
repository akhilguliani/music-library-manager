"""Tests for analysis/user2_tags.py (hand-tag-safe User2 merging)."""

from vdj_manager.analysis.mood_backend import MOOD_TOOL_HASHTAGS
from vdj_manager.analysis.user2_tags import plan_user2


def test_preserves_hand_tags_and_replaces_legacy():
    plan = plan_user2(
        "#ClearBeat #energetic #love #Tribal #neo", ["groove", "sensual"], set(), MOOD_TOOL_HASHTAGS
    )
    assert plan.after == "#ClearBeat #Tribal #neo #groove #sensual"
    assert plan.removed == {"#energetic": "legacy", "#love": "legacy"}


def test_legacy_not_removed_without_legacy_set():
    # After a track's first run, hand-typed #happy must survive.
    plan = plan_user2("#happy #groove", ["groove"], {"#groove"})
    assert plan.after == "#happy #groove" and not plan.changed


def test_hand_typed_vocab_word_is_never_removed():
    plan = plan_user2("#chill", ["drive"], owned=set())
    assert plan.after == "#chill #drive" and plan.removed == {}


def test_owned_tags_replaced_on_rerun():
    plan = plan_user2("#Kiz #chill #sensual", ["groove", "sensual"], owned={"#chill", "#sensual"})
    assert plan.after == "#Kiz #sensual #groove"
    assert plan.removed == {"#chill": "owned"}
    assert plan.kept_owned == ["#sensual"]


def test_case_insensitive_duplicate_not_added():
    plan = plan_user2("#Sensual", ["sensual"], set())
    assert plan.after == "#Sensual" and not plan.changed


def test_mood_tool_hashtags_include_heuristic_tags():
    assert {"#bright", "#unknown", "#love", "#energetic"} <= MOOD_TOOL_HASHTAGS
