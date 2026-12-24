#!lua flags=allow-oom
-- A worker gives a job up: the record, the document, the dead-letter entry and
-- the stream entry, as one step. docs/job-store.md, "Giving a job up".
-- allow-oom, so that a job can always be given up, however full the server is.
--
-- KEYS: 1 the job stream, 2 the dead-letter stream, and, unless the entry names
--       no job, 3 the job's record and 4 its document
-- ARGV: 1 the consumer group, 2 the entry's ID, 3 the consumer, 4 the job TTL in
--       seconds, 5 the time now, 6 the reason, 7 the record's error message,
--       8 the dead-letter entry's message, 9 the dead-letter stream's MAXLEN
--
-- Returns 'lost' when the entry is not pending for this consumer, and then
-- nothing is written: a worker that lost its entry cannot fail the job another
-- is running. A job that has finished, or is 'gone' (no record), only has its
-- entry acknowledged and deleted, and that word is returned. Else it returns
-- 'dead_lettered': a queued or running job has failed; a record that is not a
-- job record is left as it is; either way the dead-letter entry holds the
-- entry's own fields and why it was given up.
local stream, dead_letters, record, document = KEYS[1], KEYS[2], KEYS[3], KEYS[4]
local group, entry, consumer, ttl = ARGV[1], ARGV[2], ARGV[3], ARGV[4]
local at, reason, error_message = ARGV[5], ARGV[6], ARGV[7]
local message, maxlen = ARGV[8], ARGV[9]

local held = redis.call('XPENDING', stream, group, entry, entry, 1)
if #held == 0 or held[1][2] ~= consumer then
  return 'lost'
end
local attempts = held[1][4]

-- XDEL before XACK, here as in every script: a script that errors keeps what it
-- has written. Refused at XDEL, as by an ACL, the entry is still pending, so a
-- worker takes it back and drops it. Acknowledged first, it would stay in the
-- stream for good, counted against the API's limit on unfinished jobs.
local function drop()
  redis.call('XDEL', stream, entry)
  redis.call('XACK', stream, group, entry)
end

local fails_record = false
if record then
  local kind = redis.call('TYPE', record).ok
  if kind == 'none' then
    drop()
    return 'gone'
  end
  if kind == 'hash' then
    local status = redis.call('HGET', record, 'status')
    if status == 'succeeded' or status == 'partial' or status == 'failed' then
      drop()
      return status
    end
    fails_record = status == 'queued' or status == 'running'
  end
end

-- The entry's own fields, the first 500 of them: Lua cannot pass XADD some
-- thousands of values, and no entry may be one that cannot be given up on.
local letter = redis.call('XRANGE', stream, entry, entry)
local held_fields = letter[1] and letter[1][2] or {}
local fields = {}
for i = 1, math.min(#held_fields, 1000) do
  fields[i] = held_fields[i]
end
for _, field in ipairs({
  'attempts', attempts, 'reason', reason, 'message', message,
  'consumer', consumer, 'at', at,
}) do
  fields[#fields + 1] = field
end
-- The XADD is the first write: a script that errors keeps what it has written,
-- and this one may be refused, as when the key holds another type. Refused, it
-- has written nothing, so the job is still to be given up on.
redis.call('XADD', dead_letters, 'MAXLEN', '~', maxlen, '*', unpack(fields))
if fails_record then
  redis.call('HSET', record, 'status', 'failed', 'finished_at', at,
    'error_code', 'processing_failed', 'error_message', error_message)
  redis.call('EXPIRE', record, ttl)
  redis.call('DEL', document)
end
drop()
return 'dead_lettered'
