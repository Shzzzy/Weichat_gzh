import hashlib
import io
from collections.abc import Sequence
from decimal import Decimal
from enum import StrEnum

from PIL import Image
from pydantic import ValidationError

from wechat_ops.model_providers.base import (
    ImageGenerationRequest,
    ImageOutput,
    ModelCost,
    ModelProviderError,
    ModelResponse,
    ModelT,
    ModelTimeoutError,
    ModelUsage,
    StructuredGenerationRequest,
    TextGenerationRequest,
)


class FakeBehavior(StrEnum):
    SUCCESS = "success"
    TIMEOUT = "timeout"
    RETRYABLE_FAILURE = "retryable_failure"
    TERMINAL_FAILURE = "terminal_failure"


class FakeModelProvider:
    """确定性模型替身，用于本地开发和无网络测试。"""

    def __init__(
        self,
        *,
        default_text_response: str | None = None,
        structured_responses: Sequence[dict[str, object] | None] = (),
        behaviors: Sequence[FakeBehavior] = (),
    ) -> None:
        self._default_text_response = default_text_response
        self._structured_responses = list(structured_responses)
        self._behaviors = list(behaviors)

    async def generate_text(self, request: TextGenerationRequest) -> ModelResponse[str]:
        self._apply_behavior()
        output = self._default_text_response or self._deterministic_text(request.prompt)
        usage = self._usage(request.prompt, output)
        return ModelResponse(
            output=output,
            provider="fake",
            model=request.model or "fake-text",
            usage=usage,
            cost=self._cost(usage),
            request_id=self._request_id(request.prompt),
        )

    async def generate_structured(
        self,
        request: StructuredGenerationRequest,
        output_model: type[ModelT],
    ) -> ModelResponse[ModelT]:
        self._apply_behavior()
        if not self._structured_responses:
            raise ModelProviderError(
                "Fake Provider 没有配置结构化响应",
                provider="fake",
                retryable=False,
                code="structured_response_missing",
            )
        raw_output = self._structured_responses.pop(0)
        try:
            output = output_model.model_validate(raw_output)
        except ValidationError as exc:
            raise ModelProviderError(
                "结构化输出不符合约定 schema",
                provider="fake",
                retryable=False,
                code="invalid_structured_output",
            ) from exc
        usage = self._usage(request.prompt, str(raw_output))
        return ModelResponse(
            output=output,
            provider="fake",
            model=request.model or "fake-structured",
            usage=usage,
            cost=self._cost(usage),
            request_id=self._request_id(request.prompt),
        )

    async def generate_image(
        self,
        request: ImageGenerationRequest,
    ) -> ModelResponse[ImageOutput]:
        self._apply_behavior()
        content = self._fake_png(request.prompt, request.size)
        output = ImageOutput(
            content=content,
            mime_type="image/png",
            revised_prompt=request.prompt,
        )
        usage = ModelUsage(image_units=1)
        return ModelResponse(
            output=output,
            provider="fake",
            model=request.model or "fake-image",
            usage=usage,
            cost=ModelCost(amount=Decimal("0"), currency="CNY"),
            request_id=self._request_id(request.prompt),
        )

    def _apply_behavior(self) -> None:
        behavior = self._behaviors.pop(0) if self._behaviors else FakeBehavior.SUCCESS
        if behavior is FakeBehavior.TIMEOUT:
            raise ModelTimeoutError(provider="fake")
        if behavior is FakeBehavior.RETRYABLE_FAILURE:
            raise ModelProviderError(
                "模拟可重试失败",
                provider="fake",
                retryable=True,
                code="simulated_retryable_failure",
            )
        if behavior is FakeBehavior.TERMINAL_FAILURE:
            raise ModelProviderError(
                "模拟不可重试失败",
                provider="fake",
                retryable=False,
                code="simulated_terminal_failure",
            )

    @staticmethod
    def _deterministic_text(prompt: str) -> str:
        digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:16]
        return f"确定性测试输出-{digest}"

    @staticmethod
    def _usage(prompt: str, output: str) -> ModelUsage:
        input_tokens = max(1, len(prompt) // 4)
        output_tokens = max(1, len(output) // 4)
        return ModelUsage(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=input_tokens + output_tokens,
        )

    @staticmethod
    def _cost(usage: ModelUsage) -> ModelCost:
        amount = Decimal(usage.input_tokens) * Decimal("0.001") + Decimal(
            usage.output_tokens
        ) * Decimal("0.002")
        return ModelCost(amount=amount, currency="CNY")

    @staticmethod
    def _request_id(prompt: str) -> str:
        return "fake-" + hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def _fake_png(prompt: str, size: str) -> bytes:
        try:
            width_text, height_text = size.lower().split("x", maxsplit=1)
            width, height = int(width_text), int(height_text)
        except (TypeError, ValueError) as exc:
            raise ValueError("Fake 图片尺寸必须使用 WIDTHxHEIGHT 格式") from exc
        if not 1 <= width <= 1024 or not 1 <= height <= 1024:
            raise ValueError("Fake 图片尺寸必须在 1x1 到 1024x1024 之间")

        digest = hashlib.sha256(f"{prompt}|{size}".encode()).digest()
        image = Image.new("RGB", (width, height), tuple(digest[:3]))
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return buffer.getvalue()
