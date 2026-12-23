-- Frees a half-open probe slot, but only if this request still holds it.
-- KEYS: 1 probe slot. ARGV: 1 probe token. Returns 1 when released, else 0.
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('DEL', KEYS[1])
end
return 0
