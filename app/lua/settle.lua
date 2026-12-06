-- Atomic settlement: refund or top-up the reservation to the real usage,
-- guarded by a persistent settlement marker so a replay returns the first
-- result instead of refunding twice.
-- KEYS[1] reservation hash          gw:resv:{reservation_id}
-- KEYS[2] quota counter hash
-- KEYS[3] per-user daily key ('' when disabled)
-- KEYS[4] warning dedupe key
-- KEYS[5] settlement marker hash    gw:quota:settle:{reservation_id}
-- ARGV[1] actual total tokens (prompt + completion)
-- ARGV[2] token_limit
-- ARGV[3] warn_ratio
-- ARGV[4] quota window ttl (seconds)
-- ARGV[5] per-user daily ttl (seconds)
-- ARGV[6] settlement marker ttl (seconds)
-- ARGV[7] org_id, stored for replay authorisation
-- Returns {status, reserved, actual, refunded, tokens_after, calls_after,
--          user_after, warn_new, over_quota}
-- status: 2 = replay of the first settlement (marker hit)
--         1 = first settlement applied
--         0 = unknown/expired reservation

local function num(value)
  if value == false or value == nil then
    return 0
  end
  return tonumber(value)
end

if redis.call('EXISTS', KEYS[5]) == 1 then
  local m = redis.call('HMGET', KEYS[5], 'reserved_tokens', 'actual_tokens',
    'refunded_tokens', 'used_tokens', 'used_calls', 'used_user_tokens',
    'warn_new', 'over_quota')
  return {2, num(m[1]), num(m[2]), num(m[3]), num(m[4]), num(m[5]),
    num(m[6]), num(m[7]), num(m[8])}
end

local reserved_raw = redis.call('HGET', KEYS[1], 'tokens')
if not reserved_raw then
  return {0, 0, 0, 0, 0, 0, 0, 0, 0}
end

local reserved = tonumber(reserved_raw)
local reserved_user = tonumber(redis.call('HGET', KEYS[1], 'user_tokens') or '0')
local actual = tonumber(ARGV[1])
local delta = actual - reserved
local refunded = reserved - actual

local new_tokens = tonumber(redis.call('HINCRBY', KEYS[2], 'tokens', delta))
if new_tokens < 0 then
  redis.call('HSET', KEYS[2], 'tokens', 0)
  new_tokens = 0
end

local new_user = 0
if KEYS[3] ~= '' then
  local user_delta = actual - reserved_user
  new_user = tonumber(redis.call('INCRBY', KEYS[3], user_delta))
  if new_user < 0 then
    redis.call('SET', KEYS[3], 0)
    new_user = 0
  end
  if redis.call('TTL', KEYS[3]) < 0 then
    redis.call('EXPIRE', KEYS[3], ARGV[5])
  end
end

-- Deleting the reservation makes a repeated settlement a no-op (idempotent).
redis.call('DEL', KEYS[1])

local calls = tonumber(redis.call('HGET', KEYS[2], 'calls') or '0')
local over = 0
if tonumber(ARGV[2]) >= 0 and new_tokens > tonumber(ARGV[2]) then
  over = 1
end

local warn_new = 0
if tonumber(ARGV[2]) > 0 and new_tokens >= tonumber(ARGV[2]) * tonumber(ARGV[3]) then
  if redis.call('SET', KEYS[4], '1', 'NX', 'EX', ARGV[4]) then
    warn_new = 1
  end
end

-- Persist the first result. The marker is written in the same atomic step as
-- the counter update, so concurrent settlements of one reservation can only
-- apply once; every loser reads these values back.
-- HSET is called field by field because Redis 3.x has no multi-field HSET.
local function set_field(field, value)
  redis.call('HSET', KEYS[5], field, value)
end
set_field('org_id', ARGV[7])
set_field('reserved_tokens', reserved)
set_field('actual_tokens', actual)
set_field('refunded_tokens', refunded)
set_field('used_tokens', new_tokens)
set_field('used_calls', calls)
set_field('used_user_tokens', new_user)
set_field('warn_new', warn_new)
set_field('over_quota', over)
set_field('user_key', KEYS[3])
redis.call('EXPIRE', KEYS[5], ARGV[6])

return {1, reserved, actual, refunded, new_tokens, calls, new_user, warn_new, over}
