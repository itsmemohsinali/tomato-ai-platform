-- Admits one request: revocation, per-key requests per minute (GCRA), team budget reservation.
--
-- KEYS: 1 revoked marker, 2 rate-limit TAT, 3 budget hash, 4 reservation hash
--       (all share the team hash tag, so the script touches one cluster slot)
-- ARGV: 1 rpm (0 = no limit), 2 rupee limit in micro-INR (-1 = none), 3 token limit (-1 = none),
--       4 strict ("1" | "0"), 5 estimated cost in micro-INR, 6 estimated tokens,
--       7 reservation field (trace id), 8 reservation TTL in ms
-- Returns one of:
--   {"revoked"}
--   {"rate_limited", retry_after_ms, reset_ms}
--   {"budget_exceeded", "micro_inr" | "tokens"}
--   {"ok", remaining_requests (-1 = no limit), reset_ms, reserved_micro_inr, reserved_tokens}
--
-- Nothing is written unless every check passes, so a refused request uses no rate-limit slot
-- and reserves nothing. Large numbers are written with %.0f: tostring() would switch to
-- scientific notation and lose digits.

local revoked_key, rate_key, budget_key, reservations_key = KEYS[1], KEYS[2], KEYS[3], KEYS[4]
local rpm = tonumber(ARGV[1])
local limit_micro_inr = tonumber(ARGV[2])
local limit_tokens = tonumber(ARGV[3])
local is_strict = ARGV[4] == '1'
local estimate_micro_inr = tonumber(ARGV[5])
local estimate_tokens = tonumber(ARGV[6])
local reservation_field = ARGV[7]
local reservation_ttl_ms = tonumber(ARGV[8])

if redis.call('EXISTS', revoked_key) == 1 then
  return {'revoked'}
end

local time = redis.call('TIME')
local now_us = tonumber(time[1]) * 1000000 + tonumber(time[2])

-- GCRA keeps one "theoretical arrival time" per key. Each request pushes it one interval
-- forward; a request is allowed while that time stays within one burst of now.
local remaining, reset_ms, new_tat = -1, 0, nil
if rpm > 0 then
  local interval_us = math.ceil(60000000 / rpm)
  local burst_us = interval_us * rpm
  local tat = tonumber(redis.call('GET', rate_key) or now_us)
  if tat < now_us then
    tat = now_us
  end
  new_tat = tat + interval_us
  local allowed_at = new_tat - burst_us
  if allowed_at > now_us then
    return {'rate_limited', math.ceil((allowed_at - now_us) / 1000), math.ceil((tat - now_us) / 1000)}
  end
  remaining = math.floor((now_us + burst_us - new_tat) / interval_us)
  reset_ms = math.ceil((new_tat - now_us) / 1000)
end

local reserve_micro_inr, reserve_tokens = 0, 0
if limit_micro_inr >= 0 or limit_tokens >= 0 then
  local spent = redis.call('HMGET', budget_key, 'spent_micro_inr', 'spent_tokens')
  local held_micro_inr, held_tokens = 0, 0
  for _, value in ipairs(redis.call('HVALS', reservations_key)) do
    local micro_inr, tokens = string.match(value, '^(%d+) (%d+)$')
    held_micro_inr = held_micro_inr + tonumber(micro_inr)
    held_tokens = held_tokens + tonumber(tokens)
  end

  local function reserve(limit, spent_value, held, estimate)
    local available = limit - (tonumber(spent_value) or 0) - held
    if available <= 0 or (is_strict and estimate > available) then
      return nil
    end
    return math.min(estimate, available)
  end

  if limit_micro_inr >= 0 then
    reserve_micro_inr = reserve(limit_micro_inr, spent[1], held_micro_inr, estimate_micro_inr)
    if reserve_micro_inr == nil then
      return {'budget_exceeded', 'micro_inr'}
    end
  end
  if limit_tokens >= 0 then
    reserve_tokens = reserve(limit_tokens, spent[2], held_tokens, estimate_tokens)
    if reserve_tokens == nil then
      return {'budget_exceeded', 'tokens'}
    end
  end
end

if new_tat then
  redis.call('SET', rate_key, string.format('%.0f', new_tat), 'PX', reset_ms)
end
if reserve_micro_inr > 0 or reserve_tokens > 0 then
  redis.call('HSET', reservations_key, reservation_field,
    string.format('%.0f %.0f', reserve_micro_inr, reserve_tokens))
  -- Per-field expiry: a reservation left by a crashed replica disappears by itself.
  redis.call('HPEXPIRE', reservations_key, reservation_ttl_ms, 'FIELDS', 1, reservation_field)
end
return {'ok', remaining, reset_ms, reserve_micro_inr, reserve_tokens}
