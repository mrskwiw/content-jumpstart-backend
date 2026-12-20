"""Bug #302: near-duplicate hooks that the hook validator used to miss."""

from typing import List

import pytest

from src.models.post import Post
from src.validators.hook_validator import HookValidator, hook_opener, normalize_hook

THREE = "Build a quiz in 3 minutes. Share the link. Watch your group compete live or async."
TWO = "Build a quiz in 2 minutes. Share the link. Watch your group compete live or async."


def _posts(hooks: List[str]) -> List[Post]:
    return [
        Post(
            content=f"{hook}\n\nBody text number {i} with its own distinct detail.",
            template_id=i + 1,
            template_name=f"T{i}",
            variant=1,
            client_name="Acme",
        )
        for i, hook in enumerate(hooks)
    ]


def _pairs(hooks: List[str], **kw: object) -> List[tuple]:
    result = HookValidator(**kw).validate(_posts(hooks))  # type: ignore[arg-type]
    return [(d["post1_idx"], d["post2_idx"]) for d in result["duplicates"]]


def test_normalize_collapses_numbers_and_punctuation() -> None:
    assert normalize_hook("Build a quiz in 3 minutes!") == normalize_hook(
        "build a quiz in 12 minutes"
    )


def test_hook_opener_extracts_ellipsis_lead_in() -> None:
    assert hook_opener("Everyone says\u2026 but nobody does.") == "everyone says"
    assert hook_opener("No lead in here.") == ""


@pytest.mark.parametrize("optimized", [False, True])
def test_hooks_differing_only_in_a_number_are_flagged(optimized: bool) -> None:
    hooks = [THREE, TWO, "Stop guessing what your team actually knows."]
    kw = {"minhash_threshold": 1} if optimized else {"use_optimized": False}
    assert _pairs(hooks, **kw) == [(0, 1)]


@pytest.mark.parametrize("optimized", [False, True])
def test_shared_everyone_says_opener_is_flagged(optimized: bool) -> None:
    hooks = [
        "Everyone says\u2026 quizzes are for school.",
        "Stop guessing what your team actually knows.",
        "Everyone says\u2026 culture can't be measured.",
    ]
    kw = {"minhash_threshold": 1} if optimized else {"use_optimized": False}
    assert _pairs(hooks, **kw) == [(0, 2)]


def test_three_word_shared_prefix_is_flagged() -> None:
    hooks = ["Most teams never measure learning.", "Most teams never celebrate wins."]
    assert _pairs(hooks, use_optimized=False) == [(0, 1)]


@pytest.mark.parametrize("optimized", [False, True])
def test_genuinely_different_hooks_are_not_flagged(optimized: bool) -> None:
    hooks = [
        "Build a quiz in 3 minutes.",
        "Your onboarding deck is why new hires quit.",
        "Most people think trivia is a toy. It is a data source.",
        "Here is what 40 teams taught us about engagement.",
        "Everyone says remote is dead. The numbers disagree.",
        "Friday quiz night beats another status meeting.",
    ]
    kw = {"minhash_threshold": 1} if optimized else {"use_optimized": False}
    assert _pairs(hooks, **kw) == []
