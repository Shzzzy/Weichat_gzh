# AI 微信公众号自动化运营系统

当前完成 T01-T06，并已完成 T07 Task 1-Task 6：最小 FastAPI 应用、综合健康检查、阶段 A 数据模型与迁移、文件与模型基础设施、可靠任务队列、文章版本持久化、公众号风格渲染预览、独立 QA 质量核查、可独立部署的 QA Worker、人工审核、不可变文章修订和发布资格数据库门禁。T07 Task 6 阶段整体验收尚待 ChatGPT 最终复审，审核通知和公众号发布仍未在本阶段实现。

## T03 能力

- MinIO/S3 兼容对象存储适配器，Bucket 默认私有，前端只使用短时预签名 URL。
- 每次启动适配器都会检查现有 Bucket 的 policy 和 ACL；发现匿名公开访问或无法可靠判断时拒绝使用。
- 上传同时校验扩展名、声明 MIME、真实内容、文件大小和 SHA-256。
- `stored_objects` 保存共享内容对象及 `pending`、`ready`、`failed`、`deleting` 状态；`stored_files` 独立保存每次业务引用和派生关系。
- 删除操作持久化到 `file_deletion_jobs`，支持引用检查、共享对象计数、失败重试、进程崩溃恢复和幂等重复调用。
- `recover_object()` 可校验并恢复 pending/failed 对象，校验失败原因保存在数据库中。
- 图片处理限制像素数、边长、输入输出大小，压缩后清除 EXIF 等元数据，并保存原图到处理图的派生关系。
- 统一文本、图片和结构化输出模型接口，提供可模拟超时与失败的 Fake Provider，以及不绑定具体供应商的 OpenAI-compatible HTTP 适配器。

## T04 能力

- PostgreSQL `jobs`/`job_events` 是任务事实来源，不依赖 Redis 状态。
- 使用 `FOR UPDATE SKIP LOCKED` 扫描领取任务，并通过租约令牌、到期时间、自动续租和 fencing 防止并发重复执行。
- 相同幂等键只创建一个生成任务；相同键对应不同请求时拒绝复用。
- 模型失败区分可重试与终止失败，租约过期任务可被新 Worker 安全接管。
- 成功生成会创建不可变 `article_versions`、封面资产和 `job_events`，并通过 `generation_job_id` 建立唯一关联。
- 重复执行同一任务返回已有版本，不创建重复版本。
- 生成原图和处理图在上传对象前先持久化 `generation_job_id`、尝试次数和角色；失败或租约丢失后可幂等清理，已关联版本或仍被共享的资产不会被删除。
- 本阶段仅保存 `t04-unrendered` 渲染占位；公众号预览渲染属于 T05。

## T05 能力

- 独立 Markdown 渲染器支持标题、段落、列表、引用、代码块、表格、封面和正文图片。
- Markdown 转 HTML 后统一使用 Bleach 清理脚本、危险标签、事件属性和不安全 URL 协议。
- 渲染产物使用内联样式和移动端适配，不依赖外部 CSS。
- 正文图片只允许通过受控 API 读取，不暴露 MinIO 公共地址。
- 空渲染版本可一次性写入 `rendered_html`、`render_hash` 和 `renderer_version`；正文、标题、摘要、快照以及已生效渲染结果继续保持不可变。
- `GET /api/articles/{article_id}/versions/{version_id}/preview` 返回指定版本完整 HTML。
- `GET /preview/articles/{article_id}/versions/{version_id}` 提供最小管理端预览页。
- `GET /api/articles/{article_id}/versions/{version_id}/assets/{stored_file_id}` 校验版本归属后，通过私有存储服务读取图片。

## T06 能力

- 独立 QA 服务只接收明确的 `article_id` 和 `version_id`，重新读取不可变文章版本、`snapshot_hash`、来源关联和来源原文。
- 主张由独立结构化模型调用从文章正文抽取，必须能在正文中定位；观点和事实分别记录，观点不参与事实成立判断。
- 模型给出的风险等级只作为初始判断；后端会对医疗健康内容、绝对化研究结论、过度概括和因果关系执行独立风险下限校验，并在 QA 报告中记录每次风险提升的原因。
- 证据匹配逐条保存实际 `source_document_id`、原文引用、引用位置、关系、核验说明和一致性判断，冲突、部分支持、不支持及无法验证分别记录。
- QA 规则会阻断无证据关键事实、证据不匹配、来源冲突、高风险医疗表述和明显过度概括；单一可靠来源的中高风险事实进入人工复核警告。
- `quality_reports`、`quality_findings`、`claims` 和 `claim_evidence` 按文章、版本和报告保持可追溯；文章、版本或报告跨文章关联受 PostgreSQL 复合外键约束。
- QA 任务复用现有 `jobs`、任务事件、租约、自动续租和 fencing；旧 Worker 失去租约后不能写主张、证据或最终报告。
- `GET /api/articles/{article_id}/versions/{version_id}/qa-reports` 返回指定版本的 QA 历史、问题、主张和证据关联标识。

## T07 当前能力

- `POST /api/articles/{article_id}/versions/{version_id}/qa-jobs` 以 HTTP 202 创建或复用指定文章版本的 QA 任务，不等待模型执行。
- `GET /api/articles/{article_id}/versions/{version_id}/qa-jobs/{job_id}` 查询数据库中的任务状态、尝试次数、错误和报告关联。
- QA Worker 作为独立进程轮询 PostgreSQL Jobs 队列，复用租约、续租、fencing、重试和任务事件机制。
- Worker 进程重启不会丢失任务；重复 Worker 不能同时执行同一任务。
- 收到 SIGINT/SIGTERM 后停止领取新任务，排空当前任务并完成结果持久化后退出；Compose 默认给予 12 分钟停止宽限期。
- 停止宽限期按两次模型调用各最多 300 秒，再预留 120 秒数据库提交和进程退出时间计算，可通过 `QA_WORKER_STOP_GRACE_PERIOD` 调整。
- development/test 可使用 Fake Provider；production 禁止 Fake Provider，必须配置 OpenAI-compatible 模型。
- Docker Compose 新增 `qa-worker` 服务，API 与 Worker 使用相同镜像独立运行。
- Review 已通过复合外键和触发器绑定文章、当前版本、snapshot 和对应 QualityReport。
- CONDITIONAL 审核通过记录必须确认该 QA 报告的全部 WARNING Finding；直接 SQL 无法绕过。
- Review 历史记录禁止更新和删除；文章 audit_status 进入 approved、returned 或 rejected 前必须存在匹配 Review。
- Review 创建后，绑定的 QualityReport 最终状态、版本、snapshot 及全部 Findings 被冻结；未被 Review 引用的报告仍可由 QA 流程正常写入。
- QA 任务创建、任务查询、QA 报告和 Review API 统一使用 `Authorization: Bearer` 单审核人认证；Health 和 Worker 内部执行不要求 HTTP Token。
- Review Service 在单个数据库事务中完成 Review 记录、版本 audit_status 和审计事件写入，重复相同请求幂等返回已有记录。
- `POST /api/articles/{article_id}/versions/{version_id}/reviews` 支持 approved、returned、rejected；`GET` 同一路径返回版本审核状态与历史。
- `POST /api/articles/{article_id}/versions/{version_id}/revisions` 使用同一 Bearer Token 认证，要求客户端提交当前版本的 `expected_snapshot_hash`。
- 修订服务锁定 Article 和当前版本，在单个事务内创建 append-only 新版本、复制图片与来源关联、重新计算 snapshot_hash，并原子更新 `Article.current_version_id`。
- 新版本固定从 `generated`、`not_submitted`、`not_entered` 开始，不继承旧版本 QA、审核或发布状态；旧版本及其 QA、Review、Finding 历史保持不变。
- 新版本先保存空 HTML 和修订渲染占位，首次预览时由 T05 渲染服务按现有一次性持久化规则生成实际 HTML。
- `GET /api/articles/{article_id}/versions/{version_id}/publication-eligibility` 返回指定版本的结构化发布资格和全部阻断原因。
- 发布资格服务以最新 `run_no` 的 QA 报告为准，不允许旧 PASSED 报告覆盖更新的 FAILED、BLOCKED 或 RUNNING 报告。
- Review 必须绑定当前版本、当前 snapshot 和最新 QA 报告；CONDITIONAL 报告必须完整确认该报告的全部 WARNING Finding。
- 数据库触发器在进入 `scheduled`、`publishing`、`manual_handoff_pending` 或 `manual_confirmation_pending` 时重新执行完整资格校验。
- QA 报告创建和发布状态转换共享版本级 PostgreSQL advisory transaction lock，避免发布检查使用过期报告状态。
- T07 Task 6 增加跨模块 A-F 验收测试，覆盖 QA Worker、审核、修订、发布资格、认证、事务与正反向并发锁顺序。

## 本地开发

```powershell
uv sync
docker compose up -d postgres redis minio
uv run uvicorn wechat_ops.main:app --reload
```

访问 `http://127.0.0.1:8000/healthz` 检查应用、PostgreSQL、Redis 和 MinIO。

单独启动 QA Worker：

```powershell
uv run python -m wechat_ops.qa.worker
```

QA 和审核 API 使用单审核人 Token：

```dotenv
REVIEWER_API_TOKEN=请替换为至少32字符的随机Token
REVIEWER_IDENTITY=审核人显示名
```

调用示例：

```powershell
$headers = @{ Authorization = "Bearer $env:REVIEWER_API_TOKEN" }
Invoke-RestMethod -Headers $headers http://127.0.0.1:8000/api/articles/.../qa-reports
```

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

迁移会创建文章、版本、来源、证据、质检、审核、任务、通知和审计历史表，并通过数据库触发器保护不可变内容与历史记录。T03 迁移额外增加共享对象、业务文件引用、删除任务和图片派生链。T06 迁移扩展 QA 主张与证据结论枚举，并增加报告、主张和证据的同文章约束。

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
