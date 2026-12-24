"""mask_email: audit rows never carry a full invitee address (QA #335 issue-052)."""

import pytest

from backend.services.audit_service import mask_email


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("jane@example.com", "j***@example.com"),
        ("J.Doe+tag@Example.COM", "J***@Example.COM"),
        ("a@x.io", "a***@x.io"),  # one-character local part
        ("  bob@example.com ", "b***@example.com"),
    ],
)
def test_masks_first_char_and_keeps_domain(raw, expected):
    assert mask_email(raw) == expected


@pytest.mark.parametrize("raw", ["", "no-at-sign", "@nolocal.com", "nodomain@", "   "])
def test_malformed_address_reveals_nothing(raw):
    assert mask_email(raw) == "***"
