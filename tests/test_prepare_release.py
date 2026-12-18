"""Tests of the version and changelog of the next release."""

import pytest

from scripts.prepare_release import classify, next_version, update_changelog


@pytest.mark.parametrize(
    ("message", "heading", "text"),
    [
        ("feat: add a thing", "New", "Add a thing"),
        ("Add a thing", "New", "Add a thing"),
        ("fix(delivery): retry", "Fixed", "Retry"),
        ("Fix the retry", "Fixed", "Fix the retry"),
        ("feat!: drop a thing", "Breaking changes", "Drop a thing"),
        ("Drop a thing\n\nBREAKING CHANGE: it is gone", "Breaking changes", "Drop a thing"),
        ("Word it better", "Changed", "Word it better"),
    ],
)
def test_classify(message: str, heading: str, text: str) -> None:
    """The subject of a commit says what kind of change it is."""
    assert classify(message) == (heading, text)


def test_next_version() -> None:
    """The most important change decides the version."""
    assert next_version((1, 2, 3), {"Fixed", "New", "Breaking changes"}) == (2, 0, 0)
    assert next_version((1, 2, 3), {"Fixed", "New"}) == (1, 3, 0)
    assert next_version((1, 2, 3), {"Changed"}) == (1, 2, 4)


def test_update_changelog() -> None:
    """A new run replaces the notes of an unreleased version and keeps the released ones."""
    released = "# Changelog\n\n## 1.0.0\n\nThe first release.\n"
    once = update_changelog(released, (1, 0, 0), (1, 0, 1), "- Fix")
    assert once == "# Changelog\n\n## 1.0.1\n\n- Fix\n\n## 1.0.0\n\nThe first release.\n"
    twice = update_changelog(once, (1, 0, 0), (1, 1, 0), "- New")
    assert twice == "# Changelog\n\n## 1.1.0\n\n- New\n\n## 1.0.0\n\nThe first release.\n"
