"""MEDIA-WIZARD-01 step 1: the three visual columns reach every database.

New databases get them from the models (create_all) and schema.sql; existing ones
get them from ``ensure_media_visual_columns``, which init_db runs on every boot.
"""

from sqlalchemy import create_engine, inspect, text

from backend.database import ensure_media_visual_columns
from backend.models.media import MediaJob
from backend.models.post import Post


def test_models_declare_the_columns():
    assert "media_asset_id" in Post.__table__.columns
    assert "post_id" in MediaJob.__table__.columns
    assert "credits_charged" in MediaJob.__table__.columns
    assert MediaJob.__table__.columns["post_id"].nullable
    assert Post.__table__.columns["media_asset_id"].nullable


def _old_db():
    eng = create_engine("sqlite://")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE posts (id TEXT PRIMARY KEY, content TEXT)"))
        c.execute(text("CREATE TABLE media_jobs (id TEXT PRIMARY KEY, status TEXT)"))
        c.execute(text("INSERT INTO media_jobs (id, status) VALUES ('j1', 'done')"))
    return eng


def test_existing_database_gains_the_columns():
    eng = _old_db()
    with eng.connect() as conn:
        ensure_media_visual_columns(conn, inspect(eng))
    insp = inspect(eng)
    post_cols = {c["name"] for c in insp.get_columns("posts")}
    job_cols = {c["name"] for c in insp.get_columns("media_jobs")}
    assert "media_asset_id" in post_cols
    assert {"post_id", "credits_charged"} <= job_cols
    with eng.connect() as c:
        # Existing rows read as "nothing charged", so the refund sweep ignores them.
        assert c.execute(text("SELECT credits_charged FROM media_jobs")).scalar() == 0


def test_running_twice_is_harmless():
    eng = _old_db()
    for _ in range(2):
        with eng.connect() as conn:
            ensure_media_visual_columns(conn, inspect(eng))


def test_missing_tables_are_skipped():
    eng = create_engine("sqlite://")
    with eng.connect() as conn:
        ensure_media_visual_columns(conn, inspect(eng))


def test_image_post_columns_reach_models_and_old_databases():
    """MEDIA-WIZARD-02: post_format and image_prompt."""
    assert Post.__table__.columns["post_format"].nullable
    assert Post.__table__.columns["image_prompt"].nullable
    eng = _old_db()
    with eng.connect() as conn:
        ensure_media_visual_columns(conn, inspect(eng))
    cols = {c["name"] for c in inspect(eng).get_columns("posts")}
    assert {"post_format", "image_prompt"} <= cols


def test_image_alt_text_column_reaches_model_and_old_databases():
    """MEDIA-FOLLOWUPS A: posts.image_alt_text, idempotent on re-run."""
    assert Post.__table__.columns["image_alt_text"].nullable
    eng = _old_db()
    for _ in range(2):
        with eng.connect() as conn:
            ensure_media_visual_columns(conn, inspect(eng))
    cols = {c["name"] for c in inspect(eng).get_columns("posts")}
    assert "image_alt_text" in cols
