"""Fixed alert copy (NOTIFICATIONS spec §8.5) — strings must match character for character."""

import pytest

from backend.services.notification_copy import render
from backend.services.notifications import EVENT_TYPES

CASES = [
    (
        "publish_failed",
        dict(platform="linkedin", client="Acme", n=3),
        "A scheduled post didn't publish",
        "Your LinkedIn post for Acme couldn't be published after 3 tries. "
        "Open it to check the connection and try again.",
    ),
    (
        "publish_outcome_unknown",
        dict(platform="twitter", client="Acme"),
        "Check whether your post went out",
        "We sent your Twitter / X post for Acme but couldn't confirm it was published. "
        "Check Twitter / X before retrying, so it isn't posted twice.",
    ),
    (
        "publish_succeeded",
        dict(platform="bluesky", client="Acme"),
        "Post published",
        "Your Bluesky post for Acme is live.",
    ),
    (
        "generation_finished",
        dict(count=30, project="Launch"),
        "Content is ready",
        "30 posts for Launch are ready to review.",
    ),
    (
        "generation_failed",
        dict(project="Launch", refunded=True),
        "Generation didn't finish",
        "Generating posts for Launch failed. Any credits it used were refunded. "
        "Try again from the project.",
    ),
    (
        "media_finished",
        dict(kind="image", project="Launch", client="Acme"),
        "Your image is ready",
        "The image for Launch finished.",
    ),
    (
        "media_failed",
        dict(kind="video", project="Launch", refunded=True),
        "Your video couldn't be made",
        "The video for Launch failed. Any credits it used were refunded.",
    ),
    (
        "credits_low",
        dict(balance=42),
        "Credits are running low",
        "Your workspace has 42 credits left. Add credits so scheduled work doesn't stop.",
    ),
    (
        "credits_expiring",
        dict(amount=250, date="Dec 28, 2026"),
        "Credits expire soon",
        "250 credits expire on Dec 28, 2026. Use them before then.",
    ),
]


def test_cases_cover_every_event():
    assert {c[0] for c in CASES} == set(EVENT_TYPES)


@pytest.mark.parametrize("event,fields,title,body", CASES)
def test_render_every_event_matches_spec_copy(event, fields, title, body):
    assert render(event, **fields) == (title, body)


def test_render_ignores_unknown_keys():
    assert render("publish_succeeded", platform="linkedin", client="A", bogus=1)[0] == (
        "Post published"
    )


def test_render_fallbacks():
    # No client (an account-level post): leave the client out, never "for your client" (#352)
    assert render("publish_succeeded", platform="linkedin")[1] == "Your LinkedIn post is live."
    assert render("publish_succeeded", platform="linkedin", client="  ")[1] == (
        "Your LinkedIn post is live."
    )
    assert render("publish_failed", platform="bluesky", n=3)[1] == (
        "Your Bluesky post couldn't be published after 3 tries. "
        "Open it to check the connection and try again."
    )
    assert render("publish_outcome_unknown", platform="twitter")[1] == (
        "We sent your Twitter / X post but couldn't confirm it was published. "
        "Check Twitter / X before retrying, so it isn't posted twice."
    )
    assert render("generation_finished", count=5)[1] == (
        "5 posts for your project are ready to review."
    )
    assert render("media_finished", kind="image")[1] == "The image for your project finished."
    # project, else client, else "your project"
    assert render("media_finished", kind="image", client="Acme")[1] == (
        "The image for Acme finished."
    )


def test_render_unknown_platform_capitalised():
    assert render("publish_succeeded", platform="mastodon", client="A")[1] == (
        "Your Mastodon post for A is live."
    )


def test_render_kind_words():
    assert render("media_finished", kind="GEN_IMAGE")[0] == "Your image is ready"
    assert render("media_finished", kind="talking_head")[0] == "Your video is ready"


def test_render_refund_clause_toggle():
    off = render("generation_failed", project="P")[1]
    on = render("generation_failed", project="P", refunded=True)[1]
    assert "refunded" not in off and "refunded" in on
    assert off == "Generating posts for P failed. Try again from the project."
    assert render("media_failed", kind="image", project="P")[1] == "The image for P failed."
    assert "refunded" in render("media_failed", kind="image", project="P", refunded=True)[1]


def test_render_unknown_event_raises():
    with pytest.raises(ValueError):
        render("nope")


def test_render_kind_does_not_match_bare_head():
    assert render("media_finished", kind="overhead_shot")[0] == "Your media is ready"
    assert render("media_finished", kind="headline")[0] == "Your media is ready"
