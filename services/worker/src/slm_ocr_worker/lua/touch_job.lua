#!lua flags=allow-oom
-- A worker says it still holds an entry: its idle time goes back to zero, so
-- that no other worker takes it back. docs/job-store.md, "Heartbeats and
-- taking back". allow-oom, so that a full server takes no job from its worker.
--
-- KEYS: 1 the job stream
-- ARGV: 1 the consumer group, 2 the entry's ID, 3 the consumer,
--       4 '1' to set the delivery count back by one as well, else '0'
--
-- Returns 1, or 0 when the entry is not pending for this consumer, and then
-- nothing is written. Without '1' the delivery count is left as it is.
local stream = KEYS[1]
local group, entry, consumer, set_back = ARGV[1], ARGV[2], ARGV[3], ARGV[4]

local held = redis.call('XPENDING', stream, group, entry, entry, 1)
if #held == 0 or held[1][2] ~= consumer then
  return 0
end
if set_back == '1' then
  redis.call('XCLAIM', stream, group, consumer, 0, entry,
    'RETRYCOUNT', math.max(held[1][4] - 1, 0), 'JUSTID')
else
  redis.call('XCLAIM', stream, group, consumer, 0, entry, 'JUSTID')
end
return 1
