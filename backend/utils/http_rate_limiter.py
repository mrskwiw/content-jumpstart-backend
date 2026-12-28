"""
HTTP Rate Limiting (TR-004)

Protects API endpoints from abuse and DoS attacks by limiting request rates.

Rate Limits (per route; authenticated routes key by user id, others by client IP):
- Auth: login 10/hour per (email, IP) + 50/hour per email + 30/hour per IP;
  register 3/hour, forgot-password 5/hour (composite IP key)
- Costed operations (AI generation, research, Stripe, file generation): strict
  literals at each decorator (5-50/hour)
- Cheap authenticated reads (list/detail GETs): READ_LIMIT (600/minute)
- Cheap CRUD writes (save/archive/delete): WRITE_LIMIT (120/minute)

OWASP Top 10 2021: API4:2023 - Unrestricted Resource Consumption
"""

import hashlib
import logging
import math
import time
from urllib.parse import urlparse

from limits import RateLimitItem, parse
from slowapi import Limiter
from slowapi.util import get_remote_address
from fastapi import Request
from fastapi.responses import JSONResponse
from backend.config import settings

logger = logging.getLogger(__name__)


def get_real_ip(request: Request) -> str:
    """
    Extract the client IP for rate-limit keys without trusting client-forgeable values.

    Security: the order is the same in production and DEBUG_MODE (Bug #301). DEBUG_MODE
    no longer short-circuits to the socket peer: behind ``--forwarded-allow-ips "*"``
    uvicorn reports the client-forged left-most ``X-Forwarded-For`` entry as the peer.

    1. ``CF-Connecting-IP`` - Render fronts every service with Cloudflare, which
       OVERWRITES this header with the address it accepted the TCP connection from,
       so a client cannot choose its value.
    2. The RIGHT-MOST ``X-Forwarded-For`` entry - the one appended by the proxy
       nearest to us. Render's proxy appends to (never replaces) a client-supplied
       ``X-Forwarded-For``, so the FIRST entry is whatever the client sent; keying on
       it let an attacker rotate it to dodge every IP-keyed limit.
    3. The socket peer address.

    ``X-Real-IP`` is no longer consulted: nothing in the Render path sets it, so its
    value would always come from the client.

    Args:
        request: The incoming request.

    Returns:
        The client IP address as a string.
    """
    cf_ip = request.headers.get("CF-Connecting-IP")
    if cf_ip and cf_ip.strip():
        return cf_ip.strip()

    x_forwarded_for = request.headers.get("X-Forwarded-For")
    if x_forwarded_for:
        hops = [hop.strip() for hop in x_forwarded_for.split(",") if hop.strip()]
        if hops:
            return hops[-1]

    return get_remote_address(request)


def get_storage_uri() -> str:
    """
    Determine storage URI for rate limiter.

    Tries Redis first (from settings.RATE_LIMIT_STORAGE), falls back to in-memory if unavailable.

    Returns:
        Storage URI string (redis:// or memory://)
    """
    storage = getattr(settings, "RATE_LIMIT_STORAGE", "memory://")

    if not storage or storage == "memory://":
        return "memory://"

    # Try to connect to Redis to verify it's available
    try:
        import redis

        parsed = urlparse(storage)
        host = parsed.hostname or "localhost"
        port = parsed.port or 6379
        db_path = parsed.path.lstrip("/")
        db = int(db_path) if db_path.isdigit() else 0
        r = redis.Redis(host=host, port=port, db=db, socket_connect_timeout=1)
        r.ping()
        r.close()
        return storage
    except Exception:
        return "memory://"


# Determine storage URI at module load time
_storage_uri = get_storage_uri()


def get_user_id_or_ip(request: Request) -> str:
    """
    Get rate limit key - user ID if authenticated, otherwise IP address.

    This allows per-user rate limiting for authenticated endpoints
    and per-IP limiting for public endpoints.
    """
    # Check if user is authenticated (from auth middleware)
    # request.state.user is set by get_current_user (auth_dependency), which FastAPI
    # resolves before the slowapi-decorated endpoint wrapper evaluates the limit.
    if hasattr(request.state, "user") and request.state.user:
        return f"user:{request.state.user.id}"

    # Fall back to real IP address (proxy-aware)
    return get_real_ip(request)


def get_composite_key(request: Request) -> str:
    """
    Combine IP + user ID to prevent VPN bypass.

    This is more secure than IP-only or user-only limiting because:
    - Prevents single user from bypassing limits via VPN/proxies
    - Prevents single IP from creating multiple accounts to bypass limits
    - Provides defense-in-depth for critical operations
    """
    ip = get_real_ip(request)
    user = getattr(request.state, "user", None)

    if user and hasattr(user, "id"):
        return f"{ip}:user-{user.id}"

    return f"{ip}:anonymous"


def login_email_fingerprint(email: str) -> str:
    """
    Return the rate-limit fingerprint of a submitted login email.

    The email is normalised (surrounding whitespace stripped, lower-cased) so case or
    spacing variants of one address share a bucket, then SHA-256 hashed so raw email
    addresses never appear in rate-limit storage keys.

    Args:
        email: The email exactly as submitted in the login body.

    Returns:
        The hex SHA-256 digest of the normalised email.
    """
    return hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()


def _login_email_or_none(request: Request) -> str | None:
    """Return the fingerprint ``bind_login_email`` stored on the request, if any."""
    fingerprint = getattr(request.state, "login_email_fingerprint", None)
    return fingerprint if isinstance(fingerprint, str) and fingerprint else None


def get_login_email_ip_key(request: Request) -> str:
    """
    Key login attempts by (submitted email, client IP) - the strict per-pair limit.

    The key depends only on what the client submitted, never on whether an account
    exists for that email, so the limit cannot be used to enumerate accounts (Bug #301,
    fix round 1). Including the IP means one attacker IP that exhausts the pair's
    budget does not lock the account's owner out from their own IP.

    ``POST /api/auth/login`` is unauthenticated, so the route's ``bind_login_email``
    dependency stores the email fingerprint on ``request.state`` before the slowapi
    wrapper evaluates the limit. A body without a valid email keys per IP.

    Args:
        request: The incoming login request.

    Returns:
        ``"login:<email sha256>:<ip>"``, or ``"login:invalid:<ip>"`` without an email.
    """
    fingerprint = _login_email_or_none(request) or "invalid"
    return f"login:{fingerprint}:{get_real_ip(request)}"


def get_login_email_key(request: Request) -> str:
    """
    Key login attempts by submitted email alone - the looser cap across all IPs.

    Bounds distributed guessing against one address (any number of IPs share it) while
    staying loose enough that a single IP cannot trip it on the owner's behalf. Like
    ``get_login_email_ip_key`` it never depends on whether the account exists.

    Args:
        request: The incoming login request.

    Returns:
        ``"login:<email sha256>"``, or ``"login:invalid:<ip>"`` without an email.
    """
    fingerprint = _login_email_or_none(request)
    if fingerprint:
        return f"login:{fingerprint}"
    return f"login:invalid:{get_real_ip(request)}"


# Per-route limit tiers (Bug #301). One operator's SPA session fires several list
# GETs per page view plus refetches; 100/hour per route was exhausted in minutes.
# Reads are cheap DB queries scoped to the caller, so they get a high per-user
# ceiling. Auth/login and costed (AI / Stripe / file-generation) routes keep their
# own strict literals at the decorator.
READ_LIMIT = "600/minute"
"""Ceiling for cheap authenticated reads (list/detail GETs), per user and route."""

WRITE_LIMIT = "120/minute"
"""Ceiling for cheap CRUD writes (save/archive/delete; no AI or third-party spend)."""

INVITE_LIMIT = "30/hour"
"""Team invites per user (BUGS #320): each can email an arbitrary address."""

LISTING_SEARCH_LIMIT = "30/hour"
"""Google listing lookups per user (BUGS #359): each is a paid SerpAPI search."""


# Create limiter instance (default for all endpoints)
limiter = Limiter(
    key_func=get_user_id_or_ip,
    default_limits=["60/minute"],  # Default limit for all endpoints
    storage_uri=_storage_uri,  # Determined at module load (Redis or memory fallback)
    strategy="fixed-window",  # Fixed time window
)


# Strict limiter for expensive operations (research, generation)
# Uses composite key (IP + user ID) to prevent VPN bypass
strict_limiter = Limiter(
    key_func=get_composite_key,
    default_limits=[],  # No default - explicitly set per endpoint
    storage_uri=_storage_uri,
    strategy="fixed-window",
)


# Standard limiter for normal operations (projects, clients, briefs)
standard_limiter = Limiter(
    key_func=get_user_id_or_ip,
    default_limits=["100/hour"],  # Standard limit for authenticated operations
    storage_uri=_storage_uri,
    strategy="fixed-window",
)


# Lenient limiter for cheap read operations (posts, health checks)
lenient_limiter = Limiter(
    key_func=get_user_id_or_ip,
    default_limits=["1000/hour"],  # High limit for cheap operations
    storage_uri=_storage_uri,
    strategy="fixed-window",
)


LOGIN_MFA_FAILURE_LIMIT: RateLimitItem = parse("10/hour")
"""Second-factor codes tried at login, per account across all client IPs."""


def reserve_login_mfa_attempt(user_id: str) -> int | None:
    """
    Atomically reserve one second-factor attempt at login against the account's budget.

    The login route's 50/hour per-email cap is loose on purpose (one IP must not lock
    the owner out), but an attacker holding the password could spend it guessing TOTP
    codes from several IPs. Second-factor attempts therefore get their own 10/hour
    budget keyed by account, in the shared limiter storage. Only a caller who already
    passed the password check reaches it, so it is no enumeration oracle.

    The attempt is counted with one atomic storage increment BEFORE the code is
    verified, so concurrent requests cannot all pass a check before any failure is
    recorded. Every attempt counts, including a successful one: ``limits`` has no
    decrement, and refunding a success would reopen that race.

    Args:
        user_id: The account whose second factor is about to be checked.

    Returns:
        ``None`` if the attempt may proceed, else seconds until the window resets.
    """
    backend = strict_limiter.limiter
    if backend.hit(LOGIN_MFA_FAILURE_LIMIT, "login-mfa", user_id):
        return None
    stats = backend.get_window_stats(LOGIN_MFA_FAILURE_LIMIT, "login-mfa", user_id)
    return max(int(math.ceil(stats.reset_time - time.time())), 1)


def _window_reset(request: Request, item: RateLimitItem) -> float:
    """
    Return the epoch time (seconds, fractional) at which the tripped fixed window resets.

    slowapi records the tripped limit's storage identifiers on
    ``request.state.view_rate_limit``. The four Limiter instances each own a storage,
    so ask each for that window and use the one that reports it exhausted. Falls back
    to ``now + window`` when no storage knows the key, or when reading the window
    raises (a storage outage is logged, never surfaced as a 500).

    Args:
        request: The request that was rejected.
        item: The ``limits`` item that tripped.

    Returns:
        Reset time as epoch seconds (not rounded).
    """
    view = getattr(getattr(request, "state", None), "view_rate_limit", None)
    identifiers = list(view[1]) if view and len(view) > 1 else []
    if identifiers:
        for candidate in (limiter, strict_limiter, standard_limiter, lenient_limiter):
            try:
                stats = candidate.limiter.get_window_stats(item, *identifiers)
            except Exception:
                # A storage outage (e.g. Redis) must not turn the 429 into a 500; the
                # caller still gets an honest limit with a conservative reset.
                logger.warning(
                    "Rate-limit window stats unavailable; using now + expiry", exc_info=True
                )
                break
            if stats.remaining == 0:
                return float(stats.reset_time)
    return float(int(time.time()) + int(item.get_expiry()))


def rate_limit_exceeded_handler(request: Request, exc: Exception) -> JSONResponse:
    """
    Build the 429 response from the limit that ACTUALLY tripped (Bug #301).

    The previous handler hard-coded ``X-RateLimit-Limit: 10`` and reported the reset
    as ``now + 1 hour`` on every blocked request, so every 429 looked like a 10/hour
    limit whose window slid forward on each retry. Now the limit, ``Retry-After`` and
    reset come from the tripped fixed window itself.

    Args:
        request: The rejected request.
        exc: slowapi's ``RateLimitExceeded`` (its ``.limit.limit`` is the limits item).

    Returns:
        A 429 JSON response with truthful ``Retry-After`` / ``X-RateLimit-*`` headers.
    """
    tripped = getattr(getattr(exc, "limit", None), "limit", None)
    now = time.time()
    if isinstance(tripped, RateLimitItem):
        reset = max(_window_reset(request, tripped), now + 1)
        limit_amount = str(tripped.amount)
        limit_text = str(tripped)
    else:  # defensive: an unexpected exception shape still yields a sane 429
        reset = now + 60
        limit_amount = "0"
        limit_text = "unknown"
    reset_at = int(math.ceil(reset))
    # Measured from the unrounded times: rounding the reset up and ``now`` down could
    # report a wait one second longer than the window itself.
    retry_after = max(1, int(math.ceil(reset - now)))

    headers = {
        "Retry-After": str(retry_after),
        "X-RateLimit-Limit": limit_amount,
        "X-RateLimit-Remaining": "0",
        "X-RateLimit-Reset": str(reset_at),
    }

    return JSONResponse(
        status_code=429,
        content={
            "error": {
                "code": "RATE_LIMIT_EXCEEDED",
                "message": "Too many requests. Please try again later.",
                "retry_after": retry_after,
                "reset_at": reset_at,
                "limit": limit_text,
            }
        },
        headers=headers,
    )
