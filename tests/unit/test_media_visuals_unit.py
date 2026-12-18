"""MEDIA-WIZARD-01: unit-level branches of visuals.py and availability.py.

The integration suite (test_media_visuals.py) covers the request flows; these
cover the parsing, fallback and failure branches it doesn't reach.
"""

import json
from types import SimpleNamespace

import pytest

from backend.services.media import availability, visuals
from backend.services.media.storage import StorageError

# ── availability ──────────────────────────────────────────────────────────────


def test_unknown_pipeline_is_unavailable(monkeypatch):
    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    assert availability.pipeline_availability("no_such_pipeline") == (False, [])


def test_premium_cinematic_request_is_unavailable(monkeypatch):
    # _build_cinematic rejects premium (Veo) up front; availability must agree.
    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    assert availability.is_available("cinematic", {"prompt": "x", "quality": "premium"}) is False


def test_provider_without_declared_keys_fails_closed(monkeypatch):
    monkeypatch.delenv("MEDIA_DRY_RUN", raising=False)
    monkeypatch.setattr(availability, "PROVIDER_ENV_KEYS", {})
    assert availability.pipeline_availability("gen_image") == (False, [])
    entry = availability.availability_for(is_admin=True)["gen_image"]
    # No missing key to name: admins get the generic reason too.
    assert entry == {
        "available": False,
        "reason": availability.GENERIC_REASON,
        "missing_env": None,
    }


# ── prompt parsing ────────────────────────────────────────────────────────────


def test_parse_prompts_accepts_a_fenced_block_and_skips_bad_entries():
    raw = (
        "```json\n"
        + json.dumps(
            {
                "prompts": [
                    {"post_id": "a", "prompt": "  a lighthouse  "},
                    {"post_id": "b"},
                    "junk",
                    {"prompt": "no id"},
                ]
            }
        )
        + "\n```"
    )
    assert visuals._parse_prompts(raw) == {"a": "a lighthouse"}


def test_parse_prompts_caps_length():
    raw = json.dumps({"prompts": [{"post_id": "a", "prompt": "x" * 5000}]})
    assert len(visuals._parse_prompts(raw)["a"]) == visuals.MAX_PROMPT_CHARS


@pytest.mark.parametrize("raw", ["", "no braces here", "{not json}"])
def test_parse_prompts_rejects_unreadable_answers(raw):
    with pytest.raises(visuals.VisualsError) as e:
        visuals._parse_prompts(raw)
    assert e.value.status_code == 502


def test_fallback_prompt_uses_the_first_line_and_bans_text():
    post = SimpleNamespace(content="Ship faster.\nSecond line.")
    prompt = visuals._fallback_prompt(post)
    assert "Ship faster." in prompt and "Second line" not in prompt
    assert "no text" in prompt.lower()


def test_size_for_platform():
    assert visuals.size_for("Pinterest") == (768, 1344)
    assert visuals.size_for(None) == visuals.DEFAULT_SIZE
    assert visuals.size_for("unknown") == visuals.DEFAULT_SIZE


# ── brand context ─────────────────────────────────────────────────────────────


def test_brand_context_combines_archetype_and_research(monkeypatch):
    import backend.services.research_context_builder as rcb

    monkeypatch.setattr(rcb, "get_brand_archetype_from_research", lambda db, cid: "Guide")
    monkeypatch.setattr(
        rcb, "build_research_context", lambda db, cid: {"formatted_text": "Voice: warm. " * 400}
    )
    ctx = visuals._brand_context(None, "client-1")
    assert ctx.startswith("Brand archetype: Guide")
    assert len(ctx) <= len("Brand archetype: Guide\n") + 2000


def test_brand_context_is_empty_without_a_client():
    assert visuals._brand_context(None, None) == ""


def test_brand_context_failure_is_not_fatal(monkeypatch):
    import backend.services.research_context_builder as rcb

    def boom(db, cid):
        raise RuntimeError("research store down")

    monkeypatch.setattr(rcb, "get_brand_archetype_from_research", boom)
    assert visuals._brand_context(None, "client-1") == ""


# ── submit guards, refund and signing failures ────────────────────────────────


def test_submit_rejects_empty_and_oversized_batches(monkeypatch):
    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    user = SimpleNamespace(id="u1")
    with pytest.raises(visuals.VisualsError) as e:
        visuals.submit_visuals(None, user, [])
    assert e.value.status_code == 400
    too_many = [
        visuals.VisualItem(post_id=f"p{i}", prompt="x") for i in range(visuals.MAX_BATCH + 1)
    ]
    with pytest.raises(visuals.VisualsError) as e:
        visuals.submit_visuals(None, user, too_many)
    assert e.value.status_code == 400


def test_owned_posts_rejects_an_empty_list():
    with pytest.raises(visuals.VisualsError) as e:
        visuals.owned_posts(None, SimpleNamespace(id="u1"), [])
    assert e.value.status_code == 400


class _FailingRefundDB:
    """A session whose conditional UPDATE wins but whose refund then fails."""

    def __init__(self):
        self.rolled_back = False

    def execute(self, stmt):
        return SimpleNamespace(rowcount=1)

    def rollback(self):
        self.rolled_back = True


def test_refund_failure_rolls_back_for_the_next_sweep(monkeypatch):
    from backend.services import credit_service

    def boom(*a, **k):
        raise RuntimeError("ledger unavailable")

    monkeypatch.setattr(credit_service, "refund_credits", boom)
    db = _FailingRefundDB()
    assert visuals._refund_one(db, "job-1", "user-1", 10) is False
    assert db.rolled_back is True


def test_unsignable_thumbnail_reads_as_none(monkeypatch):
    def boom(url):
        raise StorageError("storage down")

    monkeypatch.setattr(visuals, "signed_url_for", boom)
    assert visuals._signed(SimpleNamespace(id="a1", url="media/x.png")) is None
    assert visuals._signed(None) is None
