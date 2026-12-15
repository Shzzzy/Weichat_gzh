# T08 Task 1：现有通知基础盘点与通知事件契约设计

- 基线分支：`codex/t03-storage-model-adapters`
- 基线提交：`e554a5f53b8e2c2331f6a369ad029b78398b64b1`
- 本报告只做源码盘点与设计，不修改业务代码、数据库迁移、依赖或 `docs/`。

## 结论摘要

1. 当前项目只有一个早期占位模型 `NotificationDelivery` / `NotificationStatus` 和初始迁移中的 `notification_deliveries` 表；没有任何运行时服务、Worker、API、Feishu 适配器或测试使用它。
2. 已有可靠的数据库任务基础：`Job`、`JobEvent`、`FOR UPDATE SKIP LOCKED`、租约、心跳、续租、fencing、重试和任务事件。通知投递应复用这套 Job 基础设施，不新建第二套任务队列。
3. 当前没有 Outbox。`JobEvent` 和 `AuditEvent` 只是各领域的追加日志，不能承担“待发送通知”的事务性事件事实来源。
4. 现有 `notification_deliveries` 不能直接实现 T08：它混淆了“业务事件”和“投递记录”，缺少事件 ID、文章 ID、接收目标、消息摘要、幂等键、重试状态、调度时间、租约和 Job 关联。
5. 现行状态机缺少一个 T08 依赖的业务状态：QA 报告成功或条件通过后，`ArticleVersion.audit_status` 不会被持久化设为 `pending_review`。当前只在 Review 提交事务中短暂经过 `pending_review`，随后立即变成最终审核状态。
6. 生成任务在创建任何 `ArticleVersion` 前就可能终止失败；此时只有 `Job.article_id`，没有 `article_version_id`。如果“所有通知必须同时关联文章和版本”是不可放宽的要求，这类任务异常通知无法在不伪造版本的情况下实现，必须在 Task 2 前明确例外或改为仅通知已存在版本的事件。

## 一、当前通知相关代码和数据库结构

### 1.1 ORM 模型

文件：`src/wechat_ops/models/notification.py`

#### `NotificationStatus`

```python
class NotificationStatus(StrEnum):
    PENDING = "pending"
    SENDING = "sending"
    SENT = "sent"
    FAILED = "failed"
```

现状：

- 没有“等待重试”状态。
- `FAILED` 无法区分可重试失败和永久失败。

#### `NotificationDelivery`

表名：`notification_deliveries`

当前字段：

| 字段 | 类型/约束 | 说明 |
|---|---|---|
| `id` | UUID 主键 | 只有记录 ID，没有业务事件 ID |
| `article_version_id` | UUID、可空、FK → `article_versions.id`、`RESTRICT` | 没有 `article_id`，也不保证版本属于同一篇文章 |
| `event_type` | `String(64)` | 只存字符串，没有统一事件契约 |
| `snapshot_hash` | `String(64)`、可空 | 只校验格式；可空，且不与 `ArticleVersion.snapshot_hash` 自动绑定 |
| `channel` | `String(64)` | 渠道标识，没有接收目标 |
| `status` | `NotificationStatus` | 与 Jobs 状态体系并存时将产生双状态源 |
| `attempt_count` | `Integer` | 没有非负约束；没有 `max_attempts` |
| `provider_message_id` | `String(255)`、可空 | 没有唯一或索引策略 |
| `last_error` | `Text`、可空 | 没有长度、脱敏或可重试分类 |
| `sent_at` | 带时区时间、可空 | 没有状态一致性约束 |
| `created_at` / `updated_at` | `TimestampMixin` | 可更新 |

当前表级约束只有一个：

```text
snapshot_hash IS NULL OR snapshot_hash ~ '^[0-9a-f]{64}$'
```

缺失的关键能力：

- 没有 `event_id`、`article_id`、`target_key`。
- 没有业务事件幂等键或唯一约束。
- 没有 Job 关联、租约、调度时间、最大尝试次数。
- 没有事件发生时间、消息摘要或模板版本。
- 没有 `(event_id, target_key)` 唯一约束。
- 没有投递目标和事件来源之间的关系。
- 无法区分业务事件和一次目标投递。

### 1.2 初始迁移

文件：`alembic/versions/1fa5523d3f2e_stage_a_data_model.py`

`notification_deliveries` 在该迁移中创建，定义与 ORM 模型一致：

```text
status: pending | sending | sent | failed
```

并创建索引：

```text
ix_notification_deliveries_article_version_id
ix_notification_deliveries_status
```

没有后续迁移扩展通知表。`git log -- src/wechat_ops/models/notification.py` 只显示初始 Stage A 数据模型和后续文件换行规范化。

### 1.3 现有“不可删除”触发器

同一初始迁移中：

```python
("notification_deliveries", "DELETE", "notification history")
```

实际生成的是：

```text
trg_notification_deliveries_append_only
BEFORE DELETE ON notification_deliveries
```

因此当前只禁止 DELETE，**允许 UPDATE 任意字段**。这适合未来更新投递结果，但不保护事件类型、文章/版本引用、接收目标等身份字段不被篡改。现表也没有触发器限制非法状态跳转。

### 1.4 测试与运行时引用

源码搜索 `NotificationDelivery` / `NotificationStatus` / `notification_deliveries`：

- `src/wechat_ops/models/__init__.py`：导入和导出 `NotificationDelivery`。
- `alembic/env.py`：导入模型供 Alembic 元数据使用。
- `tests/integration/test_migration.py`：`EXPECTED_TABLES` 只断言表存在。
- 没有任何 service、API、worker、adapter 或行为测试引用该模型。

当前开发数据库查询结果：

```text
notification_delivery_rows = 0
```

但后续迁移不能依赖所有环境都为零行；仍需保留无法推断事件/目标/Job 的历史记录。

## 二、已有事件与任务体系盘点

### 2.1 `jobs` / `job_events`

文件：`src/wechat_ops/models/job.py`

#### `JobStatus`

```python
QUEUED = "queued"
RUNNING = "running"
SUCCEEDED = "succeeded"
FAILED_RETRYABLE = "failed_retryable"
FAILED_TERMINAL = "failed_terminal"
CANCELLED = "cancelled"
```

#### `Job` 关键字段

- `job_type`
- `status`
- `idempotency_key`
- `article_id`
- `article_version_id`
- `payload` JSONB
- `attempt_count` / `max_attempts`
- `next_run_at`
- `locked_by` / `locked_at`
- `lease_expires_at`
- `lease_token`
- `heartbeat_at`
- `last_error`

已有约束：

```text
uq_jobs_type_idempotency_key (job_type, idempotency_key)
attempt_count >= 0
max_attempts > 0
attempt_count <= max_attempts
lease_fields_consistent
```

租约一致性约束：

```text
RUNNING 必须有 locked_by/locked_at/lease_expires_at/lease_token；
非 RUNNING 必须全部为空。
```

#### `JobEvent`

字段：

- `job_id`
- `event_type`
- `from_status`
- `to_status`
- `details` JSONB
- `created_at`

数据库触发器禁止 UPDATE/DELETE，保证任务事件追加不可变。

### 2.2 现有任务领取、续租与 fencing

#### 生成任务

文件：`src/wechat_ops/generation/service.py`

关键实现：

- `ArticleGenerationService.create_job`
- `ArticleGenerationService.claim_next`
- `ArticleGenerationService.heartbeat`
- `ArticleGenerationService.recover_expired_leases`
- `_LeaseRenewalGuard`
- `_assert_lease`

领取使用：

```text
Job.status in (QUEUED, FAILED_RETRYABLE)
Job.next_run_at is null or <= now
ORDER BY created_at, id
FOR UPDATE SKIP LOCKED
LIMIT 1
```

生成任务事件包括：

```text
created
claimed
lease_expired_requeued / lease_expired_terminal
succeeded
retry_scheduled
failed
```

持久化版本前会重新锁 Job 并调用 `_assert_lease`，确认：

- `job.status == RUNNING`
- `locked_by == claim.worker_id`
- `lease_token == claim.lease_token`
- 当前真实时间早于 `lease_expires_at`

这可以作为通知 Worker 的 fencing 模板。

#### QA 任务

文件：`src/wechat_ops/qa/service.py`

关键实现：

- `ArticleQAService.create_job` / `enqueue_result`
- `claim_next`
- `heartbeat`
- `recover_expired_leases`
- `_LeaseRenewalGuard`
- `_assert_lease`

QA 任务事件包括：

```text
created
claimed
qa_report_started
succeeded
qa_failed
reused_existing_qa_report
lease_expired
```

Worker 文件：`src/wechat_ops/qa/worker.py`

- `QAWorker.run_once`
- `QAWorker.run_forever`
- SIGINT/SIGTERM → `stop_event.set()`
- 当前 `run_once()` 完成后才退出，空闲等待也会响应 `stop_event`
- Compose 为 `qa-worker` 配置独立 `stop_grace_period`

### 2.3 `audit_events`

文件：`src/wechat_ops/models/audit.py`

字段：

- `actor`
- `entity_type`
- `entity_id`
- `action`
- `details`
- `created_at` / `updated_at`

数据库禁止 UPDATE/DELETE。

当前唯一写入点是 `ReviewService.submit_review`：

文件：`src/wechat_ops/review/service.py`

```text
actor = reviewer.identity
entity_type = "article_version"
entity_id = version.id
action = "review.approved" | "review.returned" | "review.rejected"
details = {
  review_id,
  article_id,
  quality_report_id,
  snapshot_hash,
  acknowledged_finding_ids
}
```

这个 AuditEvent 与 Review、ArticleVersion 状态在同一事务中写入，但目前没有“待投递”状态、消息目标或投递结果，不能直接充当通知队列。

### 2.4 QA 完成事件

文件：`src/wechat_ops/qa/service.py`

#### 成功完成：`_persist_success`

在同一事务中：

1. 锁 `Job` 并校验租约。
2. 锁 `QualityReport`。
3. 写入 `Claim`、`ClaimEvidence`、`QualityFinding`。
4. 设置 `QualityReport.status` 为 `passed`、`conditional` 或 `blocked`。
5. 设置 `Job.status = SUCCEEDED`。
6. 写入 `JobEvent(event_type="succeeded", details={report_id, qa_status, claim_count, finding_count})`。

当前**没有**通知事件写入，也没有把 `ArticleVersion.audit_status` 设置为 `pending_review`。

#### 执行失败：`_finish_failure`

在同一事务中：

1. 锁 `Job` 并校验租约。
2. 将 `QualityReport.status` 设为 `FAILED`。
3. 根据错误是否可重试、尝试次数决定 `FAILED_RETRYABLE` 或 `FAILED_TERMINAL`。
4. 写 `JobEvent(event_type="qa_failed", details={report_id, retryable, error_type})`。

当前没有通知事件写入。

### 2.5 Review 提交事件

文件：`src/wechat_ops/review/service.py`

`ReviewService.submit_review` 在同一事务中：

1. 锁 `Article`。
2. 锁当前 `ArticleVersion`。
3. 验证 QA 最新报告和 Review 绑定。
4. 写入 `Review`。
5. `_apply_audit_status` 先设 `pending_review`，随后设置 `approved` / `returned` / `rejected`。
6. 写入 `AuditEvent(action="review.<decision>")`。
7. 提交。

重复的相同审核请求在 `existing_review` 分支直接返回 `created=False`，不会再次写 Review 或 AuditEvent。这一幂等出口适合作为通知事件幂等设计依据。

### 2.6 文章版本状态变更与缺口

文件：`src/wechat_ops/models/article.py`

`ArticleVersion` 状态字段：

```text
production_status:
  pending | running | generated | failed | needs_attention | terminated

audit_status:
  not_submitted | pending_review | approved | returned | rejected

publication_status:
  not_entered | scheduled | publishing | manual_handoff_pending
  | manual_confirmation_pending | published | failed | unknown
```

数据库触发器：

- `alembic/versions/1fa5523d3f2e_stage_a_data_model.py`
  - `validate_article_version_status_transition()`
  - `trg_article_versions_initial_status`
  - `trg_article_versions_status_transition`
- `alembic/versions/103e7c499831_enforce_cross_article_and_publish_gate.py`
  - 扩展发布状态门禁
- `alembic/versions/d7c1e4a9b2f3_enforce_publication_eligibility.py`
  - `enforce_article_version_publication_eligibility()`
  - `trg_article_versions_zz_publication_eligibility`

关键缺口：

1. `ArticleGenerationService._persist_generated_version` 创建版本时设置：
   ```text
   production_status=generated
   audit_status=not_submitted
   publication_status=not_entered
   ```
2. `RevisionService.create_revision` 同样创建 `audit_status=not_submitted` 的新版本。
3. `ArticleQAService._persist_success` 即使得到 `passed` 或 `conditional`，也不把 `ArticleVersion.audit_status` 从 `not_submitted` 改成 `pending_review`。
4. `ReviewService.submit_review` 只是为了通过数据库状态转换约束，在同一个事务里先设为 `pending_review`，紧接着设为最终审核状态；提交后不会留下 `pending_review`。

因此，“QA 通过后文章已进入待人工审核”当前不是一个持久化状态。T08 若要发送 `article.review_pending`，Task 2/3 必须先解决：

- 是否应在 QA 最终报告为 `passed`/`conditional` 时，将当前版本 `audit_status` 原子更新为 `pending_review`；
- 该状态必须与最新报告、snapshot_hash、当前版本一致；
- QA 后续出现新 FAILED/BLOCKED 报告时，是否撤销该待审核状态或阻止审核；
- 该修改属于补齐 T07 状态流，不能仅由通知前端推断。

现有数据库还会通过以下触发器保护审核语义：

- `alembic/versions/9d8c7b6a5f4e_bind_reviews_to_qa_reports.py`
  - `validate_review_binding()`
  - `validate_article_version_audit_review_binding()`
- `alembic/versions/4b7e1d2c9a6f_protect_reviewed_quality_records.py`
  - `protect_reviewed_quality_report()`
  - `protect_reviewed_quality_finding()`

Review 创建后不能通过普通 UPDATE 修改决定和绑定；被 Review 引用的 QualityReport/Finding 也不能再变更。因此通知事件必须在 QA/Review 的原始业务事务中捕获不可变摘要，不能依赖事后回查一个可能已被冻结或继续变化的状态来“补发”。

### 2.7 没有 Outbox

现有表：

- `job_events`：任务状态审计日志，必须有 `job_id`。
- `audit_events`：人工操作审计日志，通用 `entity_type/entity_id`。
- `notification_deliveries`：孤立的占位投放表，无事件和调用方。

没有以下能力：

- 业务事务写入“待发送事件”；
- 独立投递状态与重试；
- 事件 ID 与业务来源唯一绑定；
- 多目标扇出；
- 通知 Worker 扫描；
- HTTP 发送失败恢复。

## 三、现有配置与外部服务

### 3.1 Settings

文件：`src/wechat_ops/config.py`

配置体系：

- `Settings(BaseSettings)`
- `env_file=".env"`
- `case_sensitive=False`
- `extra="ignore"`
- 敏感字段使用 `SecretStr`
- `get_settings()` 使用 `@lru_cache`
- `reject_insecure_production_credentials()` 在生产环境拒绝开发默认凭据和后端实现

当前没有：

- Feishu Webhook URL
- Feishu 开关
- 通知目标标识
- 通知 HTTP 超时
- 通知 Worker 轮询、租约或重试配置

生产校验必须继续失败关闭：

- 启用飞书通知但未配置 Webhook → 拒绝启动通知 Worker；
- Webhook 不得写入日志、数据库事件、Job payload 或错误信息；
- `SecretStr.get_secret_value()` 只在构造 HTTP 请求时调用。

### 3.2 Docker Compose

文件：`docker-compose.yml`

当前共享环境锚点：

```text
x-api-environment
```

使用该锚点的服务：

- `api`
- `qa-worker`

当前没有：

- `notification-worker` 服务；
- `FEISHU_*` 环境变量；
- 通知 Worker 的 `stop_grace_period`。

后续不应把 Webhook URL 放入 API 和 QA Worker 也共享的 `x-api-environment`。建议只为通知 Worker 注入 Webhook Secret；API/QA Worker 只写 Outbox，不需要读取 Webhook。

### 3.3 HTTP Client 现状

文件：`src/wechat_ops/main.py`

`AppResources`：

- `http_client: httpx.AsyncClient`
- `_build_resources()` 创建 `httpx.AsyncClient()`
- `AppResources.close()` 关闭
- 当前只在 `MinioProbe` 中作为通用健康检查客户端使用

模型访问：

文件：`src/wechat_ops/model_providers/factory.py`

- `build_model_provider()` 为 OpenAI-compatible Provider 创建独立 `httpx.AsyncClient`
- `ModelProviderRuntime.close()` 关闭该 client

`OpenAICompatibleProvider._post` 已实现：

- 显式 timeout
- `httpx.TimeoutException`
- `httpx.RequestError`
- HTTP 错误分类
- `Retry-After` 解析

但它是模型接口专用实现，不能直接作为 Feishu 通知适配器。

当前没有：

- Feishu client/adapter
- Webhook 请求/响应模型
- Webhook 签名/密钥处理
- 通知卡片格式器
- 通用 Webhook 发送封装

`httpx` 已是项目依赖：

```text
httpx>=0.28,<1.0
```

纯飞书 Webhook 接入不需要新增依赖。

## 四、已有能力与缺失能力对照

| 能力 | 已有实现 | 是否可复用 | 缺口 |
|---|---|---|---|
| 数据库任务队列 | `Job`、`JobStatus`、`JobEvent` | 是 | 通知服务需使用独立 `job_type` 和幂等键 |
| `SKIP LOCKED` 领取 | 生成与 QA Service | 是 | 通知 Worker 复用同一 SQL 模式 |
| 租约、续租、fencing | `_LeaseRenewalGuard`、`heartbeat`、`_assert_lease` | 是 | 通知 Worker 需在提交结果前校验 token |
| 重试 | `next_run_at`、`max_attempts`、`FAILED_RETRYABLE` | 是 | 需定义 Feishu 可重试错误分类 |
| 任务事件 | `JobEvent` | 是 | 不作为业务 Outbox；只记录投递任务变化 |
| 审核审计 | `AuditEvent` | 是，做审计旁证 | 不能替代不可变通知事件和投递记录 |
| 业务事件触发 | QA/Review/Generation 事务点已存在 | 是 | 当前没有 Outbox 写入 |
| 通知事件表 | 无 | 否 | 必须新增不可变 `notification_events` |
| 通知目标 | 无 | 否 | 需增加目标标识，不存 Webhook Secret |
| 通知投递表 | `notification_deliveries` 占位 | 仅表名可复用 | 当前字段和约束不足，需迁移/重塑 |
| 幂等 | Jobs 有 `(job_type,idempotency_key)` | 是 | 业务事件仍需独立幂等键 |
| Feishu 配置 | 无 | 否 | Settings/Compose 增加，默认关闭、生产失败关闭 |
| HTTP 适配 | `httpx` 依赖和模型客户端 | 部分复用 | 新建 Feishu adapter，独立生命周期 |
| 通知 Worker | 无 | 否 | 复用 Jobs，不新建队列 |

## 五、推荐复用关系

推荐调用关系：

```text
现有业务 Service 的数据库事务
  ├─ 写业务事实
  │   ├─ QualityReport / Review / AuditEvent
  │   └─ ArticleVersion / Job / JobEvent
  ├─ NotificationOutboxService.record_event(session, ...)
  │   ├─ INSERT notification_events
  │   ├─ INSERT notification_deliveries（每个 target 一行）
  │   └─ INSERT jobs（job_type="notification_delivery"）
  └─ COMMIT

NotificationDeliveryWorker
  ├─ 从 jobs 领取 job_type="notification_delivery"
  ├─ 根据 payload.notification_delivery_id 读取 delivery/event
  ├─ FeishuWebhookAdapter.send(...)
  └─ 在同一事务中更新 jobs/job_events 和 delivery 结果
```

原则：

1. 业务事务只写数据库 Outbox/Job，不发 HTTP。
2. 飞书请求由独立通知 Worker 执行。
3. HTTP 超时、飞书拒绝、Worker 崩溃不会回滚已经提交的文章、QA 或审核事务。
4. Outbox 持久化与业务事实同事务；如果数据库本身无法写入 Outbox，业务事实也不应假装“已安排通知”。
5. `Jobs` 是通知投递执行、租约、尝试次数、重试入口的事实来源。
6. `JobEvent` 记录每次任务状态变化；`notification_events` 保持业务事件内容不可变。

## 六、统一通知事件契约

### 6.1 逻辑事件 DTO

建议定义独立的 `NotificationEventEnvelope`，不复用 `Job.payload` 作为完整业务事件：

```text
event_id: UUID
event_type: NotificationEventType
idempotency_key: str
article_id: UUID
article_version_id: UUID | null
snapshot_hash: str | null
source_entity_type: str
source_entity_id: UUID
occurred_at: datetime
target_keys: tuple[str, ...]
summary: NotificationSummary
```

字段说明：

| 字段 | 约束 |
|---|---|
| `event_id` | 数据库生成 UUID，永久稳定；通知消息中可显示该 ID 便于人工排查重复 |
| `event_type` | 稳定枚举，不允许调用方传任意字符串 |
| `idempotency_key` | 唯一约束；同一业务事实只能写入一次 |
| `article_id` | 非空；所有通知必须有文章归属 |
| `article_version_id` | 版本事件必须非空，并与 `article_id` 匹配；生成前失败为显式例外，见风险章节 |
| `snapshot_hash` | 版本事件必须非空且等于版本 snapshot_hash；只能为版本事件的受控副本 |
| `source_entity_type` / `source_entity_id` | 标识 QA Report、Review、Job 等来源，用于追溯 |
| `occurred_at` | 业务事实发生时间，使用 UTC |
| `target_keys` | 通知目标列表，如 `("feishu_default",)`；不是 Webhook URL |
| `summary` | 按事件类型校验的最小业务摘要 |

### 6.2 建议事件类型

首批事件类型：

```text
article.review_pending
review.approved
review.returned
review.rejected
qa.blocked
qa.failed
generation.failed_terminal
```

不把文章完整正文、完整来源、完整模型输出、审核人 Token、Webhook URL 放进事件摘要。

### 6.3 最小业务摘要

公共摘要：

```text
article_title
article_version_no
snapshot_hash
internal_link_path
```

按事件补充：

| 事件 | 允许的最小摘要 |
|---|---|
| `article.review_pending` | `quality_report_id`、`qa_status`、`warning_count`、最多 3 条 Finding 摘要（每条截断） |
| `review.approved` | `review_id`、`decision`、`reviewer`、`reviewed_at` |
| `review.returned` | `review_id`、`decision`、`reviewer`、`reason_excerpt`（截断并清洗） |
| `review.rejected` | `review_id`、`decision`、`reviewer`、`reason_excerpt` |
| `qa.blocked` | `quality_report_id`、`blocking_count`、`warning_count`、`summary` |
| `qa.failed` | `job_id`、`quality_report_id`、`error_code`、安全的 `error_summary`、`attempt_count` |
| `generation.failed_terminal` | `job_id`、`error_code`、安全的 `error_summary`、`attempt_count` |

禁止进入摘要或 Job payload：

- Webhook URL、Token、Authorization header；
- 完整 `markdown_body`、完整来源 `raw_text`；
- 完整 `ClaimEvidence` 或模型 prompt；
- 数据库连接串；
- 未清洗的第三方响应体和堆栈。

### 6.4 幂等键

建议事件幂等键由稳定来源 ID 构成：

```text
review:<decision>:<review_id>
qa.blocked:<quality_report_id>
qa.failed:<quality_report_id>
article.review_pending:<quality_report_id>
generation.failed_terminal:<job_id>:<attempt_count>
```

投递 Job 幂等键：

```text
notification:<event_id>:<target_key>
```

约束：

```text
notification_events.idempotency_key UNIQUE
notification_deliveries (event_id, target_key) UNIQUE
jobs (job_type, idempotency_key) UNIQUE
```

### 6.5 事务内事件写入点

| 业务点 | 事件 | 写入位置 | 幂等依据 |
|---|---|---|---|
| QA 最终状态为 `passed`/`conditional` | `article.review_pending` | `ArticleQAService._persist_success` 事务 | `quality_report_id` |
| QA 最终状态为 `blocked` | `qa.blocked` | `ArticleQAService._persist_success` 事务 | `quality_report_id` |
| QA 终止失败 | `qa.failed` | `ArticleQAService._finish_failure` 且 `FAILED_TERMINAL` | `quality_report_id` 或 `job_id` |
| Review 首次创建 | `review.approved`/`returned`/`rejected` | `ReviewService.submit_review` 的 Review/AuditEvent 事务 | `review_id` |
| 生成任务终止失败 | `generation.failed_terminal` | `ArticleGenerationService._schedule_failure` 且 `FAILED_TERMINAL` | `job_id` + `attempt_count` |

`ArticleQAService._finish_failure` 的可重试失败不直接发通知，避免一次任务多次抖动产生噪音；只在达到 `FAILED_TERMINAL` 时发。

`ReviewService.submit_review` 的重复审核幂等分支直接返回 `created=False`，不写新事件。

## 七、通知投递状态机

### 7.1 状态来源

推荐 `Jobs` 作为投递执行状态的唯一事实来源，不维护第二套调度状态：

| 业务状态 | Jobs 状态 | 含义 |
|---|---|---|
| `pending` | `queued` | 等待 Worker 领取 |
| `sending` | `running` | 已领取并持有租约，正在发送 |
| `sent` | `succeeded` | Feishu 返回成功且结果已持久化 |
| `retry_wait` | `failed_retryable` + `next_run_at` | 等待下次重试 |
| `failed` | `failed_terminal` | 不可重试或尝试次数耗尽 |
| `cancelled` | `cancelled` | 人工取消；首期可不提供操作入口 |

`notification_deliveries` 不再存一套独立的状态机。查询 API 通过 JOIN `jobs` 获得状态和 `attempt_count`。

### 7.2 状态转换

```text
pending
  └─ claim → sending

sending
  ├─ Feishu 成功 → sent
  ├─ 可重试失败且未耗尽 → retry_wait
  ├─ 不可重试错误或耗尽 → failed
  └─ 租约过期由恢复器处理 → pending

retry_wait
  └─ next_run_at 到期且被领取 → sending
```

状态转换规则：

- 只有 `claim_next` 能把 `queued`/`failed_retryable` 变为 `running`。
- 只有租约仍有效、worker ID 和 lease token 都匹配时，Worker 才能写终态。
- 租约过期后，旧 Worker 的提交必须被 fencing 拒绝。
- `succeeded` 后不得再重试或改回失败。
- `failed_terminal` 后默认不再自动重试；人工重试需产生明确审计操作。

### 7.3 重试分类

建议：

- 可重试：
  - 连接失败、DNS/网络错误；
  - HTTP 408、425、429；
  - HTTP 5xx；
  - Feishu 响应中明确为频率限制/暂时不可用的业务码。
- 不可重试：
  - HTTP 400/401/403/404；
  - Webhook 配置缺失、非法 URL；
  - 消息模板构造错误；
  - Feishu 明确返回参数或签名错误。

重试使用 `Jobs.next_run_at`，优先尊重 `Retry-After`，否则指数退避并设置上限；每轮最多发送一次。

### 7.4 租约、超时和进程中断

- 通知 Worker 复用 `FOR UPDATE SKIP LOCKED` 领取方式。
- 每次发送前检查租约；HTTP 请求耗时大时使用自动续租。
- lease 时长必须大于一次 HTTP 超时和收尾提交时间的总和，续租间隔小于 lease/2。
- Worker 进程中断后，租约过期由恢复器将任务重新入队或置终态。
- 旧 Worker 恢复后，提交前必须再次比较 `worker_id`、`lease_token` 和当前时间。
- `notification_deliveries` 与 `Jobs`/`JobEvent` 的成功/失败结果在同一事务中更新。

### 7.5 exactly-once 边界

飞书 Webhook 普通 HTTP 请求不保证“服务端已接收但确认响应丢失”时的 exactly-once。

因此系统可以提供：

- 数据库内同一业务事件只有一个 `notification_events`；
- 同一 `(event, target)` 只有一个投递 Job；
- 同一时刻只有一个 Worker 有权提交；
- 进程在发送前崩溃不会重复。

但不能承诺外部绝对只收到一次：

- 如果 Feishu 已接受消息，随后响应丢失或进程在提交成功前崩溃，重试可能再次发送；
- 若飞书 Webhook 不支持幂等键，这是协议限制，不是重试代码能彻底消除的。

缓解方式：

- 消息中包含稳定 `event_id`；
- 日志记录 `event_id`、`delivery_id`、`job_id`、`attempt_count`；
- 默认不因超时无限重试；
- 人工排查界面后续可按 `event_id` 定位。

## 八、数据库需要新增或调整的内容

### 8.1 新增 `notification_events`

建议字段：

| 字段 | 类型 | 约束 |
|---|---|---|
| `id` | UUID | PK，对应 `event_id` |
| `event_type` | String/Enum | 非空 |
| `idempotency_key` | String(255) | 非空、UNIQUE |
| `article_id` | UUID | 非空、FK `articles.id`、RESTRICT |
| `article_version_id` | UUID | 版本事件非空；生成前失败例外需单独约束 |
| `snapshot_hash` | String(64) | 版本事件非空、格式校验、与版本一致 |
| `source_entity_type` | String(64) | 非空 |
| `source_entity_id` | UUID | 非空 |
| `occurred_at` | timestamptz | 非空 |
| `payload_version` | Integer | 非空，初始 1 |
| `payload` | JSONB | 非空，只存最小摘要 |
| `created_at` | timestamptz | 数据库默认 now |

约束/触发器：

- `idempotency_key UNIQUE`；
- 复合 FK 确保 `(article_id, article_version_id)` 属于同一篇文章；
- 版本事件要求 `article_version_id` 和 `snapshot_hash` 非空；
- 触发器验证 snapshot_hash 与版本一致；
- 事件表禁止 UPDATE/DELETE。

### 8.2 调整 `notification_deliveries`

推荐将现有表改造成“事件—目标”的投递绑定与结果记录，不再承担任务调度：

保留或增加：

| 字段 | 说明 |
|---|---|
| `event_id` | FK `notification_events.id`、RESTRICT |
| `channel` | 首期为 `feishu_webhook` |
| `target_key` | 非敏感逻辑目标，例如 `feishu_default` |
| `job_id` | FK `jobs.id`，UNIQUE，任务执行入口 |
| `provider_message_id` | 飞书返回的消息标识 |
| `http_status` | 最后一次 HTTP 状态码 |
| `response_code` | 脱敏后的飞书业务码/分类 |
| `last_error` | 脱敏、截断错误摘要 |
| `sent_at` | 成功时间 |

不应继续维护：

- 独立的 `status`；
- 独立的 `attempt_count`；
- 租约字段；
- `next_run_at`；
- `max_attempts`。

这些全部由 `Jobs` 提供，避免两个状态源。

现有列的处理：

- `event_type`、`article_version_id`、`snapshot_hash` 属于事件层，不应在两表重复保存；
- 当前表无运行时写入者，开发库为 0 行，但迁移仍必须兼容可能存在的外部环境历史行；
- 建议把无法推断 `event_id`/`target_key`/`job_id` 的旧行标记为 `legacy_unbound=true` 并保留，不伪造通知事件；新格式行通过 CHECK 强制三个关联非空；
- 旧 `status`/`attempt_count` 可作为 legacy 列保留或迁移到归档表，新代码不得把其作为执行状态。

### 8.3 不新增任务队列表

无需新增 `notification_jobs`：

- 直接使用 `jobs.job_type = "notification_delivery"`；
- `jobs.idempotency_key = "notification:<event_id>:<target_key>"`；
- `jobs.article_id` / `article_version_id` 建立查询关联；
- `jobs.payload` 只保存 `notification_delivery_id`，不保存 Webhook 或敏感正文；
- `JobEvent` 记录 `claimed`、`succeeded`、`retry_scheduled`、`failed`、`lease_expired`。

### 8.4 目标配置与密钥

事件和投递只保存逻辑 `target_key`。Webhook URL 属于 Secret：

- 不落数据库；
- 不写 Job payload；
- 不写 `JobEvent.details`；
- 不写日志；
- 不出现在异常文本和飞书响应错误中。

建议后续 Settings 增加：

```text
feishu_notifications_enabled: bool = False
feishu_webhook_url: SecretStr | None = None
feishu_target_key: str = "feishu_default"
notification_worker_id: str | None = None
notification_worker_poll_seconds: float = 1.0
notification_http_timeout_seconds: float = 10.0
notification_lease_seconds: float = 60.0
notification_retry_base_seconds: float = 10.0
```

生产环境如果 `feishu_notifications_enabled=true` 而 Webhook 未配置或非法，应启动失败。`FEISHU_WEBHOOK_URL` 只配置给通知 Worker，不放入 API/QA Worker 共享环境。

## 九、后续 T08 Task 2–5 建议实施顺序

### Task 2：通知事件与投递数据模型、迁移、数据库约束

范围：

- 新增 `notification_events`；
- 重塑 `notification_deliveries` 并通过 `job_id` 关联 `jobs`；
- 唯一约束、复合归属约束、不可变事件触发器；
- `legacy_unbound` 兼容历史投递行；
- 完整 downgrade 与真实 PostgreSQL Schema 测试。

不实现 HTTP 和 Feishu。

### Task 3：事务性事件生产者与业务状态缺口修复

范围：

- 在 QA、Review、Generation 的现有事务中写入 `notification_events` 和投递 Job；
- 保证 Review 幂等返回不重复创建事件；
- QA 只在 `passed`/`conditional`/`blocked` 或终止失败时创建事件；
- 解决 QA 通过后 `ArticleVersion.audit_status` 是否原子进入 `pending_review`；
- 解决生成前失败的版本关联例外；
- 用事务回滚测试验证“业务事实与 Outbox 同成同败”。

### Task 4：Feishu Webhook 适配器与通知 Worker

范围：

- `FeishuWebhookAdapter`、最小消息摘要模板；
- 独立 `httpx.AsyncClient` 生命周期；
- 通知 Worker 领取 `job_type="notification_delivery"`；
- 租约续租、fencing、超时、重试分类、`Retry-After`；
- SIGINT/SIGTERM 排空当前投递；
- Settings、Compose `notification-worker`、生产失败关闭、凭据脱敏。

### Task 5：端到端、故障恢复与安全验收

范围：

- API/业务事务 → Outbox → Job → Worker → 假飞书服务完整链路；
- 投递失败不影响业务事务；
- 超时、429/5xx、非重试 4xx、租约过期、Worker 崩溃/重启；
- 重复事件、重复 Worker、成功响应丢失重试；
- 日志/数据库/Job 中无 Webhook Secret；
- 旧 `notification_deliveries` 迁移兼容和 downgrade/upgrade；
- Docker Compose 实际运行与健康检查。

## 十、关键异常、幂等和并发风险

1. **当前表可被直接 UPDATE**：`trg_notification_deliveries_append_only` 只阻止 DELETE，未保护身份字段。拆分不可变事件与可更新投递结果后，必须重新定义触发器。
2. **重复投递 Job**：依靠 `jobs(job_type,idempotency_key)` 唯一约束，不靠 Worker 查重。
3. **同一事件多目标**：用 `(event_id,target_key)` 唯一约束，每目标一个 Job。
4. **Review 重复请求**：`ReviewService.submit_review` 的现有幂等分支不产生新 Review，也不得产生新通知事件。
5. **QA 重试抖动**：可重试中间失败不通知；只在终止失败、blocked 或待审核状态通知。
6. **旧报告事件**：幂等键和事件均绑定 `quality_report_id`、`article_version_id`、`snapshot_hash`，避免旧 PASSED 报告触发新版本事件。
7. **版本状态缺口**：QA 成功后无 `pending_review` 持久化状态，必须先在 Task 2/3 明确状态归属，否则事件名称与实际状态不一致。
8. **无版本生成失败**：`ArticleGenerationService._schedule_failure` 将 `job.article_version_id = None`。严格版本关联需求与“生成失败也通知”存在不可同时满足的冲突，必须由需求方确认例外。
9. **双状态源风险**：不要在 `notification_deliveries` 和 `jobs` 同时独立维护状态/attempt/lease；应只以 Jobs 为执行状态源。
10. **外部 exactly-once 限制**：响应丢失时可能重发；必须明确 at-least-once 语义并用稳定 `event_id` 排查/去重。
11. **租约与慢请求**：HTTP 超时不能大于剩余租约；需要在请求期间续租，否则另一个 Worker 可能重新领取。
12. **旧 Worker 提交**：最终更新前必须校验 `status=RUNNING`、`locked_by`、`lease_token`、`lease_expires_at`。
13. **Webhook Secret 泄漏**：`httpx` 日志、异常 `str(exc)`、URL query、响应体都可能包含密钥；日志只能记录 `target_key`、`delivery_id`、`event_id`。
14. **SSRF/任意 URL**：Webhook 地址必须来自受信配置，不接受事件 payload 提供 URL；生产可限制为 HTTPS + Feishu 域名。
15. **通知内容泄漏**：最小摘要只包含标题、版本号、状态、截断理由/错误码；禁止完整文章、来源原文、证据全文和模型 prompt。
16. **Outbox 与业务一致性**：可靠通知要求 Outbox 与业务事实同事务。这里所谓“通知失败不影响业务”应定义为飞书 HTTP/Worker 失败不影响业务；数据库写入 Outbox 失败属于同一数据库事务失败，不能用 after-commit 发送来换取表面解耦而丢失事件。
17. **直接 SQL 状态变更**：T07 已证明状态可能由数据库门禁直接变更；T08 若只靠 Service 发通知，应明确直接 SQL 不自动触发业务通知，或通过数据库触发器生成 Outbox，但不能两套机制同时无条件写。

## 十一、Task 2 开工前必须确认的三项决策

1. **待审核状态**：QA 报告为 `passed`/`conditional` 时，是否在同一事务把当前 `ArticleVersion.audit_status` 改为 `pending_review`？若不改，`article.review_pending` 事件没有对应的持久化业务状态。
2. **生成前失败**：生成任务在尚未创建 `ArticleVersion` 时终止失败，是否允许该事件 `article_version_id=null`？推荐允许该唯一运维例外，不伪造版本；若不允许，则该类失败无法满足“同时关联文章和版本”。
3. **旧投递表迁移**：确认外部环境是否存在非零 `notification_deliveries` 行；Task 2 默认采用 `legacy_unbound` 保留旧行，不删除、不伪造事件/目标，新格式记录强制关联事件和 Job。
