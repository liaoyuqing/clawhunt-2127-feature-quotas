# clawhunt-2127 · 会员空间平台「按功能配额」网关

按功能维度（feature_code）限制大模型调用的日 / 月 token 配额与调用次数配额：调用前用 Redis Lua 原子预占，调用后用结算脚本多退少补；首次跨过预警比例时每个周期只投递一次 `gw.quota.warning`；硬超额返回 429（含 `reset_at`），软超额放行并标记 `over_quota`；配额配置带审计与软删除。

技术栈：Python 3.11 · FastAPI 0.115 · SQLAlchemy 2.0（同步 Session，同步端点交给 FastAPI 线程池，因此并发测试是真并发）· Alembic 1.14 · PostgreSQL 16 · Redis 3.0.504（Lua 5.1）。

## 1. 目录结构

```
clawhunt-2127-feature-quotas/
├── alembic/
│   ├── env.py
│   └── versions/20261206_0001_create_gw_feature_quotas.py   # 建表 + 部分唯一索引 + 审计表
├── alembic.ini
├── app/
│   ├── api/
│   │   ├── deps.py            # 依赖装配
│   │   ├── events.py          # GET /api/gw/events（事件总线桩的读取接口）
│   │   ├── inference.py       # reserve / settle / complete
│   │   └── quotas.py          # 配额管理 + usage
│   ├── core/
│   │   ├── config.py          # 环境变量
│   │   ├── db.py              # Session 工厂
│   │   ├── errors.py          # 统一错误信封（含 429 的 reset_at）
│   │   ├── request_context.py # request_id 上下文
│   │   └── timeutil.py        # 按 GW_QUOTA_TZ 计算日/月窗口与 reset_at
│   ├── lua/
│   │   ├── reserve.lua        # 原子检查 + 预占 + 预警去重
│   │   └── settle.lua         # 原子多退少补 + 幂等
│   ├── models/quota.py        # GwFeatureQuota / GwQuotaAuditLog
│   ├── schemas/quota.py       # Pydantic 校验（period 枚举 / 非负 / warn_ratio 0~1）
│   ├── services/
│   │   ├── audit.py           # 审计记录与序列化
│   │   ├── event_bus.py       # 事件总线桩（内存 + JSONL）
│   │   ├── identity.py        # 身份 / 角色桩
│   │   ├── quota_service.py   # 领域逻辑
│   │   ├── redis_client.py    # Redis 连接
│   │   ├── scripts.py         # Lua 加载与键构造
│   │   └── upstream_stub.py   # 上游模型桩
│   └── main.py
├── docker-compose.yml         # 可选一键环境：postgres:16 + redis:3.0.504 + test 容器
├── examples/                  # curl 用的示例 JSON
├── scripts/
│   ├── run_tests.sh           # bash：校验环境变量 → alembic upgrade head → pytest
│   └── run_tests.ps1          # Windows 无 bash 时的等价脚本（已实跑，见第 8 节）
├── requirements.txt
├── pytest.ini
├── tests/                     # 40 个用例：管理、预占结算、预警、拒绝、软删除、并发、迁移
└── .env.example
```

## 2. 环境变量

| 变量 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `DATABASE_URL` | 是 | — | PostgreSQL 16 连接串，示例 `postgresql+psycopg://postgres:CHANGE_ME@db.internal.example:5432/appdb` |
| `REDIS_URL` | 是 | — | Redis 连接串，示例 `redis://redis.internal.example:6379/0` |
| `GW_QUOTA_TZ` | 否 | `UTC` | 日 / 月窗口对齐时区，决定 `reset_at` 的偏移（本仓库测试用 `Asia/Shanghai`，输出 `+08:00`） |
| `GW_ADMIN_ROLES` | 否 | `gateway_admin` | 逗号分隔的网关管理员角色码 |
| `GW_DEFAULT_WARN_RATIO` | 否 | `0.8` | 预警比例默认值（写入配置时显式值优先） |
| `GW_RESERVATION_TTL_SECONDS` | 否 | `7200` | 预占凭证的存活时间，防止未结算的预占永久占用额度 |
| `GW_PROMPT_CHARS_PER_TOKEN` | 否 | `4` | 提示词 token 估算比例（字符数 / 该值，向上取整） |
| `GW_EVENT_LOG_PATH` | 否 | 空 | 事件桩的 JSONL 镜像路径，例如 `var/events.jsonl`；留空只保留内存 |

> `GW_DEFAULT_WARN_RATIO` 只在没有显式传 `warn_ratio` 时生效，多进程间不需要保持一致。

## 3. 迁移与启动

### Option A：本机已装 PostgreSQL 16 / Redis（交付验证走的就是这条路）

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt   # Linux/macOS 用 .venv/bin/python
export DATABASE_URL="postgresql+psycopg://postgres:CHANGE_ME@<host>:5432/appdb"
export REDIS_URL="redis://<host>:6379/0"
export GW_QUOTA_TZ="Asia/Shanghai"
python -m alembic upgrade head
python -m uvicorn app.main:app --host <host> --port <port>
```

### Option B：docker compose

```bash
docker compose up -d postgres redis      # 等到两个服务 healthy
docker compose run --rm test             # 容器内 pip install + bash scripts/run_tests.sh
docker compose down -v
```

`docker-compose.yml` 提供 `postgres:16`、`redis:3.0.504` 与一个跑 pytest 的 `test` 服务（`DATABASE_URL` 指向 `postgres`，`REDIS_URL` 用 `/11`，`depends_on` 带 healthcheck 条件）。**交付机器没有 Docker，这个文件未在本机执行过**，它是与本机实测等价的声明式环境定义；本机实测走的是 Option A。

`alembic upgrade head` 的实测输出（空库从零迁移，并验证 `current`、`downgrade base`、再次 `upgrade head`）：

```text
--- alembic upgrade head ---
INFO  [alembic.runtime.migration] Context impl PostgresqlImpl.
INFO  [alembic.runtime.migration] Will assume transactional DDL.
INFO  [alembic.runtime.migration] Running upgrade  -> 20261206_0001, create gw_feature_quotas and gw_quota_audit_logs
--- alembic current ---
INFO  [alembic.runtime.migration] Context impl PostgresqlImpl.
INFO  [alembic.runtime.migration] Will assume transactional DDL.
20261206_0001 (head)
--- alembic downgrade base ---
INFO  [alembic.runtime.migration] Context impl PostgresqlImpl.
INFO  [alembic.runtime.migration] Will assume transactional DDL.
INFO  [alembic.runtime.migration] Running downgrade 20261206_0001 -> , create gw_feature_quotas and gw_quota_audit_logs
--- alembic upgrade head (again) ---
INFO  [alembic.runtime.migration] Context impl PostgresqlImpl.
INFO  [alembic.runtime.migration] Will assume transactional DDL.
INFO  [alembic.runtime.migration] Running upgrade  -> 20261206_0001, create gw_feature_quotas and gw_quota_audit_logs
```

## 4. 数据模型

`gw_feature_quotas`（迁移 `20261206_0001` 建表）：

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `id` | `uuid` PK，`gen_random_uuid()` | |
| `org_id` / `site_id` | `uuid` NOT NULL | 租户与站点（统一审计字段） |
| `feature_code` | `varchar(64)` NOT NULL | 功能码，正则 `^[a-z0-9][a-z0-9_.-]*$` |
| `period` | `varchar(8)` NOT NULL | `day` / `month`，带 CHECK 约束 |
| `token_limit` | `bigint` NOT NULL | `>= 0`，0 表示当前窗口不再放行 token |
| `call_limit` | `bigint` NOT NULL | `>= 0` |
| `per_user_daily_tokens` | `bigint` NULL | 可空；非空时按用户按自然日额外限额 |
| `warn_ratio` | `numeric(4,3)` NOT NULL DEFAULT `0.8` | `0 ~ 1` |
| `hard_reject` | `boolean` NOT NULL DEFAULT `true` | 超额是拒绝还是放行标记 |
| `created_at` / `created_by` / `updated_at` / `deleted_at` | `timestamptz` / `varchar(64)` | 统一审计字段，`deleted_at` 为软删除标记 |

活动行唯一性用**部分唯一索引**保证，软删除的历史行可以共存：

```sql
CREATE UNIQUE INDEX uq_gw_feature_quotas_active_org_feature
    ON gw_feature_quotas (org_id, feature_code)
    WHERE deleted_at IS NULL;
```

`gw_quota_audit_logs`：`id`、`org_id`、`quota_id`、`feature_code`、`action`（create / update / soft_delete）、`before`（JSONB）、`after`（JSONB）、`operator`、`request_id`、`created_at`。一次写入 = 一条审计，`before` 在软删除时为删除前的完整快照。

## 5. Redis 键空间与 Lua 脚本

| 键 | 类型 | 内容 | TTL |
| --- | --- | --- | --- |
| `gw:quota:{org}:{feature}:{period}:{window}` | hash | `tokens`、`calls` 两个计数器 | 窗口剩余秒数 + 120 秒宽限 |
| `gw:quota:user:{org}:{feature}:{day}:{user}` | string | 当日该用户已用 token | 当日剩余秒数 + 120 秒宽限 |
| `gw:quota:{...}:{window}:warned` | string `1` | 本窗口预警是否已发（`SET NX` 去重） | 同配额键 |
| `gw:resv:{reservation_id}` | hash | 预占快照：tokens、配额键、用户键、limits、warn_ratio、各 TTL、窗口与 reset_at | `GW_RESERVATION_TTL_SECONDS` |

日窗口键形如 `gw:quota:{org}:ai.summary:day:2026-12-06`，月窗口键形如 `gw:quota:{org}:ai.summary:month:2026-12`。TTL 用「距窗口结束 + 120 秒宽限」而不是固定值：跨零点时旧键自然过期，新窗口从 0 开始，同时避免临界秒内旧键提前消失。

### 5.1 `reserve.lua`：原子检查 + 预占 + 预警去重

`KEYS[1]` 配额 hash，`KEYS[2]` 用户日键（无用户限额时传空串），`KEYS[3]` 预警去重键，`KEYS[4]` 预占 hash。

`ARGV`：`1` 预占 token（提示词估算 + `max_tokens`）、`2` 预占调用次数（恒为 1）、`3` token_limit、`4` call_limit、`5` per_user_daily_tokens（0 表示关闭）、`6` warn_ratio、`7` hard_reject（`1`/`0`）、`8` 配额键 TTL、`9` 用户键 TTL、`10` 预占 TTL、`11` feature_code、`12` org_id、`13` user_id、`14` period、`15` 窗口标签、`16` reset_at（ISO8601）。

返回值是扁平数组（Redis 3.0 的 Lua 不能返回嵌套表）：`{allowed, reason, tokens_after, calls_after, user_after, warn_new, over_quota}`。

核心片段：

```lua
local cur_tokens = tonumber(redis.call('HGET', KEYS[1], 'tokens') or '0')
local cur_calls  = tonumber(redis.call('HGET', KEYS[1], 'calls') or '0')

if token_limit >= 0 and cur_tokens + tokens > token_limit then over = 1; reason = 'token_limit' end
if call_limit  >= 0 and cur_calls + calls  > call_limit  then over = 1; reason = 'call_limit'  end
if over == 1 and hard_reject then
  return {0, reason, cur_tokens, cur_calls, cur_user, 0, 1}
end

local new_tokens = tonumber(redis.call('HINCRBY', KEYS[1], 'tokens', tokens))
local new_calls  = tonumber(redis.call('HINCRBY', KEYS[1], 'calls',  calls))
if redis.call('TTL', KEYS[1]) < 0 then redis.call('EXPIRE', KEYS[1], quota_ttl) end

if token_limit > 0 and new_tokens >= token_limit * warn_ratio then
  if redis.call('SET', KEYS[3], '1', 'NX', 'EX', quota_ttl) then warn_new = 1 end
end
```

检查与自增在同一个脚本里完成，Redis 单线程执行脚本，因此 N 个并发请求不会出现「都读到 9、都放行」的超卖。`SET NX` 使预警去重也具备原子性：10 个并发请求同时跨过阈值，只有一个能抢到 `warned` 键。

脚本把**当时的** limit、warn_ratio、键名与 TTL 一起写进 `gw:resv:{id}`。结算只读快照，所以在途请求不会因为管理员改配置或软删除而算错。

Redis 3.x 兼容性：脚本用逐字段 `HSET`（`set_field` 循环）而不是 `HSET key f1 v1 f2 v2 ...`（多字段 HSET 自 Redis 4.0 才有），返回扁平数组也不用 `cjson`。这三处是本地在 Redis 3.0.504 上实跑踩出来的，见「已知边界」。

### 5.2 `settle.lua`：多退少补 + 幂等

`KEYS[1]` 预占 hash，`KEYS[2]` 配额 hash，`KEYS[3]` 用户日键（空串表示关），`KEYS[4]` 预警去重键；`ARGV[1]` 实际 token 总数，`ARGV[2]` token_limit，`ARGV[3]` warn_ratio，`ARGV[4]`/`ARGV[5]` 配额键与用户键 TTL。

```lua
local reserved = tonumber(redis.call('HGET', KEYS[1], 'tokens'))
local delta = tonumber(ARGV[1]) - reserved          -- 实际 - 预占，负数即退款
local new_tokens = tonumber(redis.call('HINCRBY', KEYS[2], 'tokens', delta))
if new_tokens < 0 then redis.call('HSET', KEYS[2], 'tokens', 0); new_tokens = 0 end
redis.call('DEL', KEYS[1])                          -- 删掉预占 => 重复结算变成 no-op
```

返回 `{settled, status, tokens_after, calls_after, user_after, warn_new, over_quota}`。实际用量大于预占时 `delta` 为正，额度被补扣，可能把计数推到 limit 之上，此时 `over_quota = 1` 由调用方透出。调用次数只在预占时 +1，结算不回退，这样「一次调用」与「一次计费」严格一一对应。

## 6. 接口与 curl 示例

身份通过请求头传入（见第 8 节桩契约）：`X-User-Id`、`X-Org-Id`、`X-Site-Id`、`X-Roles`。写入配额需要 `gateway_admin` 角色。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/gw/quotas` | 当前租户的活动配额列表（不含已软删除） |
| PUT | `/api/gw/quotas/{feature_code}` | 新建或更新配额，写审计 |
| DELETE | `/api/gw/quotas/{feature_code}` | 软删除，写审计 |
| GET | `/api/gw/quotas/{feature_code}/usage?user_id=` | 当前窗口用量 |
| POST | `/api/gw/inference/reserve` | 调用前原子预占 |
| POST | `/api/gw/inference/settle` | 调用后结算 |
| POST | `/api/gw/inference/complete` | 预占 → 上游桩 → 结算 的串联演示 |
| GET | `/api/gw/events?topic=` | 读取事件总线桩（管理员） |
| GET | `/healthz` | 存活检查 |

以下命令与输出为一台演示实例（<host>:<port>，独立库与 Redis db 12）上的原样记录，`-w` 打印状态码；示例 JSON 在 `examples/` 下。

### 6.1 新建配额

```bash
curl -s -X PUT "http://<host>:<port>/api/gw/quotas/ai.summary" -H "Content-Type: application/json" \
  -H "X-User-Id: u-admin" -H "X-Org-Id: 11111111-1111-1111-1111-111111111111" \
  -H "X-Site-Id: 22222222-2222-2222-2222-222222222222" -H "X-Roles: gateway_admin" \
  --data-binary "@examples/quota.json"
```

```json
{"id":"271a4ccf-0037-486f-94ea-042e4633ad08","org_id":"11111111-1111-1111-1111-111111111111","site_id":"22222222-2222-2222-2222-222222222222","feature_code":"ai.summary","period":"day","token_limit":1000,"call_limit":2,"per_user_daily_tokens":900,"warn_ratio":0.8,"hard_reject":true,"created_at":"2026-12-06T09:59:57.083836+08:00","created_by":"u-admin","updated_at":"2026-12-06T09:59:59.636948+08:00"}
HTTP 200
```

`created_at` / `updated_at` 带 `+08:00`，因为 `GW_QUOTA_TZ=Asia/Shanghai`。

### 6.2 预占 400 token（第一次调用）

```bash
curl -s -X POST "http://<host>:<port>/api/gw/inference/reserve" -H "Content-Type: application/json" \
  -H "X-User-Id: u-member-42" -H "X-Org-Id: 11111111-1111-1111-1111-111111111111" \
  -H "X-Site-Id: 22222222-2222-2222-2222-222222222222" -H "X-Roles: member" \
  --data-binary "@examples/reserve.json"
```

```json
{"reservation_id":"beb1910d-5703-45e4-aa77-d6d46038b9ff","feature_code":"ai.summary","period":"day","window":"2026-12-06","window_start":"2026-12-06T00:00:00+08:00","reset_at":"2026-12-07T00:00:00+08:00","reserved_tokens":400,"reserved_calls":1,"token_limit":1000,"call_limit":2,"per_user_daily_tokens":900,"used_tokens":400,"used_calls":1,"used_user_tokens":400,"over_quota":false,"warning_emitted":false}
HTTP 200
```

`reserved_tokens = 400` 是 `prompt_tokens(0) + max_tokens(400)`；`reset_at` 是下一个日窗口起点。

### 6.3 再预占 400：800 / 1000 = 80%，触发一次预警

```json
{"reservation_id":"7fd5006e-f673-475d-b1ec-548563d77c65","feature_code":"ai.summary","period":"day","window":"2026-12-06","window_start":"2026-12-06T00:00:00+08:00","reset_at":"2026-12-07T00:00:00+08:00","reserved_tokens":400,"reserved_calls":1,"token_limit":1000,"call_limit":2,"per_user_daily_tokens":900,"used_tokens":800,"used_calls":2,"used_user_tokens":800,"over_quota":false,"warning_emitted":true}
HTTP 200
```

`used_calls=2` 说明调用次数同样被原子累加；`warning_emitted=true` 只在这一步出现，同窗口后续调用会命中 `warned` 键而返回 `false`。

### 6.4 结算：实际用量 20 + 100 = 120，退回 280

```bash
echo '{"reservation_id":"7fd5006e-f673-475d-b1ec-548563d77c65","actual_prompt_tokens":20,"actual_completion_tokens":100}' > settle-runtime.json
curl -s -X POST "http://<host>:<port>/api/gw/inference/settle" -H "Content-Type: application/json" \
  -H "X-User-Id: u-member-42" -H "X-Org-Id: 11111111-1111-1111-1111-111111111111" \
  -H "X-Site-Id: 22222222-2222-2222-2222-222222222222" -H "X-Roles: member" \
  --data-binary "@settle-runtime.json"
```

```json
{"reservation_id":"7fd5006e-f673-475d-b1ec-548563d77c65","status":"settled","reserved_tokens":400,"actual_tokens":120,"refunded_tokens":280,"used_tokens":520,"used_calls":2,"used_user_tokens":520,"over_quota":false,"warning_emitted":false}
HTTP 200
```

`settle-runtime.json` 内容为 `{"reservation_id":"<上一步的 id>","actual_prompt_tokens":20,"actual_completion_tokens":100}`；`examples/settle.json` 是同样结构的模板，`reservation_id` 需替换为真实预占 id。

### 6.5 查用量

```bash
curl -s "http://<host>:<port>/api/gw/quotas/ai.summary/usage?user_id=u-1001" \
  -H "X-User-Id: u-member-42" -H "X-Org-Id: 11111111-1111-1111-1111-111111111111" \
  -H "X-Site-Id: 22222222-2222-2222-2222-222222222222" -H "X-Roles: member"
```

```json
{"feature_code":"ai.summary","period":"day","window":"2026-12-06","window_start":"2026-12-06T00:00:00+08:00","reset_at":"2026-12-07T00:00:00+08:00","token_limit":1000,"call_limit":2,"per_user_daily_tokens":900,"warn_ratio":0.8,"hard_reject":true,"used_tokens":520,"used_calls":2,"used_user_tokens":520,"warning_emitted":true}
HTTP 200
```

### 6.6 第三次调用：call_limit=2 已用尽，硬超额 429

```bash
curl -s -X POST "http://<host>:<port>/api/gw/inference/reserve" -H "Content-Type: application/json" \
  -H "X-User-Id: u-member-42" -H "X-Org-Id: 11111111-1111-1111-1111-111111111111" \
  -H "X-Site-Id: 22222222-2222-2222-2222-222222222222" -H "X-Roles: member" \
  --data-binary "@examples/reserve-small.json"
```

```json
{"code":"QUOTA_EXCEEDED","message":"feature quota exceeded (call_limit)","request_id":"req_efefc429b408495f","reset_at":"2026-12-07T00:00:00+08:00","detail":{"feature_code":"ai.summary","period":"day","reason":"call_limit","reset_at":"2026-12-07T00:00:00+08:00","token_limit":1000,"call_limit":2,"used_tokens":520,"used_calls":2,"requested_tokens":10,"requested_calls":1}}
HTTP 429
```

响应同时带 `Retry-After`（距 `reset_at` 的秒数）。`reset_at` 是下一个周期起点，带时区偏移。

### 6.7 预警事件只发一次

```bash
curl -s "http://<host>:<port>/api/gw/events?topic=gw.quota.warning" \
  -H "X-User-Id: u-admin" -H "X-Org-Id: 11111111-1111-1111-1111-111111111111" \
  -H "X-Site-Id: 22222222-2222-2222-2222-222222222222" -H "X-Roles: gateway_admin"
```

```json
{"count":1,"items":[{"event_id":"ef8bfc82-b6ad-4e80-860c-7d2a1065cac6","topic":"gw.quota.warning","occurred_at":"2026-12-06T02:00:00.331654+00:00","org_id":"11111111-1111-1111-1111-111111111111","site_id":"22222222-2222-2222-2222-222222222222","feature_code":"ai.summary","period":"day","window":"2026-12-06","used_tokens":800,"token_limit":1000,"warn_ratio":0.8,"threshold_tokens":800,"reset_at":"2026-12-07T00:00:00+08:00","request_id":"req_0837d019d31b4e47"}]}
HTTP 200
```

后续 6.4 的结算把用量从 800 退到 520、6.5 也未再触发，仍然只有 1 条事件。`tests/test_warning.py::test_warning_fires_once_when_usage_crosses_the_ratio` 覆盖 500 → 750 → 810 → 860 四次调用只发 1 次。

### 6.8 非管理员写配置：403

```json
{"code":"FORBIDDEN","message":"gateway administrator role required","request_id":"req_b450f8a426ef4b2b","detail":{"required_roles":["gateway_admin"],"actual_roles":["member"]}}
HTTP 403
```

### 6.9 非法 period：422

```bash
curl -s -X PUT "http://<host>:<port>/api/gw/quotas/ai.summary" -H "Content-Type: application/json" \
  -H "X-User-Id: u-admin" -H "X-Org-Id: 11111111-1111-1111-1111-111111111111" \
  -H "X-Site-Id: 22222222-2222-2222-2222-222222222222" -H "X-Roles: gateway_admin" \
  --data-binary "@examples/quota-invalid-period.json"
```

```json
{"code":"VALIDATION_ERROR","message":"request payload failed validation","request_id":"req_ce96ef7d00484dbc","detail":[{"loc":["body","period"],"msg":"Input should be 'day' or 'month'","type":"literal_error"}]}
HTTP 422
```

### 6.10 错误码

| HTTP | code | 场景 |
| --- | --- | --- |
| 400 | `USER_ID_REQUIRED` / `INVALID_IDENTITY` | 配额要求按用户限额但没传 `user_id`；身份头不是 UUID |
| 401 | `UNAUTHENTICATED` | 缺 `X-User-Id` / `X-Org-Id` / `X-Site-Id` |
| 403 | `FORBIDDEN` | 非网关管理员写配置或读事件 |
| 404 | `QUOTA_NOT_CONFIGURED` | 该功能没有活动配额（含已软删除） |
| 409 | `RESERVATION_NOT_FOUND` / `QUOTA_CONFLICT` | 预占已结算或不存在；并发配置写冲突 |
| 422 | `VALIDATION_ERROR` | 参数校验失败（period、负数、warn_ratio 越界等） |
| 429 | `QUOTA_EXCEEDED` | 硬超额，`detail.reason` ∈ `token_limit` / `call_limit` / `per_user_daily_tokens` |
| 503 | `QUOTA_BACKEND_UNAVAILABLE` | Redis 不可用，宁可失败也不放行 |

所有错误响应都带 `request_id`；429 顶层额外带 `reset_at`。

## 7. 对接点与桩契约

本仓库依赖三个外部能力，全部用接口桩实现，替换点各自单一：

### 7.1 身份与角色（对应 S2-IAM）

`app/services/identity.py::get_principal` 从请求头构造 `Principal(user_id, org_id, site_id, roles)`：

| 头 | 必填 | 说明 |
| --- | --- | --- |
| `X-User-Id` | 是 | 不透明用户标识，写进审计与按用户限额键 |
| `X-Org-Id` | 是 | 租户 UUID，配额与 Redis 键都按它隔离 |
| `X-Site-Id` | 是 | 站点 UUID，写入配额行与事件 |
| `X-Roles` | 否 | 逗号分隔角色码，命中 `GW_ADMIN_ROLES` 即为网关管理员 |

真接 IAM 时只替换 `get_principal`：从访问令牌解析出同样的 `Principal`，端点与领域逻辑无需改动。鉴权中间件必须保证这四个字段来自可信令牌而不是客户端任意头。

### 7.2 事件总线（对应 S2-EVT）

`app/services/event_bus.py::EventBusStub.publish(topic, payload)` 把事件追加到进程内列表（最多 1000 条），并在配置了 `GW_EVENT_LOG_PATH` 时镜像到 JSONL。`GET /api/gw/events?topic=` 让测试与运维断言投递结果。

唯一被投递的主题是 `gw.quota.warning`，payload 字段固定为：`event_id`、`topic`、`occurred_at`（UTC ISO8601）、`org_id`、`site_id`、`feature_code`、`period`、`window`、`used_tokens`、`token_limit`、`warn_ratio`、`threshold_tokens`、`reset_at`、`request_id`。

换成真实消息总线时替换 `publish` 的实现，**保留 `SET NX` 去重**：去重键在 Redis 里，跨进程只放行一次；消费侧仍应按 `event_id` 幂等。

### 7.3 上游模型（对应模型服务）

`app/services/upstream_stub.py::complete(prompt, max_tokens) -> (text, completion_tokens)` 是唯一的模型调用点，`/api/gw/inference/complete` 用它串起「预占 → 调用 → 结算」。换真实模型时保持返回值形状（文本 + 实际 completion token），结算逻辑不变。

## 8. 测试

一键脚本（推荐，脚本先跑迁移再跑 pytest，任一步失败即退出）：

```bash
createdb -h <host> -p 5432 -U postgres gw_quotas_test
export DATABASE_URL="postgresql+psycopg://postgres:CHANGE_ME@<host>:5432/gw_quotas_test"
export REDIS_URL="redis://<host>:6379/11"
export GW_QUOTA_TZ="Asia/Shanghai"
bash scripts/run_tests.sh            # Windows 无 bash：pwsh -File scripts/run_tests.ps1
```

也可以手动执行同样的步骤（`-s` 让并发用例的 print 不被 pytest 捕获）：

```bash
python -m alembic upgrade head
python -m pytest -v -s
```

本机 `scripts/run_tests.ps1` 实跑尾部输出（`scripts/run_tests.sh` 是本机无 bash 时的同步骤孪生脚本，交付机用 ps1 验证）：

```text
[run_tests] python: Python 3.11.9
[run_tests] alembic upgrade head
[run_tests] pytest
...
============================= 40 passed in 39.90s =============================
```

`tests/conftest.py` 对测试库执行 `alembic downgrade base`（忽略空库报错）+ `alembic upgrade head`，每个用例前清空两张表并 `flushdb` 测试库 Redis，然后在空闲端口起真实 uvicorn，用 httpx 发真 HTTP 请求——测的是真 PG、真 Redis、真 ASGI 服务，不是 mock。

实测输出（保留 pytest 头部两行路径以外的全部内容；本机中文目录在控制台按 GBK 解码显示为乱码，故省略）：

```text
============================= test session starts =============================
collecting ... collected 40 items

tests/test_admin_api.py::test_put_creates_quota_with_documented_defaults PASSED
tests/test_admin_api.py::test_put_defaults_apply_when_omitted PASSED
tests/test_admin_api.py::test_get_lists_only_active_quotas_of_the_tenant PASSED
tests/test_admin_api.py::test_member_cannot_write PASSED
tests/test_admin_api.py::test_missing_identity_is_401 PASSED
tests/test_admin_api.py::test_put_rejects_invalid_payload[payload0] PASSED
tests/test_admin_api.py::test_put_rejects_invalid_payload[payload1] PASSED
tests/test_admin_api.py::test_put_rejects_invalid_payload[payload2] PASSED
tests/test_admin_api.py::test_put_rejects_invalid_payload[payload3] PASSED
tests/test_admin_api.py::test_put_rejects_invalid_payload[payload4] PASSED
tests/test_admin_api.py::test_put_rejects_invalid_payload[payload5] PASSED
tests/test_admin_api.py::test_update_writes_before_and_after_audit PASSED
tests/test_admin_api.py::test_response_carries_request_id PASSED
tests/test_admin_api.py::test_soft_delete_hides_quota_and_keeps_the_row PASSED
tests/test_concurrency.py::test_fifty_concurrent_reservations_get_exactly_ten_slots 
[concurrency] 50 threads, call_limit=10 -> 200=10 429=40 other=0
[concurrency] redis counters -> tokens=100 calls=10
PASSED
tests/test_concurrency.py::test_concurrent_reserve_and_settle_keep_the_counters_consistent PASSED
tests/test_concurrency.py::test_settling_the_same_reservation_concurrently_applies_once PASSED
tests/test_migration.py::test_alembic_head_is_applied PASSED
tests/test_migration.py::test_gw_feature_quotas_columns PASSED
tests/test_migration.py::test_soft_delete_unique_index_is_partial PASSED
tests/test_migration.py::test_audit_table_exists PASSED
tests/test_migration.py::test_model_metadata_matches_migration_table_names PASSED
tests/test_reject.py::test_429_contains_reset_at_at_next_day_start PASSED
tests/test_reject.py::test_call_limit_rejects_the_eleventh_call PASSED
tests/test_reject.py::test_month_period_resets_at_first_day_of_next_month PASSED
tests/test_reject.py::test_hard_reject_false_passes_through_and_marks_over_quota PASSED
tests/test_reject.py::test_soft_deleted_quota_is_not_enforced PASSED
tests/test_reserve_settle.py::test_prompt_is_estimated_into_the_reservation PASSED
tests/test_reserve_settle.py::test_under_usage_is_refunded_and_counters_match PASSED
tests/test_reserve_settle.py::test_over_usage_is_charged_extra_and_settlement_is_single_shot PASSED
tests/test_reserve_settle.py::test_calls_are_counted_once_per_reservation PASSED
tests/test_reserve_settle.py::test_per_user_daily_limit_is_separate_from_the_feature_budget PASSED
tests/test_reserve_settle.py::test_complete_runs_reserve_call_settle_end_to_end PASSED
tests/test_soft_delete.py::test_deleted_row_stays_in_the_table_but_is_not_listed PASSED
tests/test_soft_delete.py::test_recreating_after_soft_delete_makes_a_new_active_row PASSED
tests/test_soft_delete.py::test_delete_unknown_feature_is_404 PASSED
tests/test_soft_delete.py::test_delete_requires_admin PASSED
tests/test_warning.py::test_warning_fires_once_when_usage_crosses_the_ratio PASSED
tests/test_warning.py::test_warning_flag_has_a_ttl_that_covers_the_window PASSED
tests/test_warning.py::test_warning_requires_admin_to_read PASSED

======================== 40 passed in 60.34s (0:01:00) ========================
```

并发用例的三个断言：50 线程 Barrier 同时发预占，恰好 10 个 200、40 个 429，Redis 计数恰好 `tokens=100 calls=10`（每次预占 10 token / 1 call）；20 线程各自「预占 50 → 结算实际 40」，最终 `used_tokens=800`、`used_calls=20`，说明退款没有丢失也没有重复；5 线程同时结算同一预占，只有 1 个 200、4 个 409，最终计数只扣一次。

演示实例上 Redis 键的实测快照（结算后预占键已被删除）：

```text
gw:quota:11111111-1111-1111-1111-111111111111:ai.summary:day:2026-12-06  type=hash ttl=50501 {'tokens': '520', 'calls': '2'}
gw:quota:11111111-1111-1111-1111-111111111111:ai.summary:day:2026-12-06:warned  type=string ttl=50501 value=1
gw:quota:user:11111111-1111-1111-1111-111111111111:ai.summary:2026-12-06:u-1001  type=string ttl=50501 value=520
gw:resv:beb1910d-5703-45e4-aa77-d6d46038b9ff  type=hash ttl=7182 {'token_limit': '1000', 'window': '2026-12-06', 'tokens': '400', 'warn_ratio': '0.8', 'feature_code': 'ai.summary'}
```

## 9. 验收对照

| # | 需求 | 实现位置 | 测试用例 | 实测结果 |
| --- | --- | --- | --- | --- |
| 1 | `gw_feature_quotas` 表 + 统一审计字段 | `app/models/quota.py`、`alembic/versions/20261206_0001_create_gw_feature_quotas.py` | `test_migration.py::test_gw_feature_quotas_columns` | 通过；`alembic upgrade head` 输出见第 3 节 |
| 2 | period=day/month，warn_ratio 默认 0.8，hard_reject 默认 true | `app/schemas/quota.py`、`app/models/quota.py` | `test_admin_api.py::test_put_defaults_apply_when_omitted` | 通过（返回 `warn_ratio: 0.8`、`hard_reject: true`） |
| 3 | 调用前 Lua 原子预占 token + 调用次数 + 按用户日额度 | `app/lua/reserve.lua`、`quota_service.reserve` | `test_reserve_settle.py::test_prompt_is_estimated_into_the_reservation`、`::test_per_user_daily_limit_is_separate_from_the_feature_budget` | 通过（提示词 40 字符 → 预占 110 = 10 + 100；用户 80 后再要 30 → 429） |
| 4 | 并发预占不超卖 | `app/lua/reserve.lua`（检查与自增同一脚本） | `test_concurrency.py::test_fifty_concurrent_reservations_get_exactly_ten_slots` | 通过：`200=10 429=40 other=0`、`tokens=100 calls=10` |
| 5 | 结算多退少补、并发安全、幂等 | `app/lua/settle.lua`、`quota_service.settle` | `test_reserve_settle.py::test_under_usage_is_refunded_and_counters_match`、`::test_over_usage_is_charged_extra_and_settlement_is_single_shot`、`test_concurrency.py::test_settling_the_same_reservation_concurrently_applies_once` | 通过（预占 100 / 实际 30 → 退 70；预占 50 / 实际 120 → 补扣 70 且重复结算 409） |
| 6 | 日/月窗口键与覆盖窗口的 TTL | `app/services/scripts.py`、`app/core/timeutil.py`、`quota_service._ttl` | `test_warning.py::test_warning_flag_has_a_ttl_that_covers_the_window` | 通过（`0 < ttl <= 86520`，即窗口剩余 + 120 秒宽限） |
| 7 | 硬超额 429 + `QUOTA_EXCEEDED` + `reset_at` | `quota_service.reserve`、`app/core/errors.py` | `test_reject.py::test_429_contains_reset_at_at_next_day_start`、`::test_call_limit_rejects_the_eleventh_call`、`::test_month_period_resets_at_first_day_of_next_month` | 通过；`reset_at` 等于次日 00:00 / 次月 1 日 00:00（`+08:00`），实测见 6.6 |
| 8 | 软超额放行并标记 over_quota | `reserve.lua`（`over=1` 分支） | `test_reject.py::test_hard_reject_false_passes_through_and_marks_over_quota` | 通过（200，`over_quota: true`，`used_tokens 120 > limit 100`） |
| 9 | 首次跨 warn_ratio 每周期只发一次 `gw.quota.warning` | `reserve.lua` 的 `SET NX`、`quota_service._emit_warning`、`app/services/event_bus.py` | `test_warning.py::test_warning_fires_once_when_usage_crosses_the_ratio` | 通过（500/750 不触发，810 触发一次，860 不再触发；事件里 `threshold_tokens=800`） |
| 10 | GET / PUT 管理接口，仅网关管理员可写 | `app/api/quotas.py`、`identity.require_admin` | `test_admin_api.py::test_member_cannot_write`、`::test_missing_identity_is_401` | 通过（member → 403 `FORBIDDEN`，缺身份 → 401） |
| 11 | 写入校验 period 枚举 / 非负 / warn_ratio 0~1 | `app/schemas/quota.py`（`Literal`、`ge`、`le`） | `test_admin_api.py::test_put_rejects_invalid_payload`（6 组参数） | 通过（全部 422 `VALIDATION_ERROR`） |
| 12 | 变更写审计（前后值 / 操作人 / 时间 / request_id） | `app/services/audit.py`、`upsert_quota`、`soft_delete_quota` | `test_admin_api.py::test_update_writes_before_and_after_audit` | 通过（`action=update`，before/after 均落库，`request_id=req-audit-001`） |
| 13 | 软删除后不再生效 | `soft_delete_quota`、`_active_quota`、部分唯一索引 | `test_soft_delete.py`、`test_reject.py::test_soft_deleted_quota_is_not_enforced` | 通过（行保留 `deleted_at`，列表为空，重建生成新行，预占 → 404） |

## 10. 已知边界

1. **事件总线桩是进程内存储**：`GET /api/gw/events` 只返回本进程收到的事件，多 worker 部署时各自一份；跨进程的「只发一次」由 Redis 的 `SET NX` 保证，不受影响。进程重启后内存列表清空（需要留档就配置 `GW_EVENT_LOG_PATH`）。
2. **预警投递不是事务性的**：先抢 `SET NX` 再 `publish`。若进程在两步之间崩溃，本窗口的预警会丢。要严格保证需换成「Redis Stream 队列 + 消费确认」，本单按接口桩的定位留作集成时替换。
3. **提示词 token 是确定性估算**（字符数 / 4，向上取整），不是分词器结果；调用方可以传 `prompt_tokens` 显式覆盖估算值。预占偏差由结算的多退少补兜住。
4. **结算按预占快照的 limit 判定**：在途请求不受配置变更或软删除影响；反过来，管理员改小 limit 后已经预占的请求仍按旧 limit 结算。
5. **软删除再重建会沿用同一窗口的计数**，因为键只由 `org + feature + period + window` 决定。若业务上要求「重建即清零」，需要在软删除时显式删除对应 Redis 键（本单未做，避免误删其他在途预占的计数）。
6. **没有签名校验 / 限流**：身份桩信任请求头，属于对接前的占位；`REDIS` 或 `PG` 不可用时接口返回 503，不降级放行。
7. 未引入 Docker 与前端；`var/` 与 `.venv/` 已在 `.gitignore` 中。

## 11. 版本与兼容性说明

- 在 Redis **3.0.504** 实跑通过：脚本避免多字段 `HSET`、避免 `cjson`、返回扁平数组。
- PostgreSQL **16.16** 实跑通过；`gen_random_uuid()` 来自内置 `pgcrypto`（PG13+ 可用 `gen_random_uuid`，本单已在 16 上验证）。
- Python **3.11.9**；依赖钉在 `requirements.txt`。

