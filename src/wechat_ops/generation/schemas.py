from dataclasses import dataclass, field
from uuid import UUID

from pydantic import BaseModel, Field


class OutlineSection(BaseModel):
    heading: str = Field(min_length=1)
    purpose: str = Field(min_length=1)
    key_points: list[str] = Field(min_length=1)


class ArticleOutline(BaseModel):
    thesis: str = Field(min_length=1)
    sections: list[OutlineSection] = Field(min_length=2)


class ArticleMetadata(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    summary: str = Field(min_length=1, max_length=500)
    cover_prompt: str = Field(min_length=1, max_length=2_000)


@dataclass(frozen=True, slots=True)
class GenerationJobRequest:
    account_id: UUID
    idempotency_key: str
    topic: str
    reader_problem: str
    instructions: str
    input_snapshot: dict[str, object] = field(default_factory=dict)
    article_id: UUID | None = None
    disclosure: str = ""
    max_attempts: int = 3
