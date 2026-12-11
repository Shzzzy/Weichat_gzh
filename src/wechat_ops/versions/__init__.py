"""文章版本修订领域服务。"""

from wechat_ops.versions.schemas import RevisionRequest, RevisionResponse
from wechat_ops.versions.service import (
    RevisionConflictError,
    RevisionResourceNotFoundError,
    RevisionResult,
    RevisionService,
)

__all__ = [
    "RevisionConflictError",
    "RevisionRequest",
    "RevisionResourceNotFoundError",
    "RevisionResponse",
    "RevisionResult",
    "RevisionService",
]
