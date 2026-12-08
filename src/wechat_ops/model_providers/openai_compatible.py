import base64
import time
from decimal import Decimal
from typing import Any

import httpx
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


class OpenAICompatibleProvider:
    """通过 HTTP 调用 OpenAI 兼容接口，不绑定具体供应商。"""

    provider_name = "openai-compatible"

    def __init__(
        self,
        *,
        client: httpx.AsyncClient,
        api_key: str,
        text_model: str | None = None,
        image_model: str | None = None,
        input_cost_per_million: Decimal = Decimal("0"),
        output_cost_per_million: Decimal = Decimal("0"),
        currency: str = "USD",
        default_timeout_seconds: float = 60.0,
    ) -> None:
        if not api_key:
            raise ValueError("api_key 不能为空")
        self._client = client
        self._api_key = api_key
        self._text_model = text_model
        self._image_model = image_model
        self._input_cost_per_million = input_cost_per_million
        self._output_cost_per_million = output_cost_per_million
        self._currency = currency
        self._default_timeout_seconds = default_timeout_seconds

    async def generate_text(self, request: TextGenerationRequest) -> ModelResponse[str]:
        model = request.model or self._text_model
        if not model:
            raise ValueError("文本模型名称不能为空")
        payload: dict[str, Any] = {
            "model": model,
            "messages": self._messages(request.system_prompt, request.prompt),
            "temperature": request.temperature,
        }
        if request.max_output_tokens is not None:
            payload["max_tokens"] = request.max_output_tokens
        started = time.monotonic()
        response = await self._post(
            "chat/completions",
            payload,
            request.timeout_seconds,
        )
        data = self._extract_json(response)
        try:
            output = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise self._invalid_response("文本响应结构无效") from exc
        usage = self._usage_from_payload(data.get("usage"))
        return ModelResponse(
            output=str(output),
            provider=self.provider_name,
            model=str(data.get("model", model)),
            usage=usage,
            cost=self._calculate_cost(usage),
            request_id=self._optional_str(data.get("id")),
            latency_ms=self._elapsed_ms(started),
        )

    async def generate_structured(
        self,
        request: StructuredGenerationRequest,
        output_model: type[ModelT],
    ) -> ModelResponse[ModelT]:
        model = request.model or self._text_model
        if not model:
            raise ValueError("结构化输出模型名称不能为空")
        payload: dict[str, Any] = {
            "model": model,
            "messages": self._messages(request.system_prompt, request.prompt),
            "temperature": request.temperature,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": request.schema_name,
                    "schema": request.json_schema,
                    "strict": True,
                },
            },
        }
        started = time.monotonic()
        response = await self._post(
            "chat/completions",
            payload,
            request.timeout_seconds,
        )
        data = self._extract_json(response)
        try:
            content = data["choices"][0]["message"]["content"]
            output = output_model.model_validate_json(content)
        except (
            KeyError,
            IndexError,
            TypeError,
            ValidationError,
            ValueError,
        ) as exc:
            raise self._invalid_response("结构化输出不符合约定 schema") from exc
        usage = self._usage_from_payload(data.get("usage"))
        return ModelResponse(
            output=output,
            provider=self.provider_name,
            model=str(data.get("model", model)),
            usage=usage,
            cost=self._calculate_cost(usage),
            request_id=self._optional_str(data.get("id")),
            latency_ms=self._elapsed_ms(started),
        )

    async def generate_image(
        self,
        request: ImageGenerationRequest,
    ) -> ModelResponse[ImageOutput]:
        model = request.model or self._image_model
        if not model:
            raise ValueError("图片模型名称不能为空")
        payload = {
            "model": model,
            "prompt": request.prompt,
            "size": request.size,
            "response_format": "b64_json",
        }
        started = time.monotonic()
        response = await self._post(
            "images/generations",
            payload,
            request.timeout_seconds,
        )
        data = self._extract_json(response)
        try:
            item = data["data"][0]
            content = base64.b64decode(item["b64_json"], validate=True)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise self._invalid_response("图片响应结构无效") from exc
        usage = ModelUsage(image_units=1)
        return ModelResponse(
            output=ImageOutput(
                content=content,
                mime_type="image/png",
                revised_prompt=str(item.get("revised_prompt", "")),
            ),
            provider=self.provider_name,
            model=model,
            usage=usage,
            cost=ModelCost(amount=Decimal("0"), currency=self._currency),
            request_id=self._optional_str(data.get("id")),
            latency_ms=self._elapsed_ms(started),
        )

    async def _post(
        self,
        path: str,
        payload: dict[str, Any],
        timeout_seconds: float | None,
    ) -> httpx.Response:
        try:
            response = await self._client.post(
                path,
                json=payload,
                headers={"Authorization": f"Bearer {self._api_key}"},
                timeout=timeout_seconds or self._default_timeout_seconds,
            )
        except httpx.TimeoutException as exc:
            raise ModelTimeoutError(provider=self.provider_name) from exc
        except httpx.RequestError as exc:
            raise ModelProviderError(
                "模型网络请求失败",
                provider=self.provider_name,
                retryable=True,
                code="network_error",
            ) from exc

        if response.is_error:
            retryable = response.status_code in {408, 409, 425, 429} or (
                response.status_code >= 500
            )
            raise ModelProviderError(
                f"模型接口返回 HTTP {response.status_code}",
                provider=self.provider_name,
                retryable=retryable,
                retry_after_seconds=self._retry_after(response),
                code=f"http_{response.status_code}",
            )
        return response

    @staticmethod
    def _extract_json(response: httpx.Response) -> dict[str, Any]:
        try:
            payload = response.json()
        except ValueError as exc:
            raise OpenAICompatibleProvider._invalid_response("模型响应不是有效 JSON") from exc
        if not isinstance(payload, dict):
            raise OpenAICompatibleProvider._invalid_response("模型响应必须是 JSON 对象")
        return payload

    @staticmethod
    def _messages(system_prompt: str, prompt: str) -> list[dict[str, str]]:
        messages: list[dict[str, str]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        return messages

    @staticmethod
    def _usage_from_payload(payload: object) -> ModelUsage:
        if not isinstance(payload, dict):
            return ModelUsage()
        input_tokens = int(payload.get("prompt_tokens", 0))
        output_tokens = int(payload.get("completion_tokens", 0))
        total_tokens = int(payload.get("total_tokens", input_tokens + output_tokens))
        return ModelUsage(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
        )

    def _calculate_cost(self, usage: ModelUsage) -> ModelCost:
        amount = Decimal(usage.input_tokens) * self._input_cost_per_million / Decimal(
            1_000_000
        ) + Decimal(usage.output_tokens) * self._output_cost_per_million / Decimal(1_000_000)
        return ModelCost(amount=amount, currency=self._currency)

    @staticmethod
    def _retry_after(response: httpx.Response) -> float | None:
        value = response.headers.get("retry-after")
        if value is None:
            return None
        try:
            return max(0.0, float(value))
        except ValueError:
            return None

    @staticmethod
    def _optional_str(value: object) -> str | None:
        return None if value is None else str(value)

    @staticmethod
    def _elapsed_ms(started: float) -> int:
        return max(0, round((time.monotonic() - started) * 1000))

    @staticmethod
    def _invalid_response(message: str) -> ModelProviderError:
        return ModelProviderError(
            message,
            provider=OpenAICompatibleProvider.provider_name,
            retryable=False,
            code="invalid_response",
        )
