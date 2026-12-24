#!lua flags=allow-oom
-- A worker takes a job: queued to running. docs/job-store.md, "What a worker
-- does". allow-oom, so that a full server still lets a job start and finish.
--
-- KEYS: 1 the job's record, 2 the job stream
-- ARGV: 1 the consumer group, 2 the entry's ID, 3 started_at
--
-- Returns 'running' when the job is to be processed. A job that is 'gone' (no
-- record) or finished ('succeeded', 'partial', 'failed') is not: its entry is
-- acknowledged and deleted here, and that word is returned.
local record, stream = KEYS[1], KEYS[2]
-- The entry is deleted and then acknowledged, the last two steps, so that a
-- script refused part way leaves it pending (dead_letter_job.lua says why).
local group, entry, started_at = ARGV[1], ARGV[2], ARGV[3]

local status = redis.call('HGET', record, 'status')
if status == 'queued' then
  redis.call('HSET', record, 'status', 'running', 'started_at', started_at)
  return 'running'
end
if status == 'running' then
  return 'running'
end
if status and status ~= 'succeeded' and status ~= 'partial' and status ~= 'failed' then
  return redis.error_reply('ERR the job record has an unknown status')
end
redis.call('XDEL', stream, entry)
redis.call('XACK', stream, group, entry)
return status or 'gone'
