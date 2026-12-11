from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from wechat_ops.domain.statuses import (
    AuditStatus,
    ProductionStatus,
    PublicationStatus,
)


class RevisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_snapshot_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    title: str | None = Field(default=None, min_length=1, max_length=500)
    summary: str | None = Field(default=None, max_length=20_000)
    markdown_body: str | None = Field(default=None, min_length=1)
    disclosure: str | None = Field(default=None, max_length=20_000)

    @model_validator(mode="after")
    def require_content_change(self) -> "RevisionRequest":
        if all(
            value is None
            for value in (
                self.title,
                self.summary,
                self.markdown_body,
                self.disclosure,
            )
        ):
            raise ValueError("至少提供一个修订字段")
        return self


class RevisionResponse(BaseModel):
    article_id: UUID
    old_version_id: UUID
    new_version_id: UUID
    version_no: int
    snapshot_hash: str
    render_hash: str
    production_status: ProductionStatus
    audit_status: AuditStatus
    publication_status: PublicationStatus
    is_current_version: bool
