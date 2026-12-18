"""Request schema for the client-exit workspace wipe (``POST /api/privacy/instance/wipe``)."""

from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


class WorkspaceWipeRequest(BaseModel):
    """Dry run by default; a real wipe needs ``dry_run=false`` and the typed phrase."""

    model_config = ConfigDict(extra="forbid")

    dry_run: bool = True
    confirm: Optional[str] = Field(default=None, max_length=100)
    skip_export_check: bool = False
    override_reason: Optional[str] = Field(default=None, max_length=500)
    retry_files: bool = Field(
        default=False,
        description="On an already-wiped workspace: retry the file deletes it could not finish.",
    )
