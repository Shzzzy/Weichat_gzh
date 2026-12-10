from wechat_ops.config import Settings
from wechat_ops.model_providers.factory import build_model_provider
from wechat_ops.model_providers.fake import FakeModelProvider
from wechat_ops.model_providers.openai_compatible import OpenAICompatibleProvider


async def test_model_provider_factory_uses_fake_in_test_environment() -> None:
    runtime = build_model_provider(Settings(_env_file=None, environment="test"))
    try:
        assert isinstance(runtime.provider, FakeModelProvider)
        assert runtime.http_client is None
    finally:
        await runtime.close()


async def test_model_provider_factory_builds_openai_compatible_runtime() -> None:
    settings = Settings(
        _env_file=None,
        environment="test",
        model_provider="openai_compatible",
        model_api_key="test-model-key",
        model_base_url="https://models.example/v1",
        model_text_model="test-structured-model",
    )

    runtime = build_model_provider(settings)
    try:
        assert isinstance(runtime.provider, OpenAICompatibleProvider)
        assert runtime.http_client is not None
    finally:
        await runtime.close()
