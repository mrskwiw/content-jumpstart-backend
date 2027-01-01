"""
Backend configuration settings loaded from environment variables.
"""

import os
import tempfile
from pathlib import Path
import re
from typing import List, Optional

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Allow selecting an alternate env file for local/remote runs.
ENV_FILE = os.getenv("ENV_FILE", ".env")

# Get backend directory for relative paths
BACKEND_DIR = Path(__file__).parent
DATA_DIR = BACKEND_DIR / "data"

# Try to create data directory, fallback to temp if permission denied
try:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
except PermissionError:
    DATA_DIR = Path(tempfile.gettempdir()) / "content_jumpstart"
    DATA_DIR.mkdir(parents=True, exist_ok=True)


class Settings(BaseSettings):
    """Application settings"""

    # API Configuration
    API_HOST: str = "0.0.0.0"  # nosec B104 - intentional server binding, configured via env
    API_PORT: int = 8000
    API_TITLE: str = "Content Jumpstart API"
    API_VERSION: str = "1.0.0"
    DEBUG_MODE: bool = True
    DEBUG_CREDITS: int = 100000  # Credits granted to new users in debug/dev mode
    STARTING_CREDITS: int = 1000  # Credits granted to new accounts on registration (production)

    # Personal notifications (NOTIFICATIONS spec §7, §8.3)
    CREDITS_LOW_THRESHOLD: int = 100  # shared pool dropping below this alerts admins
    CREDITS_EXPIRING_DAYS: int = 3  # a lot expiring within this window alerts admins
    NOTIFICATION_LOOP_SECONDS: int = 30  # outbox loop tick
    NOTIFICATION_OUTBOX_BATCH: int = 20  # outbox rows claimed per tick
    NOTIFICATION_LEASE_MINUTES: int = 5  # a claimed row is re-claimable after this
    NOTIFICATION_BACKOFF_MINUTES: tuple[int, ...] = (1, 5, 15, 60, 240)  # retry delays
    NOTIFICATION_MAX_ATTEMPTS: int = 5  # the row is marked failed after this many attempts
    NOTIFICATION_RETENTION_DAYS: int = 90  # read/old notifications deleted after this

    # CORS
    CORS_ORIGINS: str = "http://localhost:5173,http://localhost:5174,http://localhost:3000"

    @property
    def cors_origins_list(self) -> List[str]:
        """Parse CORS origins from comma-separated string"""
        return [origin.strip() for origin in self.CORS_ORIGINS.split(",")]

    # Database (use DATA_DIR constant defined at module level)
    DATABASE_URL: str = f"sqlite:///{DATA_DIR / 'operator.db'}"

    # When True, a failed connection to a configured PostgreSQL database is
    # allowed to silently fall back to an ephemeral in-memory SQLite database.
    # This is a DEV-ONLY convenience: in production it hides a real outage and
    # runs on data that vanishes on restart. Default False so a broken
    # DATABASE_URL fails loudly at startup instead of degrading silently.
    ALLOW_SQLITE_FALLBACK: bool = False

    # Database Connection Pool Settings
    # These settings optimize connection management for production PostgreSQL
    # For SQLite (default), pooling is limited due to single-threaded nature
    DB_POOL_SIZE: int = 20  # Number of connections to keep open
    DB_MAX_OVERFLOW: int = 40  # Max additional connections beyond pool_size
    DB_POOL_RECYCLE: int = (
        7200  # Recycle connections after 2 hours (was 1h, increased for long-running batches)
    )
    DB_POOL_PRE_PING: bool = True  # Test connections before using (detect stale)
    DB_ECHO_POOL: bool = False  # Log connection pool operations (debug only)
    DB_POOL_TIMEOUT: int = (
        60  # Wait up to 60 seconds for connection from pool (was 30s, increased for batch waits)
    )

    # JWT Authentication
    # CRITICAL SECURITY: SECRET_KEY must be cryptographically random and unique
    # Generate with: python -c "import secrets; print(secrets.token_urlsafe(32))"
    # NEVER use default values in production
    SECRET_KEY: str  # No default - must be set via environment variable
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 480  # 8 hours — covers a full work session
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7
    # Auth cookies carry Secure. False is refused (forced True) when RENDER is set.
    COOKIE_SECURE: bool = True
    # Self-service password-reset link lifetime (GAP-AUTH-01). Short by design;
    # the token is single-use (its "pv" claim invalidates once the password changes).
    PASSWORD_RESET_TOKEN_EXPIRE_MINUTES: int = 30
    # Email-verification link lifetime (GAP-AUTH-02). 24h by default.
    EMAIL_VERIFICATION_TOKEN_EXPIRE_MINUTES: int = 1440
    # When True, login (and every authenticated request) is blocked with 403 until the
    # user's email is verified. Enabled by default now that the self-service verify /
    # resend pages exist (GAP-AUTH-02 end-to-end). Accounts that predate the feature were
    # grandfathered to verified by the schema migration, and operator-provisioned accounts
    # (admin-seed, admin-created) are stamped verified at creation, so only self-registered
    # addresses are actually gated. Set REQUIRE_EMAIL_VERIFICATION=false to opt an instance
    # back out without a code change.
    REQUIRE_EMAIL_VERIFICATION: bool = True

    # Super Admin Configuration
    # Comma-separated list of email addresses for super admins (original system administrators)
    # Only these users can grant free credits, even if other users are promoted to admin
    # Example: "admin@example.com,owner@example.com"
    SUPER_ADMIN_EMAILS: str = ""

    @property
    def super_admin_emails_list(self) -> List[str]:
        """Parse super admin emails from comma-separated string"""
        if not self.SUPER_ADMIN_EMAILS:
            return []
        return [email.strip().lower() for email in self.SUPER_ADMIN_EMAILS.split(",")]

    # Authorization / data ownership
    # Governs whether the instance treats data as per-user or shared:
    #   True  -> per-user isolation (the AI assistant filters reads/actions to
    #            the requesting user; superusers bypass).
    #   False -> "global" mode (default): every authenticated operator shares the
    #            instance's data, matching the one-database-per-customer model.
    # The AI assistant reads THIS flag (via authorization.assistant_scope_query)
    # so its data visibility tracks the app's ownership policy in one place.
    # NOTE: the per-endpoint IDOR guards (verify_*_ownership / filter_user_* in
    # backend.middleware.authorization) currently enforce per-user independently
    # of this flag; unifying them onto it is a separate security review (they are
    # covered by the IDOR test suite) and is intentionally out of scope here.
    ENFORCE_RESOURCE_OWNERSHIP: bool = False

    @field_validator("SECRET_KEY")
    @classmethod
    def validate_secret_key(cls, v: str) -> str:
        """Validate SECRET_KEY is not a known weak/default value"""
        # Known weak/default values that must be rejected
        weak_keys = [
            "dev-secret-key-change-in-production",
            "your-secret-key-here-change-in-production",
            "your-secret-key-here",
            "change-me",
            "secret",
            "password",
            "admin",
            "test",
            "demo",
        ]

        # Check if key is in known weak list (case-insensitive)
        if v.lower() in weak_keys:
            raise ValueError(
                f"CRITICAL SECURITY ERROR: Detected weak/default SECRET_KEY '{v}'. "
                'Generate a secure key with: python -c "import secrets; print(secrets.token_urlsafe(32))"'
            )

        # Check for placeholder patterns (TR-001)
        placeholder_patterns = [
            r"REPLACE.*WITH",
            r"YOUR.*SECRET",
            r"YOUR.*KEY",
            r"CHANGEME",
            r"TODO",
            r"EXAMPLE",
            r"PLACEHOLDER",
            r"FIXME",
        ]

        v_upper = v.upper()
        for pattern in placeholder_patterns:
            if re.search(pattern, v_upper):
                raise ValueError(
                    f"CRITICAL SECURITY ERROR: SECRET_KEY appears to be a placeholder: '{v}'. "
                    'Generate a secure key with: python -c "import secrets; print(secrets.token_urlsafe(32))"'
                )

        # Enforce minimum length (32 characters for 256-bit equivalent)
        if len(v) < 32:
            raise ValueError(
                f"SECRET_KEY must be at least 32 characters (got {len(v)}). "
                'Generate with: python -c "import secrets; print(secrets.token_urlsafe(32))"'
            )

        return v

    # Anthropic API
    ANTHROPIC_API_KEY: str
    ANTHROPIC_MODEL: str = "claude-sonnet-5"  # Claude Sonnet 5 — pipeline default

    # Per-workload model routing — must mirror src/config/settings.py. Each
    # falls back to ANTHROPIC_MODEL when unset. See src/utils/model_capabilities.py
    ANTHROPIC_MODEL_GENERATION: Optional[str] = None  # None -> ANTHROPIC_MODEL
    ANTHROPIC_MODEL_RESEARCH: Optional[str] = "claude-opus-5"
    ANTHROPIC_MODEL_ASSISTANT: Optional[str] = "claude-opus-5"

    # Effort overrides; None derives the level from the call's temperature.
    ANTHROPIC_EFFORT_GENERATION: Optional[str] = None
    ANTHROPIC_EFFORT_RESEARCH: Optional[str] = None
    ANTHROPIC_EFFORT_ASSISTANT: Optional[str] = None

    # Rate Limiting (70% of Anthropic limits)
    RATE_LIMIT_REQUESTS_PER_MINUTE: int = 2800
    RATE_LIMIT_TOKENS_PER_MINUTE: int = 280000
    RATE_LIMIT_STORAGE: str = (
        "memory://"  # Use "redis://localhost:6379/1" for production clustering
    )

    # Research spend guardrail (GAP-PAY-02) — SOFT alert (does not block) when a
    # user's ACTUAL research API $-spend (ResearchResult.actual_cost_usd, cache
    # hits excluded) exceeds these per-window caps. The credit balance already
    # bounds total spend; this surfaces real API-cost velocity (runaway/abuse).
    RESEARCH_DAILY_SPEND_CAP_USD: float = 2000.0
    RESEARCH_MONTHLY_SPEND_CAP_USD: float = 10000.0

    # Content Generation
    PARALLEL_GENERATION: bool = True
    MAX_CONCURRENT_API_CALLS: int = 10

    # File Upload
    MAX_UPLOAD_SIZE_MB: int = 10
    ALLOWED_BRIEF_EXTENSIONS: str = ".txt,.md,.docx"

    @property
    def allowed_extensions_list(self) -> List[str]:
        """Parse allowed extensions from comma-separated string"""
        return [ext.strip() for ext in self.ALLOWED_BRIEF_EXTENSIONS.split(",")]

    # Paths (use DATA_DIR constant defined at module level)
    BRIEFS_DIR: str = str(DATA_DIR / "briefs")
    OUTPUTS_DIR: str = str(DATA_DIR / "outputs")
    LOGS_DIR: str = str(BACKEND_DIR / "logs")

    # Cache Configuration
    # Tuned for production load: 10 concurrent projects, 300 total posts
    # Week 3 optimization: Increased from initial values (100/50/20)

    # Cache TTLs (Time To Live) in seconds
    CACHE_TTL_SHORT: int = 300  # 5 minutes - frequently changing data
    CACHE_TTL_MEDIUM: int = 600  # 10 minutes - semi-static data
    CACHE_TTL_LONG: int = 3600  # 1 hour - static data

    # Cache size limits (max entries per tier)
    # Short: Projects list, posts list, runs (high volume, frequent changes)
    CACHE_MAX_SIZE_SHORT: int = 500
    # Medium: Individual projects, clients (moderate volume, occasional changes)
    CACHE_MAX_SIZE_MEDIUM: int = 200
    # Long: Templates, system data (low volume, rare changes)
    CACHE_MAX_SIZE_LONG: int = 100

    # Celery Configuration (Phase 2 optimization)
    # Background job queue for long-running content generation tasks
    # Default: Redis on localhost for development
    # Production: Use Redis cluster with persistence enabled
    CELERY_BROKER_URL: str = "redis://localhost:6379/0"
    CELERY_RESULT_BACKEND: str = "redis://localhost:6379/0"

    # Celery task configuration
    CELERY_TASK_TRACK_STARTED: bool = True  # Track task start time
    CELERY_TASK_SEND_SENT_EVENT: bool = True  # Send task-sent events
    CELERY_TASK_TIME_LIMIT: int = 600  # 10 minutes max per task
    CELERY_TASK_SOFT_TIME_LIMIT: int = 540  # 9 minutes soft limit (allows cleanup)

    # Redis connection settings
    REDIS_URL: str = "redis://localhost:6379/0"
    REDIS_MAX_CONNECTIONS: int = 50

    # Stripe Payments
    STRIPE_SECRET_KEY: str = ""
    STRIPE_PUBLISHABLE_KEY: str = ""
    STRIPE_WEBHOOK_SECRET: str = ""
    # Base URL of the control plane that manages this instance (set at provisioning).
    # When set and the instance is claimed, credit top-ups go through it (BUGS #371).
    CONTROL_PLANE_URL: str = ""

    # U.S. Census Bureau API (optional — enhances Audience Research with real demographic data)
    # Free key at: https://api.census.gov/data/key_signup.html
    CENSUS_API_KEY: str = ""

    # DataForSEO (optional — Google Trends fallback when pytrends is rate-limited)
    # Sign up at: https://dataforseo.com — ~$0.002/keyword, pay-as-you-go
    DATAFORSEO_LOGIN: str = ""
    DATAFORSEO_PASSWORD: str = ""

    model_config = SettingsConfigDict(env_file=ENV_FILE, case_sensitive=True, extra="ignore")


# Global settings instance
settings = Settings()
