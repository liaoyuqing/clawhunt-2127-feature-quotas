# clawhunt-2127 · 会员空间平台「按功能配额」网关

按功能维度（feature_code）限制大模型调用的日 / 月 token 配额与调用次数配额：调用前用 Redis Lua 原子预占，调用后用结算脚本多退少补；首次跨过预警比例时每个周期只投递一次 `gw.quota.warning`；硬超额返回 429（含 `reset_at`），软超额放行并标记 `over_quota`；配额配置带审计与软删除；管理写接口只认 `Authorization: Bearer` 管理员令牌，不信任客户端自带角色头。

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
│   │   └── settle.lua         # 原子多退少补 + 结算幂等标记
│   ├── models/quota.py        # GwFeatureQuota / GwQuotaAuditLog
│   ├── schemas/quota.py       # Pydantic 校验（period 枚举 / 非负 / warn_ratio 0~1）
│   ├── services/
│   │   ├── audit.py           # 审计记录与序列化
│   │   ├── event_bus.py       # 事件总线桩（内存 + JSONL）
│   │   ├── identity.py        # 管理员令牌校验 + 网关注入的数据范围
│   │   ├── quota_service.py   # 领域逻辑
│   │   ├── redis_client.py    # Redis 连接
│   │   ├── scripts.py         # Lua 加载与键构造
│   │   └── upstream_stub.py   # 上游模型桩
│   └── main.py
├── docker-compose.yml         # 可选一键环境：postgres:16 + redis:3.0.504 + test 容器
├── examples/                  # curl 用的示例 JSON
├── scripts/
│   ├── demo_offline.py        # 用 fakeredis 在内存里跑同一套配额逻辑（无需 PG/Redis）
│   ├── run_tests.sh           # bash：校验环境变量 → alembic upgrade head → pytest
│   └── run_tests.ps1          # Windows 无 bash 时的等价脚本（已实跑，见第 8 节）
├── requirements.txt
├── requirements-dev.txt       # 追加 fakeredis[lua]，供离线演示使用
├── pytest.ini
├── tests/                     # 44 个用例：管理/鉴权、预占结算、预警、拒绝、软删除、并发、迁移
└── .env.example
```

## 2. 环境变量

| 变量 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `DATABASE_URL` | 是 | — | PostgreSQL 16 连接串，示例 `postgresql+psycopg://postgres:CHANGE_ME@db.internal.example:5432/appdb` |
| `REDIS_URL` | 是 | — | Redis 连接串，示例 `redis://redis.internal.example:6379/0` |
| `GW_QUOTA_TZ` | 否 | `UTC` | 日 / 月窗口对齐时区，决定 `reset_at` 的偏移（本仓库测试用 `Asia/Shanghai`，输出 `+08:00`） |
| `GW_ADMIN_TOKEN` | 是（管理接口） | — | 网关管理员 Bearer 令牌；未配置时管理写/读一律 403 |
| `GW_ADMIN_OPERATOR` | 否 | `gateway-admin` | 管理员操作人标识，写入审计 `operator` 与响应 `created_by` |
| `GW_SETTLE_MARKER_TTL_SECONDS` | 否 | `604800` | 结算幂等标记的保留时间（秒），重放请求在标记有效期内都返回首次结果 |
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
export GW_ADMIN_TOKEN="CHANGE_ME_TO_A_LONG_RANDOM_SECRET"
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
| `gw:quota:settle:{reservation_id}` | hash | 结算幂等标记：首次结算的结果与 org_id | `GW_SETTLE_MARKER_TTL_SECONDS` |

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

### 5.2 `settle.lua`：多退少补 + 结算幂等

`KEYS[1]` 预占 hash，`KEYS[2]` 配额 hash，`KEYS[3]` 用户日键（空串表示关），`KEYS[4]` 预警去重键，`KEYS[5]` 结算幂等标记 `gw:quota:settle:{reservation_id}`。

`ARGV`：`1` 实际 token 总数、`2` token_limit、`3` warn_ratio、`4` 配额键 TTL、`5` 用户键 TTL、`6` 标记 TTL、`7` org_id。

```lua
if redis.call('EXISTS', KEYS[5]) == 1 then
  return {2, redis.call('HGET', KEYS[5], 'reserved_tokens'),
              redis.call('HGET', KEYS[5], 'actual_tokens'),
              redis.call('HGET', KEYS[5], 'refunded_tokens'),
              redis.call('HGET', KEYS[5], 'used_tokens'),
              redis.call('HGET', KEYS[5], 'used_calls'),
              redis.call('HGET', KEYS[5], 'used_user_tokens'),
              redis.call('HGET', KEYS[5], 'warn_new'),
              redis.call('HGET', KEYS[5], 'over_quota')}
end
local reserved = tonumber(redis.call('HGET', KEYS[1], 'tokens'))
local delta = tonumber(ARGV[1]) - reserved          -- 实际 - 预占，负数即退款
local new_tokens = tonumber(redis.call('HINCRBY', KEYS[2], 'tokens', delta))
if new_tokens < 0 then redis.call('HSET', KEYS[2], 'tokens', 0); new_tokens = 0 end
redis.call('DEL', KEYS[1])                          -- 预占删除后，重放只剩标记这一条路
set_field(KEYS[5], 'org_id', ARGV[7]) ...           -- 逐字段写入首次结果
redis.call('EXPIRE', KEYS[5], marker_ttl)
```

返回 `{status, reserved, actual, refunded, used, calls, user, warn_new, over_quota}`，`status`：`1` 首次结算成功、`2` 命中标记的重放、`0` 预占不存在。

- 重放不重新计算：`quota_service.settle` 先查标记，命中就按标记里的首次结果返回同一份 JSON（`status` 仍是 `settled`），不重复退款、不重复写用户计数、不重复发预警。
- 并发同 id：两个线程同时结算同一预占，Lua 串行执行，先到者写标记，后到者命中标记返回 `status 2`，最终只有一个 200 语义（两份完全相同的响应体）。
- 退款下限：`delta` 为负时 `HINCRBY` 后若小于 0 会被夹回 0，因此正常流程与异常重放都不会出现负计数。
- 标记到期后再次重放会因预占已删返回 409 `RESERVATION_NOT_FOUND`；`GW_SETTLE_MARKER_TTL_SECONDS` 默认 7 天，覆盖调用方重试窗口。

调用次数只在预占时 +1，结算不回退，这样「一次调用」与「一次计费」严格一一对应。

## 6. 接口与 curl 示例

鉴权分两条通道：

- **管理接口**（`GET/PUT/DELETE /api/gw/quotas*`、`GET /api/gw/events`）只认 `Authorization: Bearer <GW_ADMIN_TOKEN>`；缺失 → 401 `UNAUTHENTICATED`，错误令牌 → 403 `FORBIDDEN`。审计里的操作人来自 `GW_ADMIN_OPERATOR`，不是请求头。
- **推理接口**（`/api/gw/inference/*`）的用户身份 `X-User-Id` / `X-Org-Id` / `X-Site-Id` 由下游网关在鉴权后注入，本服务只把这些头当数据范围使用，**不把它们当角色凭证**；`X-Roles` 完全不被读取。生产由 S2-IAM 解析令牌后注入。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/gw/quotas` | 当前租户的活动配额列表（管理员） |
| PUT | `/api/gw/quotas/{feature_code}` | 新建或更新配额，写审计（管理员） |
| DELETE | `/api/gw/quotas/{feature_code}` | 软删除，写审计（管理员） |
| GET | `/api/gw/quotas/{feature_code}/usage?user_id=` | 当前窗口用量（管理员） |
| POST | `/api/gw/inference/reserve` | 调用前原子预占 |
| POST | `/api/gw/inference/settle` | 调用后结算（幂等） |
| POST | `/api/gw/inference/complete` | 预占 → 上游桩 → 结算 的串联演示 |
| GET | `/api/gw/events?topic=` | 读取事件总线桩（管理员） |
| GET | `/healthz` | 存活检查 |

以下命令与输出为一台演示实例（<host>:<port>，独立库与 Redis db 12）上的原样记录，`-w` 打印状态码；示例 JSON 在 `examples/` 下。

### 6.1 新建配额（管理员 Bearer）

```bash
curl -s -X PUT "http://<host>:<port>/api/gw/quotas/ai.summary" -H "Content-Type: application/json" \
  -H "Authorization: Bearer $GW_ADMIN_TOKEN" \
  -H "X-Org-Id: 11111111-1111-1111-1111-111111111111" \
  -H "X-Site-Id: 22222222-2222-2222-2222-222222222222" \
  --data-binary "@examples/quota.json"
```

```json
{"id":"ad49bfec-b02a-4f3a-8030-89b4f341e2a8","org_id":"11111111-1111-1111-1111-111111111111","site_id":"22222222-2222-2222-2222-222222222222","feature_code":"ai.summary","period":"day","token_limit":1000,"call_limit":2,"per_user_daily_tokens":900,"warn_ratio":0.8,"hard_reject":true,"created_at":"2026-12-06T11:44:49.841965+08:00","created_by":"gateway-admin","updated_at":"2026-12-06T11:44:49.987292+08:00"}
HTTP 200
```

`created_at` / `updated_at` 带 `+08:00`，因为 `GW_QUOTA_TZ=Asia/Shanghai`；`created_by` 是 `GW_ADMIN_OPERATOR`，不是客户端头。

### 6.2 预占 400 token（第一次调用）

```bash
curl -s -X POST "http://<host>:<port>/api/gw/inference/reserve" -H "Content-Type: application/json" \
  -H "X-User-Id: u-member-42" -H "X-Org-Id: 11111111-1111-1111-1111-111111111111" \
  -H "X-Site-Id: 22222222-2222-2222-2222-222222222222" \
  --data-binary "@examples/reserve.json"
```

```json
{"reservation_id":"9d401c70-a047-4782-9a31-3a9535473127","feature_code":"ai.summary","period":"day","window":"2026-12-06","window_start":"2026-12-06T00:00:00+08:00","reset_at":"2026-12-07T00:00:00+08:00","reserved_tokens":400,"reserved_calls":1,"token_limit":1000,"call_limit":2,"per_user_daily_tokens":900,"used_tokens":400,"used_calls":1,"used_user_tokens":400,"over_quota":false,"warning_emitted":false}
HTTP 200
```

`reserved_tokens = 400` 是 `prompt_tokens(0) + max_tokens(400)`；`reset_at` 是下一个日窗口起点。

### 6.3 再预占 400：800 / 1000 = 80%，触发一次预警

```json
{"reservation_id":"033700b9-5ed0-4843-bf1c-ee07f2289cdf","feature_code":"ai.summary","period":"day","window":"2026-12-06","window_start":"2026-12-06T00:00:00+08:00","reset_at":"2026-12-07T00:00:00+08:00","reserved_tokens":400,"reserved_calls":1,"token_limit":1000,"call_limit":2,"per_user_daily_tokens":900,"used_tokens":800,"used_calls":2,"used_user_tokens":800,"over_quota":false,"warning_emitted":true}
HTTP 200
```

`used_calls=2` 说明调用次数同样被原子累加；`warning_emitted=true` 只在这一步出现，同窗口后续调用会命中 `warned` 键而返回 `false`。

### 6.4 结算：实际用量 20 + 100 = 120，退回 280

```bash
curl -s -X POST "http://<host>:<port>/api/gw/inference/settle" -H "Content-Type: application/json" \
  -H "X-User-Id: u-member-42" -H "X-Org-Id: 11111111-1111-1111-1111-111111111111" \
  -H "X-Site-Id: 22222222-2222-2222-2222-222222222222" \
  --data-binary '{"reservation_id":"033700b9-5ed0-4843-bf1c-ee07f2289cdf","actual_prompt_tokens":20,"actual_completion_tokens":100}'
```

```json
{"reservation_id":"033700b9-5ed0-4843-bf1c-ee07f2289cdf","status":"settled","reserved_tokens":400,"actual_tokens":120,"refunded_tokens":280,"used_tokens":520,"used_calls":2,"used_user_tokens":520,"over_quota":false,"warning_emitted":false}
HTTP 200
```

同一 `reservation_id` 再结算一次，返回与上面逐字段相同的 JSON（`status` 仍是 `settled`，`refunded_tokens` 不会变成 560）：

```json
{"reservation_id":"033700b9-5ed0-4843-bf1c-ee07f2289cdf","status":"settled","reserved_tokens":400,"actual_tokens":120,"refunded_tokens":280,"used_tokens":520,"used_calls":2,"used_user_tokens":520,"over_quota":false,"warning_emitted":false}
HTTP 200
```

`examples/settle.json` 是同样结构的模板，`reservation_id` 需替换为真实预占 id。

### 6.5 查用量（管理员）

```bash
curl -s "http://<host>:<port>/api/gw/quotas/ai.summary/usage?user_id=u-1001" \
  -H "Authorization: Bearer $GW_ADMIN_TOKEN" \
  -H "X-Org-Id: 11111111-1111-1111-1111-111111111111" \
  -H "X-Site-Id: 22222222-2222-2222-2222-222222222222"
```

```json
{"feature_code":"ai.summary","period":"day","window":"2026-12-06","window_start":"2026-12-06T00:00:00+08:00","reset_at":"2026-12-07T00:00:00+08:00","token_limit":1000,"call_limit":2,"per_user_daily_tokens":900,"warn_ratio":0.8,"hard_reject":true,"used_tokens":520,"used_calls":2,"used_user_tokens":520,"warning_emitted":true}
HTTP 200
```

### 6.6 第三次调用：call_limit=2 已用尽，硬超额 429

```json
{"code":"QUOTA_EXCEEDED","message":"feature quota exceeded (call_limit)","request_id":"req_eb9cf162f57b464c","reset_at":"2026-12-07T00:00:00+08:00","detail":{"feature_code":"ai.summary","period":"day","reason":"call_limit","reset_at":"2026-12-07T00:00:00+08:00","token_limit":1000,"call_limit":2,"used_tokens":520,"used_calls":2,"requested_tokens":10,"requested_calls":1}}
HTTP 429
```

响应同时带 `Retry-After`（距 `reset_at` 的秒数）。`reset_at` 是下一个周期起点，带时区偏移。

### 6.7 预警事件只发一次

```bash
curl -s "http://<host>:<port>/api/gw/events?topic=gw.quota.warning" \
  -H "Authorization: Bearer $GW_ADMIN_TOKEN" \
  -H "X-Org-Id: 11111111-1111-1111-1111-111111111111" \
  -H "X-Site-Id: 22222222-2222-2222-2222-222222222222"
```

```json
{"count":1,"items":[{"event_id":"7682bc2d-f958-4c26-93d2-f5e91eb4c148","topic":"gw.quota.warning","occurred_at":"2026-12-06T03:44:50.674274+00:00","org_id":"11111111-1111-1111-1111-111111111111","site_id":"22222222-2222-2222-2222-222222222222","feature_code":"ai.summary","period":"day","window":"2026-12-06","used_tokens":800,"token_limit":1000,"warn_ratio":0.8,"threshold_tokens":800,"reset_at":"2026-12-07T00:00:00+08:00","request_id":"req_1d8c27fe2e814dc2"}]}
HTTP 200
```

后续 6.4 的结算把用量从 800 退到 520、6.5 也未再触发，仍然只有 1 条事件。`tests/test_warning.py::test_warning_fires_once_when_usage_crosses_the_ratio` 覆盖 500 → 750 → 810 → 860 四次调用只发 1 次。

### 6.8 管理鉴权：缺令牌 401、错令牌 403

```json
{"code":"UNAUTHENTICATED","message":"missing bearer token","request_id":"req_ad9ce698b7fc4653"}
HTTP 401
```

```json
{"code":"FORBIDDEN","message":"invalid gateway administrator token","request_id":"req_31cbbf14558242ba"}
HTTP 403
```

伪造 `X-Roles: gateway_admin` 不会改变结果，服务根本不读这个头（`test_admin_api.py::test_forged_role_header_does_not_grant_admin`）。

### 6.9 非法 period：422

```json
{"code":"VALIDATION_ERROR","message":"request payload failed validation","request_id":"req_ce96ef7d00484dbc","detail":[{"loc":["body","period"],"msg":"Input should be 'day' or 'month'","type":"literal_error"}]}
HTTP 422
```

### 6.10 错误码

| HTTP | code | 场景 |
| --- | --- | --- |
| 400 | `USER_ID_REQUIRED` / `INVALID_IDENTITY` | 配额要求按用户限额但没传 `user_id`；身份头不是 UUID |
| 401 | `UNAUTHENTICATED` | 管理接口缺 Bearer 令牌；推理接口缺 `X-User-Id` / `X-Org-Id` / `X-Site-Id` |
| 403 | `FORBIDDEN` | Bearer 令牌错误；实例未配置 `GW_ADMIN_TOKEN` |
| 404 | `QUOTA_NOT_CONFIGURED` | 该功能没有活动配额（含已软删除） |
| 409 | `RESERVATION_NOT_FOUND` / `QUOTA_CONFLICT` | 预占已结算且幂等标记已过期、或不存在；并发配置写冲突 |
| 422 | `VALIDATION_ERROR` | 参数校验失败（period、负数、warn_ratio 越界等） |
| 429 | `QUOTA_EXCEEDED` | 硬超额，`detail.reason` ∈ `token_limit` / `call_limit` / `per_user_daily_tokens` |
| 503 | `QUOTA_BACKEND_UNAVAILABLE` | Redis 不可用，宁可失败也不放行 |

所有错误响应都带 `request_id`；429 顶层额外带 `reset_at`。

## 7. 对接点与桩契约

本仓库依赖三个外部能力，全部用接口桩实现，替换点各自单一：

### 7.1 管理鉴权与身份（对应 S2-IAM）

`app/services/identity.py::require_admin`：

```python
expected = settings.admin_token
scheme, _, token = authorization.partition(' ')
if scheme.lower() != 'bearer' or not token: 401 UNAUTHENTICATED
if not hmac.compare_digest(token, expected): 403 FORBIDDEN
```

| 能力 | 桩实现 | 生产替换 |
| --- | --- | --- |
| 管理员令牌 | `GW_ADMIN_TOKEN` 环境变量，静态共享密钥 | 由 S2-IAM 解析访问令牌并注入管理员身份；本服务只校验令牌，不解析用户 |
| 租户/站点范围 | `X-Org-Id` / `X-Site-Id`（管理员请求也必须带） | 由 IAM 从令牌 claim 注入，禁止客户端直传 |
| 操作人 | `GW_ADMIN_OPERATOR`（默认 `gateway-admin`） | 用令牌里的 `sub`，写审计 `operator` |
| 推理用户 | `X-User-Id` / `X-Org-Id` / `X-Site-Id` 由下游网关注入 | 见下行 |

推理接口的 `get_principal` 只读取上面三个数据范围头，**不读 `X-Roles`**：角色/令牌校验发生在网关侧，本服务不把任何客户端头当授权依据。直接把本服务暴露到公网会绕过这层前提，必须置于网关之后。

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
bash scripts/run_tests.sh            # Windows 无 bash：powershell -File scripts/run_tests.ps1
```

也可以手动执行同样的步骤（`-s` 让并发用例的 print 不被 pytest 捕获）：

```bash
python -m alembic upgrade head
python -m pytest -v -s
```

`tests/conftest.py` 对测试库执行 `alembic downgrade base`（忽略空库报错）+ `alembic upgrade head`，每个用例前清空两张表并 `flushdb` 测试库 Redis，然后在空闲端口起真实 uvicorn，用 httpx 发真 HTTP 请求——测的是真 PG、真 Redis、真 ASGI 服务，不是 mock。它同时设置 `GW_ADMIN_TOKEN` 与 `GW_ADMIN_OPERATOR`，所以管理用例都走真实 Bearer 校验。

本机 `scripts/run_tests.ps1` 实跑尾部输出：

```text
[run_tests] python: Python 3.11.9
[run_tests] alembic upgrade head
[run_tests] pytest
...
======================== 44 passed in 61.85s (0:01:01) ========================
```

实测输出（44 个用例，保留 pytest 路径行以外的用例名与并发打印；本机中文目录在控制台按 GBK 解码显示为乱码，故省略路径行）：

```text
============================= test session starts =============================
collected 44 items

tests/test_admin_api.py::test_put_creates_quota_with_documented_defaults PASSED
tests/test_admin_api.py::test_put_defaults_apply_when_omitted PASSED
tests/test_admin_api.py::test_get_lists_only_active_quotas_of_the_tenant PASSED
tests/test_admin_api.py::test_put_without_bearer_token_is_401 PASSED
tests/test_admin_api.py::test_forged_role_header_does_not_grant_admin PASSED
tests/test_admin_api.py::test_wrong_bearer_token_is_403 PASSED
tests/test_admin_api.py::test_admin_reads_require_the_bearer_token PASSED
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
tests/test_concurrency.py::test_settling_the_same_reservation_concurrently_applies_once 
[idempotency] 5 concurrent settles of one reservation -> 200=5 other=0
[idempotency] all replies identical=True refunded=70 used=30
PASSED
tests/test_concurrency.py::test_mixed_concurrent_reserve_and_settle_conserves_the_counters 
[mixed-concurrency] 20 threads (settled=10, reserved_only=10) used=1400 expected=1400 refunded=600 expected_refund=600 calls=20
PASSED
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
tests/test_reserve_settle.py::test_over_usage_is_charged_extra_and_settlement_is_idempotent PASSED
tests/test_reserve_settle.py::test_settle_replay_creates_no_negative_counters PASSED
tests/test_reserve_settle.py::test_calls_are_counted_once_per_reservation PASSED
tests/test_reserve_settle.py::test_per_user_daily_limit_is_separate_from_the_feature_budget PASSED
tests/test_reserve_settle.py::test_complete_runs_reserve_call_settle_end_to_end PASSED
tests/test_soft_delete.py::test_deleted_row_stays_in_the_table_but_is_not_listed PASSED
tests/test_soft_delete.py::test_recreating_after_soft_delete_makes_a_new_active_row PASSED
tests/test_soft_delete.py::test_delete_unknown_feature_is_404 PASSED
tests/test_soft_delete.py::test_delete_requires_the_admin_bearer_token PASSED
tests/test_warning.py::test_warning_fires_once_when_usage_crosses_the_ratio PASSED
tests/test_warning.py::test_warning_flag_has_a_ttl_that_covers_the_window PASSED
tests/test_warning.py::test_warning_requires_admin_to_read PASSED

======================== 44 passed in 61.85s (0:01:01) ========================
```

并发用例的四个断言：

- 50 线程 Barrier 同时发预占，恰好 10 个 200、40 个 429，Redis 计数恰好 `tokens=100 calls=10`（每次预占 10 token / 1 call）；
- 20 线程各自「预占 50 → 结算实际 40」，最终 `used_tokens=800`、`used_calls=20`，说明退款没有丢失也没有重复；
- 5 线程同时结算同一预占：全部 200 且响应体逐字段相同（`refunded=70 used=30`），只扣一次；
- 混合并发 20 线程（10 个只预占、10 个预占后结算实际 40）：最终 `used=1400` 与 `Σ实际 + Σ未结算预占` 相等，`refunded=600` 与 `10 × (60 - 40)` 相等，调用数 20。

演示实例上 Redis 键的实测快照（采集时剩余 TTL；第二个预占尚未结算所以 `gw:resv:` 键仍在，幂等标记保留 7 天；未列出的字段为节省篇幅省略）：

```text
gw:quota:11111111-1111-1111-1111-111111111111:ai.summary:day:2026-12-06  type=hash ttl=43976 {'tokens': '520', 'calls': '2'}
gw:quota:11111111-1111-1111-1111-111111111111:ai.summary:day:2026-12-06:warned  type=string ttl=43976 value=1
gw:quota:user:11111111-1111-1111-1111-111111111111:ai.summary:2026-12-06:u-1001  type=string ttl=43976 value=520
gw:quota:settle:033700b9-5ed0-4843-bf1c-ee07f2289cdf  type=hash ttl=604548 {'used_user_tokens': '520', 'used_calls': '2', 'org_id': '11111111-1111-1111-1111-111111111111', 'reserved_tokens': '400', 'refunded_tokens': '280', 'used_tokens': '520', 'warn_new': '0', 'actual_tokens': '120', 'user_key': 'gw:quota:user:11111111-1111-1111-1111-111111111111:ai.summary:2026-12-06:u-1001', 'over_quota': '0'}
gw:resv:9d401c70-a047-4782-9a31-3a9535473127  type=hash ttl=6947 {'tokens': '400', 'user_tokens': '400', 'reset_at': '2026-12-07T00:00:00+08:00', 'feature_code': 'ai.summary', 'window': '2026-12-06'}
```

### 8.1 离线演示（无需 PG / Redis）

`scripts/demo_offline.py` 用 `fakeredis[lua]` 在进程内跑**同一份** `quota_service` 与 `reserve.lua` / `settle.lua`，只替换 Redis 连接和配额读取（`FakeSession.scalar` 返回一条 day 配额），因此不依赖 PostgreSQL、Redis 或网络，便于评审快速复现核心行为：

```bash
pip install -r requirements-dev.txt   # 追加 fakeredis[lua]==2.41.0
python scripts/demo_offline.py
```

本机实跑输出（固定 `token_limit=300 call_limit=5 warn_ratio=0.8`，`Asia/Shanghai`，脚本退出码 0）：

```text
offline demo: feature=ai.summary token_limit=300 call_limit=5 warn_ratio=0.8 tz=Asia/Shanghai
redis backend: fakeredis (in-memory, Lua via lupa), no server process

step 1: reserve  reserved= 107 used= 107 calls= 1 warning=False over_quota=False window=2026-12-06 reset_at=2026-12-07T00:00:00+08:00
step 2: settle   reserved= 107 actual=  40 refunded=  67 used=  40 calls= 1 warning=False over_quota=False
step 2b: replay  same reservation settled again -> refunded=67 used=40 identical=True (marker hit, no double refund)
step 3: reserve  reserved= 225 used= 265 calls= 2 warning=True over_quota=False window=2026-12-06 reset_at=2026-12-07T00:00:00+08:00
step 4: reserve  HTTP 429 QUOTA_EXCEEDED reason=token_limit reset_at=2026-12-07T00:00:00+08:00 retry_after=43326s
step 5: settle   reserved= 225 actual= 230 refunded=  -5 used= 270 calls= 2 warning=False over_quota=False
step 6: reserve  reserved=  12 used= 282 calls= 3 warning=False over_quota=False window=2026-12-06 reset_at=2026-12-07T00:00:00+08:00
step 7: reserve  HTTP 429 QUOTA_EXCEEDED reason=token_limit reset_at=2026-12-07T00:00:00+08:00 retry_after=43326s

events: gw.quota.warning count=1
event payload: {"feature_code": "ai.summary", "window": "2026-12-06", "used_tokens": 265, "token_limit": 300, "threshold_tokens": 240, "reset_at": "2026-12-07T00:00:00+08:00"}

offline assertions: reserve/settle/replay/warning/429/replay numbers all matched

redis: gw:quota:45cde1c3-761e-42b7-8b63-cad2c4918b35:ai.summary:day:2026-12-06 type=hash ttl=43446 {'tokens': '282', 'calls': '3'}
redis: gw:quota:45cde1c3-761e-42b7-8b63-cad2c4918b35:ai.summary:day:2026-12-06:warned type=string ttl=43446 value=1
redis: gw:quota:settle:2d2db81f-a81b-4fb0-aab2-f84fd2d03b04 type=hash ttl=604800 {'org_id': '45cde1c3-761e-42b7-8b63-cad2c4918b35', 'reserved_tokens': '225', 'actual_tokens': '230', 'refunded_tokens': '-5', 'used_tokens': '270', 'used_calls': '2', 'used_user_tokens': '0', 'warn_new': '0', 'over_quota': '0', 'user_key': ''}
redis: gw:quota:settle:4e3f6be4-1a84-4211-8c10-30d390490432 type=hash ttl=604800 {'org_id': '45cde1c3-761e-42b7-8b63-cad2c4918b35', 'reserved_tokens': '107', 'actual_tokens': '40', 'refunded_tokens': '67', 'used_tokens': '40', 'used_calls': '1', 'used_user_tokens': '0', 'warn_new': '0', 'over_quota': '0', 'user_key': ''}
redis: gw:resv:eab56df6-8bae-4571-99a3-f107366fbf15 type=hash ttl=7200 {'tokens': '12', 'user_tokens': '0', 'quota_key': 'gw:quota:45cde1c3-761e-42b7-8b63-cad2c4918b35:ai.summary:day:2026-12-06', 'user_key': '', 'warn_key': 'gw:quota:45cde1c3-761e-42b7-8b63-cad2c4918b35:ai.summary:day:2026-12-06:warned', 'token_limit': '300', 'warn_ratio': '0.8', 'quota_ttl': '43446', 'user_ttl': '43446', 'feature_code': 'ai.summary', 'org_id': '45cde1c3-761e-42b7-8b63-cad2c4918b35', 'user_id': '', 'period': 'day', 'window': '2026-12-06', 'reset_at': '2026-12-07T00:00:00+08:00'}
```

上面 `redis:` 各行是脚本最后的 `HGETALL/TTL` 快照（采集时剩余 TTL），脚本只对 key 名做隐藏前缀替换，其余字段原样打印。输出逐行对应：预占（提示词 27 字符 → 7 token，+ `max_tokens` 100）、少用退款（107 - 40 = 67）、重复结算命中标记（`identical=True`）、用量 265 跨过 240 阈值只发一次预警、硬拒绝 429（`reset_at=2026-12-07T00:00:00+08:00`）、实际用量超过预占时补扣 5（`refunded=-5`）、并发窗口键里 `tokens=282` 与 `calls=3` 一致累加。真实 PG + Redis 的 44 个集成用例仍以第 8 节为准。

## 9. 验收对照

| # | 需求 | 实现位置 | 测试用例 | 实测结果 |
| --- | --- | --- | --- | --- |
| 1 | `gw_feature_quotas` 表 + 统一审计字段 | `app/models/quota.py`、`alembic/versions/20261206_0001_create_gw_feature_quotas.py` | `test_migration.py::test_gw_feature_quotas_columns` | 通过；`alembic upgrade head` 输出见第 3 节 |
| 2 | period=day/month，warn_ratio 默认 0.8，hard_reject 默认 true | `app/schemas/quota.py`、`app/models/quota.py` | `test_admin_api.py::test_put_defaults_apply_when_omitted` | 通过（返回 `warn_ratio: 0.8`、`hard_reject: true`） |
| 3 | 调用前 Lua 原子预占 token + 调用次数 + 按用户日额度 | `app/lua/reserve.lua`、`quota_service.reserve` | `test_reserve_settle.py::test_prompt_is_estimated_into_the_reservation`、`::test_per_user_daily_limit_is_separate_from_the_feature_budget` | 通过（提示词 40 字符 → 预占 110 = 10 + 100；用户 80 后再要 30 → 429） |
| 4 | 并发预占不超卖 | `app/lua/reserve.lua`（检查与自增同一脚本） | `test_concurrency.py::test_fifty_concurrent_reservations_get_exactly_ten_slots` | 通过：`200=10 429=40 other=0`、`tokens=100 calls=10` |
| 5 | 结算多退少补、并发安全 | `app/lua/settle.lua`、`quota_service.settle` | `test_reserve_settle.py::test_under_usage_is_refunded_and_counters_match`、`::test_over_usage_is_charged_extra_and_settlement_is_idempotent` | 通过（预占 100 / 实际 30 → 退 70；预占 50 / 实际 120 → 补扣 70） |
| 6 | 结算幂等：重复/并发同 id 只生效一次且不出负计数 | `settle.lua` 的 `gw:quota:settle:{id}` 标记、`quota_service._settle_replay` | `test_reserve_settle.py::test_settle_replay_creates_no_negative_counters`、`test_concurrency.py::test_settling_the_same_reservation_concurrently_applies_once` | 通过（5 次重放后 `tokens=20 calls=1`，标记 `refunded=-480` 不被二次扣；5 并发全部 200 且响应体相同 `refunded=70 used=30`） |
| 7 | 日/月窗口键与覆盖窗口的 TTL | `app/services/scripts.py`、`app/core/timeutil.py`、`quota_service._ttl` | `test_warning.py::test_warning_flag_has_a_ttl_that_covers_the_window` | 通过（`0 < ttl <= 86520`，即窗口剩余 + 120 秒宽限） |
| 8 | 硬超额 429 + `QUOTA_EXCEEDED` + `reset_at` | `quota_service.reserve`、`app/core/errors.py` | `test_reject.py::test_429_contains_reset_at_at_next_day_start`、`::test_call_limit_rejects_the_eleventh_call`、`::test_month_period_resets_at_first_day_of_next_month` | 通过；`reset_at` 等于次日 00:00 / 次月 1 日 00:00（`+08:00`），实测见 6.6 |
| 9 | 软超额放行并标记 over_quota | `reserve.lua`（`over=1` 分支） | `test_reject.py::test_hard_reject_false_passes_through_and_marks_over_quota` | 通过（200，`over_quota: true`，`used_tokens 120 > limit 100`） |
| 10 | 首次跨 warn_ratio 每周期只发一次 `gw.quota.warning` | `reserve.lua` 的 `SET NX`、`quota_service._emit_warning`、`app/services/event_bus.py` | `test_warning.py::test_warning_fires_once_when_usage_crosses_the_ratio` | 通过（500/750 不触发，810 触发一次，860 不再触发；事件里 `threshold_tokens=800`） |
| 11 | GET / PUT 管理接口，仅网关管理员可写（Bearer，不信客户端角色头） | `app/api/quotas.py`、`identity.require_admin` | `test_admin_api.py::test_put_without_bearer_token_is_401`、`::test_wrong_bearer_token_is_403`、`::test_forged_role_header_does_not_grant_admin`、`::test_admin_reads_require_the_bearer_token` | 通过（缺令牌 401、错令牌 403、伪造 `X-Roles: gateway_admin` 仍 401；读接口同样要令牌） |
| 12 | 写入校验 period 枚举 / 非负 / warn_ratio 0~1 | `app/schemas/quota.py`（`Literal`、`ge`、`le`） | `test_admin_api.py::test_put_rejects_invalid_payload`（6 组参数） | 通过（全部 422 `VALIDATION_ERROR`） |
| 13 | 变更写审计（前后值 / 操作人 / 时间 / request_id） | `app/services/audit.py`、`upsert_quota`、`soft_delete_quota` | `test_admin_api.py::test_update_writes_before_and_after_audit` | 通过（`action=update`，before/after 均落库，`operator=gateway-admin`，`request_id=req-audit-001`） |
| 14 | 软删除后不再生效 | `soft_delete_quota`、`_active_quota`、部分唯一索引 | `test_soft_delete.py`、`test_reject.py::test_soft_deleted_quota_is_not_enforced` | 通过（行保留 `deleted_at`，列表为空，重建生成新行，预占 → 404） |
| 15 | 混合并发下用量守恒 | `reserve.lua` + `settle.lua` | `test_concurrency.py::test_mixed_concurrent_reserve_and_settle_conserves_the_counters` | 通过：`used=1400 = Σ实际 400 + Σ未结算预占 1000`，`refunded=600`，`calls=20` |
| 16 | 无 PG/Redis 也能复现核心逻辑 | `scripts/demo_offline.py`、`requirements-dev.txt` | 脚本内 12 条断言，任一不符即退出码非 0 | 通过：真实输出见 8.1，退出码 0 |

## 10. 已知边界

1. **事件总线桩是进程内存储**：`GET /api/gw/events` 只返回本进程收到的事件，多 worker 部署时各自一份；跨进程的「只发一次」由 Redis 的 `SET NX` 保证，不受影响。进程重启后内存列表清空（需要留档就配置 `GW_EVENT_LOG_PATH`）。
2. **预警投递不是事务性的**：先抢 `SET NX` 再 `publish`。若进程在两步之间崩溃，本窗口的预警会丢。要严格保证需换成「Redis Stream 队列 + 消费确认」，本单按接口桩的定位留作集成时替换。
3. **提示词 token 是确定性估算**（字符数 / 4，向上取整），不是分词器结果；调用方可以传 `prompt_tokens` 显式覆盖估算值。预占偏差由结算的多退少补兜住。
4. **结算按预占快照的 limit 判定**：在途请求不受配置变更或软删除影响；反过来，管理员改小 limit 后已经预占的请求仍按旧 limit 结算。
5. **软删除再重建会沿用同一窗口的计数**，因为键只由 `org + feature + period + window` 决定。若业务上要求「重建即清零」，需要在软删除时显式删除对应 Redis 键（本单未做，避免误删其他在途预占的计数）。
6. **管理鉴权是单把静态共享密钥**：`GW_ADMIN_TOKEN` 无轮换、无过期、无按人审计，靠部署侧保密；生产由 S2-IAM 解析令牌后注入。推理接口的身份头同样是网关注入约定，服务本身不校验，必须置于网关之后，不能直接暴露公网。
7. 未引入 Docker 与前端；`var/` 与 `.venv/` 已在 `.gitignore` 中。

## 11. 版本与兼容性说明

- 在 Redis **3.0.504** 实跑通过：脚本避免多字段 `HSET`、避免 `cjson`、返回扁平数组；结算幂等标记用逐字段 `HSET` + `EXPIRE`。
- PostgreSQL **16.16** 实跑通过；`gen_random_uuid()` 来自内置 `pgcrypto`（PG13+ 可用 `gen_random_uuid`，本单已在 16 上验证）。
- Python **3.11.9**；依赖钉在 `requirements.txt`，离线演示依赖 `requirements-dev.txt` 的 `fakeredis[lua]==2.41.0`（自带 `lupa`，Lua 5.1 兼容）。