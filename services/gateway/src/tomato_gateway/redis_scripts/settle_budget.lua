-- Charges a finished request: frees its reservation and adds what it actually used.
--
-- KEYS: 1 budget hash, 2 reservation hash (same team hash tag)
-- ARGV: 1 reservation field (trace id), 2 cost in micro-INR, 3 tokens,
--       4 budget hash expiry (unix ms: end of the period plus the retention margin)
-- Runs for every admitted request, with or without a budget, so spend is always counted.

redis.call('HDEL', KEYS[2], ARGV[1])
local cost_micro_inr, tokens = tonumber(ARGV[2]), tonumber(ARGV[3])
if cost_micro_inr > 0 then
  redis.call('HINCRBY', KEYS[1], 'spent_micro_inr', ARGV[2])
end
if tokens > 0 then
  redis.call('HINCRBY', KEYS[1], 'spent_tokens', ARGV[3])
end
if cost_micro_inr > 0 or tokens > 0 then
  redis.call('PEXPIREAT', KEYS[1], ARGV[4])
end
return 1
