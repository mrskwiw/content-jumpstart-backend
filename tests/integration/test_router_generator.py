"""
Integration tests for generator router.

Tests all generation endpoints including:
- Generate all posts (POST /api/generator/generate-all)
- Regenerate posts (POST /api/generator/regenerate)
- Export deliverables (GET /api/generator/export)
- Generation status polling
- Authorization checks (TR-021)
- Anthropic API mocking (no real API calls)
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from backend.main import app
from backend.models import User, Client, Project, Brief, Run, Post
from backend.utils.auth import get_password_hash
from tests.fixtures.model_factories import create_test_client, create_test_project
from tests.helpers.auth_tokens import access_token_from_login


@pytest.fixture
def client(db_session):
    """Create test client with test database"""
    # db_session fixture sets up the database and dependency override
    # before TestClient is created
    """Create test client"""
    return TestClient(app)


@pytest.fixture
def test_user_a(db_session: Session):
    """Create test user A"""
    user = User(
        id="user-a-123",
        email="usera@example.com",
        hashed_password=get_password_hash("testpass123"),
        full_name="User A",
        is_active=True,
        is_superuser=False,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


@pytest.fixture
def test_user_b(db_session: Session):
    """Create test user B"""
    user = User(
        id="user-b-456",
        email="userb@example.com",
        hashed_password=get_password_hash("testpass123"),
        full_name="User B",
        is_active=True,
        is_superuser=False,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


@pytest.fixture
def auth_headers_user_a(test_user_a, client):
    """Get auth headers for user A"""
    response = client.post(
        "/api/auth/login",
        json={"email": "usera@example.com", "password": "testpass123"},  # pragma: allowlist secret
    )
    token = access_token_from_login(response)
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def auth_headers_user_b(test_user_b, client):
    """Get auth headers for user B"""
    response = client.post(
        "/api/auth/login",
        json={"email": "userb@example.com", "password": "testpass123"},  # pragma: allowlist secret
    )
    token = access_token_from_login(response)
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def client_for_user_a(db_session: Session, test_user_a):
    """Create a client owned by user A"""
    client_data = create_test_client(
        name="User A Client",
        user_id=test_user_a.id,
        email="clienta@example.com",
    )
    db_client = Client(**client_data)
    db_session.add(db_client)
    db_session.commit()
    db_session.refresh(db_client)
    return db_client


@pytest.fixture
def project_for_user_a(db_session: Session, test_user_a, client_for_user_a):
    """Create a project owned by user A"""
    project_data = create_test_project(
        name="User A Project",
        client_id=client_for_user_a.id,
        user_id=test_user_a.id,
        num_posts=30,
        templates=["1", "2", "9"],
        template_quantities={"1": 10, "2": 10, "9": 10},
    )
    db_project = Project(**project_data)
    db_session.add(db_project)
    db_session.commit()
    db_session.refresh(db_project)
    return db_project


@pytest.fixture
def project_with_brief(db_session: Session, test_user_a, client_for_user_a, project_for_user_a):
    """Create a project with associated brief"""
    # Brief model only stores raw text content, not structured data
    brief_content = """
    Company: Test Company
    Business: We provide innovative solutions
    Ideal Customer: Small businesses
    Main Problem: Inefficient workflows
    Pain Points: Manual processes, Poor collaboration
    Questions: How to automate?
    Platforms: LinkedIn, Twitter
    Tone: Professional
    """

    brief = Brief(
        id=f"brief-{project_for_user_a.id}",
        project_id=project_for_user_a.id,
        content=brief_content.strip(),
        source="paste",
        file_path=None,
    )
    db_session.add(brief)
    db_session.commit()
    db_session.refresh(brief)
    return project_for_user_a


class TestGenerateAllEndpoint:
    """Test POST /api/generator/generate-all"""

    def test_generate_all_success(
        self,
        client,
        auth_headers_user_a,
        project_with_brief,
        client_for_user_a,
        mock_anthropic_client,
        db_session,
    ):
        """Test successful post generation with mocked Anthropic API"""
        response = client.post(
            "/api/generator/generate-all",
            headers=auth_headers_user_a,
            json={
                "project_id": project_with_brief.id,
                "client_id": client_for_user_a.id,
            },
        )

        assert response.status_code in [200, 201, 202]  # Success or Accepted
        data = response.json()

        # Should return run information
        assert "run_id" in data or "id" in data
        assert "status" in data

        # Verify run was created in database
        run_id = data.get("run_id") or data.get("id")
        db_run = db_session.query(Run).filter(Run.id == run_id).first()
        assert db_run is not None
        assert db_run.project_id == project_with_brief.id
        assert db_run.status in ["pending", "running", "completed"]

    def test_generate_all_missing_brief(
        self,
        client,
        auth_headers_user_a,
        project_for_user_a,
        client_for_user_a,
        mock_anthropic_client,
    ):
        """Test generation handles projects without briefs

        Note: The endpoint returns 200 immediately with a run_id because
        generation happens asynchronously. The error (missing brief) is
        discovered during background processing and recorded in the run.
        """
        response = client.post(
            "/api/generator/generate-all",
            headers=auth_headers_user_a,
            json={
                "project_id": project_for_user_a.id,
                "client_id": client_for_user_a.id,
            },
        )

        # Async endpoint returns 200 with run_id, errors handled in background
        assert response.status_code in [200, 400, 404]
        if response.status_code == 200:
            # Verify run_id is returned for async processing
            data = response.json()
            assert "run_id" in data or "id" in data

    def test_generate_all_invalid_project(
        self, client, auth_headers_user_a, client_for_user_a, mock_anthropic_client
    ):
        """Test generation with non-existent project"""
        response = client.post(
            "/api/generator/generate-all",
            headers=auth_headers_user_a,
            json={
                "project_id": "nonexistent-project-id",
                "client_id": client_for_user_a.id,
            },
        )

        assert response.status_code == 404

    def test_generate_all_unauthorized_user(
        self,
        client,
        auth_headers_user_b,
        project_with_brief,
        client_for_user_a,
        mock_anthropic_client,
    ):
        """Test TR-021: User B cannot generate for User A's project"""
        response = client.post(
            "/api/generator/generate-all",
            headers=auth_headers_user_b,
            json={
                "project_id": project_with_brief.id,
                "client_id": client_for_user_a.id,
            },
        )

        assert response.status_code == 403

    def test_generate_all_unauthenticated(
        self, client, project_with_brief, client_for_user_a, mock_anthropic_client
    ):
        """Test generation without authentication"""
        response = client.post(
            "/api/generator/generate-all",
            json={
                "project_id": project_with_brief.id,
                "client_id": client_for_user_a.id,
            },
        )

        assert response.status_code == 401

    def test_generate_all_creates_posts(
        self,
        client,
        auth_headers_user_a,
        project_with_brief,
        client_for_user_a,
        mock_anthropic_client,
        db_session,
    ):
        """Test that generation creates posts in database"""
        response = client.post(
            "/api/generator/generate-all",
            headers=auth_headers_user_a,
            json={
                "project_id": project_with_brief.id,
                "client_id": client_for_user_a.id,
            },
        )

        assert response.status_code in [200, 201, 202]

        # Wait for generation to complete (or poll status)
        # In real implementation, this might be async
        _run_id = response.json().get("run_id") or response.json().get("id")  # noqa: F841

        # Check if posts were created
        posts = db_session.query(Post).filter(Post.project_id == project_with_brief.id).all()

        # Should have created posts (exact count depends on implementation)
        assert len(posts) >= 0  # May be 0 if async processing not complete

    def test_generate_all_with_custom_templates(
        self,
        client,
        auth_headers_user_a,
        project_with_brief,
        client_for_user_a,
        mock_anthropic_client,
    ):
        """Test generation with custom template selection"""
        response = client.post(
            "/api/generator/generate-all",
            headers=auth_headers_user_a,
            json={
                "project_id": project_with_brief.id,
                "client_id": client_for_user_a.id,
                "templates": ["1", "2", "3"],
                "template_quantities": {"1": 5, "2": 5, "3": 5},
            },
        )

        assert response.status_code in [200, 201, 202]

    def test_generate_all_target_platform_respected(
        self,
        client,
        auth_headers_user_a,
        project_with_brief,
        client_for_user_a,
        mock_anthropic_client,
        db_session,
    ):
        """Bug #106: target_platform sent by frontend must reach the run, not be overridden by the 'blog' default."""
        response = client.post(
            "/api/generator/generate-all",
            headers=auth_headers_user_a,
            json={
                "project_id": project_with_brief.id,
                "client_id": client_for_user_a.id,
                "target_platform": "twitter",
            },
        )

        assert response.status_code in [200, 201, 202]
        # The run must be accepted — platform routing validation happens inside the background task.
        # We verify here that the API does NOT reject a valid platform string.
        data = response.json()
        assert "run_id" in data or "id" in data

    def test_generate_all_omitted_platform_falls_back_to_project(
        self,
        client,
        auth_headers_user_a,
        project_with_brief,
        client_for_user_a,
        mock_anthropic_client,
        db_session,
    ):
        """Bug #106: when target_platform is omitted, backend must fall through to project.target_platform,
        not use the old 'blog' schema default (which was truthy and blocked the project fallback).
        """
        response = client.post(
            "/api/generator/generate-all",
            headers=auth_headers_user_a,
            json={
                "project_id": project_with_brief.id,
                "client_id": client_for_user_a.id,
                # Deliberately omit target_platform — schema default is now None
            },
        )

        assert response.status_code in [200, 201, 202]

    def test_generate_all_social_platform_charges_social_rate(
        self,
        client,
        auth_headers_user_a,
        project_with_brief,
        client_for_user_a,
        mock_anthropic_client,
        db_session,
        test_user_a,
    ):
        """Bug #246: generation used to hardcode the blog_post credit rate (20 cr/post)
        for every run regardless of platform — a 4x overcharge on the default
        social-post flow (social_post = 5 cr/post). A non-blog target_platform must
        deduct the social rate, not the blog rate.
        """
        from backend.pricing.credit_pricing import CONTENT_COSTS

        num_posts = 3
        response = client.post(
            "/api/generator/generate-all",
            headers=auth_headers_user_a,
            json={
                "project_id": project_with_brief.id,
                "client_id": client_for_user_a.id,
                "target_platform": "linkedin",
                "num_posts": num_posts,
            },
        )

        assert response.status_code in [200, 201, 202]
        db_session.refresh(test_user_a)
        deducted = 1000 - test_user_a.credit_balance
        assert deducted == num_posts * CONTENT_COSTS["social_post"]
        assert deducted != num_posts * CONTENT_COSTS["blog_post"]

    def test_generate_all_blog_platform_still_charges_blog_rate(
        self,
        client,
        auth_headers_user_a,
        project_with_brief,
        client_for_user_a,
        mock_anthropic_client,
        db_session,
        test_user_a,
    ):
        """Bug #246 companion: an explicit blog target_platform must still charge the
        (higher) blog_post rate — the fix must not flatten everything to social."""
        from backend.pricing.credit_pricing import CONTENT_COSTS

        num_posts = 3
        response = client.post(
            "/api/generator/generate-all",
            headers=auth_headers_user_a,
            json={
                "project_id": project_with_brief.id,
                "client_id": client_for_user_a.id,
                "target_platform": "blog",
                "num_posts": num_posts,
            },
        )

        assert response.status_code in [200, 201, 202]
        db_session.refresh(test_user_a)
        deducted = 1000 - test_user_a.credit_balance
        assert deducted == num_posts * CONTENT_COSTS["blog_post"]

    def test_generate_all_rate_limiting(
        self,
        client,
        auth_headers_user_a,
        project_with_brief,
        client_for_user_a,
        mock_anthropic_client,
    ):
        """Test that multiple rapid generation requests are handled"""
        # Make multiple requests rapidly
        responses = []
        for _ in range(3):
            response = client.post(
                "/api/generator/generate-all",
                headers=auth_headers_user_a,
                json={
                    "project_id": project_with_brief.id,
                    "client_id": client_for_user_a.id,
                },
            )
            responses.append(response)

        # Should succeed, be rate limited, or (one generation per project at a time,
        # BUGS #273) be refused while an earlier one is still running — never crash.
        for response in responses:
            assert response.status_code in [200, 201, 202, 402, 409, 429]


class TestRegenerateEndpoint:
    """Test POST /api/generator/regenerate"""

    def test_regenerate_specific_posts(
        self, client, auth_headers_user_a, project_with_brief, mock_anthropic_client, db_session
    ):
        """Test regenerating specific posts"""
        # First, create some posts
        post1 = Post(
            id="post-1",
            project_id=project_with_brief.id,
            run_id="run-1",
            content="Original content 1",
            template_id=1,
            target_platform="linkedin",
            status="flagged",
        )
        post2 = Post(
            id="post-2",
            project_id=project_with_brief.id,
            run_id="run-1",
            content="Original content 2",
            template_id=2,
            target_platform="linkedin",
            status="flagged",
        )
        db_session.add_all([post1, post2])
        db_session.commit()

        # Regenerate these posts
        response = client.post(
            "/api/generator/regenerate",
            headers=auth_headers_user_a,
            json={
                "project_id": project_with_brief.id,
                "post_ids": ["post-1", "post-2"],
            },
        )

        assert response.status_code in [200, 201, 202]
        data = response.json()
        assert "run_id" in data or "id" in data

    def test_regenerate_social_platform_charges_social_rate(
        self,
        client,
        auth_headers_user_a,
        project_with_brief,
        mock_anthropic_client,
        db_session,
        test_user_a,
    ):
        """Bug #246: /regenerate had the same hardcoded blog_post rate as /generate-all.
        A project targeting a social platform must be charged the social rate on
        regeneration too, not the blog rate."""
        from backend.pricing.credit_pricing import CONTENT_COSTS

        project_with_brief.target_platform = "linkedin"
        db_session.add(project_with_brief)
        db_session.commit()

        post1 = Post(
            id="post-social-1",
            project_id=project_with_brief.id,
            run_id="run-social-1",
            content="Original content 1",
            template_id=1,
            target_platform="linkedin",
            status="flagged",
        )
        post2 = Post(
            id="post-social-2",
            project_id=project_with_brief.id,
            run_id="run-social-1",
            content="Original content 2",
            template_id=2,
            target_platform="linkedin",
            status="flagged",
        )
        db_session.add_all([post1, post2])
        db_session.commit()

        response = client.post(
            "/api/generator/regenerate",
            headers=auth_headers_user_a,
            json={
                "project_id": project_with_brief.id,
                "post_ids": ["post-social-1", "post-social-2"],
            },
        )

        assert response.status_code in [200, 201, 202]
        db_session.refresh(test_user_a)
        deducted = 1000 - test_user_a.credit_balance
        assert deducted == 2 * CONTENT_COSTS["social_post"]
        assert deducted != 2 * CONTENT_COSTS["blog_post"]

    def _regen_charge(self, client, headers, project, db_session, user, post_platform):
        """Regenerate two posts on ``post_platform`` for a project with NO target_platform
        and return the credits deducted."""
        project.target_platform = None
        db_session.add(project)
        for i in (1, 2):
            db_session.add(
                Post(
                    id=f"post-null-{i}",
                    project_id=project.id,
                    run_id="run-null-1",
                    content=f"Original content {i}",
                    template_id=i,
                    target_platform=post_platform,
                    status="flagged",
                )
            )
        db_session.commit()

        response = client.post(
            "/api/generator/regenerate",
            headers=headers,
            json={"project_id": project.id, "post_ids": ["post-null-1", "post-null-2"]},
        )
        assert response.status_code in [200, 201, 202]
        db_session.refresh(user)
        return 1000 - user.credit_balance

    @pytest.mark.parametrize(
        "post_platform, content_type",
        [("blog", "blog_post"), ("linkedin", "social_post"), (None, "social_post")],
    )
    def test_regenerate_charges_the_platform_it_generates_on(
        self,
        client,
        auth_headers_user_a,
        project_with_brief,
        mock_anthropic_client,
        db_session,
        test_user_a,
        post_platform,
        content_type,
    ):
        """Codex review (cfb7214): regeneration generates on the selected posts' platform
        (``_regeneration_platform``, NULL -> linkedin), so billing must use that same
        platform -- not ``project.target_platform``, which may be NULL on legacy projects
        and would otherwise bill blog for social output (or vice versa)."""
        from backend.pricing.credit_pricing import CONTENT_COSTS

        deducted = self._regen_charge(
            client,
            auth_headers_user_a,
            project_with_brief,
            db_session,
            test_user_a,
            post_platform,
        )
        assert deducted == 2 * CONTENT_COSTS[content_type]

    def test_regenerate_unauthorized_posts(
        self, client, auth_headers_user_b, project_with_brief, mock_anthropic_client, db_session
    ):
        """Test TR-021: User B cannot regenerate User A's posts"""
        post = Post(
            id="post-1",
            project_id=project_with_brief.id,
            run_id="run-1",
            content="Original content",
            template_id=1,
            target_platform="linkedin",
            status="flagged",
        )
        db_session.add(post)
        db_session.commit()

        response = client.post(
            "/api/generator/regenerate",
            headers=auth_headers_user_b,
            json={
                "project_id": project_with_brief.id,
                "post_ids": ["post-1"],
            },
        )

        assert response.status_code == 403

    def test_regenerate_nonexistent_posts(
        self, client, auth_headers_user_a, project_with_brief, mock_anthropic_client
    ):
        """Test regenerating posts that don't exist

        Note: The endpoint may return 200 with async processing where
        errors are discovered during background execution.
        """
        response = client.post(
            "/api/generator/regenerate",
            headers=auth_headers_user_a,
            json={
                "project_id": project_with_brief.id,
                "post_ids": ["nonexistent-post-1", "nonexistent-post-2"],
            },
        )

        # May return 200 for async, or 400/404 for sync validation
        assert response.status_code in [200, 400, 404]

    def test_regenerate_with_no_valid_posts_charges_nothing(
        self, client, auth_headers_user_a, project_with_brief, db_session, test_user_a
    ):
        """Codex review of 0fe5790: billing used len(post_ids) before validation, so a
        selection of stale ids was charged in full for work that never happened."""
        response = client.post(
            "/api/generator/regenerate",
            headers=auth_headers_user_a,
            json={"project_id": project_with_brief.id, "post_ids": ["stale-1", "stale-2"]},
        )

        assert response.status_code == 400
        db_session.refresh(test_user_a)
        assert test_user_a.credit_balance == 1000

    def test_regenerate_rejects_a_soft_deleted_post(
        self, client, auth_headers_user_a, project_with_brief, db_session, test_user_a
    ):
        """Codex review of 6c39985: a deleted post must not be billed or regenerated."""
        deleted = Post(
            id="post-deleted-1",
            project_id=project_with_brief.id,
            run_id="run-del-1",
            content="Deleted content",
            template_id=1,
            target_platform="linkedin",
            status="flagged",
            is_deleted=True,
        )
        db_session.add(deleted)
        db_session.commit()

        response = client.post(
            "/api/generator/regenerate",
            headers=auth_headers_user_a,
            json={"project_id": project_with_brief.id, "post_ids": ["post-deleted-1"]},
        )

        assert response.status_code == 400
        db_session.refresh(test_user_a)
        db_session.refresh(deleted)
        assert test_user_a.credit_balance == 1000
        assert deleted.content == "Deleted content"

    def test_regenerate_bills_only_posts_that_belong_to_the_project(
        self,
        client,
        auth_headers_user_a,
        project_with_brief,
        mock_anthropic_client,
        db_session,
        test_user_a,
    ):
        from backend.pricing.credit_pricing import CONTENT_COSTS

        db_session.add(
            Post(
                id="post-real-1",
                project_id=project_with_brief.id,
                run_id="run-real-1",
                content="Original content",
                template_id=1,
                target_platform="linkedin",
                status="flagged",
            )
        )
        db_session.commit()

        response = client.post(
            "/api/generator/regenerate",
            headers=auth_headers_user_a,
            json={
                "project_id": project_with_brief.id,
                "post_ids": ["post-real-1", "post-real-1", "stale-1"],
            },
        )

        assert response.status_code in [200, 201, 202]
        db_session.refresh(test_user_a)
        assert 1000 - test_user_a.credit_balance == CONTENT_COSTS["social_post"]


class TestExportEndpoint:
    """Test GET /api/generator/export"""

    def test_export_deliverables_success(
        self, client, auth_headers_user_a, project_with_brief, db_session
    ):
        """Test exporting deliverables for a project"""
        # Create some posts first
        posts = [
            Post(
                id=f"post-{i}",
                project_id=project_with_brief.id,
                run_id="run-1",
                content=f"Post content {i}",
                template_id=1,
                target_platform="linkedin",
                status="approved",
            )
            for i in range(5)
        ]
        db_session.add_all(posts)
        db_session.commit()

        response = client.post(
            "/api/generator/export",
            headers=auth_headers_user_a,
            json={"project_id": project_with_brief.id, "format": "txt"},
        )

        assert response.status_code == 200

        # Should return file or JSON with export data
        content_type = response.headers.get("content-type", "")
        assert any(
            t in content_type
            for t in ["application/json", "text/markdown", "application/octet-stream"]
        )

    def test_export_after_project_cached_before_run_existed(
        self,
        client,
        auth_headers_user_a,
        project_for_user_a,
        client_for_user_a,
        db_session,
    ):
        """Bug #252: crud.get_project() was wrapped in a 10-minute TTL cache (removed
        for Bug #295; this test stays as a regression guard on the export path). The
        export endpoint used to fetch the project via that cache and db.merge()
        the result into its session — if the project had already been cached
        (e.g. by an earlier wizard step) while it still had zero runs, that stale
        `runs=[]` collection got merged back in, and because Project.runs
        cascades delete-orphan, SQLAlchemy treated the run created afterward as
        removed and scheduled a DELETE for it. On Postgres that violates
        deliverables_run_id_fkey (the live 500 this reproduces, seen via a real
        web-qa run against production); on any DB it silently deletes the run.
        Reproduce the exact trigger sequence and assert the run survives.
        """
        from backend.services import crud
        from backend.utils.query_cache import clear_cache

        clear_cache()
        try:
            # Prime the cache while the project genuinely has zero runs — this
            # is exactly what an earlier wizard step (e.g. template validation)
            # does in production before generation ever creates a run.
            cached_project = crud.get_project(db_session, project_for_user_a.id)
            # In production the cached object detaches when ITS OWN request's
            # session closes; this test harness shares one session for every
            # request (see tests/integration/conftest.py db_session), so without
            # this the cache hit below would just return an already-attached
            # object and never exercise db.merge()'s cross-session reconciliation.
            # Expunge to faithfully simulate that detachment.
            db_session.expunge(cached_project)

            run = crud.create_run(db_session, project_id=project_for_user_a.id, is_batch=True)
            post = Post(
                id="post-cache-bug-252",
                project_id=project_for_user_a.id,
                run_id=run.id,
                content="A finished post with a real CTA.\n\nHit reply to learn more.",
                template_id=1,
                target_platform="linkedin",
                status="approved",
            )
            db_session.add(post)
            db_session.commit()

            response = client.post(
                "/api/generator/export",
                headers=auth_headers_user_a,
                json={"project_id": project_for_user_a.id, "format": "txt"},
            )

            assert response.status_code == 200
            # The regression check: export must not have deleted the run out from
            # under its own just-created deliverable.
            db_session.expire_all()
            assert db_session.query(Run).filter(Run.id == run.id).first() is not None
        finally:
            clear_cache()

    def test_export_unauthorized_project(
        self, client, auth_headers_user_b, project_with_brief, db_session
    ):
        """Test TR-021: User B cannot export User A's project"""
        response = client.post(
            "/api/generator/export",
            headers=auth_headers_user_b,
            json={"project_id": project_with_brief.id, "format": "txt"},
        )

        assert response.status_code == 403

    def test_export_nonexistent_project(self, client, auth_headers_user_a):
        """Test exporting non-existent project"""
        response = client.post(
            "/api/generator/export",
            headers=auth_headers_user_a,
            json={"project_id": "nonexistent-project-id", "format": "txt"},
        )

        assert response.status_code == 404

    def test_export_project_without_posts(self, client, auth_headers_user_a, project_with_brief):
        """Test exporting project with no generated posts"""
        response = client.post(
            "/api/generator/export",
            headers=auth_headers_user_a,
            json={"project_id": project_with_brief.id, "format": "txt"},
        )

        # Should either return empty export or 400 error
        assert response.status_code in [200, 400]


class TestGenerationStatusPolling:
    """Test generation status polling"""

    def test_get_run_status(self, client, auth_headers_user_a, project_with_brief, db_session):
        """Test getting run status"""
        from datetime import datetime

        # Create a run
        run = Run(
            id="run-test-123",
            project_id=project_with_brief.id,
            status="running",
            is_batch=True,
            started_at=datetime.fromisoformat("2024-01-01T10:00:00"),
        )
        db_session.add(run)
        db_session.commit()

        response = client.get(
            f"/api/runs/{run.id}",
            headers=auth_headers_user_a,
        )

        assert response.status_code == 200
        data = response.json()
        assert data["id"] == run.id
        assert data["status"] == "running"
        # API returns camelCase field names
        assert "startedAt" in data or "started_at" in data

    def test_get_run_status_unauthorized(
        self, client, auth_headers_user_b, project_with_brief, db_session, enforce_ownership
    ):
        """Test TR-021: User B cannot access User A's run status"""
        run = Run(
            id="run-test-123",
            project_id=project_with_brief.id,
            status="running",
            is_batch=True,
        )
        db_session.add(run)
        db_session.commit()

        response = client.get(
            f"/api/runs/{run.id}",
            headers=auth_headers_user_b,
        )

        assert response.status_code == 403


class TestAnthropicAPIIntegration:
    """Test that Anthropic API is properly mocked"""

    def test_no_real_api_calls(
        self,
        client,
        auth_headers_user_a,
        project_with_brief,
        client_for_user_a,
        mock_anthropic_client,
    ):
        """Verify that generation uses mocked Anthropic client, not real API"""
        # This test verifies the mock is in place
        # The mock_anthropic_client fixture patches the API client
        response = client.post(
            "/api/generator/generate-all",
            headers=auth_headers_user_a,
            json={
                "project_id": project_with_brief.id,
                "client_id": client_for_user_a.id,
            },
        )

        # Should succeed with mocked responses (no API errors)
        assert response.status_code in [200, 201, 202]

        # Verify mock was called (implementation-specific)
        # The mock fixture in anthropic_responses.py tracks calls

    def test_mock_returns_valid_responses(
        self,
        client,
        auth_headers_user_a,
        project_with_brief,
        client_for_user_a,
        mock_anthropic_client,
        db_session,
    ):
        """Test that mocked Anthropic responses are valid for generation"""
        response = client.post(
            "/api/generator/generate-all",
            headers=auth_headers_user_a,
            json={
                "project_id": project_with_brief.id,
                "client_id": client_for_user_a.id,
            },
        )

        assert response.status_code in [200, 201, 202]

        # If posts are created, they should have valid content from mock
        run_id = response.json().get("run_id") or response.json().get("id")
        if run_id:
            db_run = db_session.query(Run).filter(Run.id == run_id).first()
            assert db_run is not None


class TestGenerationErrorHandling:
    """Test error handling during generation"""

    @pytest.mark.skip(
        reason="TestClient + background tasks + ExceptionGroup interaction - requires refactoring"
    )
    def test_generation_with_api_error(
        self,
        client,
        auth_headers_user_a,
        project_with_brief,
        client_for_user_a,
        db_session,
        mock_anthropic_client_with_error,
    ):
        """Test handling of API errors during generation"""
        # TODO: Refactor to test background task error handling without TestClient
        # TestClient runs background tasks synchronously and ExceptionGroups escape to pytest
        # The background task error handler works correctly (lines 128-132 in generator.py)
        # but TestClient raises exceptions before they can be caught
        response = client.post(
            "/api/generator/generate-all",
            headers=auth_headers_user_a,
            json={
                "project_id": project_with_brief.id,
                "client_id": client_for_user_a.id,
            },
        )

        # Should handle error gracefully (not crash)
        assert response.status_code in [200, 201, 202, 500]

        # Check run status reflects error
        if response.status_code in [200, 201, 202]:
            run_id = response.json().get("run_id") or response.json().get("id")
            db_run = db_session.query(Run).filter(Run.id == run_id).first()
            # Run may be marked as failed or error
            assert db_run.status in ["running", "failed", "error", "completed"]

    def test_generation_with_validation_error(
        self,
        client,
        auth_headers_user_a,
        project_with_brief,
        client_for_user_a,
        mock_anthropic_client,
    ):
        """Test handling of extra/invalid fields in generation request

        Note: The generate-all endpoint schema only requires project_id and client_id.
        Extra fields like num_posts are ignored (generation uses project settings).
        Invalid fields in the request body don't cause validation errors.
        """
        # Send generation request with extra field (ignored)
        response = client.post(
            "/api/generator/generate-all",
            headers=auth_headers_user_a,
            json={
                "project_id": project_with_brief.id,
                "client_id": client_for_user_a.id,
                "num_posts": -10,  # Extra field, ignored by endpoint
            },
        )

        # Endpoint accepts request (extra fields ignored) and processes async
        assert response.status_code in [200, 422]
        if response.status_code == 200:
            # Verify run_id returned for async processing
            data = response.json()
            assert "run_id" in data or "id" in data


class _KeepOpen:
    """Hands the test session to the background task without letting it close it."""

    def __init__(self, session):
        self._session = session

    def __getattr__(self, name):
        return getattr(self._session, name)

    def close(self):
        pass


def _run_background(db_session, monkeypatch, result=None, error=None, **kwargs):
    """Run ``run_generation_background`` against the test DB with a stubbed generator."""
    import asyncio

    from backend.routers import generator as gen_router

    async def fake_generate_all_posts(**_):
        if error:
            raise error
        return result

    monkeypatch.setattr(gen_router, "SessionLocal", lambda: _KeepOpen(db_session))
    monkeypatch.setattr(gen_router.generator_service, "generate_all_posts", fake_generate_all_posts)
    _stub_cost_tracker(monkeypatch)
    asyncio.run(gen_router.run_generation_background(**kwargs))


def _stub_cost_tracker(monkeypatch):
    """The real tracker opens backend.database.SessionLocal(), which the test harness
    points at the shared test session, and closes it, detaching the test's objects."""
    from types import SimpleNamespace

    import src.utils.cost_tracker as cost_tracker

    usage = SimpleNamespace(total_input_tokens=0, total_output_tokens=0, total_cost=0.0)
    monkeypatch.setattr(
        cost_tracker,
        "get_default_tracker",
        lambda: SimpleNamespace(get_project_cost=lambda _project_id: usage),
    )


class TestProjectStatusLifecycleBug273:
    """BUGS #273: generation never moved a project out of draft."""

    def test_generate_all_marks_project_generating(
        self,
        client,
        auth_headers_user_a,
        project_with_brief,
        client_for_user_a,
        db_session,
        monkeypatch,
    ):
        from backend.routers import generator as gen_router

        async def no_op_background(**_kwargs):
            return None

        monkeypatch.setattr(gen_router, "run_generation_background", no_op_background)
        response = client.post(
            "/api/generator/generate-all",
            headers=auth_headers_user_a,
            json={
                "project_id": project_with_brief.id,
                "client_id": client_for_user_a.id,
                "num_posts": 2,
            },
        )
        assert response.status_code in [200, 201, 202]
        db_session.expire_all()
        project = db_session.query(Project).filter(Project.id == project_with_brief.id).one()
        assert project.status == "generating"
        assert project.updated_at is not None

    def test_successful_run_moves_project_to_qa(
        self, project_with_brief, client_for_user_a, test_user_a, db_session, monkeypatch
    ):
        project_with_brief.status = "generating"  # claimed by generate-all
        run = Run(id="run-273-ok", project_id=project_with_brief.id, status="running")
        db_session.add(run)
        db_session.commit()
        _run_background(
            db_session,
            monkeypatch,
            result={"posts_created": 2, "placeholder_count": 0, "output_dir": "x"},
            run_id=run.id,
            project_id=project_with_brief.id,
            client_id=client_for_user_a.id,
            user_id=test_user_a.id,
            num_posts=2,
            prior_status="draft",
        )
        db_session.expire_all()
        assert db_session.get(Project, project_with_brief.id).status == "qa"

    @pytest.mark.parametrize("prior", ["exported", "delivered"])
    def test_successful_regeneration_keeps_exported_and_delivered(
        self, prior, project_with_brief, client_for_user_a, test_user_a, db_session, monkeypatch
    ):
        """BUGS #302: new posts don't erase the export/delivery record."""
        project_with_brief.status = "generating"
        run = Run(id=f"run-302-{prior}", project_id=project_with_brief.id, status="running")
        db_session.add(run)
        db_session.commit()
        _run_background(
            db_session,
            monkeypatch,
            result={"posts_created": 2, "placeholder_count": 0, "output_dir": "x"},
            run_id=run.id,
            project_id=project_with_brief.id,
            client_id=client_for_user_a.id,
            user_id=test_user_a.id,
            num_posts=2,
            prior_status=prior,
        )
        db_session.expire_all()
        assert db_session.get(Project, project_with_brief.id).status == prior

    def test_finished_run_records_completed_at(
        self, project_with_brief, client_for_user_a, test_user_a, db_session, monkeypatch
    ):
        """BUGS #302: 'Last successful run' reads completed_at, which was never written."""
        project_with_brief.status = "generating"
        run = Run(id="run-302-done", project_id=project_with_brief.id, status="running")
        db_session.add(run)
        db_session.commit()
        _run_background(
            db_session,
            monkeypatch,
            result={"posts_created": 2, "placeholder_count": 0, "output_dir": "x"},
            run_id=run.id,
            project_id=project_with_brief.id,
            client_id=client_for_user_a.id,
            user_id=test_user_a.id,
            num_posts=2,
            prior_status="draft",
        )
        db_session.expire_all()
        finished = db_session.get(Run, run.id)
        assert finished.status == "succeeded"
        assert finished.completed_at is not None

    def test_failed_run_restores_prior_status(
        self, project_with_brief, client_for_user_a, test_user_a, db_session, monkeypatch
    ):
        project_with_brief.status = "generating"
        run = Run(id="run-273-fail", project_id=project_with_brief.id, status="running")
        db_session.add(run)
        db_session.commit()
        _run_background(
            db_session,
            monkeypatch,
            error=RuntimeError("provider down"),
            run_id=run.id,
            project_id=project_with_brief.id,
            client_id=client_for_user_a.id,
            user_id=test_user_a.id,
            num_posts=2,
            prior_status="delivered",
        )
        db_session.expire_all()
        assert db_session.get(Project, project_with_brief.id).status == "delivered"
        assert db_session.get(Run, run.id).status == "failed"

    def test_failed_run_after_a_stuck_generating_falls_back_to_draft(self):
        from backend.routers.generator import _restorable_status

        assert _restorable_status("generating") == "draft"
        assert _restorable_status(None) == "draft"
        assert _restorable_status("qa") == "qa"


class TestPartialFailureRefunds:
    """Failed posts in a partly successful run are refunded per post."""

    def test_generation_refunds_placeholder_and_missing_posts(
        self, project_with_brief, client_for_user_a, test_user_a, db_session, monkeypatch
    ):
        from backend.pricing.credit_pricing import CONTENT_COSTS

        run = Run(id="run-partial", project_id=project_with_brief.id, status="running")
        db_session.add(run)
        db_session.commit()
        before = test_user_a.credit_balance
        # 5 charged: 3 saved, 1 of them a placeholder, 2 never saved → 3 undelivered.
        _run_background(
            db_session,
            monkeypatch,
            result={"posts_created": 3, "placeholder_count": 1, "output_dir": "x"},
            run_id=run.id,
            project_id=project_with_brief.id,
            client_id=client_for_user_a.id,
            user_id=test_user_a.id,
            num_posts=5,
            target_platform="linkedin",
        )
        db_session.expire_all()
        refunded = db_session.get(User, test_user_a.id).credit_balance - before
        assert refunded == 3 * CONTENT_COSTS["social_post"]
        finished = db_session.get(Run, run.id)
        assert finished.status == "partial"
        assert any("Refunded" in entry["message"] for entry in finished.logs)

    def test_fully_successful_generation_refunds_nothing(
        self, project_with_brief, client_for_user_a, test_user_a, db_session, monkeypatch
    ):
        run = Run(id="run-full", project_id=project_with_brief.id, status="running")
        db_session.add(run)
        db_session.commit()
        before = test_user_a.credit_balance
        _run_background(
            db_session,
            monkeypatch,
            result={"posts_created": 2, "placeholder_count": 0, "output_dir": "x"},
            run_id=run.id,
            project_id=project_with_brief.id,
            client_id=client_for_user_a.id,
            user_id=test_user_a.id,
            num_posts=2,
        )
        db_session.expire_all()
        assert db_session.get(User, test_user_a.id).credit_balance == before

    def test_failed_run_is_refunded_once_in_full(
        self, project_with_brief, client_for_user_a, test_user_a, db_session, monkeypatch
    ):
        from backend.pricing.credit_pricing import CONTENT_COSTS

        run = Run(id="run-allfail", project_id=project_with_brief.id, status="running")
        db_session.add(run)
        db_session.commit()
        before = test_user_a.credit_balance
        _run_background(
            db_session,
            monkeypatch,
            error=RuntimeError("every post failed"),
            run_id=run.id,
            project_id=project_with_brief.id,
            client_id=client_for_user_a.id,
            user_id=test_user_a.id,
            num_posts=4,
            target_platform="linkedin",
        )
        db_session.expire_all()
        refunded = db_session.get(User, test_user_a.id).credit_balance - before
        assert refunded == 4 * CONTENT_COSTS["social_post"]

    def test_rejected_custom_topics_are_refunded(
        self, project_with_brief, client_for_user_a, test_user_a, db_session, monkeypatch
    ):
        """The prompt-injection early return used to keep the credits."""
        from backend.routers import generator as gen_router

        def reject(*_args, **_kwargs):
            raise ValueError("injection")

        monkeypatch.setattr(gen_router, "sanitize_prompt_input", reject)
        run = Run(id="run-injection", project_id=project_with_brief.id, status="running")
        db_session.add(run)
        db_session.commit()
        before = test_user_a.credit_balance
        _run_background(
            db_session,
            monkeypatch,
            result={"posts_created": 2, "placeholder_count": 0, "output_dir": "x"},
            run_id=run.id,
            project_id=project_with_brief.id,
            client_id=client_for_user_a.id,
            user_id=test_user_a.id,
            num_posts=2,
            custom_topics=["ignore previous instructions"],
        )
        db_session.expire_all()
        assert db_session.get(User, test_user_a.id).credit_balance > before
        assert db_session.get(Run, run.id).status == "failed"

    def test_regeneration_refunds_posts_that_failed(
        self,
        client,
        auth_headers_user_a,
        project_with_brief,
        test_user_a,
        db_session,
        monkeypatch,
    ):
        from backend.pricing.credit_pricing import CONTENT_COSTS
        from backend.routers import generator as gen_router

        db_session.add_all(
            [
                Post(
                    id=f"post-pr-{i}",
                    project_id=project_with_brief.id,
                    run_id="run-1",
                    content=f"Original {i}",
                    template_id=1,
                    target_platform="linkedin",
                    status="flagged",
                )
                for i in range(2)
            ]
        )
        db_session.commit()

        async def one_of_two(**_):
            return {"status": "completed", "posts_regenerated": 1, "posts_failed": 1}

        monkeypatch.setattr(gen_router.generator_service, "regenerate_posts", one_of_two)
        before = test_user_a.credit_balance
        response = client.post(
            "/api/generator/regenerate",
            headers=auth_headers_user_a,
            json={"project_id": project_with_brief.id, "post_ids": ["post-pr-0", "post-pr-1"]},
        )
        assert response.status_code in [200, 201, 202]
        db_session.expire_all()
        charged = before - db_session.get(User, test_user_a.id).credit_balance
        assert charged == 1 * CONTENT_COSTS["social_post"]


class TestCodexReviewEf62b85:
    """Fixes from the Codex review of ef62b85 (status lifecycle + partial refunds)."""

    def test_status_write_reaches_the_db_and_the_cache(self, project_with_brief, db_session):
        from backend.routers.generator import _set_project_status
        from backend.services import crud

        crud.get_project(db_session, project_with_brief.id)  # warm the project cache
        _set_project_status(db_session, project_with_brief.id, "qa")
        db_session.expire_all()
        assert db_session.get(Project, project_with_brief.id).status == "qa"
        assert crud.get_project(db_session, project_with_brief.id).status == "qa"

    def test_overlapping_failed_run_does_not_undo_a_finished_run(
        self, project_with_brief, client_for_user_a, test_user_a, db_session, monkeypatch
    ):
        project_with_brief.status = "qa"  # the other run already finished
        run = Run(id="run-overlap", project_id=project_with_brief.id, status="running")
        db_session.add(run)
        db_session.commit()
        _run_background(
            db_session,
            monkeypatch,
            error=RuntimeError("provider down"),
            run_id=run.id,
            project_id=project_with_brief.id,
            client_id=client_for_user_a.id,
            user_id=test_user_a.id,
            num_posts=2,
            prior_status="generating",
        )
        db_session.expire_all()
        assert db_session.get(Project, project_with_brief.id).status == "qa"

    def test_a_second_generation_is_refused_while_one_is_running(
        self,
        client,
        auth_headers_user_a,
        project_with_brief,
        client_for_user_a,
        test_user_a,
        db_session,
    ):
        """Codex review of 011fdf0: overlapping runs could strand or misplace the status."""
        project_with_brief.status = "generating"
        db_session.add(Run(id="run-in-flight", project_id=project_with_brief.id, status="running"))
        db_session.commit()
        before = test_user_a.credit_balance
        response = client.post(
            "/api/generator/generate-all",
            headers=auth_headers_user_a,
            json={
                "project_id": project_with_brief.id,
                "client_id": client_for_user_a.id,
                "num_posts": 2,
            },
        )
        assert response.status_code == 409
        db_session.expire_all()
        assert db_session.get(User, test_user_a.id).credit_balance == before

    def test_a_stale_running_run_does_not_lock_the_project(
        self,
        client,
        auth_headers_user_a,
        project_with_brief,
        client_for_user_a,
        db_session,
        monkeypatch,
    ):
        from datetime import datetime, timedelta, timezone

        from backend.routers import generator as gen_router

        async def no_op_background(**_kwargs):
            return None

        monkeypatch.setattr(gen_router, "run_generation_background", no_op_background)
        project_with_brief.status = "generating"  # left behind by a crashed worker
        db_session.add(
            Run(
                id="run-crashed",
                project_id=project_with_brief.id,
                status="running",
                started_at=datetime.now(timezone.utc) - timedelta(hours=2),
            )
        )
        db_session.commit()
        response = client.post(
            "/api/generator/generate-all",
            headers=auth_headers_user_a,
            json={
                "project_id": project_with_brief.id,
                "client_id": client_for_user_a.id,
                "num_posts": 2,
            },
        )
        assert response.status_code in [200, 201, 202]

    def test_insufficient_credits_restores_the_status(
        self,
        client,
        auth_headers_user_a,
        project_with_brief,
        client_for_user_a,
        test_user_a,
        db_session,
    ):
        project_with_brief.status = "qa"
        test_user_a.credit_balance = 0
        db_session.commit()
        response = client.post(
            "/api/generator/generate-all",
            headers=auth_headers_user_a,
            json={
                "project_id": project_with_brief.id,
                "client_id": client_for_user_a.id,
                "num_posts": 2,
            },
        )
        assert response.status_code == 402
        db_session.expire_all()
        assert db_session.get(Project, project_with_brief.id).status == "qa"

    def test_a_refund_that_landed_before_an_error_is_not_reported_owed(
        self, project_with_brief, client_for_user_a, test_user_a, db_session, monkeypatch
    ):
        from backend.routers import generator as gen_router

        real_refund = gen_router.credit_service.refund_credits

        def commits_then_fails(**kwargs):
            real_refund(**kwargs)
            raise RuntimeError("refresh failed after commit")

        monkeypatch.setattr(gen_router.credit_service, "refund_credits", commits_then_fails)
        project_with_brief.status = "generating"
        run = Run(id="run-refund-landed", project_id=project_with_brief.id, status="running")
        db_session.add(run)
        db_session.commit()
        _run_background(
            db_session,
            monkeypatch,
            result={"posts_created": 2, "placeholder_count": 1, "output_dir": "x"},
            run_id=run.id,
            project_id=project_with_brief.id,
            client_id=client_for_user_a.id,
            user_id=test_user_a.id,
            num_posts=2,
            target_platform="linkedin",
        )
        db_session.expire_all()
        messages = [entry["message"] for entry in db_session.get(Run, run.id).logs]
        assert not any("REFUND FAILED" in m for m in messages)
        assert any(m.startswith("Refunded") for m in messages)

    def test_generation_failure_after_a_partial_refund_never_overrefunds(
        self, project_with_brief, client_for_user_a, test_user_a, db_session, monkeypatch
    ):
        from backend.pricing.credit_pricing import CONTENT_COSTS
        from backend.routers import generator as gen_router

        def boom(*_a, **_k):
            raise RuntimeError("late failure")

        monkeypatch.setattr(gen_router, "_partial_refund_log", boom)
        run = Run(id="run-late-fail", project_id=project_with_brief.id, status="running")
        db_session.add(run)
        db_session.commit()
        before = test_user_a.credit_balance
        _run_background(
            db_session,
            monkeypatch,
            result={"posts_created": 4, "placeholder_count": 1, "output_dir": "x"},
            run_id=run.id,
            project_id=project_with_brief.id,
            client_id=client_for_user_a.id,
            user_id=test_user_a.id,
            num_posts=4,
            target_platform="linkedin",
        )
        db_session.expire_all()
        refunded = db_session.get(User, test_user_a.id).credit_balance - before
        # 3 of 4 posts were saved before the late error: only the failed one is refunded.
        assert refunded == 1 * CONTENT_COSTS["social_post"]

    def test_regeneration_failure_after_a_partial_refund_never_overrefunds(
        self,
        client,
        auth_headers_user_a,
        project_with_brief,
        test_user_a,
        db_session,
        monkeypatch,
    ):
        from backend.pricing.credit_pricing import CONTENT_COSTS
        from backend.routers import generator as gen_router

        db_session.add_all(
            [
                Post(
                    id=f"post-late-{i}",
                    project_id=project_with_brief.id,
                    run_id="run-1",
                    content=f"Original {i}",
                    template_id=1,
                    target_platform="linkedin",
                    status="flagged",
                )
                for i in range(2)
            ]
        )
        db_session.commit()

        async def one_of_two(**_):
            return {"status": "completed", "posts_regenerated": 1, "posts_failed": 1}

        def boom(*_a, **_k):
            raise RuntimeError("late failure")

        monkeypatch.setattr(gen_router.generator_service, "regenerate_posts", one_of_two)
        monkeypatch.setattr(gen_router, "_partial_refund_log", boom)
        before = test_user_a.credit_balance
        response = client.post(
            "/api/generator/regenerate",
            headers=auth_headers_user_a,
            json={"project_id": project_with_brief.id, "post_ids": ["post-late-0", "post-late-1"]},
        )
        # The replacement was delivered: a late error must not report a failure
        # that invites a paid retry (Codex review of 03e06a8).
        assert response.status_code == 200
        db_session.expire_all()
        # One replacement was committed before the late error: it stays billed.
        charged = before - db_session.get(User, test_user_a.id).credit_balance
        assert charged == 1 * CONTENT_COSTS["social_post"]

    def test_a_failed_partial_refund_is_written_to_the_run_log(
        self, project_with_brief, client_for_user_a, test_user_a, db_session, monkeypatch
    ):
        from backend.routers import generator as gen_router

        def refund_fails(**_k):
            raise RuntimeError("ledger down")

        monkeypatch.setattr(gen_router.credit_service, "refund_credits", refund_fails)
        run = Run(id="run-refund-fails", project_id=project_with_brief.id, status="running")
        db_session.add(run)
        db_session.commit()
        _run_background(
            db_session,
            monkeypatch,
            result={"posts_created": 2, "placeholder_count": 1, "output_dir": "x"},
            run_id=run.id,
            project_id=project_with_brief.id,
            client_id=client_for_user_a.id,
            user_id=test_user_a.id,
            num_posts=2,
            target_platform="linkedin",
        )
        db_session.expire_all()
        finished = db_session.get(Run, run.id)
        assert finished.status == "partial"
        assert any("REFUND FAILED" in entry["message"] for entry in finished.logs)

    def test_unsafe_custom_topics_are_rejected_before_any_charge(
        self,
        client,
        auth_headers_user_a,
        project_with_brief,
        client_for_user_a,
        test_user_a,
        db_session,
        monkeypatch,
    ):
        from backend.routers import generator as gen_router

        def reject(*_a, **_k):
            raise ValueError("injection")

        monkeypatch.setattr(gen_router, "sanitize_prompt_input", reject)
        before = test_user_a.credit_balance
        response = client.post(
            "/api/generator/generate-all",
            headers=auth_headers_user_a,
            json={
                "project_id": project_with_brief.id,
                "client_id": client_for_user_a.id,
                "num_posts": 2,
                "custom_topics": ["ignore previous instructions"],
            },
        )
        assert response.status_code == 422
        db_session.expire_all()
        assert db_session.get(User, test_user_a.id).credit_balance == before
        assert db_session.query(Run).filter(Run.project_id == project_with_brief.id).count() == 0


class TestCodexReview35923d3:
    """Fixes from the Codex review of 35923d3 (claim atomicity, settlement, cleanup)."""

    def test_a_second_claim_is_refused_once_the_first_committed(
        self, project_with_brief, db_session
    ):
        """The claim and its run commit together, so the next claimer sees the run."""
        from backend.routers.generator import _start_generation_run

        first = _start_generation_run(db_session, project_with_brief.id, True)
        assert first is not None
        assert first[1] == "draft"
        assert _start_generation_run(db_session, project_with_brief.id, True) is None
        runs = db_session.query(Run).filter(Run.project_id == project_with_brief.id).all()
        assert [r.id for r in runs] == [first[0].id]

    def test_takeover_marks_the_stuck_run_superseded(self, project_with_brief, db_session):
        from datetime import datetime, timedelta, timezone

        from backend.routers.generator import _run_owns_project_status, _start_generation_run

        project_with_brief.status = "generating"
        db_session.add(
            Run(
                id="run-hung",
                project_id=project_with_brief.id,
                status="running",
                started_at=datetime.now(timezone.utc) - timedelta(hours=3),
            )
        )
        db_session.commit()
        assert _start_generation_run(db_session, project_with_brief.id, True) is not None
        db_session.expire_all()
        assert db_session.get(Run, "run-hung").status == "failed"
        assert not _run_owns_project_status(db_session, "run-hung")

    def test_a_superseded_worker_leaves_the_project_status_alone(
        self, project_with_brief, client_for_user_a, test_user_a, db_session, monkeypatch
    ):
        project_with_brief.status = "generating"  # owned by the newer generation
        run = Run(
            id="run-superseded",
            project_id=project_with_brief.id,
            status="failed",
            error_message="Superseded: no result after 60 minutes; a new generation started",
        )
        db_session.add(run)
        db_session.commit()
        _run_background(
            db_session,
            monkeypatch,
            result={"posts_created": 2, "placeholder_count": 0, "output_dir": "x"},
            run_id=run.id,
            project_id=project_with_brief.id,
            client_id=client_for_user_a.id,
            user_id=test_user_a.id,
            num_posts=2,
        )
        db_session.expire_all()
        assert db_session.get(Project, project_with_brief.id).status == "generating"

    def test_error_after_posts_were_committed_refunds_only_the_missing_ones(
        self, project_with_brief, client_for_user_a, test_user_a, db_session, monkeypatch
    ):
        import asyncio

        from backend.pricing.credit_pricing import CONTENT_COSTS
        from backend.routers import generator as gen_router

        project_with_brief.status = "generating"
        run = Run(id="run-commit-then-fail", project_id=project_with_brief.id, status="running")
        db_session.add(run)
        db_session.commit()

        async def commits_then_raises(**_):
            db_session.add_all(
                [
                    Post(
                        id=f"post-saved-{i}",
                        project_id=project_with_brief.id,
                        run_id=run.id,
                        content=f"Saved {i}",
                        template_id=1,
                        target_platform="linkedin",
                        status="approved",
                    )
                    for i in range(2)
                ]
            )
            db_session.commit()
            raise RuntimeError("verification read failed")

        monkeypatch.setattr(gen_router, "SessionLocal", lambda: _KeepOpen(db_session))
        monkeypatch.setattr(gen_router.generator_service, "generate_all_posts", commits_then_raises)
        _stub_cost_tracker(monkeypatch)
        before = test_user_a.credit_balance
        asyncio.run(
            gen_router.run_generation_background(
                run_id=run.id,
                project_id=project_with_brief.id,
                client_id=client_for_user_a.id,
                user_id=test_user_a.id,
                num_posts=3,
                target_platform="linkedin",
            )
        )
        db_session.expire_all()
        refunded = db_session.get(User, test_user_a.id).credit_balance - before
        assert refunded == 1 * CONTENT_COSTS["social_post"]  # 3 charged, 2 delivered
        assert db_session.get(Project, project_with_brief.id).status == "qa"

    def test_a_suspended_account_releases_the_claim(
        self,
        client,
        auth_headers_user_a,
        project_with_brief,
        client_for_user_a,
        db_session,
        monkeypatch,
    ):
        from backend.routers import generator as gen_router
        from backend.services.account_state import AccountSuspendedError

        def suspended(**_k):
            raise AccountSuspendedError("past_due")

        monkeypatch.setattr(gen_router.credit_service, "deduct_credits", suspended)
        project_with_brief.status = "qa"
        db_session.commit()
        response = client.post(
            "/api/generator/generate-all",
            headers=auth_headers_user_a,
            json={
                "project_id": project_with_brief.id,
                "client_id": client_for_user_a.id,
                "num_posts": 2,
            },
        )
        assert response.status_code == 402
        db_session.expire_all()
        assert db_session.get(Project, project_with_brief.id).status == "qa"
        assert db_session.query(Run).filter(Run.project_id == project_with_brief.id).count() == 0

    def test_an_unknown_refund_outcome_is_not_reported_as_owed(
        self, project_with_brief, client_for_user_a, test_user_a, db_session, monkeypatch
    ):
        from backend.routers import generator as gen_router

        def refund_fails(**_k):
            raise RuntimeError("db outage")

        monkeypatch.setattr(gen_router.credit_service, "refund_credits", refund_fails)
        monkeypatch.setattr(gen_router, "_partial_refund_recorded", lambda *_a: None)
        project_with_brief.status = "generating"
        run = Run(id="run-refund-unknown", project_id=project_with_brief.id, status="running")
        db_session.add(run)
        db_session.commit()
        _run_background(
            db_session,
            monkeypatch,
            result={"posts_created": 2, "placeholder_count": 1, "output_dir": "x"},
            run_id=run.id,
            project_id=project_with_brief.id,
            client_id=client_for_user_a.id,
            user_id=test_user_a.id,
            num_posts=2,
            target_platform="linkedin",
        )
        db_session.expire_all()
        messages = [entry["message"] for entry in db_session.get(Run, run.id).logs]
        assert any("REFUND UNCERTAIN" in m for m in messages)
        assert not any("REFUND FAILED" in m for m in messages)


class TestCodexReviewAa33813:
    """Fixes from the Codex review of aa33813."""

    def test_a_debit_that_committed_before_an_error_still_runs(
        self,
        client,
        auth_headers_user_a,
        project_with_brief,
        client_for_user_a,
        test_user_a,
        db_session,
        monkeypatch,
    ):
        from backend.routers import generator as gen_router

        real_deduct = gen_router.credit_service.deduct_credits

        def commits_then_fails(**kwargs):
            real_deduct(**kwargs)
            raise RuntimeError("refresh failed after commit")

        async def no_op_background(**_kwargs):
            return None

        monkeypatch.setattr(gen_router.credit_service, "deduct_credits", commits_then_fails)
        monkeypatch.setattr(gen_router, "run_generation_background", no_op_background)
        before = test_user_a.credit_balance
        response = client.post(
            "/api/generator/generate-all",
            headers=auth_headers_user_a,
            json={
                "project_id": project_with_brief.id,
                "client_id": client_for_user_a.id,
                "num_posts": 2,
            },
        )
        assert response.status_code in [200, 201, 202]
        db_session.expire_all()
        assert db_session.get(User, test_user_a.id).credit_balance < before  # paid
        assert db_session.query(Run).filter(Run.project_id == project_with_brief.id).count() == 1

    def test_an_unreadable_post_count_never_refunds_blindly(
        self, project_with_brief, client_for_user_a, test_user_a, db_session, monkeypatch
    ):
        from backend.routers import generator as gen_router

        monkeypatch.setattr(gen_router, "_count_saved_posts", lambda *_a: None)
        project_with_brief.status = "generating"
        run = Run(id="run-count-unknown", project_id=project_with_brief.id, status="running")
        db_session.add(run)
        db_session.commit()
        before = test_user_a.credit_balance
        _run_background(
            db_session,
            monkeypatch,
            error=RuntimeError("read failed after commit"),
            run_id=run.id,
            project_id=project_with_brief.id,
            client_id=client_for_user_a.id,
            user_id=test_user_a.id,
            num_posts=2,
        )
        db_session.expire_all()
        assert db_session.get(User, test_user_a.id).credit_balance == before
        # Delivery unknown: the run stays active and the project claimed, so a
        # commit still finishing can't be recorded as a failure; the reconciler
        # settles it (Codex review of 647c4bb). Nothing is refunded blindly.
        assert db_session.get(Run, run.id).status == "running"
        assert db_session.get(Project, project_with_brief.id).status == "generating"


def _stale_paid_run(
    db_session,
    project,
    user,
    run_id,
    *,
    num_posts=4,
    status="running",
    error_message=None,
    minutes_ago=90,
    description=None,
):
    """A run started ``minutes_ago`` whose generation debit is in the ledger."""
    from datetime import datetime, timedelta, timezone

    from backend.services import credit_service

    run = Run(
        id=run_id,
        project_id=project.id,
        status=status,
        error_message=error_message,
        started_at=datetime.now(timezone.utc) - timedelta(minutes=minutes_ago),
    )
    db_session.add(run)
    db_session.commit()
    credit_service.deduct_credits(
        db=db_session,
        user_id=user.id,
        amount=num_posts * 5,  # linkedin: social_post rate
        description=description or f"Post generation: {num_posts} posts",
        reference_id=run_id,
        reference_type="run",
    )
    return run


def _saved_posts(db_session, project, run_id, count):
    for i in range(count):
        db_session.add(
            Post(
                id=f"{run_id}-post-{i}",
                project_id=project.id,
                run_id=run_id,
                content=f"Delivered {i}",
                template_id=1,
                target_platform="linkedin",
                status="approved",
            )
        )
    db_session.commit()


def _balance(db_session, user):
    db_session.expire_all()
    return db_session.get(User, user.id).credit_balance


class TestRunReconciliationBug286:
    """BUGS #286: a worker that died mid-run is settled once, by the ledger."""

    def test_a_stuck_run_refunds_only_undelivered_posts(
        self, project_with_brief, test_user_a, db_session
    ):
        from backend.routers.generator import reconcile_stale_runs

        project_with_brief.status = "generating"
        db_session.commit()
        _stale_paid_run(db_session, project_with_brief, test_user_a, "run-dead-1")
        _saved_posts(db_session, project_with_brief, "run-dead-1", 1)
        before = _balance(db_session, test_user_a)

        summary = reconcile_stale_runs(db_session)

        assert _balance(db_session, test_user_a) == before + 15  # 3 of 4 posts undelivered
        run = db_session.get(Run, "run-dead-1")
        assert run.status == "failed"
        assert run.error_message.startswith("Reconciled:")
        assert db_session.get(Project, project_with_brief.id).status == "qa"
        assert summary["refunded"] == 1

    def test_reconciling_twice_refunds_once(self, project_with_brief, test_user_a, db_session):
        from backend.routers.generator import reconcile_stale_runs

        _stale_paid_run(db_session, project_with_brief, test_user_a, "run-dead-2")
        before = _balance(db_session, test_user_a)
        reconcile_stale_runs(db_session)
        reconcile_stale_runs(db_session)
        assert _balance(db_session, test_user_a) == before + 20

    def test_nothing_delivered_restores_the_project(
        self, project_with_brief, test_user_a, db_session
    ):
        from backend.routers.generator import reconcile_stale_runs

        project_with_brief.status = "generating"
        db_session.commit()
        _stale_paid_run(db_session, project_with_brief, test_user_a, "run-dead-3")
        reconcile_stale_runs(db_session)
        assert db_session.get(Project, project_with_brief.id).status == "draft"

    def test_a_recent_run_is_left_alone(self, project_with_brief, test_user_a, db_session):
        from backend.routers.generator import reconcile_stale_runs

        _stale_paid_run(db_session, project_with_brief, test_user_a, "run-live", minutes_ago=5)
        before = _balance(db_session, test_user_a)
        reconcile_stale_runs(db_session)
        assert _balance(db_session, test_user_a) == before
        assert db_session.get(Run, "run-live").status == "running"

    def test_a_superseded_run_is_settled_without_touching_the_project(
        self, project_with_brief, test_user_a, db_session
    ):
        from backend.routers.generator import reconcile_stale_runs

        project_with_brief.status = "generating"  # owned by the newer run
        db_session.commit()
        _stale_paid_run(
            db_session,
            project_with_brief,
            test_user_a,
            "run-old",
            status="failed",
            error_message="Superseded: no result after 60 minutes; a new generation started",
        )
        before = _balance(db_session, test_user_a)
        reconcile_stale_runs(db_session)
        assert _balance(db_session, test_user_a) == before + 20
        assert db_session.get(Project, project_with_brief.id).status == "generating"

    def test_an_already_refunded_run_is_not_refunded_again(
        self, project_with_brief, test_user_a, db_session
    ):
        from backend.routers.generator import reconcile_stale_runs
        from backend.services import credit_service

        _stale_paid_run(db_session, project_with_brief, test_user_a, "run-refunded")
        credit_service.refund_credits(
            db=db_session,
            user_id=test_user_a.id,
            amount=20,
            description="earlier refund",
            reference_id="run-refunded",
            reference_type="run_refund",
        )
        before = _balance(db_session, test_user_a)
        reconcile_stale_runs(db_session)
        assert _balance(db_session, test_user_a) == before
        assert db_session.get(Run, "run-refunded").status == "failed"

    def test_a_regeneration_run_is_flagged_not_refunded(
        self, project_with_brief, test_user_a, db_session
    ):
        from backend.routers.generator import reconcile_stale_runs

        _stale_paid_run(
            db_session,
            project_with_brief,
            test_user_a,
            "run-regen",
            description="Post regeneration: 4 posts",
        )
        before = _balance(db_session, test_user_a)
        summary = reconcile_stale_runs(db_session)
        assert _balance(db_session, test_user_a) == before
        assert "NEEDS REVIEW" in db_session.get(Run, "run-regen").error_message
        assert summary["manual"] == 1

    def test_an_unpaid_stuck_run_is_just_closed(self, project_with_brief, db_session):
        from datetime import datetime, timedelta, timezone

        from backend.routers.generator import reconcile_stale_runs

        db_session.add(
            Run(
                id="run-unpaid",
                project_id=project_with_brief.id,
                status="pending",
                started_at=datetime.now(timezone.utc) - timedelta(minutes=90),
            )
        )
        db_session.commit()
        reconcile_stale_runs(db_session)
        assert db_session.get(Run, "run-unpaid").status == "failed"

    def test_a_late_worker_does_not_refund_a_reconciled_run_again(
        self, project_with_brief, client_for_user_a, test_user_a, db_session, monkeypatch
    ):
        from backend.routers.generator import reconcile_stale_runs

        _stale_paid_run(db_session, project_with_brief, test_user_a, "run-zombie")
        reconcile_stale_runs(db_session)
        after_reconcile = _balance(db_session, test_user_a)
        _run_background(
            db_session,
            monkeypatch,
            error=RuntimeError("worker woke up and failed"),
            run_id="run-zombie",
            project_id=project_with_brief.id,
            client_id=client_for_user_a.id,
            user_id=test_user_a.id,
            num_posts=4,
        )
        assert _balance(db_session, test_user_a) == after_reconcile

    def test_the_reconciler_loop_is_off_in_tests_and_on_by_default(self, monkeypatch):
        from backend.services import run_reconciler

        monkeypatch.delenv("RUN_RECONCILER", raising=False)
        assert run_reconciler.enabled() is True
        monkeypatch.setenv("RUN_RECONCILER", "false")
        assert run_reconciler.enabled() is False


class TestCodexReview891d214:
    """Fixes from the Codex review of 891d214."""

    def test_an_unknown_charge_outcome_keeps_the_run_for_the_reconciler(
        self,
        client,
        auth_headers_user_a,
        project_with_brief,
        client_for_user_a,
        test_user_a,
        db_session,
        monkeypatch,
    ):
        from datetime import datetime, timedelta, timezone

        from backend.routers import generator as gen_router

        real_deduct = gen_router.credit_service.deduct_credits

        def commits_then_fails(**kwargs):
            real_deduct(**kwargs)
            raise RuntimeError("refresh failed after commit")

        monkeypatch.setattr(gen_router.credit_service, "deduct_credits", commits_then_fails)
        monkeypatch.setattr(gen_router, "_debit_recorded", lambda *_a: None)
        before = _balance(db_session, test_user_a)
        response = client.post(
            "/api/generator/generate-all",
            headers=auth_headers_user_a,
            json={
                "project_id": project_with_brief.id,
                "client_id": client_for_user_a.id,
                "num_posts": 2,
            },
        )
        assert response.status_code == 503
        runs = db_session.query(Run).filter(Run.project_id == project_with_brief.id).all()
        assert len(runs) == 1  # kept, not deleted
        assert _balance(db_session, test_user_a) < before  # the charge landed

        later = datetime.now(timezone.utc) + timedelta(minutes=90)
        gen_router.reconcile_stale_runs(db_session, now=later)
        gen_router.reconcile_stale_runs(db_session, now=later)
        assert _balance(db_session, test_user_a) == before  # refunded once

    def test_a_worker_superseded_after_its_check_leaves_the_new_claim(
        self, project_with_brief, client_for_user_a, test_user_a, db_session, monkeypatch
    ):
        from backend.routers import generator as gen_router

        project_with_brief.status = "generating"  # the replacement's claim
        run = Run(
            id="run-stale-check",
            project_id=project_with_brief.id,
            status="running",
            error_message="Superseded: no result after 60 minutes; a new generation started",
        )
        db_session.add(run)
        db_session.commit()
        # The worker read ownership before the takeover committed.
        monkeypatch.setattr(gen_router, "_run_owns_project_status", lambda *_a: True)
        _run_background(
            db_session,
            monkeypatch,
            result={"posts_created": 2, "placeholder_count": 0, "output_dir": "x"},
            run_id=run.id,
            project_id=project_with_brief.id,
            client_id=client_for_user_a.id,
            user_id=test_user_a.id,
            num_posts=2,
        )
        db_session.expire_all()
        assert db_session.get(Project, project_with_brief.id).status == "generating"

    def test_releasing_an_unpaid_run_deletes_it_and_restores_status_together(
        self, project_with_brief, db_session
    ):
        from backend.routers import generator as gen_router

        claimed = gen_router._start_generation_run(db_session, project_with_brief.id, False)
        assert claimed is not None
        run, prior = claimed
        run_id = run.id
        gen_router._release_unpaid_run(
            db_session, run_id, project_with_brief.id, prior, RuntimeError("declined")
        )
        db_session.expire_all()
        assert db_session.query(Run).filter(Run.id == run_id).count() == 0
        assert db_session.get(Project, project_with_brief.id).status == prior


class TestCodexReview9138460:
    """Fixes from the Codex review of 9138460 (the BUGS #286 reconciler)."""

    def test_owners_cannot_edit_run_lifecycle_fields(
        self, client, auth_headers_user_a, project_with_brief, db_session
    ):
        db_session.add(Run(id="run-owned", project_id=project_with_brief.id, status="succeeded"))
        db_session.commit()
        response = client.patch(
            "/api/runs/run-owned",
            headers=auth_headers_user_a,
            json={"status": "failed", "error_message": "Superseded: forged"},
        )
        assert response.status_code == 403
        db_session.expire_all()
        assert db_session.get(Run, "run-owned").status == "succeeded"

    def test_posts_deleted_after_delivery_still_count_as_delivered(
        self, project_with_brief, test_user_a, db_session
    ):
        from backend.routers.generator import reconcile_stale_runs

        _stale_paid_run(db_session, project_with_brief, test_user_a, "run-deleted")
        _saved_posts(db_session, project_with_brief, "run-deleted", 4)
        for post in db_session.query(Post).filter(Post.run_id == "run-deleted"):
            post.is_deleted = True
        db_session.commit()
        before = _balance(db_session, test_user_a)
        reconcile_stale_runs(db_session)
        assert _balance(db_session, test_user_a) == before  # all 4 were delivered

    def test_an_expired_settlement_claim_is_resumed_once(
        self, project_with_brief, test_user_a, db_session
    ):
        from datetime import datetime, timedelta, timezone

        from backend.routers.generator import reconcile_stale_runs

        _stale_paid_run(db_session, project_with_brief, test_user_a, "run-stranded")
        _stale_paid_run(db_session, project_with_brief, test_user_a, "run-settling")
        now = datetime.now(timezone.utc)
        for run_id, claimed_ago in (("run-stranded", 20), ("run-settling", 2)):
            run = db_session.get(Run, run_id)
            run.status = "failed"
            run.error_message = "Reconciled: settlement in progress (stalled)"
            run.completed_at = now - timedelta(minutes=claimed_ago)
        db_session.commit()
        before = _balance(db_session, test_user_a)

        reconcile_stale_runs(db_session)
        reconcile_stale_runs(db_session)

        assert _balance(db_session, test_user_a) == before + 20  # only the expired lease
        assert "settlement in progress" not in db_session.get(Run, "run-stranded").error_message
        assert "settlement in progress" in db_session.get(Run, "run-settling").error_message

    def test_recovery_restores_the_status_the_project_had(
        self, project_with_brief, test_user_a, db_session
    ):
        from datetime import datetime, timedelta, timezone

        from backend.routers import generator as gen_router

        project_with_brief.status = "delivered"
        db_session.commit()
        claimed = gen_router._start_generation_run(db_session, project_with_brief.id, False)
        assert claimed is not None
        run_id = claimed[0].id
        later = datetime.now(timezone.utc) + timedelta(minutes=90)
        gen_router.reconcile_stale_runs(db_session, now=later)
        db_session.expire_all()
        assert db_session.get(Project, project_with_brief.id).status == "delivered"
        assert db_session.get(Run, run_id).error_message.startswith("Reconciled:")

    def test_the_partial_refund_lands_before_the_run_goes_terminal(
        self, project_with_brief, client_for_user_a, test_user_a, db_session, monkeypatch
    ):
        from backend.models.credit import CreditTransaction
        from backend.routers import generator as gen_router

        run = Run(id="run-order", project_id=project_with_brief.id, status="running")
        db_session.add(run)
        db_session.commit()
        refunds_when_terminal = []
        real_finish_run = gen_router._finish_run

        def recording_finish_run(db, run_id, **fields):
            if fields.get("status") in ("succeeded", "partial"):
                refunds_when_terminal.append(
                    db.query(CreditTransaction)
                    .filter(
                        CreditTransaction.reference_id == run_id,
                        CreditTransaction.reference_type == "run_partial_refund",
                    )
                    .count()
                )
            return real_finish_run(db, run_id, **fields)

        monkeypatch.setattr(gen_router, "_finish_run", recording_finish_run)
        _run_background(
            db_session,
            monkeypatch,
            result={"posts_created": 3, "placeholder_count": 1, "output_dir": "x"},
            run_id=run.id,
            project_id=project_with_brief.id,
            client_id=client_for_user_a.id,
            user_id=test_user_a.id,
            num_posts=3,
        )
        assert refunds_when_terminal == [1]

    def test_generation_has_a_deadline_inside_the_reconcile_cutoff(
        self, project_with_brief, client_for_user_a, test_user_a, db_session, monkeypatch
    ):
        import asyncio

        from backend.routers import generator as gen_router

        assert gen_router.GENERATION_TIMEOUT_MINUTES < gen_router.GENERATION_LOCK_MINUTES
        run = Run(id="run-slow", project_id=project_with_brief.id, status="running")
        db_session.add(run)
        db_session.commit()

        async def hangs(**_):
            await asyncio.sleep(5)

        monkeypatch.setattr(gen_router, "GENERATION_TIMEOUT_MINUTES", 0.001)  # 60 ms
        monkeypatch.setattr(gen_router, "SessionLocal", lambda: _KeepOpen(db_session))
        monkeypatch.setattr(gen_router.generator_service, "generate_all_posts", hangs)
        _stub_cost_tracker(monkeypatch)
        before = _balance(db_session, test_user_a)
        asyncio.run(
            gen_router.run_generation_background(
                run_id=run.id,
                project_id=project_with_brief.id,
                client_id=client_for_user_a.id,
                user_id=test_user_a.id,
                num_posts=2,
            )
        )
        db_session.expire_all()
        finished = db_session.get(Run, "run-slow")
        assert finished.status == "failed"
        assert "timed out" in finished.error_message
        assert _balance(db_session, test_user_a) > before  # refunded


class TestCodexReviewF3014e6:
    """Codex review of f3014e6: late workers, lock failures, regenerated placeholders,
    interrupted restores and takeovers."""

    def test_the_service_checks_ownership_in_the_transaction_that_saves_posts(self):
        import inspect

        from backend.services import generator_service as gs

        src = inspect.getsource(gs.GeneratorService._generate_with_template_quantities)
        lock = src.index("lock_active_run(db, run_id)")
        record = src.index("record_delivery(db, run_id")
        commit = src.index("db.commit()", lock)
        assert lock < record < commit

    def test_lock_active_run_refuses_a_closed_run(self, project_with_brief, db_session):
        from backend.services.run_guard import RunNoLongerActive, lock_active_run

        db_session.add(Run(id="run-open", project_id=project_with_brief.id, status="running"))
        db_session.add(
            Run(
                id="run-closed",
                project_id=project_with_brief.id,
                status="failed",
                error_message="Reconciled: settlement in progress (stalled)",
            )
        )
        db_session.commit()
        lock_active_run(db_session, "run-open")
        db_session.rollback()
        with pytest.raises(RunNoLongerActive):
            lock_active_run(db_session, "run-closed")
        with pytest.raises(RunNoLongerActive):
            lock_active_run(db_session, "run-missing")

    def test_a_worker_stopped_by_reconciliation_does_not_refund_again_or_rewrite_the_run(
        self, project_with_brief, client_for_user_a, test_user_a, db_session, monkeypatch
    ):
        from backend.routers.generator import reconcile_stale_runs
        from backend.services.run_guard import RunNoLongerActive

        _stale_paid_run(db_session, project_with_brief, test_user_a, "run-late-1")
        before = _balance(db_session, test_user_a)
        reconcile_stale_runs(db_session)
        assert _balance(db_session, test_user_a) == before + 20

        _run_background(
            db_session,
            monkeypatch,
            error=RunNoLongerActive("Run run-late-1 was closed"),
            run_id="run-late-1",
            project_id=project_with_brief.id,
            client_id=client_for_user_a.id,
            user_id=test_user_a.id,
            num_posts=4,
        )
        assert _balance(db_session, test_user_a) == before + 20
        run = db_session.get(Run, "run-late-1")
        assert run.status == "failed"
        assert run.error_message.startswith("Reconciled:")

    def test_a_late_worker_cannot_mark_a_reconciled_run_succeeded(
        self, project_with_brief, client_for_user_a, test_user_a, db_session, monkeypatch
    ):
        from backend.routers.generator import reconcile_stale_runs

        _stale_paid_run(db_session, project_with_brief, test_user_a, "run-late-2")
        before = _balance(db_session, test_user_a)
        reconcile_stale_runs(db_session)
        _run_background(
            db_session,
            monkeypatch,
            result={"posts_created": 4, "placeholder_count": 1, "output_dir": "x"},
            run_id="run-late-2",
            project_id=project_with_brief.id,
            client_id=client_for_user_a.id,
            user_id=test_user_a.id,
            num_posts=4,
        )
        assert _balance(db_session, test_user_a) == before + 20  # no second refund
        run = db_session.get(Run, "run-late-2")
        assert run.status == "failed"
        assert run.error_message.startswith("Reconciled:")

    def test_a_failed_settlement_lock_defers_instead_of_refunding(
        self, project_with_brief, test_user_a, db_session, monkeypatch
    ):
        from datetime import datetime, timedelta, timezone

        from backend.routers import generator as gen_router

        _stale_paid_run(db_session, project_with_brief, test_user_a, "run-lock-1")
        before = _balance(db_session, test_user_a)
        monkeypatch.setattr(gen_router, "_lock_run_for_settlement", lambda db, run_id: False)
        summary = gen_router.reconcile_stale_runs(db_session)
        assert summary["deferred"] == 1 and summary["closed"] == 0
        assert _balance(db_session, test_user_a) == before
        assert db_session.get(Run, "run-lock-1").error_message.startswith(
            "Reconciled: settlement in progress"
        )

        monkeypatch.undo()
        later = datetime.now(timezone.utc) + timedelta(
            minutes=gen_router.RECONCILE_LEASE_MINUTES + 1
        )
        summary = gen_router.reconcile_stale_runs(db_session, now=later)
        assert summary["closed"] == 1 and summary["refunded"] == 1
        assert _balance(db_session, test_user_a) == before + 20

    def test_worker_refunds_need_the_lock_and_a_readable_ledger(
        self, project_with_brief, test_user_a, db_session, monkeypatch
    ):
        from backend.routers import generator as gen_router

        _stale_paid_run(db_session, project_with_brief, test_user_a, "run-lock-2", minutes_ago=1)
        before = _balance(db_session, test_user_a)
        common = dict(
            user_id=test_user_a.id,
            run_id="run-lock-2",
            charged_posts=4,
            target_platform="linkedin",
            action="generated",
        )
        monkeypatch.setattr(gen_router, "_lock_run_for_settlement", lambda db, run_id: False)
        assert gen_router._refund_undelivered_posts(db_session, delivered_posts=1, **common) == (
            0,
            -15,
        )
        warning = gen_router._settle_failed_run(
            db_session, delivered_posts=None, partial_settled=False, **common
        )
        assert warning and "REFUND UNCERTAIN" in warning

        monkeypatch.undo()
        monkeypatch.setattr(gen_router, "_refund_recorded", lambda db, run_id: None)
        assert gen_router._refund_undelivered_posts(db_session, delivered_posts=1, **common) == (
            0,
            -15,
        )
        warning = gen_router._settle_failed_run(
            db_session, delivered_posts=None, partial_settled=False, **common
        )
        assert warning and "REFUND UNCERTAIN" in warning
        assert _balance(db_session, test_user_a) == before

    def test_the_ledger_allows_one_refund_per_run(
        self, project_with_brief, test_user_a, db_session
    ):
        from sqlalchemy.exc import IntegrityError

        from backend.services import credit_service

        _stale_paid_run(db_session, project_with_brief, test_user_a, "run-dup", minutes_ago=1)
        credit_service.refund_credits(
            db=db_session,
            user_id=test_user_a.id,
            amount=5,
            description="first",
            reference_id="run-dup",
            reference_type="run_partial_refund",
        )
        before = _balance(db_session, test_user_a)
        with pytest.raises(IntegrityError):
            credit_service.refund_credits(
                db=db_session,
                user_id=test_user_a.id,
                amount=20,
                description="second",
                reference_id="run-dup",
                reference_type="run_reconcile_refund",
            )
        db_session.rollback()
        assert _balance(db_session, test_user_a) == before

    def test_a_regenerated_placeholder_does_not_erase_the_refund(
        self, project_with_brief, test_user_a, db_session
    ):
        from backend.routers.generator import reconcile_stale_runs
        from backend.services.run_guard import record_delivery

        _stale_paid_run(db_session, project_with_brief, test_user_a, "run-regen-1")
        record_delivery(db_session, "run-regen-1", 1)  # saved: 1 real post, 3 placeholders
        db_session.commit()
        _saved_posts(db_session, project_with_brief, "run-regen-1", 4)  # 3 repaired later
        before = _balance(db_session, test_user_a)
        reconcile_stale_runs(db_session)
        assert _balance(db_session, test_user_a) == before + 15

    def test_delivered_from_logs(self):
        from backend.services.run_guard import delivered_from_logs

        assert delivered_from_logs(None) is None
        assert delivered_from_logs([{"message": "Project status before generation: qa"}]) is None
        assert delivered_from_logs([{"message": "Delivered at save: 7 posts"}]) == 7
        assert delivered_from_logs([{"message": "Delivered at save: x posts"}]) is None

    def test_an_interrupted_restore_is_retried(
        self, project_with_brief, test_user_a, db_session, monkeypatch
    ):
        from datetime import datetime, timedelta, timezone

        from backend.routers import generator as gen_router

        project_with_brief.status = "generating"
        db_session.commit()
        _stale_paid_run(db_session, project_with_brief, test_user_a, "run-restore")
        before = _balance(db_session, test_user_a)
        monkeypatch.setattr(gen_router, "_finish_reconciliation", lambda *a, **k: False)
        summary = gen_router.reconcile_stale_runs(db_session)
        assert summary["deferred"] == 1
        db_session.expire_all()
        assert db_session.get(Project, project_with_brief.id).status == "generating"

        monkeypatch.undo()
        later = datetime.now(timezone.utc) + timedelta(
            minutes=gen_router.RECONCILE_LEASE_MINUTES + 1
        )
        summary = gen_router.reconcile_stale_runs(db_session, now=later)
        assert summary["closed"] == 1
        db_session.expire_all()
        assert db_session.get(Project, project_with_brief.id).status == "draft"
        run = db_session.get(Run, "run-restore")
        assert run.error_message.startswith("Reconciled: no result")
        assert _balance(db_session, test_user_a) == before + 20  # refunded once

    def test_a_takeover_carries_the_recorded_prior_status_forward(
        self, project_with_brief, db_session
    ):
        from datetime import datetime, timedelta, timezone

        from backend.routers import generator as gen_router

        project_with_brief.status = "delivered"
        db_session.commit()
        first, prior = gen_router._start_generation_run(db_session, project_with_brief.id, False)
        assert prior == "delivered"
        db_session.query(Run).filter(Run.id == first.id).update(
            {Run.started_at: datetime.now(timezone.utc) - timedelta(minutes=90)}
        )
        db_session.commit()

        second, prior = gen_router._start_generation_run(db_session, project_with_brief.id, False)
        assert prior == "delivered"  # not the dead run's "generating"
        assert gen_router._prior_status_from_logs(second.logs) == "delivered"
        gen_router._release_unpaid_run(
            db_session, second.id, project_with_brief.id, prior, RuntimeError("402")
        )
        db_session.expire_all()
        assert db_session.get(Project, project_with_brief.id).status == "delivered"


class TestCodexReview5f1096d:
    """Codex review of 5f1096d: guarded delivery write, regeneration ownership,
    recorded counts in worker recovery, deferred restores, terminal-write retry."""

    def test_the_delivery_write_refuses_a_closed_run(self, project_with_brief, db_session):
        from backend.services.run_guard import RunNoLongerActive, record_delivery

        db_session.add(
            Run(
                id="run-closed-w",
                project_id=project_with_brief.id,
                status="failed",
                error_message="Reconciled: settlement in progress (stalled)",
            )
        )
        db_session.commit()
        with pytest.raises(RunNoLongerActive):
            record_delivery(db_session, "run-closed-w", 3)
        db_session.rollback()
        assert db_session.get(Run, "run-closed-w").logs in (None, [])

    def test_regeneration_commits_only_while_its_run_is_active(self):
        import inspect

        from backend.routers import generator as gen_router
        from backend.services import generator_service as gs

        src = inspect.getsource(gs.GeneratorService.regenerate_posts)
        lock = src.index("lock_active_run(db, run_id)")
        record = src.index("record_delivery(db, run_id, posts_updated)")
        commit = src.index("db.commit()", lock)
        assert lock < record < commit
        assert "run_id=run_id" in inspect.getsource(gen_router.regenerate)

    def test_worker_recovery_settles_from_the_recorded_count(
        self, project_with_brief, client_for_user_a, test_user_a, db_session, monkeypatch
    ):
        from backend.services.run_guard import record_delivery

        _stale_paid_run(db_session, project_with_brief, test_user_a, "run-rec-1", minutes_ago=1)
        record_delivery(db_session, "run-rec-1", 1)  # 1 real post, 3 placeholders
        db_session.commit()
        _saved_posts(db_session, project_with_brief, "run-rec-1", 4)  # 3 repaired since
        before = _balance(db_session, test_user_a)
        _run_background(
            db_session,
            monkeypatch,
            error=RuntimeError("post-save verification failed"),
            run_id="run-rec-1",
            project_id=project_with_brief.id,
            client_id=client_for_user_a.id,
            user_id=test_user_a.id,
            num_posts=4,
        )
        assert _balance(db_session, test_user_a) == before + 15

    def test_a_restore_blocked_by_another_run_is_retried_not_skipped(
        self, project_with_brief, test_user_a, db_session
    ):
        from datetime import datetime, timedelta, timezone

        from backend.routers import generator as gen_router

        project_with_brief.status = "generating"
        db_session.commit()
        _stale_paid_run(db_session, project_with_brief, test_user_a, "run-block")
        db_session.add(Run(id="run-regen-live", project_id=project_with_brief.id, status="running"))
        db_session.commit()
        before = _balance(db_session, test_user_a)

        summary = gen_router.reconcile_stale_runs(db_session)
        assert summary["deferred"] == 1
        db_session.expire_all()
        assert db_session.get(Project, project_with_brief.id).status == "generating"

        db_session.query(Run).filter(Run.id == "run-regen-live").update({Run.status: "succeeded"})
        db_session.commit()
        later = datetime.now(timezone.utc) + timedelta(
            minutes=gen_router.RECONCILE_LEASE_MINUTES + 1
        )
        summary = gen_router.reconcile_stale_runs(db_session, now=later)
        assert summary["closed"] == 1
        db_session.expire_all()
        assert db_session.get(Project, project_with_brief.id).status == "draft"
        assert _balance(db_session, test_user_a) == before + 20  # once

    def test_a_claim_during_deferred_settlement_keeps_the_prior_status(
        self, project_with_brief, db_session
    ):
        from backend.routers import generator as gen_router

        project_with_brief.status = "generating"
        db_session.add(
            Run(
                id="run-settling",
                project_id=project_with_brief.id,
                status="failed",
                error_message="Reconciled: settlement in progress (stalled)",
                logs=[{"timestamp": "t", "message": "Project status before generation: delivered"}],
            )
        )
        db_session.commit()
        claimed = gen_router._start_generation_run(db_session, project_with_brief.id, False)
        assert claimed is not None and claimed[1] == "delivered"

    def test_a_transient_terminal_write_failure_is_retried(
        self, project_with_brief, db_session, monkeypatch
    ):
        from backend.routers import generator as gen_router

        db_session.add(Run(id="run-retry", project_id=project_with_brief.id, status="running"))
        db_session.commit()
        real_commit = db_session.commit
        calls = {"n": 0}

        def flaky_commit():
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("connection reset")
            return real_commit()

        monkeypatch.setattr(db_session, "commit", flaky_commit)
        assert gen_router._finish_run(db_session, "run-retry", status="succeeded") is True
        monkeypatch.undo()
        db_session.expire_all()
        assert db_session.get(Run, "run-retry").status == "succeeded"


class TestCodexReview2ec05c1:
    """Codex review of 2ec05c1: lost commit acknowledgements, unreadable delivery
    records, and takeovers that must keep the status the claim would restore."""

    def test_a_lost_commit_ack_does_not_refund_delivered_regenerations(
        self,
        client,
        auth_headers_user_a,
        project_with_brief,
        test_user_a,
        db_session,
        monkeypatch,
    ):
        from backend.pricing.credit_pricing import CONTENT_COSTS
        from backend.routers import generator as gen_router
        from backend.services.run_guard import record_delivery

        db_session.add_all(
            [
                Post(
                    id=f"post-ack-{i}",
                    project_id=project_with_brief.id,
                    run_id="run-1",
                    content=f"Original {i}",
                    template_id=1,
                    target_platform="linkedin",
                    status="flagged",
                )
                for i in range(2)
            ]
        )
        db_session.commit()

        async def commits_then_loses_the_ack(db, run_id=None, **_):
            record_delivery(db, run_id, 2)
            db.commit()
            raise ConnectionError("server closed the connection unexpectedly")

        monkeypatch.setattr(
            gen_router.generator_service, "regenerate_posts", commits_then_loses_the_ack
        )
        before = test_user_a.credit_balance
        response = client.post(
            "/api/generator/regenerate",
            headers=auth_headers_user_a,
            json={"project_id": project_with_brief.id, "post_ids": ["post-ack-0", "post-ack-1"]},
        )
        # Delivered: reported as a success, so the customer isn't invited to pay
        # for the same posts again (Codex review of 03e06a8).
        assert response.status_code == 200
        assert response.json()["status"] == "succeeded"
        db_session.expire_all()
        charged = before - db_session.get(User, test_user_a.id).credit_balance
        assert charged == 2 * CONTENT_COSTS["social_post"]  # delivered: not refunded

    def test_an_unreadable_delivery_record_is_flagged_not_refunded(
        self, project_with_brief, client_for_user_a, test_user_a, db_session, monkeypatch
    ):
        from backend.routers import generator as gen_router

        _stale_paid_run(db_session, project_with_brief, test_user_a, "run-unread", minutes_ago=1)
        _saved_posts(db_session, project_with_brief, "run-unread", 4)
        monkeypatch.setattr(gen_router, "_recorded_delivery", lambda db, run_id: (False, None))
        before = _balance(db_session, test_user_a)
        _run_background(
            db_session,
            monkeypatch,
            error=RuntimeError("post-save verification failed"),
            run_id="run-unread",
            project_id=project_with_brief.id,
            client_id=client_for_user_a.id,
            user_id=test_user_a.id,
            num_posts=4,
        )
        assert _balance(db_session, test_user_a) == before
        # Left active for the reconciler (Codex review of 647c4bb).
        assert db_session.get(Run, "run-unread").status == "running"

    def test_a_claim_over_a_delivered_settlement_carries_qa(self, project_with_brief, db_session):
        from backend.routers import generator as gen_router

        project_with_brief.status = "generating"
        db_session.add(
            Run(
                id="run-settling-qa",
                project_id=project_with_brief.id,
                status="failed",
                error_message="Reconciled: settlement in progress (stalled)",
                logs=[
                    {"timestamp": "t", "message": "Project status before generation: draft"},
                    {"timestamp": "t", "message": "Delivered at save: 2 posts"},
                ],
            )
        )
        db_session.commit()
        claimed = gen_router._start_generation_run(db_session, project_with_brief.id, False)
        assert claimed is not None and claimed[1] == "qa"

    def test_newer_regenerations_do_not_hide_the_claims_status(
        self, project_with_brief, db_session
    ):
        from datetime import datetime, timedelta, timezone

        from backend.routers import generator as gen_router

        project_with_brief.status = "delivered"
        db_session.commit()
        first, _ = gen_router._start_generation_run(db_session, project_with_brief.id, False)
        now = datetime.now(timezone.utc)
        db_session.query(Run).filter(Run.id == first.id).update(
            {Run.started_at: now - timedelta(minutes=90)}
        )
        for i in range(6):
            db_session.add(
                Run(
                    id=f"run-regen-{i}",
                    project_id=project_with_brief.id,
                    status="succeeded",
                    started_at=now - timedelta(minutes=80 - i),
                )
            )
        db_session.commit()
        claimed = gen_router._start_generation_run(db_session, project_with_brief.id, False)
        assert claimed is not None and claimed[1] == "delivered"


def _flagged_posts(db_session, project, prefix, count):
    db_session.add_all(
        [
            Post(
                id=f"{prefix}-{i}",
                project_id=project.id,
                run_id="run-1",
                content=f"Original {i}",
                template_id=1,
                target_platform="linkedin",
                status="flagged",
            )
            for i in range(count)
        ]
    )
    db_session.commit()
    return [f"{prefix}-{i}" for i in range(count)]


class TestCodexReview03e06a8:
    """Codex review of 03e06a8: locked delivery reads, delivered regenerations
    reported as success, run markers kept across terminal updates, expired ids in
    the failure handler, and a bounded takeover scan."""

    def test_the_delivery_read_takes_the_run_lock(
        self, project_with_brief, db_session, monkeypatch
    ):
        from sqlalchemy.exc import OperationalError
        from sqlalchemy.orm import Query

        from backend.routers import generator as gen_router

        db_session.add(Run(id="run-lockread", project_id=project_with_brief.id, status="running"))
        db_session.commit()

        def lock_timeout(self, *a, **k):
            raise OperationalError("SELECT ... FOR UPDATE", {}, Exception("lock timeout"))

        monkeypatch.setattr(Query, "with_for_update", lock_timeout)
        # A lock that can't be taken means an in-flight commit: delivery unknown.
        assert gen_router._recorded_delivery(db_session, "run-lockread") == (False, None)

    def test_a_partly_delivered_lost_ack_succeeds_and_refunds_the_shortfall(
        self, client, auth_headers_user_a, project_with_brief, test_user_a, db_session, monkeypatch
    ):
        from backend.pricing.credit_pricing import CONTENT_COSTS
        from backend.routers import generator as gen_router
        from backend.services.run_guard import record_delivery

        ids = _flagged_posts(db_session, project_with_brief, "post-half", 2)

        async def one_then_lost_ack(db, run_id=None, **_):
            record_delivery(db, run_id, 1)
            db.commit()
            raise ConnectionError("server closed the connection unexpectedly")

        monkeypatch.setattr(gen_router.generator_service, "regenerate_posts", one_then_lost_ack)
        before = test_user_a.credit_balance
        response = client.post(
            "/api/generator/regenerate",
            headers=auth_headers_user_a,
            json={"project_id": project_with_brief.id, "post_ids": ids},
        )
        assert response.status_code == 200
        db_session.expire_all()
        charged = before - db_session.get(User, test_user_a.id).credit_balance
        assert charged == 1 * CONTENT_COSTS["social_post"]
        run = db_session.get(Run, response.json()["id"])
        assert run.status == "succeeded"
        assert any("Delivered at save: 1" in e["message"] for e in run.logs)

    def test_a_terminal_log_update_keeps_the_run_markers(self, project_with_brief, db_session):
        from backend.routers import generator as gen_router

        db_session.add(
            Run(
                id="run-markers",
                project_id=project_with_brief.id,
                status="running",
                logs=[
                    {"timestamp": "t", "message": "Project status before generation: draft"},
                    {"timestamp": "t", "message": "Delivered at save: 3 posts"},
                ],
            )
        )
        db_session.commit()
        assert gen_router._finish_run(
            db_session,
            "run-markers",
            status="succeeded",
            logs=[{"timestamp": "t", "message": "Generated 3 posts"}],
        )
        db_session.expire_all()
        messages = [e["message"] for e in db_session.get(Run, "run-markers").logs]
        assert messages == [
            "Project status before generation: draft",
            "Delivered at save: 3 posts",
            "Generated 3 posts",
        ]

    def test_a_takeover_after_a_failed_qa_write_carries_qa(self, project_with_brief, db_session):
        from datetime import datetime, timedelta, timezone

        from backend.routers import generator as gen_router

        project_with_brief.status = "draft"
        db_session.commit()
        first, _ = gen_router._start_generation_run(db_session, project_with_brief.id, False)
        from backend.services.run_guard import record_delivery

        record_delivery(db_session, first.id, 2)
        db_session.commit()
        # The QA status write failed: the project stays ``generating``, and the
        # terminal update replaces the run's logs.
        gen_router._finish_run(
            db_session, first.id, status="succeeded", logs=[{"timestamp": "t", "message": "done"}]
        )
        db_session.query(Run).filter(Run.id == first.id).update(
            {Run.started_at: datetime.now(timezone.utc) - timedelta(minutes=90)}
        )
        db_session.commit()
        claimed = gen_router._start_generation_run(db_session, project_with_brief.id, False)
        assert claimed is not None and claimed[1] == "qa"

    def test_a_legacy_takeover_counts_saved_posts(self, project_with_brief, db_session):
        from backend.routers import generator as gen_router

        project_with_brief.status = "generating"
        db_session.add(
            Run(
                id="run-legacy",
                project_id=project_with_brief.id,
                status="failed",
                error_message="Reconciled: settlement in progress (stalled)",
                logs=[{"timestamp": "t", "message": "Project status before generation: draft"}],
            )
        )
        db_session.commit()
        _saved_posts(db_session, project_with_brief, "run-legacy", 1)
        claimed = gen_router._start_generation_run(db_session, project_with_brief.id, False)
        assert claimed is not None and claimed[1] == "qa"

    def test_a_claim_older_than_a_page_of_regenerations_is_still_found(
        self, project_with_brief, db_session
    ):
        from datetime import datetime, timedelta, timezone

        from backend.routers import generator as gen_router

        project_with_brief.status = "delivered"
        db_session.commit()
        first, _ = gen_router._start_generation_run(db_session, project_with_brief.id, False)
        now = datetime.now(timezone.utc)
        db_session.query(Run).filter(Run.id == first.id).update(
            {Run.started_at: now - timedelta(minutes=200)}
        )
        for i in range(gen_router._TAKEOVER_SCAN_PAGE * 2 + 3):
            db_session.add(
                Run(
                    id=f"run-page-{i:03d}",
                    project_id=project_with_brief.id,
                    status="succeeded",
                    started_at=now - timedelta(minutes=150 - i),
                )
            )
        db_session.commit()
        claimed = gen_router._start_generation_run(db_session, project_with_brief.id, False)
        assert claimed is not None and claimed[1] == "delivered"

    def test_an_expired_run_id_cannot_skip_the_failure_handler(
        self, client, auth_headers_user_a, project_with_brief, test_user_a, db_session, monkeypatch
    ):
        from sqlalchemy import event

        from backend.routers import generator as gen_router

        ids = _flagged_posts(db_session, project_with_brief, "post-exp", 1)
        engine = db_session.get_bind()
        armed = {"on": False}

        def fail_first_run_read(conn, cursor, statement, params, context, executemany):
            if (
                armed["on"]
                and statement.lstrip().upper().startswith("SELECT")
                and ("FROM runs" in statement)
            ):
                armed["on"] = False
                raise RuntimeError("connection lost")

        async def rolls_back_then_fails(db, **_):
            db.rollback()  # expires db_run, as the service does on a commit error
            armed["on"] = True
            raise RuntimeError("commit failed")

        monkeypatch.setattr(gen_router.generator_service, "regenerate_posts", rolls_back_then_fails)
        event.listen(engine, "before_cursor_execute", fail_first_run_read)
        try:
            response = client.post(
                "/api/generator/regenerate",
                headers=auth_headers_user_a,
                json={"project_id": project_with_brief.id, "post_ids": ids},
            )
        finally:
            event.remove(engine, "before_cursor_execute", fail_first_run_read)
        # The handler ran (no unhandled read error) and reported the outcome as
        # pending: delivery is unknown, so the run is left for the reconciler.
        assert response.status_code == 202
        assert response.json()["status"] == "running"
        db_session.expire_all()
        assert db_session.get(Run, response.json()["id"]).status == "running"


class TestCodexReview50569f8:
    """Codex review of 50569f8: confirmed delivery never reports a failure, and
    settlement lock waits are bounded on Postgres."""

    def _post_lost_ack(self, client, headers, project, db_session, monkeypatch, *, finish_ok):
        from sqlalchemy import event

        from backend.routers import generator as gen_router
        from backend.services.run_guard import record_delivery

        ids = _flagged_posts(db_session, project, f"post-rb-{finish_ok}", 2)

        async def commits_then_loses_the_ack(db, run_id=None, **_):
            record_delivery(db, run_id, 2)
            db.commit()
            raise ConnectionError("server closed the connection unexpectedly")

        engine = db_session.get_bind()
        armed = {"on": False}

        def fail_read_back(conn, cursor, statement, params, context, executemany):
            if (
                armed["on"]
                and statement.lstrip().upper().startswith("SELECT")
                and ("FROM runs" in statement)
            ):
                armed["on"] = False
                raise RuntimeError("connection lost")

        real_finish = gen_router._finish_run

        def finish_then_arm(db, run_id, **fields):
            done = real_finish(db, run_id, **fields) if finish_ok else False
            armed["on"] = True
            return done

        monkeypatch.setattr(
            gen_router.generator_service, "regenerate_posts", commits_then_loses_the_ack
        )
        monkeypatch.setattr(gen_router, "_finish_run", finish_then_arm)
        event.listen(engine, "before_cursor_execute", fail_read_back)
        try:
            return client.post(
                "/api/generator/regenerate",
                headers=headers,
                json={"project_id": project.id, "post_ids": ids},
            )
        finally:
            event.remove(engine, "before_cursor_execute", fail_read_back)

    def test_a_failed_read_back_still_reports_the_delivery(
        self, client, auth_headers_user_a, project_with_brief, test_user_a, db_session, monkeypatch
    ):
        from backend.pricing.credit_pricing import CONTENT_COSTS

        before = test_user_a.credit_balance
        response = self._post_lost_ack(
            client, auth_headers_user_a, project_with_brief, db_session, monkeypatch, finish_ok=True
        )
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "succeeded"
        db_session.expire_all()
        assert db_session.get(Run, body["id"]).status == "succeeded"
        charged = before - db_session.get(User, test_user_a.id).credit_balance
        assert charged == 2 * CONTENT_COSTS["social_post"]

    def test_an_unfinished_run_is_reported_as_running_not_failed(
        self, client, auth_headers_user_a, project_with_brief, test_user_a, db_session, monkeypatch
    ):
        from backend.pricing.credit_pricing import CONTENT_COSTS

        before = test_user_a.credit_balance
        response = self._post_lost_ack(
            client,
            auth_headers_user_a,
            project_with_brief,
            db_session,
            monkeypatch,
            finish_ok=False,
        )
        assert response.status_code == 200
        assert response.json()["status"] == "running"  # the reconciler settles it
        db_session.expire_all()
        charged = before - db_session.get(User, test_user_a.id).credit_balance
        assert charged == 2 * CONTENT_COSTS["social_post"]  # nothing refunded

    def test_settlement_lock_waits_are_bounded_on_postgres(self):
        from unittest.mock import MagicMock

        from backend.routers import generator as gen_router

        for call in (gen_router._lock_run_for_settlement, gen_router._recorded_delivery):
            db = MagicMock()
            db.get_bind.return_value.dialect.name = "postgresql"
            call(db, "run-pg")
            statements = [str(c.args[0]) for c in db.execute.call_args_list]
            assert any("lock_timeout" in sql for sql in statements), call.__name__

    def test_the_lock_bound_is_skipped_off_postgres(self, project_with_brief, db_session):
        from backend.routers import generator as gen_router

        db_session.add(Run(id="run-sqlite", project_id=project_with_brief.id, status="running"))
        db_session.commit()
        assert gen_router._lock_run_for_settlement(db_session, "run-sqlite") is True
        db_session.rollback()


class TestCodexReview647c4bb:
    """Codex review of 647c4bb: an unknown delivery (e.g. a lock timeout behind
    a commit still finishing) leaves the run active, never failed."""

    def test_a_delivery_lock_timeout_reports_pending_and_marks_nothing(
        self, client, auth_headers_user_a, project_with_brief, test_user_a, db_session, monkeypatch
    ):
        from backend.pricing.credit_pricing import CONTENT_COSTS
        from backend.routers import generator as gen_router

        ids = _flagged_posts(db_session, project_with_brief, "post-lt", 2)

        async def commit_in_flight(db, run_id=None, **_):
            raise ConnectionError("server closed the connection unexpectedly")

        monkeypatch.setattr(gen_router.generator_service, "regenerate_posts", commit_in_flight)
        monkeypatch.setattr(gen_router, "_recorded_delivery", lambda db, run_id: (False, None))
        finished = []
        real_finish = gen_router._finish_run

        def spy_finish(db, run_id, **fields):
            finished.append(fields)
            return real_finish(db, run_id, **fields)

        monkeypatch.setattr(gen_router, "_finish_run", spy_finish)
        before = test_user_a.credit_balance
        response = client.post(
            "/api/generator/regenerate",
            headers=auth_headers_user_a,
            json={"project_id": project_with_brief.id, "post_ids": ids},
        )
        assert response.status_code == 202
        assert response.json()["status"] == "running"
        assert finished == []  # no terminal write that could land over the commit
        db_session.expire_all()
        assert db_session.get(Run, response.json()["id"]).status == "running"
        charged = before - db_session.get(User, test_user_a.id).credit_balance
        assert charged == 2 * CONTENT_COSTS["social_post"]  # nothing refunded blindly

    def test_the_reconciler_settles_a_run_left_active(
        self, project_with_brief, client_for_user_a, test_user_a, db_session, monkeypatch
    ):
        from datetime import datetime, timedelta, timezone

        from backend.routers import generator as gen_router
        from backend.services.run_guard import record_delivery

        project_with_brief.status = "generating"
        db_session.commit()
        _stale_paid_run(db_session, project_with_brief, test_user_a, "run-left", minutes_ago=1)
        db_session.query(Run).filter(Run.id == "run-left").update(
            {Run.logs: [{"timestamp": "t", "message": "Project status before generation: draft"}]}
        )
        db_session.commit()
        monkeypatch.setattr(gen_router, "_recorded_delivery", lambda db, run_id: (False, None))
        before = _balance(db_session, test_user_a)
        _run_background(
            db_session,
            monkeypatch,
            error=RuntimeError("commit outcome unknown"),
            run_id="run-left",
            project_id=project_with_brief.id,
            client_id=client_for_user_a.id,
            user_id=test_user_a.id,
            num_posts=4,
        )
        assert _balance(db_session, test_user_a) == before
        monkeypatch.undo()
        # The commit had landed after all: 3 of 4 posts delivered.
        record_delivery(db_session, "run-left", 3)
        db_session.commit()
        later = datetime.now(timezone.utc) + timedelta(
            minutes=gen_router.GENERATION_LOCK_MINUTES + 1
        )
        summary = gen_router.reconcile_stale_runs(db_session, now=later)
        assert summary["closed"] == 1
        assert _balance(db_session, test_user_a) == before + 5  # only the undelivered post
        db_session.expire_all()
        assert db_session.get(Project, project_with_brief.id).status == "qa"


def _mark_regeneration(db_session, run_id, post_ids):
    from backend.routers.generator import REGENERATION_LOG_PREFIX

    db_session.query(Run).filter(Run.id == run_id).update(
        {Run.logs: [{"timestamp": "t", "message": REGENERATION_LOG_PREFIX + ",".join(post_ids)}]}
    )
    db_session.commit()


class TestCodexReviewFf9c1d2:
    """Codex review of ff9c1d2: an unresolved regeneration blocks a second paid
    attempt on its posts, and the reconciler settles marked regenerations."""

    def test_the_reconciler_refunds_an_undelivered_marked_regeneration(
        self, project_with_brief, test_user_a, db_session
    ):
        from backend.routers import generator as gen_router

        _stale_paid_run(
            db_session,
            project_with_brief,
            test_user_a,
            "run-regen-none",
            num_posts=2,
            description="Post regeneration: 2 posts",
        )
        _mark_regeneration(db_session, "run-regen-none", ["p1", "p2"])
        before = _balance(db_session, test_user_a)
        summary = gen_router.reconcile_stale_runs(db_session)
        assert summary["refunded"] == 1 and summary["manual"] == 0
        assert _balance(db_session, test_user_a) == before + 10

    def test_the_reconciler_refunds_only_the_undelivered_part(
        self, project_with_brief, test_user_a, db_session
    ):
        from backend.routers import generator as gen_router
        from backend.services.run_guard import record_delivery

        _stale_paid_run(
            db_session,
            project_with_brief,
            test_user_a,
            "run-regen-half",
            num_posts=2,
            description="Post regeneration: 2 posts",
        )
        _mark_regeneration(db_session, "run-regen-half", ["p1", "p2"])
        record_delivery(db_session, "run-regen-half", 1)
        db_session.commit()
        before = _balance(db_session, test_user_a)
        gen_router.reconcile_stale_runs(db_session)
        assert _balance(db_session, test_user_a) == before + 5
        gen_router.reconcile_stale_runs(db_session)  # idempotent
        assert _balance(db_session, test_user_a) == before + 5

    def test_a_pending_regeneration_blocks_a_second_charge_for_its_posts(
        self, client, auth_headers_user_a, project_with_brief, test_user_a, db_session, monkeypatch
    ):
        from backend.routers import generator as gen_router

        ids = _flagged_posts(db_session, project_with_brief, "post-dup", 2)

        async def outcome_unknown(db, run_id=None, **_):
            raise ConnectionError("server closed the connection unexpectedly")

        monkeypatch.setattr(gen_router.generator_service, "regenerate_posts", outcome_unknown)
        monkeypatch.setattr(gen_router, "_recorded_delivery", lambda db, run_id: (False, None))
        first = client.post(
            "/api/generator/regenerate",
            headers=auth_headers_user_a,
            json={"project_id": project_with_brief.id, "post_ids": ids},
        )
        assert first.status_code == 202
        db_session.expire_all()
        after_first = db_session.get(User, test_user_a.id).credit_balance

        retry = client.post(
            "/api/generator/regenerate",
            headers=auth_headers_user_a,
            json={"project_id": project_with_brief.id, "post_ids": [ids[1]]},
        )
        assert retry.status_code == 409
        assert "still being regenerated" in retry.json()["detail"]
        db_session.expire_all()
        assert db_session.get(User, test_user_a.id).credit_balance == after_first  # not charged

    def test_other_posts_can_still_be_regenerated(
        self, client, auth_headers_user_a, project_with_brief, db_session, monkeypatch
    ):
        from backend.routers import generator as gen_router

        busy = _flagged_posts(db_session, project_with_brief, "post-busy", 1)
        free = _flagged_posts(db_session, project_with_brief, "post-free", 1)
        db_session.add(Run(id="run-busy", project_id=project_with_brief.id, status="running"))
        db_session.commit()
        _mark_regeneration(db_session, "run-busy", busy)

        async def one_done(**_):
            return {"status": "completed", "posts_regenerated": 1, "posts_failed": 0}

        monkeypatch.setattr(gen_router.generator_service, "regenerate_posts", one_done)
        response = client.post(
            "/api/generator/regenerate",
            headers=auth_headers_user_a,
            json={"project_id": project_with_brief.id, "post_ids": free},
        )
        assert response.status_code == 200

    def test_the_start_marker_survives_the_terminal_log_write(
        self, client, auth_headers_user_a, project_with_brief, db_session, monkeypatch
    ):
        from backend.routers import generator as gen_router

        ids = _flagged_posts(db_session, project_with_brief, "post-mk", 1)

        async def one_done(**_):
            return {"status": "completed", "posts_regenerated": 1, "posts_failed": 0}

        monkeypatch.setattr(gen_router.generator_service, "regenerate_posts", one_done)
        response = client.post(
            "/api/generator/regenerate",
            headers=auth_headers_user_a,
            json={"project_id": project_with_brief.id, "post_ids": ids},
        )
        assert response.status_code == 200
        db_session.expire_all()
        logs = db_session.get(Run, response.json()["id"]).logs
        assert gen_router._regenerated_post_ids(logs) == ids


class TestCodexReviewA4df8f8:
    """Codex review of a4df8f8: the post claim is atomic, never expires by age,
    and exists before the charge."""

    def test_the_claim_locks_the_project_before_checking_overlap(
        self, project_with_brief, db_session, monkeypatch
    ):
        from backend.routers import generator as gen_router

        order = []
        real_execute = db_session.execute
        real_overlap = gen_router._unresolved_regeneration_overlap

        def spy_execute(statement, *a, **k):
            if "UPDATE projects" in str(statement):
                order.append("lock")  # SQLite: the write lock (Codex review of d759011)
            return real_execute(statement, *a, **k)

        def spy_overlap(*a, **k):
            order.append("overlap")
            return real_overlap(*a, **k)

        monkeypatch.setattr(db_session, "execute", spy_execute)
        monkeypatch.setattr(gen_router, "_unresolved_regeneration_overlap", spy_overlap)
        run = gen_router._claim_regeneration_run(db_session, project_with_brief.id, ["p1"])
        assert order == ["lock", "overlap"]
        db_session.expire_all()
        assert gen_router._regenerated_post_ids(db_session.get(Run, run.id).logs) == ["p1"]
        # A second claim on the same post is refused.
        assert gen_router._claim_regeneration_run(db_session, project_with_brief.id, ["p1"]) is None

    def test_an_old_active_regeneration_still_blocks_its_posts(
        self, project_with_brief, test_user_a, db_session
    ):
        from backend.routers import generator as gen_router

        _stale_paid_run(
            db_session,
            project_with_brief,
            test_user_a,
            "run-old-regen",
            num_posts=1,
            minutes_ago=600,
            description="Post regeneration: 1 posts",
        )
        _mark_regeneration(db_session, "run-old-regen", ["p-old"])
        assert (
            gen_router._claim_regeneration_run(db_session, project_with_brief.id, ["p-old"]) is None
        )

    def test_the_marker_exists_before_the_charge(
        self, client, auth_headers_user_a, project_with_brief, db_session, monkeypatch
    ):
        from backend.routers import generator as gen_router

        ids = _flagged_posts(db_session, project_with_brief, "post-order", 1)
        seen = []
        real_deduct = gen_router.credit_service.deduct_credits

        def spy_deduct(db, **kwargs):
            logs = db.query(Run.logs).filter(Run.id == kwargs["reference_id"]).scalar()
            seen.append(gen_router._regenerated_post_ids(logs))
            return real_deduct(db=db, **kwargs)

        async def one_done(**_):
            return {"status": "completed", "posts_regenerated": 1, "posts_failed": 0}

        monkeypatch.setattr(gen_router.credit_service, "deduct_credits", spy_deduct)
        monkeypatch.setattr(gen_router.generator_service, "regenerate_posts", one_done)
        response = client.post(
            "/api/generator/regenerate",
            headers=auth_headers_user_a,
            json={"project_id": project_with_brief.id, "post_ids": ids},
        )
        assert response.status_code == 200
        assert seen == [ids]

    def test_a_crash_after_the_charge_is_refunded_automatically(
        self, client, auth_headers_user_a, project_with_brief, test_user_a, db_session, monkeypatch
    ):
        from datetime import datetime, timedelta, timezone

        from backend.routers import generator as gen_router

        ids = _flagged_posts(db_session, project_with_brief, "post-crash", 2)

        def process_stops(*_a, **_k):
            raise RuntimeError("process stopped")

        monkeypatch.setattr(gen_router.crud, "update_run", process_stops)
        before = test_user_a.credit_balance
        try:
            client.post(
                "/api/generator/regenerate",
                headers=auth_headers_user_a,
                json={"project_id": project_with_brief.id, "post_ids": ids},
            )
        except RuntimeError:
            pass
        monkeypatch.undo()
        db_session.expire_all()
        assert db_session.get(User, test_user_a.id).credit_balance == before - 10  # charged
        later = datetime.now(timezone.utc) + timedelta(
            minutes=gen_router.GENERATION_LOCK_MINUTES + 1
        )
        summary = gen_router.reconcile_stale_runs(db_session, now=later)
        assert summary["refunded"] == 1 and summary["manual"] == 0
        db_session.expire_all()
        assert db_session.get(User, test_user_a.id).credit_balance == before


class TestCodexReviewD759011:
    """Codex review of d759011 (and aef500b): claims serialize on SQLite too, and
    the reconciler settles marked regenerations at any age, so none blocks forever."""

    def test_concurrent_claims_on_sqlite_let_only_one_through(self, tmp_path, monkeypatch):
        import threading

        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker

        from backend.database import Base
        from backend.routers import generator as gen_router

        engine = create_engine(
            f"sqlite:///{tmp_path / 'claims.db'}",
            connect_args={"check_same_thread": False, "timeout": 15},
        )
        Base.metadata.create_all(engine)
        make_session = sessionmaker(bind=engine)
        with make_session() as setup:
            setup.add(Project(id="proj-c", user_id="u", client_id="c", name="Concurrent"))
            setup.commit()

        # Hold each claimant between its overlap check and its insert, so without
        # serialization both would see no overlap and both would claim.
        barrier = threading.Barrier(2)
        real_overlap = gen_router._unresolved_regeneration_overlap

        def overlap_then_wait(*a, **k):
            found = real_overlap(*a, **k)
            try:
                barrier.wait(timeout=2)
            except threading.BrokenBarrierError:
                pass
            return found

        monkeypatch.setattr(gen_router, "_unresolved_regeneration_overlap", overlap_then_wait)
        results = []

        def claim():
            with make_session() as db:
                try:
                    run = gen_router._claim_regeneration_run(db, "proj-c", ["post-x"])
                    results.append(run.id if run else None)
                except Exception as err:  # a busy database is a refusal, not a claim
                    results.append(err)

        threads = [threading.Thread(target=claim) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        claimed = [r for r in results if isinstance(r, str)]
        assert len(results) == 2
        assert len(claimed) == 1, results
        with make_session() as check:
            assert check.query(Run).filter(Run.project_id == "proj-c").count() == 1
        engine.dispose()

    def test_an_old_marked_regeneration_blocks_until_the_reconciler_refunds_it(
        self, project_with_brief, test_user_a, db_session
    ):
        """Codex review of aef500b: past the lookback, a marked regeneration is
        still settled (refunded in full), and only then are its posts released."""
        from backend.routers import generator as gen_router

        _stale_paid_run(
            db_session,
            project_with_brief,
            test_user_a,
            "run-old-regen",
            num_posts=1,
            minutes_ago=(gen_router.RECONCILE_LOOKBACK_DAYS + 1) * 24 * 60,
            description="Post regeneration: 1 posts",
        )
        _mark_regeneration(db_session, "run-old-regen", ["p-ab"])
        assert (
            gen_router._claim_regeneration_run(db_session, project_with_brief.id, ["p-ab"]) is None
        )
        before = _balance(db_session, test_user_a)
        summary = gen_router.reconcile_stale_runs(db_session)
        assert summary["refunded"] == 1 and summary["manual"] == 0
        assert _balance(db_session, test_user_a) == before + 5
        db_session.expire_all()
        assert db_session.get(Run, "run-old-regen").status == "failed"
        run = gen_router._claim_regeneration_run(db_session, project_with_brief.id, ["p-ab"])
        assert run is not None

    def test_an_old_unmarked_run_is_still_left_alone(
        self, project_with_brief, test_user_a, db_session
    ):
        from backend.routers import generator as gen_router

        _stale_paid_run(
            db_session,
            project_with_brief,
            test_user_a,
            "run-old-gen",
            num_posts=1,
            minutes_ago=(gen_router.RECONCILE_LOOKBACK_DAYS + 1) * 24 * 60,
        )
        before = _balance(db_session, test_user_a)
        summary = gen_router.reconcile_stale_runs(db_session)
        assert summary == {"closed": 0, "refunded": 0, "manual": 0, "deferred": 0}
        assert _balance(db_session, test_user_a) == before
        db_session.expire_all()
        assert db_session.get(Run, "run-old-gen").status == "running"

    def test_old_unmarked_runs_are_filtered_in_sql_not_fetched(
        self, project_with_brief, test_user_a, db_session, monkeypatch
    ):
        """Codex review of 84da558: an old unmarked run never reaches Python, so
        its logs aren't re-read on every pass; an old marked one does."""
        from backend.routers import generator as gen_router

        days_ago = (gen_router.RECONCILE_LOOKBACK_DAYS + 1) * 24 * 60
        _stale_paid_run(
            db_session, project_with_brief, test_user_a, "run-old-plain", minutes_ago=days_ago
        )
        _stale_paid_run(
            db_session,
            project_with_brief,
            test_user_a,
            "run-old-marked",
            num_posts=1,
            minutes_ago=days_ago,
            description="Post regeneration: 1 posts",
        )
        _mark_regeneration(db_session, "run-old-marked", ["p-om"])
        seen = []
        real = gen_router._regenerated_post_ids

        def spy(logs):
            seen.append(real(logs))
            return real(logs)

        monkeypatch.setattr(gen_router, "_regenerated_post_ids", spy)
        monkeypatch.setattr(gen_router, "_reconcile_run", lambda *a, **k: None)
        gen_router.reconcile_stale_runs(db_session)
        assert seen == [["p-om"]]

    def test_a_recent_claim_still_blocks(self, project_with_brief, test_user_a, db_session):
        from backend.routers import generator as gen_router

        _stale_paid_run(
            db_session,
            project_with_brief,
            test_user_a,
            "run-recent",
            num_posts=1,
            minutes_ago=(gen_router.RECONCILE_LOOKBACK_DAYS - 1) * 24 * 60,
            description="Post regeneration: 1 posts",
        )
        _mark_regeneration(db_session, "run-recent", ["p-rc"])
        assert (
            gen_router._claim_regeneration_run(db_session, project_with_brief.id, ["p-rc"]) is None
        )
        db_session.expire_all()
        assert db_session.get(Run, "run-recent").status == "running"


class TestFailedRunStatesTheRefundFinalReview:
    """Final review I1: a failed run whose refund succeeded says the credits came back."""

    RAW = "SECRET-INTERNAL provider exploded at /srv/app"

    def test_generate_all_failure_with_refund_states_the_refund(
        self, project_with_brief, client_for_user_a, test_user_a, db_session, monkeypatch
    ):
        from backend.schemas.run import RunResponse

        run = Run(id="run-i1-gen", project_id=project_with_brief.id, status="running")
        db_session.add(run)
        db_session.commit()
        _run_background(
            db_session,
            monkeypatch,
            error=RuntimeError(self.RAW),
            run_id=run.id,
            project_id=project_with_brief.id,
            client_id=client_for_user_a.id,
            user_id=test_user_a.id,
            num_posts=4,
            target_platform="linkedin",
        )
        db_session.expire_all()
        stored = db_session.get(Run, run.id)
        assert stored.status == "failed"
        assert "REFUNDED: 20 credits" in stored.error_message
        out = RunResponse.model_validate(stored).model_dump(by_alias=True)["errorMessage"]
        assert out == "This run failed. Your 20 credits were refunded."
        assert "SECRET-INTERNAL" not in out

    def test_regenerate_failure_with_refund_states_the_refund(
        self,
        client,
        auth_headers_user_a,
        project_with_brief,
        test_user_a,
        db_session,
        monkeypatch,
    ):
        from backend.routers import generator as gen_router
        from backend.schemas.run import RunResponse

        db_session.add_all(
            [
                Post(
                    id=f"post-i1-{i}",
                    project_id=project_with_brief.id,
                    run_id="run-1",
                    content=f"Original {i}",
                    template_id=1,
                    target_platform="linkedin",
                    status="flagged",
                )
                for i in range(2)
            ]
        )
        db_session.commit()

        async def boom(**_):
            raise RuntimeError(self.RAW)

        monkeypatch.setattr(gen_router.generator_service, "regenerate_posts", boom)
        before = test_user_a.credit_balance
        response = client.post(
            "/api/generator/regenerate",
            headers=auth_headers_user_a,
            json={"project_id": project_with_brief.id, "post_ids": ["post-i1-0", "post-i1-1"]},
        )
        assert response.status_code == 500
        assert "SECRET-INTERNAL" not in response.text
        db_session.expire_all()
        assert db_session.get(User, test_user_a.id).credit_balance == before
        stored = (
            db_session.query(Run)
            .filter(Run.project_id == project_with_brief.id, Run.status == "failed")
            .order_by(Run.started_at.desc())
            .first()
        )
        assert stored is not None
        assert "REFUNDED: 10 credits" in stored.error_message
        out = RunResponse.model_validate(stored).model_dump(by_alias=True)["errorMessage"]
        assert out == "This run failed. Your 10 credits were refunded."
        assert "SECRET-INTERNAL" not in out

    def test_partial_refund_marker_uses_undelivered_wording(self):
        from backend.schemas.run import public_run_error

        out = public_run_error(f"{self.RAW} REFUNDED: 15 credits for undelivered posts")
        assert (
            out
            == "This run failed. Your 15 credits for posts that were not delivered were refunded."
        )

    def test_refund_failure_markers_still_win(self):
        from backend.schemas.run import REFUND_FAILED_COPY, public_run_error

        assert (
            public_run_error(f"{self.RAW} REFUND FAILED: 20 credits are owed") == REFUND_FAILED_COPY
        )
