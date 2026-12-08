# AI 微信公众号自动化运营系统

当前实现范围是阶段 A 的 T01：最小 FastAPI 应用，以及 PostgreSQL、Redis、MinIO 基础设施和综合健康检查。

## 本地开发

```powershell
uv sync
docker compose up -d postgres redis minio
uv run uvicorn wechat_ops.main:app --reload
```

访问 `http://127.0.0.1:8000/healthz` 检查应用、PostgreSQL、Redis 和 MinIO。

宿主机直接运行 API 时，Redis 使用宿主机地址：

```dotenv
REDIS_URL=redis://localhost:6379/0
```

通过 Docker Compose 运行时，API 容器使用 Compose 内部服务地址。`REDIS_URL_INTERNAL` 可配置用户名、密码和数据库编号，默认值只指向容器网络内的 Redis：

```dotenv
REDIS_URL_INTERNAL=redis://redis:6379/0
# 认证示例，不要把示例密码当作真实密码：
# REDIS_URL_INTERNAL=redis://default:示例密码@redis:6379/7
```

不要给 Compose 中的 API 配置 `redis://localhost:6379/0`，除非 Redis 与 API 运行在同一个容器内；当前部署中 `localhost` 指向 API 容器自身。

## Docker Compose

```powershell
docker compose up --build -d
docker compose ps
Invoke-RestMethod http://127.0.0.1:8000/healthz
```

## 数据库迁移

启动 PostgreSQL 后执行首个阶段 A 迁移：

```powershell
uv run alembic upgrade head
uv run alembic current
uv run alembic check
```

使用 Docker 镜像执行迁移：

```powershell
docker compose run --rm api alembic upgrade head
```

迁移会创建文章、版本、来源、证据、质检、审核、任务、通知和审计历史表，并通过数据库触发器保护不可变内容与历史记录。

## 测试

```powershell
uv run pytest -q
```

数据库集成测试应使用独立测试库，避免写入开发数据库：

```powershell
$env:TEST_DATABASE_URL="postgresql+psycopg://wechat_ops:wechat_ops_dev@127.0.0.1:5432/wechat_ops_test"
uv run pytest tests/integration -q
```

启用真实基础设施健康测试：

```powershell
$env:RUN_LIVE_TESTS="1"
uv run pytest tests/integration/test_live_health.py -q
```
