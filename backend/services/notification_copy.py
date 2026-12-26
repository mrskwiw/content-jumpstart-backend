"""Fixed alert copy for personal notifications (NOTIFICATIONS spec §8.5).

Every alert's title and body come from here and nowhere else. No provider text, post
text or exception text ever reaches a notification: only names and counts.
"""

from typing import Any, Callable

FALLBACK_PROJECT = "your project"

# Mirror of the frontend ``PLATFORM_LABELS``
# (operator-dashboard/src/pages/Distribution/platformLabels.ts). Keep in sync.
PLATFORM_LABELS: dict[str, str] = {
    "linkedin": "LinkedIn",
    "twitter": "Twitter / X",
    "facebook": "Facebook",
    "instagram": "Instagram",
    "tiktok": "TikTok",
    "youtube": "YouTube",
    "bluesky": "Bluesky",
    "threads": "Threads",
    "pinterest": "Pinterest",
}

_REFUND_CLAUSE = " Any credits it used were refunded."


def platform_label(platform: Any) -> str:
    """Display name for a backend platform id; unknown ids come back capitalised."""
    raw = str(platform or "").strip()
    if not raw:
        return "the platform"
    return PLATFORM_LABELS.get(raw.lower(), raw.capitalize())


def _name(value: Any, fallback: str) -> str:
    """A non-blank string, else ``fallback``."""
    text = str(value).strip() if value is not None else ""
    return text or fallback


def _kind(value: Any) -> str:
    """A readable media kind word: ``image`` or ``video`` (anything else: ``media``)."""
    raw = str(value or "").lower()
    if "image" in raw:
        return "image"
    if "video" in raw or "talking" in raw:
        return "video"
    return "media"


def _publish(fields: dict[str, Any]) -> tuple[str, str, str]:
    """``(platform label, " for <client>" or "", n)`` for the three publish alerts.

    A post with no client (an account-level post, or a client outside the recipient's
    team) leaves the client out rather than saying "for your client" (BUGS #352).
    """
    client = _name(fields.get("client"), "")
    return (
        platform_label(fields.get("platform")),
        f" for {client}" if client else "",
        str(fields.get("n", "several")),
    )


def _publish_failed(f: dict[str, Any], refunded: bool) -> tuple[str, str]:
    platform, for_client, n = _publish(f)
    return (
        "A scheduled post didn't publish",
        f"Your {platform} post{for_client} couldn't be published after {n} tries. "
        "Open it to check the connection and try again.",
    )


def _publish_unknown(f: dict[str, Any], refunded: bool) -> tuple[str, str]:
    platform, for_client, _ = _publish(f)
    return (
        "Check whether your post went out",
        f"We sent your {platform} post{for_client} but couldn't confirm it was published. "
        f"Check {platform} before retrying, so it isn't posted twice.",
    )


def _publish_ok(f: dict[str, Any], refunded: bool) -> tuple[str, str]:
    platform, for_client, _ = _publish(f)
    return "Post published", f"Your {platform} post{for_client} is live."


def _generation_finished(f: dict[str, Any], refunded: bool) -> tuple[str, str]:
    project = _name(f.get("project"), FALLBACK_PROJECT)
    return "Content is ready", f"{f.get('count', 'Your')} posts for {project} are ready to review."


def _generation_failed(f: dict[str, Any], refunded: bool) -> tuple[str, str]:
    project = _name(f.get("project"), FALLBACK_PROJECT)
    clause = _REFUND_CLAUSE if refunded else ""
    return (
        "Generation didn't finish",
        f"Generating posts for {project} failed.{clause} Try again from the project.",
    )


def _media_finished(f: dict[str, Any], refunded: bool) -> tuple[str, str]:
    kind = _kind(f.get("kind"))
    where = _name(f.get("project") or f.get("client"), FALLBACK_PROJECT)
    return f"Your {kind} is ready", f"The {kind} for {where} finished."


def _media_failed(f: dict[str, Any], refunded: bool) -> tuple[str, str]:
    kind = _kind(f.get("kind"))
    where = _name(f.get("project") or f.get("client"), FALLBACK_PROJECT)
    clause = _REFUND_CLAUSE if refunded else ""
    return f"Your {kind} couldn't be made", f"The {kind} for {where} failed.{clause}"


def _credits_low(f: dict[str, Any], refunded: bool) -> tuple[str, str]:
    return (
        "Credits are running low",
        f"Your workspace has {f.get('balance', 'few')} credits left. "
        "Add credits so scheduled work doesn't stop.",
    )


def _credits_expiring(f: dict[str, Any], refunded: bool) -> tuple[str, str]:
    return (
        "Credits expire soon",
        f"{f.get('amount', 'Some')} credits expire on {f.get('date', 'soon')}. "
        "Use them before then.",
    )


_RENDERERS: dict[str, Callable[[dict[str, Any], bool], tuple[str, str]]] = {
    "publish_failed": _publish_failed,
    "publish_outcome_unknown": _publish_unknown,
    "publish_succeeded": _publish_ok,
    "generation_finished": _generation_finished,
    "generation_failed": _generation_failed,
    "media_finished": _media_finished,
    "media_failed": _media_failed,
    "credits_low": _credits_low,
    "credits_expiring": _credits_expiring,
}


def render(event_type: str, **fields: Any) -> tuple[str, str]:
    """Return the fixed ``(title, body)`` for an event.

    Args:
        event_type: One of the nine event types in spec §7.
        **fields: Values for the placeholders (``platform``, ``client``, ``project``,
            ``n``, ``count``, ``kind``, ``balance``, ``amount``, ``date``) and
            ``refunded`` (bool, default False) for ``generation_failed`` / ``media_failed``.
            Unknown keys are ignored. A missing client is left out of the publish
            alerts; a missing project falls back to ``your project``.

    Raises:
        ValueError: ``event_type`` is not a known event.
    """
    refunded = bool(fields.pop("refunded", False))
    try:
        renderer = _RENDERERS[event_type]
    except KeyError:
        raise ValueError(f"Unknown notification event type: {event_type!r}") from None
    return renderer(fields, refunded)
