import asyncio
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from wechat_ops.api.dependencies import ApplicationServices
from wechat_ops.api.previews import api_router, page_router
from wechat_ops.api.publication_eligibility import publication_eligibility_router
from wechat_ops.api.qa_reports import qa_report_router
from wechat_ops.api.reviews import review_router
from wechat_ops.api.revisions import revision_router
from wechat_ops.config import Settings, get_settings
from wechat_ops.health import (
    ApplicationProbe,
    HealthCheckService,
    HealthService,
    MinioProbe,
    PostgresProbe,
    RedisProbe,
)
from wechat_ops.model_providers.factory import ModelProviderRuntime, build_model_provider
from wechat_ops.publication.service import PublicationEligibilityService
from wechat_ops.qa.service import ArticleQAService
from wechat_ops.rendering.service import ArticleRenderService
from wechat_ops.review.service import ReviewService
from wechat_ops.storage.minio import S3ObjectStorage
from wechat_ops.storage.repository import SqlAlchemyStoredFileRepository
from wechat_ops.storage.service import StoredFileService
from wechat_ops.versions.service import RevisionService

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


@dataclass(slots=True)
class AppResources:
    engine: AsyncEngine
    redis: Redis
    http_client: httpx.AsyncClient
    model_provider_runtime: ModelProviderRuntime
    health_service: HealthService
    application_services: ApplicationServices

    async def close(self) -> None:
        await self.http_client.aclose()
        await self.redis.aclose()
        await self.model_provider_runtime.close()
        await self.engine.dispose()


def _build_resources(settings: Settings) -> AppResources:
    engine = create_async_engine(
        settings.database_url.get_secret_value(),
        pool_pre_ping=True,
        connect_args={"connect_timeout": int(settings.healthcheck_timeout_seconds)},
    )
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    redis = Redis.from_url(
        settings.redis_url.get_secret_value(),
        socket_connect_timeout=settings.healthcheck_timeout_seconds,
        socket_timeout=settings.healthcheck_timeout_seconds,
        decode_responses=True,
    )
    http_client = httpx.AsyncClient()
    model_provider_runtime = build_model_provider(settings)
    object_storage = S3ObjectStorage(
        endpoint_url=str(settings.minio_endpoint),
        access_key=settings.minio_access_key.get_secret_value(),
        secret_key=settings.minio_secret_key.get_secret_value(),
        bucket=settings.minio_bucket,
        presign_expiry_seconds=settings.minio_presign_expiry_seconds,
    )
    file_service = StoredFileService(
        repository=SqlAlchemyStoredFileRepository(session_factory),
        storage=object_storage,
        max_upload_bytes=settings.max_upload_bytes,
        max_presign_seconds=settings.minio_presign_expiry_seconds,
    )
    application_services = ApplicationServices(
        session_factory=session_factory,
        file_service=file_service,
        render_service=ArticleRenderService(session_factory=session_factory),
        qa_service=ArticleQAService(
            session_factory=session_factory,
            provider=model_provider_runtime.provider,
        ),
        review_service=ReviewService(session_factory=session_factory),
        revision_service=RevisionService(session_factory=session_factory),
        publication_eligibility_service=PublicationEligibilityService(
            session_factory=session_factory
        ),
    )
    health_service = HealthService(
        {
            "app": ApplicationProbe(),
            "postgres": PostgresProbe(engine),
            "redis": RedisProbe(redis),
            "minio": MinioProbe(
                client=http_client,
                endpoint=str(settings.minio_endpoint),
                timeout_seconds=settings.healthcheck_timeout_seconds,
            ),
        },
        timeout_seconds=settings.healthcheck_timeout_seconds,
    )
    return AppResources(
        engine=engine,
        redis=redis,
        http_client=http_client,
        model_provider_runtime=model_provider_runtime,
        health_service=health_service,
        application_services=application_services,
    )


def create_app(
    settings: Settings | None = None,
    health_service: HealthCheckService | None = None,
    application_services: ApplicationServices | None = None,
) -> FastAPI:
    resolved_settings = settings or get_settings()
    resources = (
        _build_resources(resolved_settings)
        if health_service is None or application_services is None
        else None
    )
    active_health_service = health_service or (
        resources.health_service if resources is not None else None
    )
    if active_health_service is None:
        raise RuntimeError("健康检查服务未初始化")
    active_application_services = application_services or (
        resources.application_services if resources is not None else None
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        if resources is not None:
            await resources.close()

    app = FastAPI(
        title=resolved_settings.app_name,
        version=resolved_settings.app_version,
        lifespan=lifespan,
    )
    app.state.settings = resolved_settings
    app.state.health_service = active_health_service
    app.state.application_services = active_application_services
    app.include_router(api_router)
    app.include_router(qa_report_router)
    app.include_router(review_router)
    app.include_router(revision_router)
    app.include_router(publication_eligibility_router)
    app.include_router(page_router)

    @app.get("/healthz")
    async def healthz() -> JSONResponse:
        report = await active_health_service.check()
        status_code = 200 if report.status == "ok" else 503
        return JSONResponse(
            status_code=status_code,
            content=report.model_dump(mode="json"),
        )

    return app


app = create_app()
