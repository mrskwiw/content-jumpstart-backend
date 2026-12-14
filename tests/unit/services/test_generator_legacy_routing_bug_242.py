"""BUGS #242 (remaining gap): legacy ``num_posts`` generation could never use research.

Legacy mode (``/generate-all`` with no ``template_quantities``) ran a CLI subprocess
(``cli_executor`` -> ``run_jumpstart.py``) that has no database session, so the
research-context block (``ContentGeneratorAgent._build_research_block``, which needs
``backend_session`` + ``brief.client_id``) was always skipped. It also skipped the
batch QA pass and token sync that the in-process path runs.

Legacy mode now runs in-process through the same path as template quantities, with
``num_posts`` handed to ``generate_posts_async`` (its own equal-distribution branch).
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.services import generator_service as gs


def _project(**kw):
    base = dict(id="proj-1", name="P", template_quantities=None, num_posts=7, tone=None)
    base.update(kw)
    return SimpleNamespace(**base)


def _client():
    return SimpleNamespace(
        id="client-1",
        name="Acme",
        business_description="We build things for people who need things built.",
        ideal_customer="Builders",
        main_problem_solved="Building",
        tone_preference="professional",
        customer_pain_points=[],
        customer_questions=[],
    )


def test_legacy_mode_runs_in_process_with_num_posts():
    project = _project()
    inner = AsyncMock(return_value={"posts_created": 7, "posts_failed": 0})
    with (
        patch.object(gs.crud, "get_project", return_value=project),
        patch.object(gs.crud, "get_client", return_value=_client()),
        patch.object(gs.GeneratorService, "_generate_with_template_quantities", inner),
    ):
        asyncio.run(
            gs.GeneratorService().generate_all_posts(
                db=MagicMock(), project_id="proj-1", client_id="client-1", run_id="run-1"
            )
        )

    inner.assert_awaited_once()
    kwargs = inner.await_args.kwargs
    assert kwargs["template_quantities"] is None
    assert kwargs["num_posts"] == 7  # falls back to project.num_posts
    assert kwargs["run_id"] == "run-1"


def test_legacy_mode_no_longer_shells_out_to_the_cli():
    assert not hasattr(gs, "cli_executor")
    assert not hasattr(gs.GeneratorService, "_create_brief_file")


class _FakeAgent:
    """Stands in for ContentGeneratorAgent; records how it was built and called."""

    instances: list = []

    def __init__(self, **kwargs):
        self.init_kwargs = kwargs
        self.generate_kwargs = None
        _FakeAgent.instances.append(self)

    async def generate_posts_async(self, **kwargs):
        self.generate_kwargs = kwargs
        return []


def _run_in_process(**kw):
    _FakeAgent.instances = []
    db = MagicMock()
    with patch("src.agents.content_generator.ContentGeneratorAgent", _FakeAgent):
        coro = gs.GeneratorService()._generate_with_template_quantities(
            db=db, project=_project(), client=_client(), **kw
        )
        with pytest.raises(Exception, match="no posts"):
            asyncio.run(coro)
    return _FakeAgent.instances[0], db


def test_in_process_legacy_generation_gets_research_wiring_and_num_posts():
    agent, db = _run_in_process(template_quantities=None, num_posts=7)

    # Research injection needs the DB session on the agent and client_id on the brief.
    assert agent.init_kwargs["backend_session"] is db
    assert agent.generate_kwargs["client_brief"].client_id == "client-1"
    assert agent.generate_kwargs["template_quantities"] is None
    assert agent.generate_kwargs["num_posts"] == 7


def test_a_run_that_generates_zero_posts_fails_instead_of_succeeding_bug_264():
    # Previously only the CLI path raised on zero posts; the in-process path logged a
    # warning and reported success with 0 posts, so the router never refunded.
    _agent, db = _run_in_process(template_quantities={1: 2})
    db.commit.assert_not_called()


# ---- What the deleted CLI-path tests protected, now asserted on the shared path ----

_ERR = "[ERROR: Failed to generate post - Error code: 404 - model was not found]"


def _gen_post(content: str):
    from src.models.client_brief import Platform

    return SimpleNamespace(
        content=content,
        has_cta=True,
        target_platform=Platform.LINKEDIN,
        template_id=1,
        template_name="Problem Recognition",
        variant=1,
        word_count=len(content.split()),
        twitter_share_copy=None,
    )


def _no_llm_cta(_self, posts):
    """CTAValidator falls back to a live LLM call; every test post has a CTA."""
    return ["direct"] * len(posts)


_CTA = "src.validators.cta_validator.CTAValidator._extract_cta_types"


def _run_with_posts(posts):
    class _Agent(_FakeAgent):
        async def generate_posts_async(self, **kwargs):
            return posts

    db = MagicMock()
    db.added = []
    db.add.side_effect = db.added.append
    with (
        patch("src.agents.content_generator.ContentGeneratorAgent", _Agent),
        patch(_CTA, _no_llm_cta),
    ):
        result = asyncio.run(
            gs.GeneratorService()._generate_with_template_quantities(
                db=db, project=_project(), client=_client(), template_quantities=None, num_posts=2
            )
        )
    return result, db


def test_mixed_run_succeeds_with_the_error_post_flagged_as_a_placeholder_bug_271():
    result, db = _run_with_posts([_gen_post("A real post. Comment below."), _gen_post(_ERR)])
    assert result["posts_created"] == 2
    assert result["placeholder_count"] == 1  # router turns this into a "partial" run
    real, err = db.added
    assert real.status == "approved" and not real.is_placeholder
    assert err.is_placeholder is True and err.status == "flagged"
    db.commit.assert_called()


def test_run_where_every_post_errored_fails_before_commit_bug_271():
    class _Agent(_FakeAgent):
        async def generate_posts_async(self, **kwargs):
            return [_gen_post(_ERR), _gen_post(_ERR)]

    db = MagicMock()
    with (
        patch("src.agents.content_generator.ContentGeneratorAgent", _Agent),
        patch(_CTA, _no_llm_cta),
    ):
        with pytest.raises(Exception, match="every post failed"):
            asyncio.run(
                gs.GeneratorService()._generate_with_template_quantities(
                    db=db, project=_project(), client=_client(), template_quantities=None
                )
            )
    db.commit.assert_not_called()
    db.rollback.assert_called()
