"""
Pydantic schemas for Run API.
"""

import re
from datetime import datetime
from typing import Any, List, Optional

from pydantic import BaseModel, ConfigDict, Field, AliasChoices, field_validator, field_serializer

from backend.schemas.research_schemas import public_error_message
from backend.utils.logger import logger

#: Service-authored text shown while a regeneration's outcome is still being confirmed.
RUN_OUTCOME_PENDING_MESSAGE = (
    "The outcome of this regeneration is being confirmed. Check the posts "
    "before regenerating them again."
)


REFUND_FAILED_COPY = (
    "This run failed and we couldn't refund your credits automatically. "
    "Contact support and we'll fix it."
)
REFUND_UNCERTAIN_COPY = (
    "This run failed. We couldn't confirm the refund yet \u2014 check your credit "
    "balance, or contact support."
)
REFUNDED_COPY = "This run failed. Credits for any posts that were not delivered were refunded."

# The generator's refund-succeeded markers (``REFUNDED_MARKER`` and
# ``REFUNDED_UNDELIVERED_MARKER`` in backend/routers/generator.py). Only the integer
# is read back, never the surrounding text.
_REFUNDED_RE = re.compile(r"REFUNDED: (\d+) credits( for undelivered posts)?")


def _refunded_copy(message: str) -> Optional[str]:
    """Curated copy for a refund-succeeded marker, or None when there is none.

    Args:
        message: The stored ``Run.error_message``.

    Returns:
        "Your N credits were refunded." copy (scoped to undelivered posts for a
        partial refund), or None.
    """
    matches = list(_REFUNDED_RE.finditer(message))
    if not matches:
        return None
    last = matches[-1]
    amount = int(last.group(1))
    if last.group(2):
        return (
            f"This run failed. Your {amount} credits for posts that were not delivered "
            f"were refunded."
        )
    return f"This run failed. Your {amount} credits were refunded."


def _refund_outcome_copy(message: Optional[str]) -> Optional[str]:
    """Map a service-written refund/settlement marker to curated copy.

    The generator appends markers ("REFUND FAILED", "REFUND UNCERTAIN",
    "REFUNDED: N credits"), and the
    reconciler writes "Superseded:" / "Reconciled:" notes. Only the marker is read;
    no part of the surrounding (possibly raw exception) text is returned.

    Args:
        message: The stored ``Run.error_message``.

    Returns:
        Curated text, or None when the message carries no known marker.
    """
    if not message:
        return None
    if "REFUND FAILED" in message:
        return REFUND_FAILED_COPY
    if "REFUND UNCERTAIN" in message or "REFUND NEEDS REVIEW" in message:
        return REFUND_UNCERTAIN_COPY
    refunded = _refunded_copy(message)
    if refunded is not None:
        return refunded
    if message.startswith("Superseded:"):
        return "This run was replaced by a newer run."
    if message.startswith("Reconciled:"):
        if "settlement in progress" in message:
            return "This run stopped without a result. Its credit refund is being confirmed."
        if "nothing was refunded" in message:
            return "This run stopped without a result. You were not charged."
        if "nothing to refund" in message:
            return "This run stopped, but all of your posts were delivered."
        if "Refunded " in message or "Already refunded" in message:
            return REFUNDED_COPY
        return "This run stopped without a result and was closed."
    return None


def public_run_error(message: Optional[str]) -> Optional[str]:
    """Return the run error text that is safe to show a user.

    Curated texts (``public_error_message`` rules plus ``RUN_OUTCOME_PENDING_MESSAGE``)
    pass; anything else (stored raw exception text, tracebacks, URLs with tokens)
    becomes ``GENERIC_RUN_FAILURE_MESSAGE``. The stored value is left untouched for logs.

    Args:
        message: The stored ``Run.error_message``.

    Returns:
        None for an empty message, otherwise a user-safe string.
    """
    if message == RUN_OUTCOME_PENDING_MESSAGE:
        return message
    mapped = _refund_outcome_copy(message)
    if mapped is not None:
        return mapped
    return public_error_message(message)


class LogEntry(BaseModel):
    """Schema for structured log entry"""

    timestamp: str
    message: str


class RunCreate(BaseModel):
    """
    Schema for creating a run.

    TR-022: Mass assignment protection
    - Only allows: project_id, is_batch
    - Protected fields set by system: id, started_at, completed_at, status, logs, error_message
    """

    project_id: str = Field(..., validation_alias=AliasChoices("project_id", "projectId"))
    is_batch: bool = Field(default=False, validation_alias=AliasChoices("is_batch", "isBatch"))

    model_config = ConfigDict(
        populate_by_name=True, extra="forbid"  # TR-022: Reject unknown fields
    )


class RunUpdate(BaseModel):
    """
    Schema for updating a run.

    TR-022: Mass assignment protection
    - Only allows: status, completed_at, logs, error_message
    - Protected fields (never updatable): id, project_id, is_batch, started_at
    - Note: Typically used by system to update run status and logs
    """

    status: Optional[str] = None
    completed_at: Optional[datetime] = Field(
        default=None, validation_alias=AliasChoices("completed_at", "completedAt")
    )
    logs: Optional[List[LogEntry]] = None
    error_message: Optional[str] = Field(
        default=None, validation_alias=AliasChoices("error_message", "errorMessage")
    )

    model_config = ConfigDict(
        populate_by_name=True, extra="forbid"  # TR-022: Reject unknown fields
    )


class RunResponse(BaseModel):
    """
    Schema for run response.

    TR-022: Includes all fields including read-only ones
    """

    id: str
    project_id: str = Field(..., serialization_alias="projectId")
    is_batch: bool = Field(..., serialization_alias="isBatch")
    started_at: datetime = Field(..., serialization_alias="startedAt")
    completed_at: Optional[datetime] = Field(default=None, serialization_alias="completedAt")
    status: str  # pending, running, succeeded, failed
    logs: Optional[List[LogEntry]] = None
    error_message: Optional[str] = Field(default=None, serialization_alias="errorMessage")

    # Token usage tracking (cumulative for all posts in this run)
    total_input_tokens: Optional[int] = Field(default=None, serialization_alias="totalInputTokens")
    total_output_tokens: Optional[int] = Field(
        default=None, serialization_alias="totalOutputTokens"
    )
    total_cache_creation_tokens: Optional[int] = Field(
        default=None, serialization_alias="totalCacheCreationTokens"
    )
    total_cache_read_tokens: Optional[int] = Field(
        default=None, serialization_alias="totalCacheReadTokens"
    )
    total_cost_usd: Optional[float] = Field(default=None, serialization_alias="totalCostUsd")
    estimated_cost_usd: Optional[float] = Field(
        default=None, serialization_alias="estimatedCostUsd"
    )
    qa_score: Optional[float] = Field(default=None, serialization_alias="qaScore")

    model_config = ConfigDict(
        from_attributes=True,
        populate_by_name=True,  # Allow both snake_case and camelCase
    )

    @field_serializer("error_message")
    def serialize_error_message(self, value: Optional[str], _info) -> Optional[str]:
        """Never expose raw exception text (see ``public_run_error``)."""
        return public_run_error(value)

    @field_validator("logs", mode="before")
    @classmethod
    def convert_logs(cls, value: Any) -> Optional[List[LogEntry]]:
        """Convert plain string logs to LogEntry objects"""
        if value is None:
            return None
        if isinstance(value, list):
            # Convert plain strings to LogEntry objects
            converted = []
            for item in value:
                if isinstance(item, str):
                    # Plain string - convert to LogEntry with current timestamp
                    converted.append(LogEntry(timestamp=datetime.now().isoformat(), message=item))
                elif isinstance(item, dict):
                    # Already a dict - convert to LogEntry
                    converted.append(LogEntry(**item))
                elif isinstance(item, LogEntry):
                    # Already a LogEntry
                    converted.append(item)
            return converted
        logger.warning(f"Unexpected logs value type: {type(value)}, returning empty list")
        return []

    @field_serializer("started_at", "completed_at")
    def serialize_datetime(self, value: Optional[datetime], _info) -> Optional[str]:
        """Serialize datetime with UTC timezone.

        Ensures all datetime fields include timezone information (Z or +00:00)
        to match frontend Zod validation requirements.
        """
        if value is None:
            return None

        # If timezone-naive, treat as UTC
        from datetime import timezone

        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)

        # Serialize to ISO format with timezone
        return value.isoformat()
