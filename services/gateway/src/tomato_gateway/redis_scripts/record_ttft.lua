-- Folds one time-to-first-token sample into the deployment's moving average.
-- KEYS: 1 stats key. ARGV: 1 sample_ms, 2 alpha (0..1], 3 ttl_ms.
-- Returns the new average as a string (Lua numbers would be truncated to integers).
-- An exponentially weighted average needs O(1) memory and follows a change within a few calls.
local sample = tonumber(ARGV[1])
local current = tonumber(redis.call('GET', KEYS[1]))
local average = sample
if current then
  average = current + tonumber(ARGV[2]) * (sample - current)
end
local encoded = string.format('%.1f', average)
redis.call('SET', KEYS[1], encoded, 'PX', ARGV[3])
return encoded
