-- Atomic settlement: refund or top-up the reservation to the real usage.
-- KEYS[1] reservation hash          gw:resv:{reservation_id}
-- KEYS[2] quota counter hash
-- KEYS[3] per-user daily key ('' when disabled)
-- KEYS[4] warning dedupe key
-- ARGV[1] actual total tokens (prompt + completion)
-- ARGV[2] token_limit
-- ARGV[3] warn_ratio
-- ARGV[4] quota window ttl (seconds)
-- ARGV[5] per-user daily ttl (seconds)
-- Returns {settled(0/1), status, tokens_after, calls_after, user_after, warn_new, over_quota}

local reserved_raw = redis.call('HGET', KEYS[1], 'tokens')
if not reserved_raw then
  return {0, 'already_settled', 0, 0, 0, 0, 0}
end

local reserved = tonumber(reserved_raw)
local reserved_user = tonumber(redis.call('HGET', KEYS[1], 'user_tokens') or '0')
local actual = tonumber(ARGV[1])
local delta = actual - reserved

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

return {1, 'ok', new_tokens, calls, new_user, warn_new, over}
