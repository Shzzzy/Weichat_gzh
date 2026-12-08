import base64
from decimal import Decimal
from typing import Any

import httpx
import pytest
from PIL import Image
from pydantic import BaseModel

from wechat_ops.model_providers.base import (
    ImageGenerationRequest,
    ModelProviderError,
    ModelTimeoutError,
    StructuredGenerationRequest,
    TextGenerationRequest,
)
from wechat_ops.model_providers.fake import FakeBehavior, FakeModelProvider
from wechat_ops.model_providers.openai_compatible import OpenAICompatibleProvider


class TopicResult(BaseModel):
    title: str
    confidence: float


def test_fake_provider_returns_deterministic_text_usage_and_cost() -> None:
    provider = FakeModelProvider(default_text_response="固定内容")
    request = TextGenerationRequest(
        prompt="解释猫踩奶",
        system_prompt="你是宠物编辑",
        model="fake-text",
    )

    async def scenario() -> None:
        first = await provider.generate_text(request)
        second = await provider.generate_text(request)

        assert first.output == "固定内容"
        assert second.output == first.output
        assert first.usage.input_tokens > 0
        assert first.usage.output_tokens > 0
        assert first.cost.amount >= Decimal("0")
        assert first.provider == "fake"

    import asyncio

    asyncio.run(scenario())


def test_fake_provider_simulates_timeout_and_retryable_failure() -> None:
    provider = FakeModelProvider(behaviors=[FakeBehavior.TIMEOUT, FakeBehavior.RETRYABLE_FAILURE])
    request = TextGenerationRequest(prompt="生成标题")

    async def scenario() -> None:
        with pytest.raises(ModelTimeoutError) as timeout:
            await provider.generate_text(request)
        assert timeout.value.retryable is True

        with pytest.raises(ModelProviderError) as failure:
            await provider.generate_text(request)
        assert failure.value.retryable is True

    import asyncio

    asyncio.run(scenario())


def test_fake_provider_image_is_deterministic_and_decodable() -> None:
    provider = FakeModelProvider()
    request = ImageGenerationRequest(prompt="橘猫观察行为", size="64x64")

    async def scenario() -> None:
        first = await provider.generate_image(request)
        second = await provider.generate_image(request)

        assert first.output.content == second.output.content
        assert first.output.mime_type == "image/png"
        with Image.open(__import__("io").BytesIO(first.output.content)) as image:
            assert image.format == "PNG"
            assert image.size == (64, 64)

    import asyncio

    asyncio.run(scenario())


def test_fake_provider_validates_structured_output_contract() -> None:
    provider = FakeModelProvider(
        structured_responses=[{"title": "猫为什么踩奶", "confidence": 0.91}]
    )
    request = StructuredGenerationRequest(
        prompt="输出选题",
        schema_name="topic_result",
        json_schema=TopicResult.model_json_schema(),
    )

    async def scenario() -> None:
        response = await provider.generate_structured(request, TopicResult)
        assert response.output == TopicResult(title="猫为什么踩奶", confidence=0.91)

    import asyncio

    asyncio.run(scenario())


def test_openai_compatible_text_request_and_usage_mapping() -> None:
    captured: dict[str, Any] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["authorization"] = request.headers.get("authorization")
        captured["payload"] = request.read().decode()
        return httpx.Response(
            200,
            json={
                "id": "req-1",
                "choices": [{"message": {"content": "猫踩奶是幼年行为残留。"}}],
                "usage": {"prompt_tokens": 21, "completion_tokens": 9, "total_tokens": 30},
            },
        )

    async def scenario() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            base_url="https://model.example/v1",
        ) as client:
            provider = OpenAICompatibleProvider(
                client=client,
                api_key="secret-key",
                text_model="text-model",
                image_model="image-model",
            )
            response = await provider.generate_text(
                TextGenerationRequest(prompt="写一段", model=None)
            )

        assert captured["path"] == "/v1/chat/completions"
        assert captured["authorization"] == "Bearer secret-key"
        assert '"model":"text-model"' in captured["payload"]
        assert response.output == "猫踩奶是幼年行为残留。"
        assert response.usage.total_tokens == 30
        assert response.request_id == "req-1"

    import asyncio

    asyncio.run(scenario())


def test_openai_compatible_timeout_and_http_errors_are_normalized() -> None:
    async def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("upstream timeout", request=request)

    async def rate_limit_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            headers={"retry-after": "3"},
            json={"error": {"message": "slow down"}},
        )

    async def scenario() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(timeout_handler),
            base_url="https://model.example/v1",
        ) as client:
            provider = OpenAICompatibleProvider(
                client=client,
                api_key="secret-key",
                text_model="text-model",
            )
            with pytest.raises(ModelTimeoutError) as timeout:
                await provider.generate_text(TextGenerationRequest(prompt="写一段"))
            assert timeout.value.retryable is True

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(rate_limit_handler),
            base_url="https://model.example/v1",
        ) as client:
            provider = OpenAICompatibleProvider(
                client=client,
                api_key="secret-key",
                text_model="text-model",
            )
            with pytest.raises(ModelProviderError) as error:
                await provider.generate_text(TextGenerationRequest(prompt="写一段"))
            assert error.value.retryable is True
            assert error.value.retry_after_seconds == 3.0

    import asyncio

    asyncio.run(scenario())


def test_openai_compatible_image_response_returns_binary_content() -> None:
    image_bytes = b"\x89PNG\r\n\x1a\nfake-test-image"

    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/images/generations"
        encoded = base64.b64encode(image_bytes).decode("ascii")
        return httpx.Response(200, json={"data": [{"b64_json": encoded}]})

    async def scenario() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            base_url="https://model.example/v1",
        ) as client:
            provider = OpenAICompatibleProvider(
                client=client,
                api_key="secret-key",
                image_model="image-model",
            )
            response = await provider.generate_image(
                ImageGenerationRequest(prompt="一只橘猫", model=None)
            )

        assert response.output.content == image_bytes
        assert response.output.mime_type == "image/png"

    import asyncio

    asyncio.run(scenario())
