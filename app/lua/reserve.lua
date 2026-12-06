-- Atomic quota reservation.
-- KEYS[1] quota counter hash        gw:quota:{org}:{feature}:{period}:{window}
-- KEYS[2] per-user daily key        gw:quota:user:{org}:{feature}:{day}:{user}  ('' when disabled)
-- KEYS[3] warning dedupe key        <quota key>:warned
-- KEYS[4] reservation hash          gw:resv:{reservation_id}
-- ARGV[1] tokens to reserve (prompt estimate + max_tokens)
-- ARGV[2] calls to reserve (always 1)
-- ARGV[3] token_limit
-- ARGV[4] call_limit
-- ARGV[5] per_user_daily_tokens (0 = disabled)
-- ARGV[6] warn_ratio (0..1)
-- ARGV[7] hard_reject ('1' / '0')
-- ARGV[8] quota window ttl (seconds)
-- ARGV[9] per-user daily ttl (seconds)
-- ARGV[10] reservation ttl (seconds)
-- ARGV[11] feature_code
-- ARGV[12] org_id
-- ARGV[13] user_id ('' when anonymous)
-- ARGV[14] period
-- ARGV[15] window label
-- ARGV[16] window reset_at (ISO8601, informational)
--
-- Returns a flat array (Redis 3.0 cannot return nested tables):
-- {allowed(0/1), reason, tokens_after, calls_after, user_after, warn_new, over_quota}

local tokens = tonumber(ARGV[1])
local calls = tonumber(ARGV[2])
local token_limit = tonumber(ARGV[3])
local call_limit = tonumber(ARGV[4])
local user_limit = tonumber(ARGV[5])
local warn_ratio = tonumber(ARGV[6])
local hard_reject = ARGV[7] == '1'
local quota_ttl = tonumber(ARGV[8])
local user_ttl = tonumber(ARGV[9])
local resv_ttl = tonumber(ARGV[10])

local cur_tokens = tonumber(redis.call('HGET', KEYS[1], 'tokens') or '0')
local cur_calls = tonumber(redis.call('HGET', KEYS[1], 'calls') or '0')
local cur_user = 0
if KEYS[2] ~= '' then
  cur_user = tonumber(redis.call('GET', KEYS[2]) or '0')
end

local over = 0
local reason = 'ok'
if token_limit >= 0 and cur_tokens + tokens > token_limit then
  over = 1
  reason = 'token_limit'
end
if call_limit >= 0 and cur_calls + calls > call_limit then
  over = 1
  reason = 'call_limit'
end
if KEYS[2] ~= '' and user_limit > 0 and cur_user + tokens > user_limit then
  over = 1
  reason = 'per_user_daily_tokens'
end

if over == 1 and hard_reject then
  return {0, reason, cur_tokens, cur_calls, cur_user, 0, 1}
end

local new_tokens = tonumber(redis.call('HINCRBY', KEYS[1], 'tokens', tokens))
local new_calls = tonumber(redis.call('HINCRBY', KEYS[1], 'calls', calls))
if redis.call('TTL', KEYS[1]) < 0 then
  redis.call('EXPIRE', KEYS[1], quota_ttl)
end

local new_user = 0
if KEYS[2] ~= '' then
  new_user = tonumber(redis.call('INCRBY', KEYS[2], tokens))
  if redis.call('TTL', KEYS[2]) < 0 then
    redis.call('EXPIRE', KEYS[2], user_ttl)
  end
end

-- The reservation carries everything settlement needs (keys, limits, TTLs), so a
-- later config change or soft delete cannot corrupt an in-flight settlement.
-- HSET is called field by field: multi-field HSET only exists from Redis 4.0,
-- while production also supports Redis 3.x.
local function set_field(field, value)
  redis.call('HSET', KEYS[4], field, value)
end
set_field('tokens', tokens)
set_field('user_tokens', (KEYS[2] ~= '' and tokens or 0))
set_field('quota_key', KEYS[1])
set_field('user_key', KEYS[2])
set_field('warn_key', KEYS[3])
set_field('token_limit', token_limit)
set_field('warn_ratio', tostring(warn_ratio))
set_field('quota_ttl', quota_ttl)
set_field('user_ttl', user_ttl)
set_field('feature_code', ARGV[11])
set_field('org_id', ARGV[12])
set_field('user_id', ARGV[13])
set_field('period', ARGV[14])
set_field('window', ARGV[15])
set_field('reset_at', ARGV[16])
redis.call('EXPIRE', KEYS[4], resv_ttl)

local warn_new = 0
if token_limit > 0 and new_tokens >= token_limit * warn_ratio then
  if redis.call('SET', KEYS[3], '1', 'NX', 'EX', quota_ttl) then
    warn_new = 1
  end
end

return {1, reason, new_tokens, new_calls, new_user, warn_new, over}
