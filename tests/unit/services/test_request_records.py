"""MEDIA-FOLLOWUPS C: request_records claims and the 10-minute duplicate window.

``claim`` takes a key before any work (so Claude is never called twice for one
key) and ``check_duplicate`` refuses an identical request sent under another key
within ``DUPLICATE_WINDOW``. Runs on the unit SQLite fixture.
"""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, inspect, text

from backend.models import RequestRecord
from backend.services import request_records as rr

SCOPE = "image_posts"


def _claim(db, user_id, key, h="h1", result_ref=None):
    return rr.claim(db, user_id=user_id, scope=SCOPE, key=key, req_hash=h, result_ref=result_ref)


def _record(db, user_id, key):
    db.expire_all()
    return db.get(RequestRecord, rr.record_id(user_id, SCOPE, key))


def _age(db, user_id, key, minutes):
    rec = _record(db, user_id, key)
    past = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    rec.created_at = past
    rec.updated_at = past
    db.commit()


def test_constants_match_the_decisions():
    assert rr.DUPLICATE_WINDOW == timedelta(minutes=10)
    assert rr.STALE_CLAIM == timedelta(minutes=15)


def test_claim_new(db_session, sample_user):
    assert _claim(db_session, sample_user.id, "key-a", result_ref="run-a") is None
    rec = _record(db_session, sample_user.id, "key-a")
    assert rec.status == "in_progress"
    assert rec.scope == SCOPE
    assert rec.request_hash == "h1"
    assert rec.result_ref == "run-a"
    assert rec.idempotency_key == "key-a"


def test_claim_is_committed_on_its_own(db_session, sample_user):
    _claim(db_session, sample_user.id, "key-a")
    db_session.rollback()  # the caller's later rollback can't undo the claim
    assert _record(db_session, sample_user.id, "key-a") is not None


def test_claim_replay_completed(db_session, sample_user):
    _claim(db_session, sample_user.id, "key-a")
    rr.complete(db_session, rr.record_id(sample_user.id, SCOPE, "key-a"), "run-a")
    db_session.commit()
    existing = _claim(db_session, sample_user.id, "key-a")
    assert existing is not None
    assert existing.status == "completed"
    assert existing.result_ref == "run-a"


def test_claim_in_progress_raises(db_session, sample_user):
    _claim(db_session, sample_user.id, "key-a")
    with pytest.raises(rr.InProgress):
        _claim(db_session, sample_user.id, "key-a")


def test_claim_reclaims_failed(db_session, sample_user):
    _claim(db_session, sample_user.id, "key-a", h="old")
    rr.fail(db_session, rr.record_id(sample_user.id, SCOPE, "key-a"))
    assert _record(db_session, sample_user.id, "key-a").status == "failed"
    assert _claim(db_session, sample_user.id, "key-a", h="new") is None
    rec = _record(db_session, sample_user.id, "key-a")
    assert rec.status == "in_progress"
    assert rec.request_hash == "new"


def test_claim_reclaims_stale_in_progress(db_session, sample_user):
    _claim(db_session, sample_user.id, "key-a")
    _age(db_session, sample_user.id, "key-a", minutes=16)
    assert _claim(db_session, sample_user.id, "key-a") is None
    rec = _record(db_session, sample_user.id, "key-a")
    assert rec.status == "in_progress"
    created = rec.created_at.replace(tzinfo=rec.created_at.tzinfo or timezone.utc)
    assert datetime.now(timezone.utc) - created < timedelta(minutes=1)


def test_fresh_in_progress_is_not_stale(db_session, sample_user):
    _claim(db_session, sample_user.id, "key-a")
    _age(db_session, sample_user.id, "key-a", minutes=14)
    with pytest.raises(rr.InProgress):
        _claim(db_session, sample_user.id, "key-a")


def test_keys_are_per_user_and_scope(db_session, sample_user):
    _claim(db_session, sample_user.id, "key-a")
    assert (
        rr.claim(db_session, user_id=sample_user.id, scope="visuals", key="key-a", req_hash="h1")
        is None
    )


def test_claim_without_a_key_generates_one(db_session, sample_user):
    assert rr.claim(db_session, user_id=sample_user.id, scope=SCOPE, key=None, req_hash="h") is None
    assert rr.claim(db_session, user_id=sample_user.id, scope=SCOPE, key=None, req_hash="h") is None
    assert db_session.query(RequestRecord).count() == 2


def test_complete_joins_the_callers_transaction(db_session, sample_user):
    _claim(db_session, sample_user.id, "key-a")
    rr.complete(db_session, rr.record_id(sample_user.id, SCOPE, "key-a"), "run-a")
    db_session.rollback()  # the batch failed to commit: the record stays in progress
    assert _record(db_session, sample_user.id, "key-a").status == "in_progress"


def test_fail_commits_even_after_a_failed_transaction(db_session, sample_user):
    _claim(db_session, sample_user.id, "key-a")
    rr.complete(db_session, rr.record_id(sample_user.id, SCOPE, "key-a"), "run-a")
    rr.fail(db_session, rr.record_id(sample_user.id, SCOPE, "key-a"))  # discards the pending
    assert _record(db_session, sample_user.id, "key-a").status == "failed"


def _check(db, user_id, exclude_key, h="h1"):
    rr.check_duplicate(db, user_id=user_id, scope=SCOPE, req_hash=h, exclude_key=exclude_key)


def test_duplicate_within_window_raises_with_ref(db_session, sample_user):
    _claim(db_session, sample_user.id, "key-a", result_ref="run-a")
    rr.complete(db_session, rr.record_id(sample_user.id, SCOPE, "key-a"), "run-a")
    db_session.commit()
    _claim(db_session, sample_user.id, "key-b")
    with pytest.raises(rr.Duplicate) as e:
        _check(db_session, sample_user.id, "key-b")
    assert e.value.result_ref == "run-a"


def test_duplicate_after_window_ok(db_session, sample_user):
    _claim(db_session, sample_user.id, "key-a", result_ref="run-a")
    rr.complete(db_session, rr.record_id(sample_user.id, SCOPE, "key-a"), "run-a")
    db_session.commit()
    _age(db_session, sample_user.id, "key-a", minutes=11)
    _claim(db_session, sample_user.id, "key-b")
    _check(db_session, sample_user.id, "key-b")  # no raise


def test_in_progress_twin_is_a_duplicate_of_its_run(db_session, sample_user):
    _claim(db_session, sample_user.id, "key-a", result_ref="run-a")
    _claim(db_session, sample_user.id, "key-b")
    with pytest.raises(rr.Duplicate) as e:
        _check(db_session, sample_user.id, "key-b")
    assert e.value.result_ref == "run-a"


def test_in_progress_twin_without_a_ref_is_in_progress(db_session, sample_user):
    _claim(db_session, sample_user.id, "key-a")
    _claim(db_session, sample_user.id, "key-b")
    with pytest.raises(rr.InProgress):
        _check(db_session, sample_user.id, "key-b")


def test_a_later_claim_does_not_block_the_earlier_one(db_session, sample_user):
    """Two tabs: the first claimer proceeds, only the second is the duplicate."""
    _claim(db_session, sample_user.id, "key-a", result_ref="run-a")
    _claim(db_session, sample_user.id, "key-b", result_ref="run-b")
    _check(db_session, sample_user.id, "key-a")  # no raise
    with pytest.raises(rr.Duplicate):
        _check(db_session, sample_user.id, "key-b")


def test_failed_and_stale_records_are_not_duplicates(db_session, sample_user):
    _claim(db_session, sample_user.id, "key-a", result_ref="run-a")
    rr.fail(db_session, rr.record_id(sample_user.id, SCOPE, "key-a"))
    _claim(db_session, sample_user.id, "key-s", result_ref="run-s")
    _age(db_session, sample_user.id, "key-s", minutes=16)
    _claim(db_session, sample_user.id, "key-b")
    _check(db_session, sample_user.id, "key-b")  # no raise


def test_other_hashes_users_and_scopes_are_not_duplicates(db_session, sample_user):
    _claim(db_session, sample_user.id, "key-a", h="other", result_ref="run-a")
    rr.claim(db_session, user_id=sample_user.id, scope="visuals", key="key-v", req_hash="h1")
    _claim(db_session, sample_user.id, "key-b")
    _check(db_session, sample_user.id, "key-b")  # no raise


def test_hash_independent_of_key_order():
    a = rr.request_hash({"project_id": "p", "count": 3, "captions": True, "topics": ["x"]})
    b = rr.request_hash({"topics": ["x"], "captions": True, "count": 3, "project_id": "p"})
    assert a == b
    assert len(a) == 64
    assert a != rr.request_hash({"project_id": "p", "count": 4, "captions": True, "topics": ["x"]})


# ── migration: the table reaches fresh and upgraded databases ─────────────────


def test_table_exists_on_a_fresh_database():
    from backend.database import Base

    eng = create_engine("sqlite://")
    Base.metadata.create_all(eng)
    insp = inspect(eng)
    assert "request_records" in insp.get_table_names()
    cols = {c["name"] for c in insp.get_columns("request_records")}
    assert cols == {
        "id",
        "user_id",
        "scope",
        "idempotency_key",
        "request_hash",
        "status",
        "result_ref",
        "created_at",
        "updated_at",
    }
    uniques = [tuple(u["column_names"]) for u in insp.get_unique_constraints("request_records")]
    assert ("user_id", "scope", "idempotency_key") in uniques
    indexes = [tuple(i["column_names"]) for i in insp.get_indexes("request_records")]
    assert ("user_id", "scope", "request_hash", "created_at") in indexes


def test_table_is_added_to_an_upgraded_database():
    """An existing (pre-v11) database without the table gains it from create_all."""
    from backend.database import Base

    eng = create_engine("sqlite://")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT)"))
        c.execute(text("INSERT INTO users (id, email) VALUES ('u1', 'u1@example.com')"))
    Base.metadata.create_all(eng)  # what init_db runs on every boot
    insp = inspect(eng)
    assert "request_records" in insp.get_table_names()
    with eng.connect() as c:
        assert c.execute(text("SELECT count(*) FROM users")).scalar() == 1


def test_schema_mapping_v11_lists_the_table():
    import json
    from pathlib import Path

    import backend.migrations as migrations

    path = Path(migrations.__file__).parent / "schema_mapping.json"
    mapping = json.loads(path.read_text(encoding="utf-8"))
    assert mapping["current_version"] >= 11  # later versions build on it
    assert "request_records" in json.dumps(mapping["version_migrations"]["11"])


def test_schema_sql_creates_the_table():
    from pathlib import Path

    import backend

    sql = (Path(backend.__file__).parent / "schema" / "schema.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS request_records" in sql
    assert "UNIQUE (user_id, scope, idempotency_key)" in sql
    assert "ON request_records(user_id, scope, request_hash, created_at)" in sql
    assert "ALTER TABLE request_records" in sql


# ── review round 1: fail/complete only touch their own in-progress claim ──────


def _attempt(db, user_id, key, h="h1", result_ref=None):
    existing, attempt = rr.claim_attempt(
        db, user_id=user_id, scope=SCOPE, key=key, req_hash=h, result_ref=result_ref
    )
    assert existing is None
    return attempt


def test_claim_attempt_returns_the_claim_time_as_its_token(db_session, sample_user):
    attempt = _attempt(db_session, sample_user.id, "key-a")
    rec = _record(db_session, sample_user.id, "key-a")
    stored = rec.created_at.replace(tzinfo=rec.created_at.tzinfo or timezone.utc)
    assert stored == attempt


def test_claim_attempt_replay_has_no_token(db_session, sample_user):
    attempt = _attempt(db_session, sample_user.id, "key-a")
    rr.complete(db_session, rr.record_id(sample_user.id, SCOPE, "key-a"), "run-a", attempt=attempt)
    db_session.commit()
    existing, token = rr.claim_attempt(
        db_session, user_id=sample_user.id, scope=SCOPE, key="key-a", req_hash="h1"
    )
    assert existing is not None and existing.status == "completed"
    assert token is None


def test_fail_leaves_a_completed_record_completed(db_session, sample_user):
    attempt = _attempt(db_session, sample_user.id, "key-a")
    rid = rr.record_id(sample_user.id, SCOPE, "key-a")
    rr.complete(db_session, rid, "run-a", attempt=attempt)
    db_session.commit()
    rr.fail(db_session, rid, attempt=attempt)  # e.g. an error after the batch commit
    rr.fail(db_session, rid)  # and without a token
    rec = _record(db_session, sample_user.id, "key-a")
    assert rec.status == "completed"
    assert rec.result_ref == "run-a"


def _superseded(db, user_id, key):
    """A claims, goes stale, B reclaims: returns (A's token, B's token)."""
    old = _attempt(db, user_id, key, result_ref="run-x")
    _age(db, user_id, key, minutes=16)
    new = _attempt(db, user_id, key, result_ref="run-x")
    assert new != old
    return old, new


def test_fail_from_a_superseded_claim_leaves_the_newer_claim_alone(db_session, sample_user):
    old, _new = _superseded(db_session, sample_user.id, "key-a")
    rr.fail(db_session, rr.record_id(sample_user.id, SCOPE, "key-a"), attempt=old)
    assert _record(db_session, sample_user.id, "key-a").status == "in_progress"


def test_fail_from_a_superseded_claim_leaves_its_completed_batch_alone(db_session, sample_user):
    """The review's stale-takeover case: B completed, then A's work raises."""
    old, new = _superseded(db_session, sample_user.id, "key-a")
    rid = rr.record_id(sample_user.id, SCOPE, "key-a")
    rr.complete(db_session, rid, "run-x", attempt=new)
    db_session.commit()
    rr.fail(db_session, rid, attempt=old)
    assert _record(db_session, sample_user.id, "key-a").status == "completed"
    _claim(db_session, sample_user.id, "key-b")
    with pytest.raises(rr.Duplicate):  # the window still holds
        _check(db_session, sample_user.id, "key-b")


def test_fail_with_the_current_token_still_fails(db_session, sample_user):
    _old, new = _superseded(db_session, sample_user.id, "key-a")
    rr.fail(db_session, rr.record_id(sample_user.id, SCOPE, "key-a"), attempt=new)
    assert _record(db_session, sample_user.id, "key-a").status == "failed"


def test_complete_from_a_superseded_claim_raises_and_changes_nothing(db_session, sample_user):
    old, _new = _superseded(db_session, sample_user.id, "key-a")
    with pytest.raises(rr.ClaimLost):
        rr.complete(db_session, rr.record_id(sample_user.id, SCOPE, "key-a"), "run-z", attempt=old)
    db_session.rollback()
    rec = _record(db_session, sample_user.id, "key-a")
    assert rec.status == "in_progress"
    assert rec.result_ref == "run-x"


def test_complete_on_a_record_no_longer_in_progress_raises(db_session, sample_user):
    _claim(db_session, sample_user.id, "key-a")
    rid = rr.record_id(sample_user.id, SCOPE, "key-a")
    rr.fail(db_session, rid)
    with pytest.raises(rr.ClaimLost):
        rr.complete(db_session, rid, "run-a")
    db_session.rollback()
    assert _record(db_session, sample_user.id, "key-a").status == "failed"


def test_claim_lost_maps_to_in_progress():
    """The router turns InProgress into 409; a lost claim is answered the same way."""
    assert issubclass(rr.ClaimLost, rr.InProgress)


def _observed(db, user_id, key):
    """The completed record a replaying claim sees, and its token (``created_at``)."""
    existing, token = rr.claim_attempt(db, user_id=user_id, scope=SCOPE, key=key, req_hash="h1")
    assert existing is not None and token is None
    return existing.created_at


def test_release_completed_frees_only_a_completed_record(db_session, sample_user):
    attempt = _attempt(db_session, sample_user.id, "key-a")
    rid = rr.record_id(sample_user.id, SCOPE, "key-a")
    rr.release_completed(db_session, rid, observed=attempt)  # in progress: untouched
    assert _record(db_session, sample_user.id, "key-a").status == "in_progress"
    rr.complete(db_session, rid, "run-a", attempt=attempt)
    db_session.commit()
    rr.release_completed(db_session, rid, observed=_observed(db_session, sample_user.id, "key-a"))
    assert _record(db_session, sample_user.id, "key-a").status == "failed"


def test_a_stale_release_leaves_the_newer_completion_alone(db_session, sample_user):
    """A and B both see the old completion; A releases, redoes and completes it; B's
    late release (holding the old token) must not flip A's new completed record."""
    rid = rr.record_id(sample_user.id, SCOPE, "key-a")
    first = _attempt(db_session, sample_user.id, "key-a")
    rr.complete(db_session, rid, "run-a", attempt=first)
    db_session.commit()
    seen_by_a = _observed(db_session, sample_user.id, "key-a")
    seen_by_b = _observed(db_session, sample_user.id, "key-a")
    rr.release_completed(db_session, rid, observed=seen_by_a)
    second = _attempt(db_session, sample_user.id, "key-a")
    assert second != first
    rr.complete(db_session, rid, "run-a", attempt=second)
    db_session.commit()

    rr.release_completed(db_session, rid, observed=seen_by_b)

    rec = _record(db_session, sample_user.id, "key-a")
    assert rec.status == "completed"
    with pytest.raises(rr.Duplicate):  # A's batch is still in the window
        rr.check_duplicate(
            db_session, user_id=sample_user.id, scope=SCOPE, req_hash="h1", exclude_key="key-b"
        )


def test_the_replayed_record_keeps_the_token_it_was_seen_with(db_session, sample_user):
    """The token is read under the lock: a later change to the row (another request
    reclaiming it) must not leak into the replay's ``created_at`` on access."""
    rid = rr.record_id(sample_user.id, SCOPE, "key-a")
    first = _attempt(db_session, sample_user.id, "key-a")
    rr.complete(db_session, rid, "run-a", attempt=first)
    db_session.commit()
    existing, _ = rr.claim_attempt(
        db_session, user_id=sample_user.id, scope=SCOPE, key="key-a", req_hash="h1"
    )
    later = datetime.now(timezone.utc) + timedelta(minutes=1)
    db_session.execute(
        text("UPDATE request_records SET created_at = :t WHERE id = :id"), {"t": later, "id": rid}
    )
    db_session.commit()
    seen = existing.created_at.replace(tzinfo=existing.created_at.tzinfo or timezone.utc)
    assert seen == first
