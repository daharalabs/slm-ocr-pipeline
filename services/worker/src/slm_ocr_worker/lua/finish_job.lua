#!lua flags=allow-oom
-- A worker finishes a job: the result, the record, the document and the entry,
-- as one step. docs/job-store.md, "Finishing a job". allow-oom, so that a job
-- can always finish and free its document, however full the server is.
--
-- KEYS: 1 the job's record, 2 its document, 3 its result, 4 the job stream
-- ARGV: 1 the consumer group, 2 the entry's ID, 3 the job TTL in seconds,
--       4 'succeeded', 'partial' or 'failed', 5 finished_at,
--       6 the result's JSON or, for 'failed', the error message
--
-- Returns the status the job has now, or 'gone' when it has no record. A job
-- that is gone or had finished already only has its entry acknowledged and
-- deleted. An error reply means that nothing was written.
local record, document, result, stream = KEYS[1], KEYS[2], KEYS[3], KEYS[4]
-- The entry is deleted and then acknowledged, the last two steps, so that a
-- script refused part way leaves it pending (dead_letter_job.lua says why).
local group, entry, ttl = ARGV[1], ARGV[2], ARGV[3]
local outcome, finished_at, detail = ARGV[4], ARGV[5], ARGV[6]

local status = redis.call('HGET', record, 'status')
if not status or status == 'succeeded' or status == 'partial' or status == 'failed' then
  redis.call('XDEL', stream, entry)
  redis.call('XACK', stream, group, entry)
  return status or 'gone'
end

-- The contract's transitions: a queued job can only fail.
local has_result = outcome == 'succeeded' or outcome == 'partial'
local allowed = (status == 'running' and (has_result or outcome == 'failed'))
  or (status == 'queued' and outcome == 'failed')
if not allowed then
  return redis.error_reply('ERR a ' .. status .. ' job cannot become ' .. outcome)
end

if has_result then
  redis.call('SET', result, detail, 'EX', ttl)
  redis.call('HSET', record, 'status', outcome, 'finished_at', finished_at)
else
  redis.call('HSET', record, 'status', outcome, 'finished_at', finished_at,
    'error_code', 'processing_failed', 'error_message', detail)
end
redis.call('EXPIRE', record, ttl)
redis.call('DEL', document)
redis.call('XDEL', stream, entry)
redis.call('XACK', stream, group, entry)
return outcome
