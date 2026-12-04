# AI 微信公众号自动化运营系统

当前实现范围是阶段 A 的 T01：最小 FastAPI 应用，以及 PostgreSQL、Redis、MinIO 基础设施和综合健康检查。

## 本地开发

```powershell
uv sync
docker compose up -d postgres redis minio
uv run uvicorn wechat_ops.main:app --reload
```

访问 `http://127.0.0.1:8000/healthz` 检查应用、PostgreSQL、Redis 和 MinIO。

## Docker Compose

```powershell
docker compose up --build -d
docker compose ps
Invoke-RestMethod http://127.0.0.1:8000/healthz
```

## 测试

```powershell
uv run pytest -q
```

启用真实基础设施健康测试：

```powershell
$env:RUN_LIVE_TESTS="1"
uv run pytest tests/integration/test_live_health.py -q
```
