"""Bug #306: startup warning when MEDIA_WEBHOOK_SECRET is unset."""

import logging

import pytest

from backend.services.media.orchestrator import (
    check_webhook_secret_configured,
    verify_webhook_signature,
)

LOGGER = "backend.services.media.orchestrator"


def test_no_warning_when_secret_is_set(monkeypatch, caplog):
    monkeypatch.setenv("MEDIA_WEBHOOK_SECRET", "s3cret")
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert check_webhook_secret_configured() is None
    assert not caplog.records


@pytest.mark.parametrize("secret", [None, "", "   "])
def test_dry_run_warns_about_unsigned_callbacks(monkeypatch, caplog, secret):
    if secret is None:
        monkeypatch.delenv("MEDIA_WEBHOOK_SECRET", raising=False)
    else:
        monkeypatch.setenv("MEDIA_WEBHOOK_SECRET", secret)
    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        message = check_webhook_secret_configured()
    assert message and "UNSIGNED" in message
    assert any(
        r.levelno == logging.WARNING and "MEDIA_WEBHOOK_SECRET" in r.getMessage()
        for r in caplog.records
    )


def test_non_dry_run_warning_is_more_emphatic(monkeypatch, caplog):
    monkeypatch.delenv("MEDIA_WEBHOOK_SECRET", raising=False)
    monkeypatch.setenv("MEDIA_DRY_RUN", "false")
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        message = check_webhook_secret_configured()
    assert message and "NOT SET" in message and "rejected" in message
    assert any(r.levelno == logging.WARNING for r in caplog.records)


def test_dry_run_escape_hatch_is_preserved(monkeypatch):
    monkeypatch.delenv("MEDIA_WEBHOOK_SECRET", raising=False)
    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    assert verify_webhook_signature(b"{}", None) is True
    monkeypatch.setenv("MEDIA_DRY_RUN", "false")
    assert verify_webhook_signature(b"{}", None) is False
