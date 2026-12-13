# 嘉宾授权书：模型、上传、撤销与过期扫描（S6-POD-005）

会员空间平台「创始人播客栏目」的嘉宾授权书能力：一份授权书对应声音、肖像、节目三项使用范围，
四个使用渠道（小程序 / 播客平台 / 公众号 / 视频号），有生效与到期日期（到期日留空表示长期）。
本仓库交付表结构、增删改查 / 撤销 / 10 分钟签名下载链接接口、每日过期扫描任务、空白授权书模板、
接口测试与运行说明。全部数据为虚构示例，不含客户名称。

## 1. 交付范围

| 交付物 | 位置 |
| --- | --- |
| `guest_authorizations` 模型（含 8 条库层 CHECK、4 个索引 + 1 个部分索引） | `app/db/models.py` |
| 关联节目桩表 `podcast_episode`（按字段契约建桩，真实表由节目工单接管） | `app/db/models.py` |
| 扫描留痕表 `authorization_expiry_run`（通知工单按 run_id 取受影响节目） | `app/db/models.py` |
| Alembic 迁移（可回滚，`alembic check` 零漂移） | `migrations/versions/0001_guest_authorizations.py` |
| 建档 / 列表 / 详情 / 编辑签署 / 撤销 / 软删除接口 | `app/api/authorizations.py` |
| 请求与响应模型（越界数据在模型层变 422） | `app/api/schemas.py` |
| 状态机、机构隔离、乐观锁、撤销校验 | `app/services/authorizations.py` |
| S3 SigV4 预签名下载链接（10 分钟、前缀校验、不联网） | `app/services/storage.py` |
| 过期扫描（分批加锁、幂等、受影响节目 ID 报告） | `app/services/expiry.py` |
| 每日任务 CLI | `app/jobs/expire_authorizations.py` |
| S2-IAM 验签桩（HS256，角色声明） | `app/services/iam.py` |
| 空白授权书模板（声音 / 肖像 / 节目 / 渠道 / 期限 5 栏位） | `docs/guest-authorization-template.md` |
| pytest 86 条（真实 PostgreSQL 16.9） | `tests/` |
| 端到端演示脚本（真 HTTP + 真库） | `scripts/demo_authorization_flow.py` |
| 测试 / 迁移 / 演示 / 版本证据 | `evidence/` |

## 2. 环境变量

配置只从进程环境读取，不读 `.env`、不读配置文件；必填项缺失时启动即失败（异常信息只出现变量名）。
`env.example` 是占位清单。

| 变量 | 必填 | 说明 |
| --- | --- | --- |
| `DATABASE_URL` | 是 | `postgresql+psycopg://用户@主机:端口/库名`；默认值只指向本地开发实例 |
| `IAM_MODE` | 否 | `token`（默认，生产必须）或 `header`（仅受信内网/本地联调） |
| `IAM_HS256_SECRET` | `token` 必填 | IAM 工单分配的验签密钥 |
| `IAM_ISSUER` | 否 | 校验 token 的 `iss`；不填则不校验 |
| `IAM_LEEWAY_SECONDS` | 否 | 时钟偏移容忍，默认 30 |
| `STORAGE_BUCKET` | 是 | 授权书扫描件所在桶 |
| `STORAGE_ENDPOINT` | 是 | S3 兼容端点（OSS/OBS/MinIO 均可），path-style |
| `STORAGE_REGION` | 否 | 签名区域，默认 `cn-hangzhou` |
| `STORAGE_ACCESS_KEY_ID` / `STORAGE_ACCESS_KEY_SECRET` | 是 | 只用于本地签名，不会出现在下载 URL 里 |
| `STORAGE_AUTH_PREFIX` | 否 | 授权书对象键前缀，默认 `podcast/authorizations/` |
| `FILE_URL_TTL_SECONDS` | 否 | 固定 600 秒（10 分钟），填其他值启动失败 |
| `APP_TIMEZONE` | 否 | 判定"今天"的时区，默认 `Asia/Shanghai` |
| `EXPIRY_SCAN_BATCH` | 否 | 单批加锁行数，默认 200 |

密钥建议放云 KMS / K8s Secret，不要写进镜像、CI 变量日志或提交到仓库。

## 3. 运行

```bash
python -m pip install -r requirements.txt

export DATABASE_URL="postgresql+psycopg://postgres@127.0.0.1:5418/clawhunt2569"
export IAM_MODE=token IAM_HS256_SECRET=<IAM 分配的密钥>
export STORAGE_BUCKET=<桶名> STORAGE_ENDPOINT=https://<S3 兼容端点>
export STORAGE_ACCESS_KEY_ID=<AK> STORAGE_ACCESS_KEY_SECRET=<SK>
export APP_TIMEZONE=Asia/Shanghai

python -m alembic upgrade head                     # 建三张表（可 downgrade base 回滚）
uvicorn app.main:create_app --factory --port 8000  # 接口
python -m app.jobs.expire_authorizations --dry-run # 每日任务预演
python -m app.jobs.expire_authorizations           # 真正置为 expired 并输出报告
```

`app.main` 用工厂函数（`--factory`）：配置在启动时装配，缺变量直接失败，不用模块级单例。

列表查询示例：

```bash
curl -s "http://127.0.0.1:8000/api/admin/podcast/authorizations?status=signed&page_size=20" \
  -H "Authorization: Bearer <IAM 登录态>"
```

## 4. 测试

```bash
python -m pytest
```

- 连真实 PostgreSQL 16（默认 `postgresql+psycopg://postgres@127.0.0.1:5418/clawhunt2569_test`，
  可 `TEST_DATABASE_URL` 覆盖），测试库不存在自动创建，建表走 Alembic 迁移（与生产同一条路径）；
- 出网为零：登录态用本地 HS256 签发，对象存储只做本地签名，不访问真实桶；
- 本机实测 **86 passed**（`evidence/tests.txt`），覆盖三条验收点、状态机、机构隔离、库层约束、
  签名正确性与过期扫描的幂等 / 分批 / 机构隔离 / 跨机构节目不误报 / 多实例并发抢锁
  （`test_concurrent_scan_skips_locked_rows` 用两个会话真实验证 `FOR UPDATE SKIP LOCKED`：
  被别的实例锁住的行跳过、不重复计数），以及错误响应契约（`tests/test_error_envelope.py`）；
- 循环验证：`python scripts/verify_loop.py --cases 20 --seed 20261212` 随机生成数据集，标准答案由脚本内
  纯 Python 独立口径复算（不调用扫描实现），本机 **20/20 一致**（`evidence/verify-loop.txt`）；
  换 `--seed` / `--cases` 即任意输入，同一 seed 在任何机器上标准答案相同、可手工复算；
- 迁移演练一条命令复现：`python scripts/rehearse_migration.py`（自建/自删演练库 `clawhunt2569_mig`：
  只从 `DATABASE_URL` 借用主机/端口/账号，**库名固定为演练库**，所以 `export DATABASE_URL=<业务库>`
  之后再跑也不会碰业务库；要换库用 `--database-url`；alembic 各步真实执行并保留输出与退出码），
  见 `evidence/migration.txt`（全新库 upgrade → `alembic check` 零漂移 → 对象清单 → downgrade → 再 upgrade）；
- 端到端演示见 `evidence/demo-run.txt`（真 uvicorn + 真库，含 403、撤销、过期扫描报告与软删除）。

只跑与验收点相关的用例：

```bash
python -m pytest tests/test_expiry_scan.py tests/test_file_url.py tests/test_template.py
```

复跑命令 → 证据文件 → 验收条目一一映射：

| 命令 | 证据文件 | 对应验收条目 |
| --- | --- | --- |
| `python -m pytest` | `evidence/tests.txt`（86 passed） | 验收 1/2/3 与全部边界用例 |
| `python scripts/verify_loop.py --cases 20 --seed 20261212` | `evidence/verify-loop.txt`（20/20 一致） | 任意输入 + 标准答案可复算（过期集合 / 节目列表 / 分组） |
| `python scripts/rehearse_migration.py` | `evidence/migration.txt` | 建表、模型与库零漂移、可回滚、可再次升级 |
| `python scripts/demo_authorization_flow.py` | `evidence/demo-run.txt` | 真 HTTP 签署、600 秒链接、403、扫描报告命中节目 ID、软删除 |

桩表替换点（上线时只需换这一处）：`app/db/models.py::PodcastEpisode` 的表名与字段映射，
`app/services/expiry.py` 里对 `guest_authorization_id` / `status` / `deleted_at` / `org_id` 的查询保持不变；
节目工单接管真实表后，把 `__tablename__` 指向真实表（或用视图 `podcast_episode` 映射）即可，
验收用例无需改动（`tests/test_expiry_scan.py` 只依赖字段契约）。

## 5. 数据模型 `guest_authorizations`

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `id`、`org_id`、`site_id` | uuid | 主键与机构/空间；所有查询强制带 `org_id` |
| `created_at`、`created_by`、`updated_at`、`deleted_at` | timestamptz / uuid | 公共列；`deleted_at` 为软删除 |
| `guest_display_name` | varchar(80) | 嘉宾展示名（虚构示例，不存真实身份信息） |
| `member_company_id` | uuid，可空 | 所属会员企业 |
| `scope_voice`、`scope_portrait`、`scope_program` | boolean | 声音 / 肖像 / 节目三项使用范围 |
| `usage_channels` | text[] | 仅允许 `mini_program`、`podcast_platforms`、`official_account`、`video_channel` |
| `valid_from`、`valid_until` | date / date 可空 | 期限；`valid_until` 为空表示长期，不参与过期扫描 |
| `signed_at` | timestamptz 可空 | 实际签署时间，必须带时区 |
| `file_asset_key` | varchar(512) | 扫描件对象键，必须位于 `STORAGE_AUTH_PREFIX` 之下 |
| `status` | varchar(16) | `draft` / `signed` / `revoked` / `expired` |
| `revoked_reason`、`revoked_at`、`revoked_by` | varchar(500) / timestamptz / uuid | 撤销痕迹 |
| `expired_at` | timestamptz | 过期扫描写入的时间 |

库层约束（不只靠接口校验）：

- `ck_guest_auth_scope_any`：三项使用范围至少一项为真；
- `ck_guest_auth_status`：`status` 只能取 `draft` / `signed` / `revoked` / `expired` 四个值；
- `ck_guest_auth_channels_nonempty` / `ck_guest_auth_channels_allowed`：渠道非空且只能取四个枚举值；
- `ck_guest_auth_valid_range`：`valid_until IS NULL OR valid_until >= valid_from`；
- `ck_guest_auth_signed_complete`：`signed` 必须同时有 `signed_at` 与 `file_asset_key`；
- `ck_guest_auth_revoked_complete`：`revoked` 必须同时有 `revoked_reason` 与 `revoked_at`；
- `ck_guest_auth_expired_complete`：`expired` 必须有 `expired_at`（只有扫描任务会写）。

索引：`(org_id, status, valid_until)`、`(org_id, created_at)`、`(org_id, guest_display_name)`、
`(org_id, member_company_id)`，以及仅覆盖待扫描行的部分索引
`ix_guest_auth_due(valid_until) WHERE status='signed' AND valid_until IS NOT NULL AND deleted_at IS NULL`。

## 6. 状态机

```
draft --签署(PATCH status=signed，需 signed_at + file_asset_key)--> signed
draft --撤销--> revoked
signed --撤销--> revoked
signed --每日扫描(valid_until < 今天)--> expired
revoked / expired 为终态
```

- `expired` 只能由扫描任务写入，接口传 `status=expired` 会被 422 拒绝，避免把"过期"当成编辑动作；
- 只有 `draft` 可编辑；已签署再 PATCH 返回 409 `not_editable`，正确动作是撤销后重签；
- 撤销需 5 字以上原因，重复撤销返回 409 `invalid_transition`；
- 软删除仅 `podcast_admin`，且该授权书仍关联已发布节目时返回 409 `has_published_episodes`。

## 7. 接口

前缀 `/api/admin/podcast/authorizations`；`podcast_editor` 与 `podcast_admin` 可调用，
其他角色一律 403（先鉴角色再查资源，不泄漏 id 是否存在），无登录态 401。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/` | 建档，201；可带 `status=signed` 直接落已签件 |
| GET | `/` | 列表：`status`、`member_company_id`、`guest_name`（ILIKE，通配符已转义）、`scope_*`、`expiring_before/after`、`order`、`page`、`page_size` |
| GET | `/{id}` | 详情 |
| PATCH | `/{id}` | 编辑草稿 / 签署；可带 `expected_updated_at` 做乐观锁（不一致 409 `stale_write`） |
| POST | `/{id}/revoke` | 撤销，body `{"revoked_reason": "..."}` |
| GET | `/{id}/file-url` | 10 分钟签名下载链接 |
| DELETE | `/{id}` | 软删除（仅 `podcast_admin`） |
| POST | `/expire-scan` | 手工触发本机构扫描（仅 `podcast_admin`，支持 `dry_run`） |

错误响应：**所有**错误（领域错误、登录态/角色、参数校验、未知路由）顶层都带 `code` 与 `message`，
前端按同一个契约分支即可；参数校验失败额外给 `errors`（字段级 `loc` / `msg` 列表），
同时保留 FastAPI 原生的 `detail` 字段，兼容按 `detail` 解析的调用方（`tests/test_error_envelope.py` 覆盖 401/403/422/404）。

## 8. 扫描件下载链接

- 本地按 S3 SigV4 计算预签名 GET 地址，不引入第三方 SDK、不联网、不把密钥写进 URL；
- 有效期按需求写死 600 秒（10 分钟）：`FILE_URL_TTL_SECONDS` 填其他值、或调用方传入 601 秒，都直接报错
  （`test_ttl_is_fixed_at_ten_minutes` 覆盖 300 / 599 / 601 / 900 四个反例）；
- 对象键必须是 `STORAGE_AUTH_PREFIX` 下的相对键，`..`、`//`、绝对路径、`?`、`#` 一律拒绝（422 `invalid_asset_key`）；
- `revoked` 状态返回 409 `revoked`，无扫描件返回 409 `file_missing`；
- 过期件（`expired`）仍可下载，保留举证能力；
- 降级路径：`STORAGE_ACCESS_KEY_ID`/`SECRET` 未下发时进程启动即失败（不会静默返回未签名链接）；
  桶不可达时下载链接本身仍能生成，由对象存储返回错误，本服务不缓存、不落盘。

## 9. 每日过期扫描

```cron
CRON_TZ=Asia/Shanghai
10 1 * * * cd /srv/podcast-authz && /srv/podcast-authz/.venv/bin/python -m app.jobs.expire_authorizations >> /var/log/podcast-authz.log 2>&1
```

K8s 用 CronJob（`schedule: "10 1 * * *"`、`timeZone: Asia/Shanghai`）调同一条命令。

任务语义：

- 判定日按 `APP_TIMEZONE` 取"今天"，`valid_until < 今天` 即过期；**`valid_until` 等于今天仍视为有效**，
  次日 0 点后才会被置为 expired（`test_valid_until_today_is_still_valid` 覆盖边界）；长期授权（`valid_until` 为空）不动；
- 关联规范：授权侧 `guest_authorizations.id` ↔ 节目侧 `podcast_episode.guest_authorization_id`
  （可空外键，`ON DELETE SET NULL`）；"已发布" = `status = 'published'` 且 `deleted_at IS NULL` 且 `org_id` 同机构；
  一条授权命中多个节目时按节目 id 升序去重，报告同时给出按授权书分组的 `affected`；
- 只扫 `signed` 且未软删除的行，分批 `FOR UPDATE SKIP LOCKED`，多实例并行不会重复计数；
- 状态更新与"受影响节目"查询在同一事务内完成，随后落一行 `authorization_expiry_run`；
- 报告 JSON（stdout）字段：`run_id`、`org_id`、`scan_date`、`dry_run`、`expired_count`、
  `expired_authorization_ids`、`affected_published_episode_ids`（通知工单直接消费）、`affected`（按授权书分组）、`scanned_at`；
- 可重入：第二次跑同一批数据 `expired_count = 0`；`--dry-run` 只统计不写状态；
- `--today` 支持补跑历史日期，`--org-id` 支持单机构扫描。

示例（本机真实输出，节选）：

```json
{
  "scan_date": "2026-12-05",
  "expired_count": 1,
  "expired_authorization_ids": ["bb0a86cb-84a9-4b65-a455-c59b93ec7530"],
  "affected_published_episode_ids": ["fb7c5680-f6fe-478c-bd6a-52c7895a2ffd"]
}
```

## 10. 授权书模板

`docs/guest-authorization-template.md` 是空白模板，含 5 个必填栏位：**声音使用范围、肖像使用范围、
节目使用范围、使用渠道、授权期限**，并写明撤销方式、到期后处理与"未勾选视为不授权"。
模板不含任何真实姓名、手机号、邮箱或企业名（`tests/test_template.py` 有断言）。

## 11. 生产可行性

- **多实例与并发**：扫描任务按批 `FOR UPDATE SKIP LOCKED` 抢锁，被别的实例锁住的行跳过，多副本同时跑
  不会重复置位（`test_concurrent_scan_skips_locked_rows` 双会话实测）；撤销在 `SELECT ... FOR UPDATE`
  锁内校验状态，并发撤销只有一人成功、后到者 409；编辑默认后写覆盖，带 `expected_updated_at` 时
  后写者得到 409 `stale_write`（`test_patch_optimistic_lock`）；
- **幂等**：扫描以状态机为幂等键（`signed → expired` 只发生一次），重复执行 `expired_count=0`；
  签署与撤销都有明确终态，重复调用返回 409 而不是写入第二条痕迹；
- **超时与失败**：数据库连接 `pool_pre_ping`，任务异常以退出码 1 + stderr 报错（cron 可告警），
  事务失败整体回滚，不会出现"状态改了但报告没落"的半成品；对象存储签名纯本地计算，无网络超时；
- **真实数据来源**：授权书行由本单接口写入；节目 ID 来自依赖方 `podcast_episode`（先桩，后换真实表，
  查询字段契约不变）；对象键来自上传流程（上传接口属对象存储工单，本单只读键）；
- **安全**：机构隔离在每条 SQL 上强制；角色闸门先于资源查询；密钥只从环境变量读取；
  `file_asset_key` 前缀校验防止桶内越权读取；下载链接 10 分钟自动失效。

## 12. 对接点与不做范围

对接（本单主要作为被调方）：

- S2-IAM：`app/services/iam.py` 按 `sub / org_id / site_id / roles / iss / exp` 契约验签，
  真实 IAM 接入时替换为本平台中间件即可；角色名固定 `podcast_editor`、`podcast_admin`；
- 节目工单：读取 `podcast_episode.guest_authorization_id` + `status='published'` 判断受影响节目；
  撤销授权时也用它阻断"仍关联已发布节目"的软删除；
- 通知工单：按 `authorization_expiry_run.affected_episode_ids` 或任务 JSON 报告的
  `affected_published_episode_ids` 发通知/派单；
- 对象存储工单：上传扫描件并返回 `file_asset_key`，本单负责签名下载。

不做：对象存储上传接口本身、节目上下架与通知发送、真实 IAM 服务、前端页面、授权书 PDF 生成
（模板为 Markdown 空白稿，由业务打印签署后扫描上传）、真实会员企业主数据（`member_company_id`
只存 UUID，不建外键）。

**默认双桩（验收前必须切真）**：本单交付默认节目表为契约桩 `podcast_episode`，IAM 侧为本地 HS256
验签桩（真实 S2-IAM 未接入）。验收前按 §4「桩表替换点」四步切换：

1. 节目工单迁移在真实表加同名列并回填：
   `ALTER TABLE podcast_episode ADD COLUMN guest_authorization_id uuid REFERENCES guest_authorizations(id) ON DELETE SET NULL`；
2. `app/db/models.py::PodcastEpisode.__tablename__` 指向真实表（或建同名视图映射），查询与用例不动；
3. 重启服务（表名在导入时绑定，无额外开关，避免两套来源并存时读错表）；
4. 跑同一条扫描用例，桩与真实表两次结果必须是同一组节目 ID —— 把这次"双来源一致性记录"
   （命令 + 两次 `affected_published_episode_ids`）附在交付说明里，再进入验收。

IAM 侧同理：把 `IAM_MODE=token` 的密钥换成 IAM 工单下发的值、`IAM_ISSUER` 换成平台发行方，
`python -m pytest tests/test_iam_config.py tests/test_file_url.py` 重跑通过后即可切真。

## 13. 数据与配置来源

| 数据/配置 | 来源 | 取用方式 |
| --- | --- | --- |
| 授权书业务数据 | 本单接口写入 `guest_authorizations` | 同库读写，全部带 `org_id` |
| 嘉宾展示名、企业 ID | 运营在后台录入（虚构测试数据） | 接口入参，不抓取外部数据 |
| 扫描件对象键 | 对象存储工单的上传结果 | 只存键，不存二进制、不存公网 URL |
| 存储桶、端点、区域 | 客户自有云账号的对象存储控制台 | 环境变量注入 |
| AccessKey / IAM 密钥 | 客户云账号 RAM 子账号 + IAM 工单 | KMS/K8s Secret 注入环境变量 |
| 节目 ID 与发布状态 | 节目工单的 `podcast_episode` | 只读查询，字段契约见 `app/db/models.py` |
| 角色与机构 | S2-IAM 登录态 claims | 每个请求验签，不信任请求头自报 |

测试数据全部虚构：嘉宾名"虚构嘉宾甲/乙"、机构与空间为示例 UUID、对象键为 `podcast/authorizations/...` 占位路径。

## 14. 目录

```
app/
  api/        deps.py（会话/登录态/角色）  authorizations.py（路由）  schemas.py（模型）
  db/         models.py（三张表）  session.py
  jobs/       expire_authorizations.py（每日任务 CLI）
  services/   authorizations.py  expiry.py  storage.py  iam.py  errors.py
  config.py   main.py
migrations/   0001_guest_authorizations.py（含 downgrade）
docs/         guest-authorization-template.md
tests/        86 条（API / 约束 / 签名 / 扫描 / 模板 / 契约 / IAM / 错误响应）
scripts/      demo_authorization_flow.py（端到端演示）  verify_loop.py（循环验证）  rehearse_migration.py（迁移演练）
evidence/     tests.txt  migration.txt  demo-run.txt  verify-loop.txt  pg-version.txt
```
