"""Request schema for closing the workspace at a client exit (``POST /api/privacy/instance/close``)."""

from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


class WorkspaceCloseRequest(BaseModel):
    """The typed phrase plus proof of export (or a written reason to skip it)."""

    model_config = ConfigDict(extra="forbid")

    confirm: Optional[str] = Field(default=None, max_length=100)
    skip_export_check: bool = False
    override_reason: Optional[str] = Field(default=None, max_length=500)
    export_id: Optional[str] = Field(
        default=None,
        max_length=64,
        description="X-Export-Id of the data export (proof it was received).",
    )
    files_export_id: Optional[str] = Field(
        default=None,
        max_length=64,
        description="X-Export-Id of the files export; needed when the workspace has files.",
    )
