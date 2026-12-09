# AI 微信公众号自动化运营系统

当前完成 T01-T03：最小 FastAPI 应用、综合健康检查、阶段 A 数据模型与迁移，以及文件存储、图片安全处理和模型适配层。文章生成、自动选题、正式质检、审核通知和公众号发布尚未在本阶段实现。

## T03 能力

- MinIO/S3 兼容对象存储适配器，Bucket 默认私有，前端只使用短时预签名 URL。
- 每次启动适配器都会检查现有 Bucket 的 policy 和 ACL；发现匿名公开访问或无法可靠判断时拒绝使用。
- 上传同时校验扩展名、声明 MIME、真实内容、文件大小和 SHA-256。
- `stored_objects` 保存共享内容对象及 `pending`、`ready`、`failed`、`deleting` 状态；`stored_files` 独立保存每次业务引用和派生关系。
- 删除操作持久化到 `file_deletion_jobs`，支持引用检查、共享对象计数、失败重试、进程崩溃恢复和幂等重复调用。
- `recover_object()` 可校验并恢复 pending/failed 对象，校验失败原因保存在数据库中。
- 图片处理限制像素数、边长、输入输出大小，压缩后清除 EXIF 等元数据，并保存原图到处理图的派生关系。
- 统一文本、图片和结构化输出模型接口，提供可模拟超时与失败的 Fake Provider，以及不绑定具体供应商的 OpenAI-compatible HTTP 适配器。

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
docker compose build api
docker compose up -d
docker compose run --rm api alembic upgrade head
docker compose ps
Invoke-RestMethod http://127.0.0.1:8000/healthz
```

构建阶段通过 `PIP_INDEX_URL` 指定 Python 包索引，默认使用清华镜像。当前 WSL 环境使用主机网络构建，以绕开 BuildKit 容器网络中的大包下载卡顿。

## 数据库迁移

启动 PostgreSQL 后执行全部阶段 A 迁移：

```powershell
uv run alembic upgrade head
uv run alembic current
uv run alembic check
```

使用 Docker 镜像执行迁移：

```powershell
docker compose run --rm api alembic upgrade head
```

迁移会创建文章、版本、来源、证据、质检、审核、任务、通知和审计历史表，并通过数据库触发器保护不可变内容与历史记录。T03 迁移额外增加共享对象、业务文件引用、删除任务和图片派生链。

## 测试

```powershell
uv run pytest -q
```

数据库集成测试应使用独立测试库，避免写入开发数据库：

```powershell
$env:TEST_DATABASE_URL="postgresql+psycopg://wechat_ops:wechat_ops_dev@127.0.0.1:5432/wechat_ops_test"
uv run pytest tests/integration -q
```

启用真实基础设施健康、MinIO 和 PostgreSQL 集成测试：

```powershell
$env:RUN_LIVE_TESTS="1"
$env:TEST_DATABASE_URL="postgresql+psycopg://wechat_ops:wechat_ops_dev@127.0.0.1:5432/wechat_ops_t03_test"
uv run pytest -q
```
