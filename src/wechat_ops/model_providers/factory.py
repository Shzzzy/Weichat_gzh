from dataclasses import dataclass

import httpx

from wechat_ops.config import Settings
from wechat_ops.model_providers.base import StructuredModelProvider
from wechat_ops.model_providers.fake import FakeModelProvider
from wechat_ops.model_providers.openai_compatible import OpenAICompatibleProvider


@dataclass(slots=True)
class ModelProviderRuntime:
    """模型 Provider 及其独占 HTTP 客户端。"""

    provider: StructuredModelProvider
    http_client: httpx.AsyncClient | None = None

    async def close(self) -> None:
        if self.http_client is not None:
            await self.http_client.aclose()
            self.http_client = None


def build_model_provider(settings: Settings) -> ModelProviderRuntime:
    if settings.model_provider == "fake":
        return ModelProviderRuntime(provider=FakeModelProvider())
    if settings.model_provider != "openai_compatible":
        raise ValueError(f"不支持的 model_provider: {settings.model_provider}")
    if settings.model_api_key is None or not settings.model_text_model:
        raise ValueError("openai_compatible 必须配置 model_api_key 和 model_text_model")

    client = httpx.AsyncClient(
        base_url=str(settings.model_base_url),
        timeout=settings.model_timeout_seconds,
    )
    provider = OpenAICompatibleProvider(
        client=client,
        api_key=settings.model_api_key.get_secret_value(),
        text_model=settings.model_text_model,
        default_timeout_seconds=settings.model_timeout_seconds,
    )
    return ModelProviderRuntime(provider=provider, http_client=client)
