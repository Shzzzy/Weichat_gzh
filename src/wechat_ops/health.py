import asyncio
import logging
from datetime import UTC, datetime
from typing import Literal, Protocol

import httpx
from pydantic import BaseModel
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

logger = logging.getLogger(__name__)


class ServiceProbe(Protocol):
    async def check(self) -> None: ...


class HealthCheckService(Protocol):
    async def check(self) -> "HealthReport": ...


class DependencyStatus(BaseModel):
    status: Literal["ok", "error"]
    detail: str | None = None


class HealthReport(BaseModel):
    status: Literal["ok", "degraded"]
    checks: dict[str, DependencyStatus]
    checked_at: datetime


class HealthService:
    """并行执行依赖检查，失败详情写入日志但不对调用方泄露敏感信息。"""

    def __init__(self, probes: dict[str, ServiceProbe], timeout_seconds: float = 3.0) -> None:
        self._probes = probes
        self._timeout_seconds = timeout_seconds

    async def check(self) -> HealthReport:
        names = list(self._probes)
        results = await asyncio.gather(
            *(self._check(name) for name in names),
        )
        checks = dict(zip(names, results, strict=True))

        status: Literal["ok", "degraded"] = (
            "ok"
            if all(check.status == "ok" for check in checks.values())
            else "degraded"
        )
        return HealthReport(
            status=status,
            checks=checks,
            checked_at=datetime.now(UTC),
        )

    async def _check(self, name: str) -> DependencyStatus:
        try:
            await asyncio.wait_for(
                self._probes[name].check(),
                timeout=self._timeout_seconds,
            )
        except BaseException as exc:
            logger.warning(
                "依赖健康检查失败: dependency=%s error=%s",
                name,
                exc,
            )
            return DependencyStatus(status="error", detail="check failed")
        return DependencyStatus(status="ok")


class ApplicationProbe:
    async def check(self) -> None:
        return None


class PostgresProbe:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def check(self) -> None:
        async with self._engine.connect() as connection:
            await connection.execute(text("SELECT 1"))


class RedisProbe:
    def __init__(self, client: Redis) -> None:
        self._client = client

    async def check(self) -> None:
        if not await self._client.ping():
            raise RuntimeError("Redis ping 未返回成功")


class MinioProbe:
    def __init__(
        self,
        client: httpx.AsyncClient,
        endpoint: str,
        timeout_seconds: float,
    ) -> None:
        self._client = client
        self._health_url = f"{endpoint.rstrip('/')}/minio/health/live"
        self._timeout_seconds = timeout_seconds

    async def check(self) -> None:
        response = await self._client.get(
            self._health_url,
            timeout=self._timeout_seconds,
        )
        response.raise_for_status()
