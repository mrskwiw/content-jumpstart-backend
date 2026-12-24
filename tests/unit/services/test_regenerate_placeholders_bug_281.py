"""BUGS #281: regeneration saved ``[ERROR: …]`` placeholder text as an approved post.

``regenerate_posts`` copied every returned post's content over the original and set
``status="approved"``, ``flags=None``. When the provider failed, a good post was
replaced by error text and shown as approved content (the #271 failure mode). The
service also swallowed every exception and returned ``{"status": "failed"}``, so the
router marked the run succeeded and never refunded.
"""

import asyncio
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock, patch


from backend.services import generator_service as gs

_ERR = "[ERROR: Failed to generate post - Error code: 529 - overloaded]"


def _original(pid: str):
    return SimpleNamespace(
        id=pid,
        template_id="1",
        target_platform="linkedin",
        content=f"good original {pid}",
        ai_draft_content=f"good original {pid}",
        word_count=3,
        has_cta=True,
        status="approved",
        flags=None,
    )


def _agent_returning(new_contents):
    class _Agent:
        def __init__(self, **_kw):
            pass

        async def generate_posts_async(self, **_kw):
            return [
                SimpleNamespace(content=c, word_count=len(c.split()), has_cta=True)
                for c in new_contents
            ]

    return _Agent


class _FailingAgent:
    def __init__(self, **_kw):
        pass

    async def generate_posts_async(self, **_kw):
        raise RuntimeError("provider down")


def _regen(originals, agent_cls):
    """Run regenerate_posts with crud and the generator stubbed; return (db, outcome)."""
    db = MagicMock()
    db.query.return_value.filter.return_value.all.return_value = originals
    project = SimpleNamespace(id="proj-1", client_id="client-1", tone=None)
    client = SimpleNamespace(
        id="client-1",
        name="Acme",
        business_description="We build things.",
        ideal_customer="Builders",
        main_problem_solved="Building",
        tone_preference="professional",
        customer_pain_points=[],
        customer_questions=[],
    )
    with (
        patch.object(gs.crud, "get_project", return_value=project),
        patch.object(gs.crud, "get_client", return_value=client),
        patch("src.agents.content_generator.ContentGeneratorAgent", agent_cls),
        # The MagicMock db can't serve the instance web-search read (Task 23).
        patch.object(gs, "_instance_search_scope", lambda _db: nullcontext()),
    ):
        try:
            outcome = asyncio.run(
                gs.GeneratorService().regenerate_posts(
                    db=db, project_id="proj-1", post_ids=[p.id for p in originals]
                )
            )
        except Exception as e:  # noqa: BLE001 - the tests assert on the raised error
            outcome = e
    return db, outcome


def test_an_errored_regeneration_leaves_the_original_post_untouched():
    a, b = _original("post-a"), _original("post-b")
    db, result = _regen([a, b], _agent_returning(["A fresh, better post. Comment below.", _ERR]))

    assert result["posts_regenerated"] == 1
    assert result["posts_failed"] == 1
    assert a.content == "A fresh, better post. Comment below."
    assert b.content == "good original post-b"  # not overwritten with error text
    assert b.status == "approved"
    db.commit.assert_called_once()


def test_regeneration_where_every_post_errored_fails_so_the_router_refunds():
    a = _original("post-a")
    db, outcome = _regen([a], _agent_returning([_ERR]))

    assert isinstance(outcome, Exception)
    assert "every post failed" in str(outcome)
    assert a.content == "good original post-a"
    db.commit.assert_not_called()


def test_a_generator_exception_propagates_so_the_router_refunds():
    db, outcome = _regen([_original("post-a")], _FailingAgent)

    assert isinstance(outcome, RuntimeError)
    assert "provider down" in str(outcome)
    db.rollback.assert_called()
    db.commit.assert_not_called()


def test_a_regenerated_placeholder_is_no_longer_a_placeholder():
    """Codex review of ef62b85: the post was billed but still dropped from export."""
    placeholder = _original("post-p")
    placeholder.is_placeholder = True
    placeholder.status = "flagged"
    placeholder.flags = ["placeholder"]
    _db, result = _regen([placeholder], _agent_returning(["Real content now. Reply below."]))

    assert result["posts_regenerated"] == 1
    assert placeholder.is_placeholder is False
    assert placeholder.flags is None
