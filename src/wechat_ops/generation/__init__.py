"""文章生成任务编排与版本持久化。"""

from wechat_ops.generation.schemas import (
    ArticleMetadata,
    ArticleOutline,
    GenerationJobRequest,
    OutlineSection,
)
from wechat_ops.generation.service import (
    ArticleGenerationService,
    ClaimedGenerationJob,
    GenerationExecutionResult,
    GenerationJobConflictError,
    JobLeaseLostError,
)

__all__ = [
    "ArticleGenerationService",
    "ArticleMetadata",
    "ArticleOutline",
    "ClaimedGenerationJob",
    "GenerationExecutionResult",
    "GenerationJobConflictError",
    "GenerationJobRequest",
    "JobLeaseLostError",
    "OutlineSection",
]
