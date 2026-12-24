#!lua flags=allow-oom
-- A worker tidies the consumer group, which would otherwise keep a consumer for
-- every worker ever started. docs/job-store.md, "Idle consumers". Looking and
-- deleting are one step, because deleting a consumer that holds an entry would
-- lose it. allow-oom, as every script of a worker.
--
-- KEYS: 1 the job stream
-- ARGV: 1 the consumer group, 2 how long in milliseconds a consumer must have
--       been idle
--
-- Returns how many consumers were deleted.
local stream = KEYS[1]
local group, idle = ARGV[1], tonumber(ARGV[2])

local deleted = 0
for _, pairs_of_consumer in ipairs(redis.call('XINFO', 'CONSUMERS', stream, group)) do
  local consumer = {}
  for i = 1, #pairs_of_consumer, 2 do
    consumer[pairs_of_consumer[i]] = pairs_of_consumer[i + 1]
  end
  if consumer.pending == 0 and consumer.idle >= idle then
    redis.call('XGROUP', 'DELCONSUMER', stream, group, consumer.name)
    deleted = deleted + 1
  end
end
return deleted
