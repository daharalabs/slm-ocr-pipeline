# Job store

The **job store** is where the Kubernetes **target** keeps each **document** and **job**, and how it hands jobs to workers: a [Valkey](adr/0008-valkey-for-the-job-store.md) server, reached over the Redis protocol, and the layout on it that this page describes.

Two programs follow this page: the [API](api.md), in Rust, and the [worker](worker.md), in Python. The worker's side of the layout is in place: its scripts, the module that runs them and [the loop](worker.md#how-a-job-moves-through-the-worker) that takes jobs with them. The [stand-in worker](contract.md#the-api-and-the-stand-in-worker), which runs the API's jobs without the layout model and an engine, does the part of the worker's work that a job's life needs, with the same scripts. A change to the layout changes this page and all of them in the same pull request, as a change to the HTTP interface changes [`contracts/`](https://github.com/daharalabs/slm-ocr-pipeline/tree/main/contracts/) first. Terms in **bold** are defined in [`GLOSSARY.md`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/GLOSSARY.md).

The store is one server. Its transactions and scripts span several keys, which Redis Cluster would put in different slots.

The server of [`compose.yaml`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/compose.yaml), for local work and tests, has no password. Only the host's loopback interface has its port published, but it is on Docker's default bridge, so any other container on that bridge can reach it at the container's address. The [cluster's server](kubernetes.md#the-job-store) has the default user off and [a user for each program](kubernetes.md#users), with only the commands and keys it needs.

## Keys

Every key starts with a prefix, `slm-ocr` unless configured otherwise (`API_KEY_PREFIX` for the API, `WORKER_KEY_PREFIX` for the worker). The API and the worker are given [the same one](#what-the-api-and-the-worker-are-given-alike).

| Key | Type | What it holds | Expiry |
|---|---|---|---|
| `slm-ocr:job:<job_id>` | hash | The [job record](#the-job-record) | The job TTL, from submission. The worker sets it again when the job finishes. |
| `slm-ocr:job:<job_id>:document` | string | The document's bytes as submitted, with no encoding, at most 10,485,760 | The job TTL, from submission. The worker deletes it when the job finishes. |
| `slm-ocr:job:<job_id>:result` | string | The result, as [`result.v1`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/contracts/result.v1.schema.json) JSON in UTF-8 | The job TTL, from when the job finishes |
| `slm-ocr:jobs` | stream | The [job stream](#the-job-stream): one entry for each unfinished job | None. An entry is deleted when its job is acknowledged. |
| `slm-ocr:jobs:dead` | stream | The **dead-letter stream**: one entry for each job [given up on](#giving-a-job-up) | None. Trimmed with `MAXLEN ~`. |

`<job_id>` is the job's ID, which matches the contract's pattern, `^[A-Za-z0-9_-]+$`. The API makes it a random UUID.

The job TTL is 24 hours by default (`API_JOB_TTL` for the API, `WORKER_JOB_TTL` for the worker). The two are given the same value.

Every per-job key has an expiry from the moment it is written. The two streams have none, because a stream that expired would take its unfinished jobs and its consumer group with it. They are bounded as described below.

## The job record

A hash. Every value is text in UTF-8, and a field that does not apply is absent.

| Field | Value | Written by | Present |
|---|---|---|---|
| `status` | `queued`, `running`, `succeeded`, `partial` or `failed` | The API writes `queued`, the worker the others | Always |
| `created_at` | A time | API | Always |
| `started_at` | A time | Worker | `running`, `succeeded`, `partial`, and a `failed` job that ran |
| `finished_at` | A time | Worker | `succeeded`, `partial`, `failed` |
| `error_code` | `processing_failed` | Worker | `failed` |
| `error_message` | Why the job failed, for people; not empty | Worker | `failed` |

A time is RFC 3339 in UTC with milliseconds, ending in `Z`, such as `2026-12-24T10:11:12.345Z`. A writer writes three fraction digits. The API drops any that are finer, and refuses a time that does not end in `Z`: Python's `datetime.isoformat` ends in `+00:00`, so it needs rewriting.

A hash is not a job record if its `status` is unknown, if `created_at` or another field its status has is missing, if it holds a field of the table that its status does not have, or if a value is not as the table says. The API answers a read of such a record with 500 `internal_error` and logs the job's ID. A field that is not in the table is ignored.

## Submitting a job

The API writes a job in two steps:

1. `SET` the document, with its expiry, unless [too many jobs are unfinished](#unfinished-jobs-are-limited) or the server is [short of memory](#memory), either of which refuses the submission before anything is written.
2. In one `MULTI`/`EXEC` transaction: `HSET` the record with `status` `queued` and `created_at`, `EXPIRE` the record, and `XADD` the job stream with `job_id`.

So an entry in the stream never exists without its record and its document. A failure between the two steps, or a transaction refused while its commands are queued, as a full server refuses it, leaves only a document, which expires.

Not every failed transaction is that clean, though the API answers 503 to all of them:

- A command that fails while the transaction runs does not undo the others. If `slm-ocr:jobs` stopped being a stream between the read of its length and the transaction, the record would be written as `queued` and no entry added. A submission that finds it not a stream at the start is refused by that read, before anything is written.
- A reply lost after `EXEC` ran (a timeout or a dropped connection) leaves the job queued in full, and a worker processes it.

In both cases the client never receives the `job_id`, and the job's keys expire.

## The job stream

- **Stream** `slm-ocr:jobs`. Each entry has one field, `job_id`.
- **Consumer group** `workers`, through which the workers read the stream.
- **Creating the group:** `XGROUP CREATE slm-ocr:jobs workers 0 MKSTREAM`, where an answer of `BUSYGROUP` is success. The group starts at `0`, not `$`, so that entries added before it existed are delivered.

The API and the worker each create the group at startup, so neither has to start first. A server that comes back empty has no group: the API's `/readyz` creates it again when it finds it missing. It looks first, with `XINFO GROUPS`, because a full server refuses `XGROUP CREATE` even when the group exists.

The job stream has no `MAXLEN`: trimming removes entries that no worker has read, and those jobs would be lost. Instead an entry is deleted when it is acknowledged, with `XACK` and `XDEL` in one of the worker's [scripts](#what-a-worker-does). The stream therefore holds only unfinished jobs: `XLEN` is the number of jobs unfinished, which the API [limits](#unfinished-jobs-are-limited) and the [autoscaler](kubernetes.md#scaling) reads, and `XLEN` less the group's pending count is the number waiting.

The group's `lag` is **not** that number. When an entry is deleted while an older one is still pending, as when a second worker finishes before the first, the server can report `lag` as null, and it stays null until a consumer reads past the deleted entry. The autoscaler reads neither it nor the number waiting but the jobs unfinished, `XLEN`: it needs a count of every job that needs a worker, those a worker holds among them ([ADR 0003](adr/0003-redis-streams-for-job-delivery.md#second-amendment-2026-12-25-autoscaling-reads-the-jobs-unfinished)).

The **dead-letter stream** `slm-ocr:jobs:dead` holds the jobs the worker [gave up on](#giving-a-job-up). It is trimmed with `MAXLEN ~`.

## What a worker does

Delivery is at least once ([ADR 0003](adr/0003-redis-streams-for-job-delivery.md)): an entry may be delivered again, to the same worker or another.

A worker writes a job's record, and changes an entry it holds, only through Lua scripts, which are part of the worker's package:

| Script | When | Keys | Arguments |
|---|---|---|---|
| [`start_job.lua`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/services/worker/src/slm_ocr_worker/lua/start_job.lua) | It has been handed an entry | record, job stream | group, entry ID, `started_at` |
| [`finish_job.lua`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/services/worker/src/slm_ocr_worker/lua/finish_job.lua) | It has an outcome | record, document, result, job stream | group, entry ID, job TTL in seconds, status, `finished_at`, and the result's JSON or, for `failed`, the error message |
| [`touch_job.lua`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/services/worker/src/slm_ocr_worker/lua/touch_job.lua) | An attempt is running: the [heartbeat](#heartbeats-and-taking-back) | job stream | group, entry ID, consumer, the delivery count to set, or empty to leave it |
| [`release_job.lua`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/services/worker/src/slm_ocr_worker/lua/release_job.lua) | It [hands a job back](#handing-a-job-back) | job stream | group, entry ID, consumer, `WORKER_CLAIM_IDLE` in milliseconds, the delivery count to leave |
| [`dead_letter_job.lua`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/services/worker/src/slm_ocr_worker/lua/dead_letter_job.lua) | It [gives a job up](#giving-a-job-up) | job stream, dead-letter stream, then, unless the entry names no job, record and document | group, entry ID, consumer, job TTL in seconds, the time now, reason, the record's error message, the dead-letter entry's message, `WORKER_DEAD_LETTER_MAXLEN` |
| [`delete_idle_consumers.lua`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/services/worker/src/slm_ocr_worker/lua/delete_idle_consumers.lua) | At startup and hourly, [to tidy the group](#idle-consumers) | job stream | group, idle time in milliseconds |

A script runs as one step, so it reads and writes by what it read, with no `WATCH`. It writes only an allowed transition, and it never creates a record, because a record written after the old one expired would have no `created_at` and no expiry. `HSET` on a record leaves its expiry as it is.

Every script is flagged `allow-oom`, so that it runs on a full server. Without the flag a job could not finish there: the server refuses `SET` and `HSET`, inside `MULTI` too, and `EXEC` then discards the whole transaction, the `DEL` of the document with it. Nothing would free memory until the keys expired. Anything else a worker comes to write that takes memory needs the flag too. A script is run by its hash, `EVALSHA`, and sent with `EVAL` when the server does not hold it, as after a restart. It is not sent with `SCRIPT LOAD`, which a full server refuses.

`start_job.lua` answers `running` when the job is to be processed. Any other answer, `gone` or a finished status, means there is nothing to do: the script has acknowledged and deleted the entry.

The worker reads replies as bytes, so that an entry holding bytes that are not UTF-8 cannot break the reading of an `XREADGROUP` or `XAUTOCLAIM` reply. An entry whose `job_id` is missing, or does not match the contract's pattern, is given up on as `malformed_entry`.

### Transitions

The allowed transitions are the contract's (`x-transitions` in [`openapi.yaml`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/contracts/openapi.yaml)):

| From | To | The script writes |
|---|---|---|
| `queued` | `running` | `status`, `started_at` |
| `queued` | `failed` | `status`, `finished_at`, `error_code`, `error_message` |
| `running` | `succeeded` or `partial` | `status`, `finished_at` |
| `running` | `failed` | `status`, `finished_at`, `error_code`, `error_message` |

A finished job (`succeeded`, `partial` or `failed`) never changes: handed one, either script only acknowledges and deletes the entry. A job handed over again while it is `running`, as after its worker died, stays `running` and keeps its `started_at`.

### Finishing a job

`finish_job.lua` does all of it in one step, so that a result exists whenever the status says it does:

1. for `succeeded` and `partial`, `SET` the result, with the job TTL;
2. `HSET` the record;
3. `EXPIRE` the record with the job TTL;
4. `DEL` the document;
5. `XACK` and `XDEL` the entry.

It answers with the status the job now has, or `gone`. A transition it does not allow is an error reply, and then nothing is written.

**The entry goes last.** A script that is refused part way, as for a permission the user lacks, keeps what it has written. So every script deletes the entry and then acknowledges it, as its last two steps: refused before them, or at `XDEL`, the entry is still pending, and a worker takes it back and ends what was left. Acknowledged first, an entry would stay in the stream for good and count against the [limit on unfinished jobs](#unfinished-jobs-are-limited).

**Finishing twice is harmless.** The first script to finish a job wins: any later finish, dead-letter or start of a finished job only acknowledges and deletes the entry. A job run by two workers at once, as when heartbeats are lost to a partition longer than `WORKER_CLAIM_IDLE`, ends with whichever finishes first. That is at-least-once delivery ([ADR 0003](adr/0003-redis-streams-for-job-delivery.md)).

### When a job's keys have expired

- **No record:** the job is gone. `start_job.lua` and `finish_job.lua` acknowledge and delete the entry, write nothing and answer `gone`.
- **A record, `queued` or `running`, but no document:** the worker ends the job as `failed` with `finish_job.lua`, whose `error_code` is `processing_failed`, and a message saying that the document expired before it was processed.

The worker reads a document through a storage interface, whose first backend is a `GET` of the document's key, so that an S3-compatible one fits later. Deleting the document stays part of `finish_job.lua` for this backend.

### Heartbeats and taking back

A job whose worker died is taken back by another. It is not a long idle time that says the worker is gone, but missed **heartbeats**:

- While an attempt runs, the worker runs `touch_job.lua` on its entry every `WORKER_HEARTBEAT` (10 seconds by default). The script checks that the entry is still pending for this consumer and claims it again for the same consumer with `XCLAIM … JUSTID`, which sets its idle time to zero and leaves its delivery count as it is. When the entry is no longer this consumer's it answers 0, and the worker ends the attempt and finishes nothing.
- Before it reads a new entry, a worker with a free slot looks for one entry idle longer than `WORKER_CLAIM_IDLE` (60 seconds by default, at least three heartbeats) with `XAUTOCLAIM slm-ocr:jobs workers <consumer> <idle> <cursor> COUNT 1`. One call examines at most ten pending entries, ten times `COUNT`, so it **follows the cursor** the reply holds until an entry comes back or the cursor returns to `0-0`. Taking an entry back moves it to this consumer and counts a delivery.
- After a heartbeat has failed, as in an outage, the worker touches every entry it holds before it takes any back. If one it holds comes back to it all the same, it starts no second attempt and touches the entry with the delivery count set to what it was when the entry was taken, so that the outage adds no attempt. If what comes back is an entry it is still trying to hand back, it first ends those tries, so that none releases the entry under the attempt to come, and then takes the job on again with the count set in the same way.

So a dead worker's job is taken back about a minute after its last heartbeat, however long the job, and a slow job whose worker is alive is not taken from it while its heartbeats reach the server. A job taken back while `running` stays `running` with its `started_at`.

### Attempts

An **attempt** is a delivery: the group's delivery count of the entry (`XPENDING`), which `XREADGROUP` and `XAUTOCLAIM` raise, and touching and handing back do not. With `WORKER_MAX_ATTEMPTS` at 3, an entry delivered a fourth time is given up on without being run, and an attempt that fails on the third is given up on at once.

How an attempt ends decides what follows:

| The attempt | Then |
|---|---|
| Answers `succeeded` or `partial` | Finished with its result |
| Answers `failed`: the pipeline refused the document, or every element failed | Finished as `failed`, with the pipeline's message |
| Makes a result over `WORKER_MAX_RESULT_BYTES` | Finished as `failed`, finally |
| Ends in a crash, or is refused an allocation under its memory cap | Given up on at once, as `crashed` or `memory_limit` |
| Passes its time limit or CPU cap, ends with another signal or with no usable answer, or loses its worker | Counted: the entry stays pending and is taken back, until `WORKER_MAX_ATTEMPTS` is reached and it is given up on as `attempts_exhausted` |
| Answers `failed` or `partial`, or runs out of time, and the engine is then not ready | Handed back, not counted |
| Cannot be started | Handed back, not counted, and the worker stops |

### Handing a job back

`release_job.lua` claims the entry again for the same consumer, if it is still that consumer's, with its idle time set to `WORKER_CLAIM_IDLE` and its delivery count set to the one the worker gives, one lower than it was. The next `XAUTOCLAIM` of any worker takes it at once and raises the count to what it was, so the interrupted attempt is not counted. A worker hands back what it holds when it stops with jobs still running, when the engine is not ready after an attempt, when the engine refuses its configuration and when its parse process cannot be started. So a job is never given up on because its workers were scaled down; but a handed-back entry is still pending, so only a running worker takes it.

The worker gives the count, to a hand-back as to a touch, and the script takes nothing off itself. So a call whose reply was lost can be made again: it sets the same count.

### Giving a job up

`dead_letter_job.lua` does it in one step, and only if the entry is still pending for the consumer that calls it, so that a worker that has lost its entry cannot fail the job its successor is running. Otherwise it answers `lost` and writes nothing.

The script writes the dead-letter entry first, so a key `slm-ocr:jobs:dead` that holds something other than a stream leaves the job as it was. That is a fault of the deployment, not of the job: a worker does not start over such a key, and one that meets it while running hands the job back and stops, naming the key.

| The job's record | What happens | Answer |
|---|---|---|
| `queued` or `running` | It becomes `failed` with `processing_failed` and a message that says the job was given up on and why; the document is deleted; the record's expiry is set to the job TTL; a dead-letter entry is added; the entry is acknowledged and deleted | `dead_lettered` |
| Finished, or gone | The entry is only acknowledged and deleted | The status, or `gone` |
| Not a job record: a key of another type, or an unknown status | The record is left as it is; a dead-letter entry is added; the entry is acknowledged and deleted | `dead_lettered` |
| None: the entry names no job | A dead-letter entry is added; the entry is acknowledged and deleted | `dead_lettered` |

A dead-letter entry holds the entry's own fields, `job_id` among them (or, for `malformed_entry`, whatever it held, up to its first 500 fields), and:

| Field | Value |
|---|---|
| `attempts` | The entry's delivery count |
| `reason` | `crashed`, `memory_limit`, `attempts_exhausted`, `store_refused` or `malformed_entry` |
| `message` | What happened, for operators; it may hold a reply of the server |
| `consumer` | The consumer that gave the job up |
| `at` | When, as a [time](#the-job-record) |

The record's `error_message`, which the job's client reads, is a fixed sentence for each reason. The stream is trimmed with `MAXLEN ~ WORKER_DEAD_LETTER_MAXLEN` (10,000 by default). Nothing reads it back: it is a record for operators, and a client whose job failed submits it again.

### Idle consumers

The group keeps a consumer for every worker ever started. `delete_idle_consumers.lua` deletes those that hold no entry and have been idle for an hour. Looking and deleting are one step, because deleting a consumer that holds an entry would lose it. With no stream or no group, as on a server that came back empty, there is no consumer to delete.

### Errors from the job store

| The worker meets | It |
|---|---|
| No connection, a time-out, or an error reply that is a server state: `LOADING`, `BUSY`, `READONLY`, `MASTERDOWN`, `TRYAGAIN` or `OOM` (a server over its `maxmemory`) | Retries with a bounded backoff while it holds the entry. If the entry is taken back meanwhile, that delivery counts as an attempt. |
| A missing or wrong password | Does not retry: the same URL would be refused again |
| A refused permission: `NOPERM`, or `ERR ACL failure in script` from inside a script | Stops, naming `WORKER_REDIS_URL`, and hands back what it holds: the worker's user may not do it for any job |
| Any other error reply about one job: an unknown status, `WRONGTYPE` from a record or document key, a refused transition | Gives the job up at once as `store_refused`, with the reply as its dead-letter message, so that it neither holds a slot nor comes back |
| `NOGROUP`, as after a server that came back empty | Makes the group again. A touch, a hand-back or a dead-letter answers that the entry is not held. |

The client itself retries nothing: the worker decides.


## What the API and the worker are given alike

| What | API | Worker |
|---|---|---|
| The job store's server | `API_REDIS_URL` | `WORKER_REDIS_URL` |
| The start of every key | `API_KEY_PREFIX` | `WORKER_KEY_PREFIX` |
| The job TTL | `API_JOB_TTL` | `WORKER_JOB_TTL` |
| The most pages a PDF may have | `API_PAGE_LIMIT` | `SLM_OCR_MAX_PAGES` |

[The worker's configuration](worker.md#configuration) lists the rest of its variables.

## Memory

The server has a `maxmemory` limit and the `noeviction` policy, so that a full server refuses a write instead of dropping a job, a document or a result. The API answers a refused write with 503 `service_unavailable`. In [`compose.yaml`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/compose.yaml) the limit is 512 MiB, or `SLM_OCR_VALKEY_MAXMEMORY`; on the cluster it is [sized for each overlay](kubernetes.md#sizing), 512 MiB on kind and 13 GiB in production.

A server that is filling up must still be able to drain, which needs two things:

- **New documents are refused early.** Before it writes a document, the API refuses the submission with 503 `service_unavailable` when the server's `used_memory` is at or over `API_REDIS_HIGH_WATER` of `maxmemory`, 0.8 by default. It reads `INFO memory` at most once a second, and between readings adds what it has admitted itself, counting each document as a quarter more than its length, the most the server's allocator takes for it.
- **Workers are not refused.** Their scripts are `allow-oom`.

The mark is a margin, not a guarantee. Between two readings the API does not see what other processes write, nor, at a reading, a document still on its way. Workers' results and connections' buffers take memory too.

With a `maxmemory` of 0 the server has no limit, and the check is off. Compose always sets a limit, and so do the cluster's overlays.

### Unfinished jobs are limited

The mark does not bound what results take. It stops only new documents: a job already queued still has its result to write, the script that writes it is `allow-oom`, and the result stays for the job TTL. So jobs queued before the mark was reached can write many times `maxmemory` after it. In the review of the [milestone 8 breakdown](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/plans/milestone-08-worker.md), 40 queued jobs with tiny documents, finished one at a time with results of 1 MiB, took a server whose `maxmemory` was 8 MB to a `used_memory` of 51.67 MB. With `noeviction` nothing is evicted, but the server outgrows its container and is killed, and jobs are lost.

So the API also limits the jobs unfinished. Before it writes a document it reads the job stream's length, `XLEN`, and refuses the submission with 503 `service_unavailable` when that is `API_MAX_UNFINISHED` or more, 100 by default.

- The length is read for each submission, not kept from an earlier one as the memory reading is, so a job that a worker finishes makes room at once.
- The check and the write are not one step, so submissions in progress at once can all pass it: at most `API_MAX_SUBMISSIONS` for each API.
- `XLEN` is a read, which a server over its `maxmemory` still answers.
- An entry counts until a worker drops it, that of a job whose keys have expired too. With no worker running, the limit fills and stays full.

The margin that the mark leaves has to hold a result for every job that can be unfinished at once:

```text
(API_MAX_UNFINISHED + API_MAX_SUBMISSIONS × the API's replicas) × WORKER_MAX_RESULT_BYTES × 1.25
    ≤ (1 − API_REDIS_HIGH_WATER) × maxmemory
```

`WORKER_MAX_RESULT_BYTES` is the largest result a worker writes, 16 MiB by default (milestone 8, [C79](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/plans/milestone-08-worker.md#choices-this-breakdown-assumes)), and the 1.25 is the allocator's quarter, as for a document. APIs that share a server add up. The three values and `maxmemory` are therefore chosen together:

| | The defaults | `just serve-api` with [`compose.yaml`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/compose.yaml)'s server |
|---|---|---|
| `API_MAX_UNFINISHED` | 100 | 32 |
| `API_MAX_SUBMISSIONS` | 32 | 8 |
| APIs | 1 | 1 |
| `WORKER_MAX_RESULT_BYTES` | 16 MiB | 2 MiB (2097152) |
| The margin needed | 2,640 MiB | 100 MiB |
| `API_REDIS_HIGH_WATER` | 0.8 | 0.8 |
| `maxmemory` | at least 13,200 MiB, about 13 GiB | 512 MiB, a margin of 102.4 MiB |

The defaults do not fit Compose's 512 MiB, so what runs against it sets smaller values: `just serve-api` sets the two of the API, and a worker run against the same server needs that `WORKER_MAX_RESULT_BYTES`. The stand-in worker has no such setting: it writes the [example results](https://github.com/daharalabs/slm-ocr-pipeline/tree/main/contracts/examples/valid/), each a few kilobytes. [The cluster's overlays](kubernetes.md#sizing) size their `maxmemory`, limit and result cap by the same arithmetic.

CI's [`contract-api`](contract.md#the-api-and-the-worker) job runs six APIs, each with a worker, on one server, so their margins add up: `API_MAX_UNFINISHED` 100, above the jobs the suite or a Schemathesis run leaves unfinished, `API_MAX_SUBMISSIONS` 8 and `WORKER_MAX_RESULT_BYTES` 2 MiB need 6 × (100 + 8) × 2 MiB × 1.25 = 1,620 MiB, and the job gives the server a `maxmemory` of 8 GiB, a margin of 1,638 MiB. That is a limit, not memory set aside.

## What the metrics read

When the API's [metrics](api.md#metrics) are scraped, it asks the server, in one pipeline on a connection kept for this, not in a transaction:

| Command | For |
|---|---|
| `XLEN slm-ocr:jobs` | The jobs unfinished |
| `XPENDING slm-ocr:jobs workers` | The jobs a worker has taken; `NOGROUP`, as on a server that came back empty, reads as none |
| `XLEN slm-ocr:jobs:dead` | The dead-lettered |
| `INFO memory` | `used_memory` and `maxmemory` |

The API's user of the job store therefore also needs `XPENDING` on the job stream, and `XLEN` on the dead-letter stream, which is all the API does with that stream (read only). Refused one, the API leaves out that gauge and reports `slm_ocr_api_job_store_up` 0; its requests are not affected. Each of the connections kept for this, two at most, is checked with `PING` and `UNWATCH` when used again, as those of the requests are.

## Reading a job

A status read reads the record's key and nothing else. A result read reads the record, then, for a `succeeded` or `partial` job, the result's key, whose bytes it passes on unchanged. Neither reads the document.

The API answers 500 `internal_error` when the record is [not a job record](#the-job-record), or the result's key holds something that is not a string.
