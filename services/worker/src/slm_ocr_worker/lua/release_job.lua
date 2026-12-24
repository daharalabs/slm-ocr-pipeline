#!lua flags=allow-oom
-- A worker hands an entry back: any worker's next XAUTOCLAIM takes it at once,
-- with the delivery count the worker says, which leaves out the delivery handed
-- back. docs/job-store.md, "Handing a job back". The count is given, not taken
-- off here, so that running this twice does no more than once. allow-oom, so
-- that a full server still lets a worker stop.
--
-- KEYS: 1 the job stream
-- ARGV: 1 the consumer group, 2 the entry's ID, 3 the consumer,
--       4 the claim idle time in milliseconds, 5 the delivery count to leave
--
-- Returns 1, or 0 when the entry is not pending for this consumer, and then
-- nothing is written.
local stream = KEYS[1]
local group, entry, consumer, claim_idle = ARGV[1], ARGV[2], ARGV[3], ARGV[4]
local count = ARGV[5]

local held = redis.call('XPENDING', stream, group, entry, entry, 1)
if #held == 0 or held[1][2] ~= consumer then
  return 0
end
redis.call('XCLAIM', stream, group, consumer, 0, entry, 'IDLE', claim_idle,
  'RETRYCOUNT', count, 'JUSTID')
return 1
