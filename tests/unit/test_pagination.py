"""Unit tests for backend.utils.pagination."""

import pytest
from sqlalchemy import create_engine, Column, String, DateTime
from sqlalchemy.orm import sessionmaker, declarative_base
from sqlalchemy.pool import StaticPool
from datetime import datetime

from backend.utils.pagination import (
    PaginationMetadata,
    paginate_offset,
    paginate_cursor,
    paginate_hybrid,
    get_pagination_params,
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
)


# Minimal SQLAlchemy model for testing pagination
_Base = declarative_base()


class Item(_Base):
    __tablename__ = "test_items"
    id = Column(String, primary_key=True)
    created_at = Column(DateTime, default=datetime.utcnow)


@pytest.fixture(scope="module")
def db_with_items():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    _Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()

    # Insert 25 items with distinct timestamps
    for i in range(25):
        item = Item(
            id=f"item-{i:03d}",
            created_at=datetime(2025, 1, i + 1),
        )
        session.add(item)
    session.commit()
    yield session
    session.close()


class TestPaginationMetadata:
    def test_basic_construction(self):
        meta = PaginationMetadata(
            total=100,
            page=1,
            page_size=20,
            total_pages=5,
            has_next=True,
            has_prev=False,
            strategy="offset",
        )
        assert meta.total == 100
        assert meta.has_next is True
        assert meta.strategy == "offset"


class TestPaginateOffset:
    def test_first_page(self, db_with_items):
        query = db_with_items.query(Item)
        result = paginate_offset(query, page=1, page_size=10)
        assert len(result["items"]) == 10
        assert result["metadata"].page == 1
        assert result["metadata"].has_next is True
        assert result["metadata"].has_prev is False
        assert result["metadata"].strategy == "offset"

    def test_last_page(self, db_with_items):
        query = db_with_items.query(Item)
        result = paginate_offset(query, page=3, page_size=10)
        assert len(result["items"]) == 5  # 25 items, 3rd page of 10 = 5 items
        assert result["metadata"].has_next is False
        assert result["metadata"].has_prev is True

    def test_total_count(self, db_with_items):
        query = db_with_items.query(Item)
        result = paginate_offset(query, page=1, page_size=20)
        assert result["metadata"].total == 25

    def test_total_pages(self, db_with_items):
        query = db_with_items.query(Item)
        result = paginate_offset(query, page=1, page_size=10)
        assert result["metadata"].total_pages == 3

    def test_page_size_clamped_to_max(self, db_with_items):
        query = db_with_items.query(Item)
        result = paginate_offset(query, page=1, page_size=99999)
        assert result["metadata"].page_size == MAX_PAGE_SIZE

    def test_page_clamped_to_min_1(self, db_with_items):
        query = db_with_items.query(Item)
        result = paginate_offset(query, page=-5, page_size=10)
        assert result["metadata"].page == 1


class TestPaginateCursor:
    def test_first_page_no_cursor(self, db_with_items):
        query = db_with_items.query(Item)
        result = paginate_cursor(query, cursor=None, page_size=10)
        assert len(result["items"]) == 10
        assert result["metadata"].strategy == "cursor"
        assert result["metadata"].has_next is True
        assert result["metadata"].has_prev is False

    def test_has_next_cursor(self, db_with_items):
        query = db_with_items.query(Item)
        result = paginate_cursor(query, cursor=None, page_size=10)
        assert result["metadata"].next_cursor is not None

    def test_last_page_no_next_cursor(self, db_with_items):
        query = db_with_items.query(Item)
        result = paginate_cursor(query, cursor=None, page_size=100)
        assert result["metadata"].has_next is False
        assert result["metadata"].next_cursor is None

    def test_invalid_cursor_falls_back_to_start(self, db_with_items):
        query = db_with_items.query(Item)
        result = paginate_cursor(query, cursor="invalid-cursor", page_size=10)
        assert len(result["items"]) == 10  # Gets items from start

    def test_page_size_clamped(self, db_with_items):
        query = db_with_items.query(Item)
        result = paginate_cursor(query, page_size=99999)
        assert result["metadata"].page_size == MAX_PAGE_SIZE


class TestPaginateHybrid:
    def test_small_page_uses_offset(self, db_with_items):
        query = db_with_items.query(Item)
        result = paginate_hybrid(query, page=1, page_size=10)
        assert result["metadata"].strategy == "offset"

    def test_large_page_uses_cursor(self, db_with_items):
        query = db_with_items.query(Item)
        # offset >= OFFSET_THRESHOLD (100): page 11 * 10 = 110
        result = paginate_hybrid(query, page=11, page_size=10)
        assert result["metadata"].strategy == "cursor"

    def test_cursor_provided_uses_cursor(self, db_with_items):
        query = db_with_items.query(Item)
        first = paginate_cursor(query, page_size=5)
        cursor = first["metadata"].next_cursor
        result = paginate_hybrid(query, cursor=cursor, page_size=5)
        assert result["metadata"].strategy == "cursor"

    def test_default_first_page(self, db_with_items):
        query = db_with_items.query(Item)
        result = paginate_hybrid(query)
        assert result["metadata"].strategy == "offset"
        assert result["metadata"].page == 1


class TestGetPaginationParams:
    def test_default_values(self):
        params = get_pagination_params()
        assert params["page_size"] == DEFAULT_PAGE_SIZE
        assert params["page"] is None
        assert params["cursor"] is None

    def test_page_clamped_to_1(self):
        params = get_pagination_params(page=0)
        assert params["page"] == 1

    def test_page_size_clamped_to_max(self):
        params = get_pagination_params(page_size=99999)
        assert params["page_size"] == MAX_PAGE_SIZE

    def test_page_size_clamped_to_1(self):
        params = get_pagination_params(page_size=0)
        assert params["page_size"] == 1

    def test_cursor_passed_through(self):
        params = get_pagination_params(cursor="some-cursor")
        assert params["cursor"] == "some-cursor"


# ---- BUGS #272: offset pagination applied no ORDER BY --------------------------------
#
# paginate_hybrid serves pages 1-5 with paginate_offset, which ignored order_by_field /
# order_direction entirely. PostgreSQL then returns rows in arbitrary order, so "page 1"
# of projects was not the newest 20, pages could overlap or skip rows, and every screen
# that filtered page 1 in the browser (Client Detail, BUGS #267) silently lost data.
# These tests insert rows out of order so insertion order can't mask a missing sort.


@pytest.fixture
def db_shuffled():
    import random

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    _Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    days = list(range(1, 26))
    random.Random(272).shuffle(days)
    for day in days:
        session.add(Item(id=f"item-{day:03d}", created_at=datetime(2025, 1, day)))
    session.commit()
    yield session
    session.close()


def _days(items):
    return [i.created_at.day for i in items]


class TestOffsetOrderingBug272:
    def test_hybrid_first_page_is_newest_first(self, db_shuffled):
        result = paginate_hybrid(db_shuffled.query(Item), page=1, page_size=10)
        assert result["metadata"].strategy == "offset"
        assert _days(result["items"]) == list(range(25, 15, -1))

    def test_hybrid_pages_partition_the_rows_without_overlap(self, db_shuffled):
        seen = []
        for page in (1, 2, 3):
            seen += _days(
                paginate_hybrid(db_shuffled.query(Item), page=page, page_size=10)["items"]
            )
        assert seen == list(range(25, 0, -1))

    def test_offset_honours_ascending(self, db_shuffled):
        result = paginate_offset(
            db_shuffled.query(Item),
            page=1,
            page_size=5,
            order_by_field="created_at",
            order_direction="asc",
        )
        assert _days(result["items"]) == [1, 2, 3, 4, 5]
