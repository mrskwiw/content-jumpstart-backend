"""
Every foreign key's column type must match the column it references (BUGS #269).

SQLite (the test DB) ignores FK type mismatches, so `settings.user_id INTEGER ->
users.id VARCHAR` passed every test while making `create_all` fail outright on a
fresh PostgreSQL database. This guard checks the ORM metadata directly.
"""

import backend.models  # noqa: F401  — registers every model on Base.metadata
from backend.database import Base


def _type_family(column) -> str:
    """Collapse SQLAlchemy types to the family PostgreSQL compares FKs on."""
    python_type = column.type.python_type
    return python_type.__name__


def test_foreign_key_types_match_their_targets():
    mismatches = []
    for table in Base.metadata.sorted_tables:
        for column in table.columns:
            for fk in column.foreign_keys:
                target = fk.column
                if _type_family(column) != _type_family(target):
                    mismatches.append(
                        f"{table.name}.{column.name} ({column.type}) -> "
                        f"{target.table.name}.{target.name} ({target.type})"
                    )
    assert mismatches == []
