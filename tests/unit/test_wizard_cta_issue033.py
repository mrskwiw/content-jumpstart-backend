"""issue-033: question endings count as CTAs even with a hashtag tail; the client's
main CTA reaches the generation prompt. No LLM calls are made."""

import pytest

from src.agents.content_generator import ContentGeneratorAgent
from src.models.client_brief import ClientBrief, Platform, TonePreference
from src.models.post import Post
from src.validators.cta_validator import CTAValidator


def _post(content: str) -> Post:
    return Post(content=content, template_id=1, template_name="T1", client_name="Test")


def test_question_ending_counts_as_cta():
    types = CTAValidator()._extract_cta_types(
        [_post("Body about the front desk.\n\nWhat is the one task you would automate first?")]
    )
    assert types == ["engagement_question"]


def test_question_ending_with_hashtag_tail_counts_as_cta():
    """Hashtags are appended after QA; they must not hide the closing question."""
    types = CTAValidator()._extract_cta_types(
        [_post("Body.\n\nWhat would you automate first?\n\n#Automation #FrontDesk")]
    )
    assert types == ["engagement_question"]


def test_imperative_cta_with_hashtag_tail_counts_as_cta():
    types = CTAValidator()._extract_cta_types(
        [_post("Body.\n\nBook a free demo today.\n\n#Automation #FrontDesk")]
    )
    assert types[0] != "no_cta"


def test_plain_statement_without_cta_still_fails():
    for content in (
        "Body about the front desk.\n\nFront desks are busy places.",
        "Body.\n\nFront desks are busy places.\n\n#Automation #FrontDesk",
    ):
        assert CTAValidator()._extract_cta_types([_post(content)]) == ["no_cta"]


@pytest.fixture
def brief() -> ClientBrief:
    return ClientBrief(
        company_name="Test Company",
        business_description="We test things",
        ideal_customer="Software developers",
        main_problem_solved="Testing complexity",
        customer_pain_points=["Slow tests", "Flaky tests"],
        brand_personality=[TonePreference.DIRECT],
        main_cta="Book a free demo",
        target_platforms=[Platform.LINKEDIN],
    )


def test_client_main_cta_reaches_prompt(brief: ClientBrief):
    prompt = ContentGeneratorAgent()._build_system_prompt(brief, Platform.LINKEDIN)
    assert "Book a free demo" in prompt
    assert "CALL-TO-ACTION" in prompt


def test_prompt_without_main_cta_has_no_cta_block(brief: ClientBrief):
    brief.main_cta = None
    prompt = ContentGeneratorAgent()._build_system_prompt(brief, Platform.LINKEDIN)
    assert "CLIENT'S MAIN CALL-TO-ACTION" not in prompt
