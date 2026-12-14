"""Direct unit tests for generator_service's pure helpers (AUDIT-01 T1: the orchestration
core previously had zero direct tests — only router-level HTTP coverage).

Covers the two batch-quality checks that guard a deliverable before it ships:
- _check_batch_consistency: Bug #139 (same source reused) + Bug #143 (contradictory stats).
- _calculate_readability: the Flesch score attached to each post.
"""

from types import SimpleNamespace

from backend.services.generator_service import (
    _calculate_readability,
    _check_batch_consistency,
)


def _post(content: str):
    """A minimal stand-in for a Post — the helper only reads `.content`."""
    return SimpleNamespace(content=content)


# ── _check_batch_consistency ──────────────────────────────────────────────────


def test_no_warnings_for_a_clean_batch():
    posts = [
        _post("Productivity is a habit worth building."),
        _post("Ship small, ship often — momentum compounds."),
    ]
    assert _check_batch_consistency(posts) == []


def test_flags_the_same_source_cited_across_posts_bug_139():
    # "In <Title> by <Author>" — the trigger word is immediately followed by the title, so
    # both posts capture the same book key.
    posts = [
        _post("In Atomic Habits by James Clear, identity beats outcomes."),
        _post("From Atomic Habits by James Clear: small habits compound."),
    ]
    warnings = _check_batch_consistency(posts)
    assert len(warnings) == 1
    assert "atomic habits" in warnings[0].lower()
    assert "[1, 2]" in warnings[0]  # both offending post indices named


def test_does_not_flag_a_source_cited_once():
    posts = [
        _post("In Deep Work by Cal Newport, focus is the new IQ."),
        _post("A totally different post with no citation at all."),
    ]
    assert _check_batch_consistency(posts) == []


def test_flags_contradictory_stats_for_the_same_topic_bug_143():
    posts = [
        _post("Our data shows engagement rate increased by 73% last quarter."),
        _post("Our data shows engagement rate increased by 45% last quarter."),
    ]
    warnings = _check_batch_consistency(posts)
    assert any("contradictory statistics" in w.lower() for w in warnings)
    conflict = next(w for w in warnings if "contradictory" in w.lower())
    assert "73" in conflict and "45" in conflict


def test_same_stat_for_the_same_topic_is_not_a_conflict():
    posts = [
        _post("Our data shows engagement rate increased by 73% last quarter."),
        _post("Reminder: engagement rate increased by 73% last quarter."),
    ]
    # Identical figure for the same topic is consistent, not contradictory.
    assert not any("contradictory" in w.lower() for w in _check_batch_consistency(posts))


def test_empty_batch_is_safe():
    assert _check_batch_consistency([]) == []


# ── _calculate_readability ────────────────────────────────────────────────────


def test_readability_empty_content_is_zero():
    assert _calculate_readability("") == 0.0
    assert _calculate_readability("   ") == 0.0


def test_readability_is_clamped_to_0_100():
    for text in ("The cat sat on the mat.", "Word " * 200, "a", "supercalifragilistic " * 40):
        score = _calculate_readability(text)
        assert 0.0 <= score <= 100.0


def test_readability_short_simple_text_clamps_high():
    # A very short, simple sentence yields a >100 raw Flesch score → clamped to the 100 ceiling.
    assert _calculate_readability("The cat sat on the mat.") == 100.0


def test_readability_returns_a_rounded_float():
    score = _calculate_readability(
        "Generative engine optimization rewards concise, well-structured answers "
        "that machines can extract and cite without ambiguity."
    )
    assert isinstance(score, float)
    assert round(score, 1) == score  # rounded to one decimal


# ---- COMPLIANCE-01: AI draft snapshot -------------------------------------------


def test_set_ai_draft_sets_content_and_snapshot_together():
    from backend.models.post import Post
    from backend.services.generator_service import _set_ai_draft

    post = Post(id="p1", project_id="proj", run_id="run", content="old")
    _set_ai_draft(post, "Fresh AI draft.")
    assert post.content == "Fresh AI draft."
    assert post.ai_draft_content == "Fresh AI draft."


def test_regeneration_replaces_the_snapshot():
    # A regenerated post is compared against its NEW draft, not the one it replaced.
    from backend.models.post import Post
    from backend.services.generator_service import _set_ai_draft

    post = Post(id="p1", project_id="proj", run_id="run", content="v1", ai_draft_content="v1")
    post.content = "v1 edited by a human"
    _set_ai_draft(post, "v2 from regeneration")
    assert post.ai_draft_content == "v2 from regeneration"
    assert post.content == "v2 from regeneration"


def test_both_generation_sites_use_the_snapshot_helper():
    """Every place generation writes AI output into a post must snapshot it — a site
    that sets `content` directly would leave a stale or missing draft."""
    import inspect

    from backend.services import generator_service as gs

    for fn in (
        gs.GeneratorService._generate_with_template_quantities,
        gs.GeneratorService.regenerate_posts,
    ):
        src = inspect.getsource(fn)
        assert "_set_ai_draft(" in src, f"{fn.__name__} writes AI content without a snapshot"


# ---- regeneration platform: billing and generation must agree (Codex on cfb7214) ----


def test_regeneration_platform_is_deterministic_and_defaults_to_linkedin():
    from types import SimpleNamespace

    from backend.services.generator_service import _regeneration_platform

    a = SimpleNamespace(id="post-a", target_platform="blog")
    b = SimpleNamespace(id="post-b", target_platform="twitter")
    # Same answer regardless of query order -- the router bills and the service
    # generates from separate queries.
    assert _regeneration_platform([a, b]) == _regeneration_platform([b, a]) == "blog"
    assert _regeneration_platform([SimpleNamespace(id="x", target_platform=None)]) == "linkedin"
    assert _regeneration_platform([]) == "linkedin"


def test_regeneration_generates_on_the_billed_platform():
    import inspect

    from backend.routers import generator as router_mod
    from backend.services import generator_service as gs

    assert "_regeneration_platform(" in inspect.getsource(gs.GeneratorService.regenerate_posts)
    assert "_regeneration_platform(" in inspect.getsource(router_mod.regenerate)


# ---- BUGS #271: a run where every post errored was "succeeded" and kept the credits --
#
# Since the configured model was retired (2026-11-30), every generation produced only
# "[ERROR: Failed to generate post …]" placeholders. Placeholders are saved as posts,
# so the #264 guard (posts_created == 0) never fired: the run reported success, the
# error text became the client's content, and the router's refund never ran.

_ERR = "[ERROR: Failed to generate post - Error code: 404 - model was not found]"


def test_every_post_failed_helper_bug_271():
    from backend.services.generator_service import _every_post_failed

    assert _every_post_failed(posts_created=3, placeholder_count=3) is True
    assert _every_post_failed(posts_created=3, placeholder_count=2) is False
    assert _every_post_failed(posts_created=0, placeholder_count=0) is False  # #264 covers 0


def test_template_quantities_path_applies_the_all_failed_guard_bug_271():
    import inspect

    from backend.services import generator_service as gs

    src = inspect.getsource(gs.GeneratorService._generate_with_template_quantities)
    assert "_every_post_failed(" in src


# The legacy CLI path these tests drove was removed (BUGS #242); the same behaviour
# is asserted on the shared in-process path in test_generator_legacy_routing_bug_242.py.
