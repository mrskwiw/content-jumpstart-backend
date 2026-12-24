"""Service for managing user settings and encrypted API keys"""

import os
from datetime import datetime, timezone
from typing import Optional
from cryptography.fernet import Fernet
from sqlalchemy.orm import Session

from ..models.setting import Setting

# Get encryption key from environment or generate one.
# This key encrypts every at-rest secret the app stores: user API keys (Settings)
# AND OAuth platform tokens (Phase 10 platform_credentials). It MUST be stable
# across restarts — a per-process key silently orphans every previously-encrypted
# value (decrypt_value then returns "" and downstream publishing/lookups fail).
# In production, store it in the platform secret store (Render env var / AWS
# Secrets Manager). Generate one with:
#   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
ENCRYPTION_KEY = os.getenv("SETTINGS_ENCRYPTION_KEY")
if not ENCRYPTION_KEY:
    # DEBUG_MODE is the app's prod/dev switch (see backend/config.py). Outside
    # dev, refuse to boot without a stable key rather than silently rotate it and
    # lose access to every stored credential on the next restart.
    _is_debug = os.getenv("DEBUG_MODE", "true").strip().lower() in ("1", "true", "yes")
    if not _is_debug:
        raise RuntimeError(
            "SETTINGS_ENCRYPTION_KEY is not set. Refusing to start: a per-process "
            "encryption key would orphan all stored API keys and OAuth tokens on "
            "the next restart. Set SETTINGS_ENCRYPTION_KEY to a stable Fernet key "
            '(python -c "from cryptography.fernet import Fernet; '
            'print(Fernet.generate_key().decode())").'
        )
    # Dev-only fallback: generate an ephemeral key so local runs work, but warn
    # loudly because anything encrypted this process will be unreadable next boot.
    import logging as _logging

    _logging.getLogger(__name__).warning(
        "SETTINGS_ENCRYPTION_KEY not set - generated an EPHEMERAL dev key. "
        "Stored API keys and OAuth tokens will NOT survive a restart. Set "
        "SETTINGS_ENCRYPTION_KEY for any persistent environment."
    )
    ENCRYPTION_KEY = Fernet.generate_key().decode()

cipher_suite = Fernet(
    ENCRYPTION_KEY.encode() if isinstance(ENCRYPTION_KEY, str) else ENCRYPTION_KEY
)


def encrypt_value(value: str) -> str:
    """Encrypt a sensitive value"""
    if not value:
        return value
    return cipher_suite.encrypt(value.encode()).decode()


def decrypt_value(encrypted_value: str) -> str:
    """Decrypt a sensitive value"""
    if not encrypted_value:
        return encrypted_value
    try:
        return cipher_suite.decrypt(encrypted_value.encode()).decode()
    except Exception:
        # If decryption fails, return empty string
        return ""


def get_setting(
    db: Session, user_id: int, key: str, category: str = "integrations", decrypt: bool = True
) -> Optional[str]:
    """
    Get a setting value for a user.

    Args:
        db: Database session
        user_id: User ID
        key: Setting key (e.g., "brave_api_key")
        category: Setting category (e.g., "integrations")
        decrypt: Whether to decrypt the value if encrypted

    Returns:
        Setting value or None if not found
    """
    setting = (
        db.query(Setting)
        .filter(Setting.user_id == user_id, Setting.key == key, Setting.category == category)
        .first()
    )

    if not setting:
        return None

    if setting.is_encrypted and decrypt:
        return decrypt_value(setting.value)

    return setting.value


def set_setting(
    db: Session,
    user_id: int,
    key: str,
    value: Optional[str],
    category: str = "integrations",
    encrypt: bool = True,
) -> Setting:
    """
    Set a setting value for a user.

    Args:
        db: Database session
        user_id: User ID
        key: Setting key (e.g., "brave_api_key")
        value: Setting value
        category: Setting category (e.g., "integrations")
        encrypt: Whether to encrypt the value

    Returns:
        Updated or created Setting object
    """
    # Find existing setting
    setting = (
        db.query(Setting)
        .filter(Setting.user_id == user_id, Setting.key == key, Setting.category == category)
        .first()
    )

    # Encrypt value if requested
    stored_value = encrypt_value(value) if encrypt and value else value

    if setting:
        # Update existing
        setting.value = stored_value
        setting.is_encrypted = bool(encrypt)
    else:
        # Create new
        setting = Setting(
            user_id=user_id,
            key=key,
            value=stored_value,
            category=category,
            is_encrypted=bool(encrypt),
        )
        db.add(setting)

    db.commit()
    db.refresh(setting)
    return setting


def delete_setting(db: Session, user_id: int, key: str, category: str = "integrations") -> bool:
    """
    Delete a setting for a user.

    Args:
        db: Database session
        user_id: User ID
        key: Setting key
        category: Setting category

    Returns:
        True if deleted, False if not found
    """
    setting = (
        db.query(Setting)
        .filter(Setting.user_id == user_id, Setting.key == key, Setting.category == category)
        .first()
    )

    if setting:
        db.delete(setting)
        db.commit()
        return True

    return False


# ── Instance-global config (S-01.4a) ──────────────────────────────────────────
# Instance-global values (plan tier, account state, CORS origins, canonical
# domain) live in a dedicated SINGLETON table (backend/models/instance_config.py),
# NOT the per-user `settings` table. The control plane writes these at runtime
# (S-01.4) so plan/domain changes take effect WITHOUT a redeploy.
#
# Why a dedicated table (not a `settings` category): instance config must survive
# admin churn (create/promote/demote/soft-delete). Deriving an "owner" user to
# hold it is brittle — ownership can shift and reads can return stale/mixed rows
# (the flaw the S-01.4a adversarial review caught). One row per key has no owner
# concept, so writes and reads always agree.


# ── instance-config read cache ────────────────────────────────────────────────
# The entitlement gate reads `account_state` on EVERY authenticated request, so an
# uncached lookup put one SELECT in front of ~200 endpoints to fetch a value that
# changes perhaps monthly. Instance config is instance-GLOBAL (one row per key, no
# owner) and near-static, which is what makes a plain process-local cache safe.
#
# Writes go through set_instance_config, which invalidates — so the TTL only bounds
# staleness from a write by ANOTHER process (a control-plane suspension, or a second
# web worker). 30s is the deliberate ceiling on "how long can a suspended account
# keep working": short enough to be immaterial, long enough to erase the per-request
# query. Deliberately NOT Redis — this must stay correct while Redis is unavailable
# in production (see the startup log), and per-process is sufficient for a value
# that is global and rarely written.
_CONFIG_TTL_SECONDS = 30.0
_config_cache: dict[str, tuple[Optional[str], float]] = {}


def invalidate_instance_config_cache(key: Optional[str] = None) -> None:
    """Drop one key (or the whole cache) — called on write, and by tests."""
    if key is None:
        _config_cache.clear()
    else:
        _config_cache.pop(key, None)


def get_instance_config(db: Session, key: str, default: Optional[str] = None) -> Optional[str]:
    """Read an instance-global config value; returns ``default`` when unset.

    Cached for ``_CONFIG_TTL_SECONDS``. Note the cache stores the resolved value
    only — ``default`` is applied per call, so two callers passing different
    defaults for an unset key still each get their own.
    """
    import time

    from ..models.instance_config import InstanceConfig

    hit = _config_cache.get(key)
    if hit is not None and hit[1] > time.monotonic():
        return hit[0] if hit[0] is not None else default

    row = db.query(InstanceConfig).filter(InstanceConfig.key == key).first()
    value = (
        None
        if (row is None or row.value is None)
        else (decrypt_value(row.value) if row.is_encrypted else row.value)
    )
    _config_cache[key] = (value, time.monotonic() + _CONFIG_TTL_SECONDS)
    return value if value is not None else default


def set_instance_config(db: Session, key: str, value: Optional[str], encrypt: bool = False):
    """Upsert an instance-global config value (one row per key)."""
    from ..models.instance_config import InstanceConfig

    stored_value = encrypt_value(value) if (encrypt and value) else value
    row = db.query(InstanceConfig).filter(InstanceConfig.key == key).first()
    if row:
        row.value = stored_value
        row.is_encrypted = bool(encrypt)
    else:
        row = InstanceConfig(key=key, value=stored_value, is_encrypted=bool(encrypt))
        db.add(row)
    db.commit()
    db.refresh(row)
    # After the commit, so a failed write cannot evict a still-correct cached value.
    invalidate_instance_config_cache(key)
    return row


def get_all_instance_config(db: Session) -> dict:
    """All instance-global config as a ``{key: value}`` dict (bulk read / caching)."""
    from ..models.instance_config import InstanceConfig

    out: dict = {}
    for row in db.query(InstanceConfig).all():
        if row.value is None:
            continue
        out[row.key] = decrypt_value(row.value) if row.is_encrypted else row.value
    return out


# ── Web search: per instance, admin-set (#345, owner decision 2026-12-24) ─────
# One shared set of keys and one active provider per instance, stored in the
# instance_config singleton table (encrypted keys, plain provider). Only an admin
# changes it (routers/settings.py uses require_admin). Readers resolve each value as
# stored instance setting -> deploy-time env. Reads are NOT cached (unlike
# get_instance_config), so no module-level cache holds a key and a save takes effect
# for the next run without a restart. Nothing here writes os.environ or any env file.

WEB_SEARCH_PROVIDERS = ("brave", "tavily", "serpapi")
KEY_SOURCE_APP = "app"  # saved by an admin in the app (instance_config)
KEY_SOURCE_ENV = "environment"  # deploy-time env var
WEB_SEARCH_PROVIDER_KEY = "web_search_provider"
WEB_SEARCH_KEYS = (WEB_SEARCH_PROVIDER_KEY,) + tuple(f"{p}_api_key" for p in WEB_SEARCH_PROVIDERS)


def _stored_web_search_values(db: Session) -> dict[str, str]:
    """The instance's stored web-search values (decrypted), unset ones omitted."""
    from ..models.instance_config import InstanceConfig

    out: dict[str, str] = {}
    rows = db.query(InstanceConfig).filter(InstanceConfig.key.in_(WEB_SEARCH_KEYS)).all()
    for row in rows:
        if not row.value:
            continue
        value = decrypt_value(row.value) if row.is_encrypted else row.value
        if value:
            out[str(row.key)] = value
    return out


def get_web_search_config(db: Session) -> dict:
    """
    Get the instance's web search configuration (shared by every user).

    Each value is the stored instance setting, else the deploy-time env (keys the
    operator set on the instance), else empty.

    Returns:
        dict with keys: provider, brave_api_key, tavily_api_key, serpapi_api_key, and
        ``{name}_api_key_source`` for each provider: "app" (saved in the app),
        "environment" (deploy-time env) or None (not configured)
    """
    stored = _stored_web_search_values(db)
    provider = stored.get(WEB_SEARCH_PROVIDER_KEY) or os.getenv("WEB_SEARCH_PROVIDER") or "stub"

    config: dict = {}
    for name in WEB_SEARCH_PROVIDERS:
        own = stored.get(f"{name}_api_key")
        env = os.getenv(f"{name.upper()}_API_KEY")
        config[f"{name}_api_key"] = own or env or ""
        source = KEY_SOURCE_APP if own else (KEY_SOURCE_ENV if env else None)
        config[f"{name}_api_key_source"] = source

    # Auto-detect provider from available keys when provider is unset.
    # Handles a deploy that sets a key but not WEB_SEARCH_PROVIDER.
    if provider == "stub":
        for name in ("tavily", "brave", "serpapi"):
            if config[f"{name}_api_key"]:
                provider = name
                break

    config["provider"] = provider
    return config


def _put_instance_value(db: Session, key: str, value: str, encrypt: bool) -> None:
    """Upsert one instance_config row without committing."""
    from ..models.instance_config import InstanceConfig

    stored_value = encrypt_value(value) if encrypt else value
    row = db.query(InstanceConfig).filter(InstanceConfig.key == key).first()
    if row is None:
        db.add(InstanceConfig(key=key, value=stored_value, is_encrypted=bool(encrypt)))
    else:
        setattr(row, "value", stored_value)
        setattr(row, "is_encrypted", bool(encrypt))


def _drop_instance_value(db: Session, key: str) -> bool:
    """Delete one instance_config row without committing; True if it existed."""
    from ..models.instance_config import InstanceConfig

    row = db.query(InstanceConfig).filter(InstanceConfig.key == key).first()
    if row is None or not row.value:
        if row is not None:
            db.delete(row)
        return False
    db.delete(row)
    return True


def set_web_search_config(
    db: Session,
    provider: str,
    brave_api_key: Optional[str] = None,
    tavily_api_key: Optional[str] = None,
    serpapi_api_key: Optional[str] = None,
) -> dict:
    """
    Set the instance's web search configuration (admin only; enforced by the router).

    Writes only instance_config rows (keys Fernet-encrypted), in one commit. It never
    writes ``os.environ``, ``backend/.env`` or per-user rows (#345). A key left as None
    is kept; an empty key removes the stored key (the deploy-time env, if any, then
    applies).

    Args:
        db: Database session
        provider: "brave", "tavily", "serpapi", or "stub"
        brave_api_key: Brave Search API key (optional)
        tavily_api_key: Tavily API key (optional)
        serpapi_api_key: SerpAPI key (optional)

    Returns:
        Updated configuration dict (see get_web_search_config)
    """
    _put_instance_value(db, WEB_SEARCH_PROVIDER_KEY, provider, encrypt=False)
    for name, value in (
        ("brave", brave_api_key),
        ("tavily", tavily_api_key),
        ("serpapi", serpapi_api_key),
    ):
        if value is None:
            continue
        if value:
            _put_instance_value(db, f"{name}_api_key", value, encrypt=True)
        else:
            _drop_instance_value(db, f"{name}_api_key")
    db.commit()
    return get_web_search_config(db)


def delete_web_search_key(db: Session, provider: str) -> bool:
    """Remove the instance's stored key for ``provider``.

    Args:
        db: Database session
        provider: "brave", "tavily" or "serpapi"

    Returns:
        True if a stored key was removed, False if none was stored (a deploy-time env
        key is not stored, so it cannot be deleted here)
    """
    deleted = _drop_instance_value(db, f"{provider}_api_key")
    db.commit()
    return deleted


def _naive_utc(value: Optional[datetime]) -> datetime:
    """``value`` as a naive UTC datetime (Postgres returns aware, SQLite naive)."""
    if value is None:
        return datetime.min
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def migrate_user_web_search_settings(db: Session) -> Optional[str]:
    """Move per-user web-search rows (pre-Task 23) to the instance setting. Idempotent.

    When the instance has no web-search setting yet, the rows of the active superuser
    who saved most recently become it (ciphertext copied as is, never decrypted). Rows
    of anyone else are not used. Every per-user web-search row is then deleted, so the
    next call finds nothing and does nothing.

    Args:
        db: Database session

    Returns:
        The id of the superuser whose rows were adopted, or None
    """
    from ..models.instance_config import InstanceConfig
    from ..models.setting import Setting
    from ..models.user import User

    legacy = (
        db.query(Setting)
        .filter(Setting.category == "integrations", Setting.key.in_(WEB_SEARCH_KEYS))
        .all()
    )
    if not legacy:
        return None

    adopted: Optional[str] = None
    has_instance = (
        db.query(InstanceConfig).filter(InstanceConfig.key.in_(WEB_SEARCH_KEYS)).first() is not None
    )
    if not has_instance:
        owners = {str(r.user_id) for r in legacy}
        admins = {
            str(uid)
            for (uid,) in db.query(User.id)
            .filter(User.id.in_(owners), User.is_superuser.is_(True), User.is_active.is_(True))
            .all()
        }
        latest: dict[str, datetime] = {}
        for r in legacy:
            uid = str(r.user_id)
            if uid in admins:
                when = _naive_utc(r.updated_at or r.created_at)
                latest[uid] = max(latest.get(uid, datetime.min), when)
        if latest:
            adopted = max(latest, key=lambda u: latest[u])
            for r in legacy:
                if str(r.user_id) == adopted and r.value:
                    db.add(
                        InstanceConfig(key=r.key, value=r.value, is_encrypted=bool(r.is_encrypted))
                    )

    for r in legacy:
        db.delete(r)
    db.commit()
    return adopted
