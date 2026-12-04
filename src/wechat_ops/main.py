from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from wechat_ops.config import Settings, get_settings
from wechat_ops.health import (
    ApplicationProbe,
    HealthCheckService,
    HealthService,
    MinioProbe,
    PostgresProbe,
    RedisProbe,
)


@dataclass(slots=True)
class AppResources:
    engine: AsyncEngine
    redis: Redis
    http_client: httpx.AsyncClient
    health_service: HealthService

    async def close(self) -> None:
        await self.http_client.aclose()
        await self.redis.aclose()
        await self.engine.dispose()


def _build_resources(settings: Settings) -> AppResources:
    engine = create_async_engine(
        settings.database_url.get_secret_value(),
        pool_pre_ping=True,
        connect_args={"connect_timeout": int(settings.healthcheck_timeout_seconds)},
    )
    redis = Redis.from_url(
        settings.redis_url.get_secret_value(),
        socket_connect_timeout=settings.healthcheck_timeout_seconds,
        socket_timeout=settings.healthcheck_timeout_seconds,
        decode_responses=True,
    )
    http_client = httpx.AsyncClient()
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
        health_service=health_service,
    )


def create_app(
    settings: Settings | None = None,
    health_service: HealthCheckService | None = None,
) -> FastAPI:
    resolved_settings = settings or get_settings()
    resources = _build_resources(resolved_settings) if health_service is None else None
    active_health_service = health_service or (
        resources.health_service if resources is not None else None
    )
    if active_health_service is None:
        raise RuntimeError("健康检查服务未初始化")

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
