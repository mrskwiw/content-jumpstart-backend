#!/usr/bin/env python3
"""
Keep the vendored provisioning schema in sync with the authoritative one (Bug #239).

The authoritative schema, ``../scripts/schema.sql``, is what ``provision_customer.py``
applies to every new customer database. It lives at the repo *root*, outside this
git repo, so a CI checkout never has it and the schema-drift gate used to SKIP on
every run, validating nothing.

``backend/schema/schema.sql`` is a tracked copy that CI checks against instead.
A copy is only useful while it is identical to the source, so this check fails
whenever the two differ. It runs as a pre-commit hook on developer machines, where
the root file exists. Where it does not (CI), there is nothing to compare and the
check says so and passes.

Usage::

    python scripts/check_schema_vendored.py     # exit 1 if the copy is stale
"""

from __future__ import annotations

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
AUTHORITATIVE = _PROJECT_ROOT.parent / "scripts" / "schema.sql"
VENDORED = _PROJECT_ROOT / "backend" / "schema" / "schema.sql"


def _normalized(path: Path) -> str:
    """File text with line endings normalized, so a CRLF checkout is not 'drift'."""
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def check(authoritative: Path, vendored: Path) -> tuple[int, str]:
    """Compare the two schema files.

    Args:
        authoritative: The source of truth (``../scripts/schema.sql``).
        vendored: The tracked copy CI checks (``backend/schema/schema.sql``).

    Returns:
        ``(exit_code, message)``: 0 when in sync or when there is no source to
        compare against, 1 when the copy is missing or stale.
    """
    if not vendored.is_file():
        return 1, f"FAIL: vendored schema missing: {vendored}"
    if not authoritative.is_file():
        return 0, (
            f"SKIP: authoritative schema not present ({authoritative}); "
            "nothing to compare the vendored copy against in this checkout."
        )
    if _normalized(authoritative) != _normalized(vendored):
        return 1, (
            "FAIL: backend/schema/schema.sql is out of date with ../scripts/schema.sql.\n"
            "      Refresh it (from project/):  cp ../scripts/schema.sql backend/schema/schema.sql"
        )
    return 0, "OK: vendored schema matches ../scripts/schema.sql"


def main() -> int:
    code, message = check(AUTHORITATIVE, VENDORED)
    print(message)
    return code


if __name__ == "__main__":
    sys.exit(main())
