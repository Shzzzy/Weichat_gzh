"""统一模型适配层，业务代码不直接依赖具体供应商 SDK。"""

from wechat_ops.model_providers.base import (
    ImageGenerationRequest,
    ImageOutput,
    ModelCost,
    ModelProviderError,
    ModelResponse,
    ModelTimeoutError,
    ModelUsage,
    StructuredGenerationRequest,
    TextGenerationRequest,
)
from wechat_ops.model_providers.factory import ModelProviderRuntime, build_model_provider
from wechat_ops.model_providers.fake import FakeBehavior, FakeModelProvider
from wechat_ops.model_providers.openai_compatible import OpenAICompatibleProvider

__all__ = [
    "FakeBehavior",
    "FakeModelProvider",
    "ImageGenerationRequest",
    "ImageOutput",
    "ModelCost",
    "ModelProviderError",
    "ModelProviderRuntime",
    "ModelResponse",
    "ModelTimeoutError",
    "ModelUsage",
    "OpenAICompatibleProvider",
    "StructuredGenerationRequest",
    "TextGenerationRequest",
    "build_model_provider",
]
