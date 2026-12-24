# Job store

The **job store** is where the Kubernetes **target** keeps each **document** and **job**, and how it hands jobs to workers: a [Valkey](adr/0008-valkey-for-the-job-store.md) server, reached over the Redis protocol, and the layout on it that this page describes.

Two programs follow this page: the [API](api.md), in Rust, and the worker, in Python (milestone 8). The [stand-in worker](contract.md#the-api-and-the-stand-in-worker), which tests the API before there is a worker, does the part of the worker's work that a job's life needs, with the same scripts. A change to the layout changes this page and all of them in the same pull request, as a change to the HTTP interface changes [`contracts/`](../contracts/) first. Terms in **bold** are defined in [`GLOSSARY.md`](../GLOSSARY.md).

The store is one server. Its transactions and scripts span several keys, which Redis Cluster would put in different slots.

The server of [`compose.yaml`](../compose.yaml), for local work and tests, has no password. Only the host's loopback interface has its port published, but it is on Docker's default bridge, so any other container on that bridge can reach it at the container's address. Authentication on the cluster's server comes in milestone 9.

## Keys

Every key starts with a prefix, `slm-ocr` unless configured otherwise (`API_KEY_PREFIX` for the API). The API and the worker are given the same one.

| Key | Type | What it holds | Expiry |
|---|---|---|---|
| `slm-ocr:job:<job_id>` | hash | The [job record](#the-job-record) | The job TTL, from submission. The worker sets it again when the job finishes. |
| `slm-ocr:job:<job_id>:document` | string | The document's bytes as submitted, with no encoding, at most 10,485,760 | The job TTL, from submission. The worker deletes it when the job finishes. |
| `slm-ocr:job:<job_id>:result` | string | The result, as [`result.v1`](../contracts/result.v1.schema.json) JSON in UTF-8 | The job TTL, from when the job finishes |
| `slm-ocr:jobs` | stream | The [job stream](#the-job-stream): one entry for each unfinished job | None. An entry is deleted when its job is acknowledged. |
| `slm-ocr:jobs:dead` | stream | The dead-letter stream (milestone 8): one entry for each job given up on | None. Trimmed with `MAXLEN ~`. |

`<job_id>` is the job's ID, which matches the contract's pattern, `^[A-Za-z0-9_-]+$`. The API makes it a random UUID.

The job TTL is 24 hours by default (`API_JOB_TTL` for the API). The worker is given the same value.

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

The job stream has no `MAXLEN`: trimming removes entries that no worker has read, and those jobs would be lost. Instead an entry is deleted when it is acknowledged, with `XACK` and `XDEL` in one of the worker's [scripts](#what-a-worker-does). The stream therefore holds only unfinished jobs: `XLEN` is the number of jobs unfinished, which the API [limits](#unfinished-jobs-are-limited), and `XLEN` less the group's pending count is the number waiting.

The group's `lag` is **not** that number. When an entry is deleted while an older one is still pending, as when a second worker finishes before the first, the server can report `lag` as null, and it stays null until a consumer reads past the deleted entry. So the autoscaler of milestone 9 reads the number waiting, `XLEN` less the pending count, not `lag` ([ADR 0003](adr/0003-redis-streams-for-job-delivery.md#amendment-2026-12-24-autoscaling-reads-the-jobs-waiting-not-the-lag)).

The **dead-letter stream** `slm-ocr:jobs:dead` arrives with the worker's retries (milestone 8). Each entry holds at least the `job_id`, and the stream is trimmed with `MAXLEN ~`.

## What a worker does

Delivery is at least once ([ADR 0003](adr/0003-redis-streams-for-job-delivery.md)): an entry may be delivered again, to the same worker or another.

A worker writes a job's record only through two Lua scripts:

| Script | When | Keys | Arguments |
|---|---|---|---|
| [`start_job.lua`](../services/api/lua/start_job.lua) | It has been handed an entry | record, job stream | group, entry ID, `started_at` |
| [`finish_job.lua`](../services/api/lua/finish_job.lua) | It has an outcome | record, document, result, job stream | group, entry ID, job TTL in seconds, status, `finished_at`, and the result's JSON or, for `failed`, the error message |

A script runs as one step, so it reads the status and writes by it, with no `WATCH`. It writes only an allowed transition, and it never creates a record, because a record written after the old one expired would have no `created_at` and no expiry. `HSET` on a record leaves its expiry as it is.

Both scripts are flagged `allow-oom`, so that they run on a full server. Without the flag a job could not finish there: the server refuses `SET` and `HSET`, inside `MULTI` too, and `EXEC` then discards the whole transaction, the `DEL` of the document with it. Nothing would free memory until the keys expired. Whatever else a worker comes to write that takes memory, such as a dead-letter entry (milestone 8), needs the flag too.

`start_job.lua` answers `running` when the job is to be processed. Any other answer, `gone` or a finished status, means there is nothing to do: the script has acknowledged and deleted the entry.

### Transitions

The allowed transitions are the contract's (`x-transitions` in [`openapi.yaml`](../contracts/openapi.yaml)):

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

### When a job's keys have expired

- **No record:** the job is gone. Both scripts acknowledge and delete the entry, write nothing and answer `gone`.
- **A record, `queued` or `running`, but no document:** the worker ends the job as `failed` with `finish_job.lua`, whose `error_code` is `processing_failed`, and a message saying that the document expired before it was processed.

## Memory

The server has a `maxmemory` limit and the `noeviction` policy, so that a full server refuses a write instead of dropping a job, a document or a result. The API answers a refused write with 503 `service_unavailable`. In [`compose.yaml`](../compose.yaml) the limit is 512 MiB, or `SLM_OCR_VALKEY_MAXMEMORY`; the cluster's server gets its limit in milestone 9.

A server that is filling up must still be able to drain, which needs two things:

- **New documents are refused early.** Before it writes a document, the API refuses the submission with 503 `service_unavailable` when the server's `used_memory` is at or over `API_REDIS_HIGH_WATER` of `maxmemory`, 0.8 by default. It reads `INFO memory` at most once a second, and between readings adds what it has admitted itself, counting each document as a quarter more than its length, the most the server's allocator takes for it.
- **Workers are not refused.** Their scripts are `allow-oom`.

The mark is a margin, not a guarantee. Between two readings the API does not see what other processes write, nor, at a reading, a document still on its way. Workers' results and connections' buffers take memory too.

With a `maxmemory` of 0 the server has no limit, and the check is off. Compose always sets a limit, and so must the cluster's server (milestone 9).

### Unfinished jobs are limited

The mark does not bound what results take. It stops only new documents: a job already queued still has its result to write, the script that writes it is `allow-oom`, and the result stays for the job TTL. So jobs queued before the mark was reached can write many times `maxmemory` after it. In the review of the [milestone 8 breakdown](../plans/milestone-08-worker.md), 40 queued jobs with tiny documents, finished one at a time with results of 1 MiB, took a server whose `maxmemory` was 8 MB to a `used_memory` of 51.67 MB. With `noeviction` nothing is evicted, but the server outgrows its container and is killed, and jobs are lost.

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

`WORKER_MAX_RESULT_BYTES` is the largest result a worker writes, 16 MiB by default (milestone 8, [C79](../plans/milestone-08-worker.md#choices-this-breakdown-assumes)), and the 1.25 is the allocator's quarter, as for a document. APIs that share a server add up. The three values and `maxmemory` are therefore chosen together:

| | The defaults | `just serve-api` with [`compose.yaml`](../compose.yaml)'s server |
|---|---|---|
| `API_MAX_UNFINISHED` | 100 | 32 |
| `API_MAX_SUBMISSIONS` | 32 | 8 |
| APIs | 1 | 1 |
| `WORKER_MAX_RESULT_BYTES` | 16 MiB | 2 MiB (2097152) |
| The margin needed | 2,640 MiB | 100 MiB |
| `API_REDIS_HIGH_WATER` | 0.8 | 0.8 |
| `maxmemory` | at least 13,200 MiB, about 13 GiB | 512 MiB, a margin of 102.4 MiB |

The defaults do not fit Compose's 512 MiB, so what runs against it sets smaller values: `just serve-api` sets the two of the API, and a worker run against the same server needs that `WORKER_MAX_RESULT_BYTES`. The stand-in worker has no such setting: it writes the [example results](../contracts/examples/valid/), each a few kilobytes. Milestone 9 sizes the cluster's `maxmemory`, limit and result cap by the same arithmetic.

## Reading a job

A status read reads the record's key and nothing else. A result read reads the record, then, for a `succeeded` or `partial` job, the result's key, whose bytes it passes on unchanged. Neither reads the document.

The API answers 500 `internal_error` when the record is [not a job record](#the-job-record), or the result's key holds something that is not a string.
