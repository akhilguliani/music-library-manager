"""Plan changes to ``Tags/@User2`` without touching hand-written tags.

Shared by every tag vocabulary (dance moods, elements). The tool may remove
only:

* tags the tag history says this vocabulary family wrote (``owned``), and
* on a track's first run for the family, the given ``legacy`` tags (the old
  mood tooling's output), so later hand-typed tags are never removed.

Everything else is kept exactly, in order. A new tag is not added if the
track already has it in any letter case.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class User2Plan:
    """Planned change to one track's ``Tags/@User2``."""

    before: str
    after: str
    added: list[str]
    removed: dict[str, str]  # tag -> why: "owned" or "legacy"
    kept_owned: list[str]  # tool tags that stay (re-confirmed this run)

    @property
    def changed(self) -> bool:
        return self.before.split() != self.after.split()


def plan_user2(
    current: str,
    new_tags: list[str],
    owned: set[str],
    legacy: frozenset[str] | set[str] = frozenset(),
) -> User2Plan:
    """Merge ``new_tags`` (without ``#``) into ``current``."""
    wanted = [f"#{t}" for t in new_tags]
    kept: list[str] = []
    removed: dict[str, str] = {}
    kept_owned: list[str] = []
    for word in current.split():
        if word in owned:
            if word in wanted:
                kept.append(word)
                kept_owned.append(word)
            else:
                removed[word] = "owned"
        elif word in legacy:
            removed[word] = "legacy"
        else:
            kept.append(word)
    present = {w.lower() for w in kept}
    added = [t for t in wanted if t.lower() not in present]
    return User2Plan(current, " ".join(kept + added), added, removed, kept_owned)
