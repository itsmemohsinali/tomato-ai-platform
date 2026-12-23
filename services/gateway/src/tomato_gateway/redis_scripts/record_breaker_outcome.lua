-- Records one provider call outcome and applies the circuit breaker transitions atomically.
--
-- KEYS: 1 state hash, 2 window hash, 3 open marker, 4 probe slot (all share one hash tag)
-- ARGV: 1 outcome ("success" | "failure"), 2 probe token ("" when the call was not a probe),
--       3 window_s, 4 min_calls, 5 failure_rate_pct, 6 consecutive_failures,
--       7 cooldown_ms, 8 max_cooldown_ms, 9 probe_successes, 10 state_ttl_ms
-- Returns {state, transition}: state is closed | open | half_open; transition is opened |
-- reopened | closed | "" (none).
--
-- Open -> half-open needs no timer: the open marker expires after the cooldown, and a tripped
-- state hash without an open marker is half-open by definition.

local state_key, window_key, open_key, probe_key = KEYS[1], KEYS[2], KEYS[3], KEYS[4]
local is_success = ARGV[1] == 'success'
local probe_token = ARGV[2]
local window_s = tonumber(ARGV[3])
local min_calls = tonumber(ARGV[4])
local failure_rate_pct = tonumber(ARGV[5])
local consecutive_limit = tonumber(ARGV[6])
local cooldown_ms = tonumber(ARGV[7])
local max_cooldown_ms = tonumber(ARGV[8])
local probe_successes_needed = tonumber(ARGV[9])
local state_ttl_ms = tonumber(ARGV[10])

local function trip(cooldown, transition)
  redis.call('SET', open_key, '1', 'PX', cooldown)
  redis.call('DEL', window_key)
  redis.call('HSET', state_key, 'tripped', '1', 'cooldown_ms', cooldown,
    'probe_successes', 0, 'consecutive_failures', 0)
  redis.call('PEXPIRE', state_key, state_ttl_ms)
  return {'open', transition}
end

if probe_token ~= '' and redis.call('GET', probe_key) == probe_token then
  redis.call('DEL', probe_key)
end

-- Late outcomes of calls started before the trip change nothing while open.
if redis.call('EXISTS', open_key) == 1 then
  return {'open', ''}
end

if redis.call('HGET', state_key, 'tripped') == '1' then
  if probe_token == '' then
    return {'half_open', ''}
  end
  if not is_success then
    local doubled = tonumber(redis.call('HGET', state_key, 'cooldown_ms')) * 2
    return trip(math.min(doubled, max_cooldown_ms), 'reopened')
  end
  if redis.call('HINCRBY', state_key, 'probe_successes', 1) >= probe_successes_needed then
    redis.call('DEL', state_key, window_key)
    return {'closed', 'closed'}
  end
  redis.call('PEXPIRE', state_key, state_ttl_ms)
  return {'half_open', ''}
end

-- Closed: one bucket per second and outcome; the hash never holds more than two buckets per
-- second of the window, so summing it is O(window), not O(traffic).
local now = tonumber(redis.call('TIME')[1])
redis.call('HINCRBY', window_key, (is_success and 'ok:' or 'fail:') .. now, 1)
redis.call('PEXPIRE', window_key, (window_s + 1) * 1000)

local consecutive = 0
if is_success then
  redis.call('HDEL', state_key, 'consecutive_failures')
else
  consecutive = redis.call('HINCRBY', state_key, 'consecutive_failures', 1)
  redis.call('PEXPIRE', state_key, state_ttl_ms)
end

local calls, failures = 0, 0
local oldest_kept = now - window_s
local buckets = redis.call('HGETALL', window_key)
for i = 1, #buckets, 2 do
  local kind, second = string.match(buckets[i], '^(%a+):(%d+)$')
  if tonumber(second) <= oldest_kept then
    redis.call('HDEL', window_key, buckets[i])
  else
    local count = tonumber(buckets[i + 1])
    calls = calls + count
    if kind == 'fail' then
      failures = failures + count
    end
  end
end

if not is_success and (consecutive >= consecutive_limit
    or (calls >= min_calls and failures * 100 >= calls * failure_rate_pct)) then
  return trip(cooldown_ms, 'opened')
end
return {'closed', ''}
