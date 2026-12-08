from dataclasses import dataclass, field
from decimal import Decimal
from typing import Protocol, TypeVar

from pydantic import BaseModel

OutputT = TypeVar("OutputT")


@dataclass(frozen=True, slots=True)
class ModelUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    image_units: int = 0


@dataclass(frozen=True, slots=True)
class ModelCost:
    amount: Decimal = Decimal("0")
    currency: str = "CNY"


@dataclass(frozen=True, slots=True)
class TextGenerationRequest:
    prompt: str
    system_prompt: str = ""
    model: str | None = None
    temperature: float = 0.7
    max_output_tokens: int | None = None
    timeout_seconds: float | None = None


@dataclass(frozen=True, slots=True)
class ImageGenerationRequest:
    prompt: str
    model: str | None = None
    size: str = "1024x1024"
    timeout_seconds: float | None = None


@dataclass(frozen=True, slots=True)
class StructuredGenerationRequest:
    prompt: str
    schema_name: str
    json_schema: dict[str, object]
    system_prompt: str = ""
    model: str | None = None
    temperature: float = 0.0
    timeout_seconds: float | None = None


@dataclass(frozen=True, slots=True)
class ImageOutput:
    content: bytes
    mime_type: str
    revised_prompt: str = ""


@dataclass(frozen=True, slots=True)
class ModelResponse[OutputT]:
    output: OutputT
    provider: str
    model: str
    usage: ModelUsage = field(default_factory=ModelUsage)
    cost: ModelCost = field(default_factory=ModelCost)
    request_id: str | None = None
    latency_ms: int = 0


class ModelProviderError(RuntimeError):
    """统一模型错误，调用方只根据 retryable 决定是否重试。"""

    def __init__(
        self,
        message: str,
        *,
        provider: str,
        retryable: bool,
        retry_after_seconds: float | None = None,
        code: str = "model_error",
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.retryable = retryable
        self.retry_after_seconds = retry_after_seconds
        self.code = code


class ModelTimeoutError(ModelProviderError):
    def __init__(self, *, provider: str, message: str = "模型调用超时") -> None:
        super().__init__(
            message,
            provider=provider,
            retryable=True,
            code="timeout",
        )


ModelT = TypeVar("ModelT", bound=BaseModel)


class TextModelProvider(Protocol):
    async def generate_text(self, request: TextGenerationRequest) -> ModelResponse[str]: ...


class ImageModelProvider(Protocol):
    async def generate_image(
        self,
        request: ImageGenerationRequest,
    ) -> ModelResponse[ImageOutput]: ...


class StructuredModelProvider(Protocol):
    async def generate_structured(
        self,
        request: StructuredGenerationRequest,
        output_model: type[ModelT],
    ) -> ModelResponse[ModelT]: ...


class ModelProvider(TextModelProvider, ImageModelProvider, StructuredModelProvider, Protocol):
    """阶段 A 所需的统一模型供应商接口。"""
