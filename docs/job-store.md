# Job store

The **job store** is where the Kubernetes **target** keeps each **document** and **job**, and how it hands jobs to workers: a [Valkey](adr/0008-valkey-for-the-job-store.md) server, reached over the Redis protocol, and the layout on it that this page describes.

Two programs follow this page: the [API](api.md), in Rust, and the worker, in Python (milestone 8). A change to the layout changes this page and both of them in the same pull request, as a change to the HTTP interface changes [`contracts/`](../contracts/) first. Terms in **bold** are defined in [`GLOSSARY.md`](../GLOSSARY.md).

The store is one server. Its transactions span several keys, which Redis Cluster would put in different slots.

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

1. `SET` the document, with its expiry.
2. In one `MULTI`/`EXEC` transaction: `HSET` the record with `status` `queued` and `created_at`, `EXPIRE` the record, and `XADD` the job stream with `job_id`.

So an entry in the stream never exists without its record and its document. A failure between the two steps, or a transaction refused while its commands are queued, as a full server refuses it, leaves only a document, which expires.

Not every failed transaction is that clean, though the API answers 503 to all of them:

- A command that fails while the transaction runs does not undo the others. With `slm-ocr:jobs` holding something that is not a stream, the record is written as `queued` and no entry is added.
- A reply lost after `EXEC` ran (a timeout or a dropped connection) leaves the job queued in full, and a worker processes it.

In both cases the client never receives the `job_id`, and the job's keys expire.

## The job stream

- **Stream** `slm-ocr:jobs`. Each entry has one field, `job_id`.
- **Consumer group** `workers`, through which the workers read the stream.
- **Creating the group:** `XGROUP CREATE slm-ocr:jobs workers 0 MKSTREAM`, where an answer of `BUSYGROUP` is success. The group starts at `0`, not `$`, so that entries added before it existed are delivered.

The API and the worker each create the group at startup, so neither has to start first. A server that comes back empty has no group: the API's `/readyz` creates it again when it finds it missing. It looks first, with `XINFO GROUPS`, because a full server refuses `XGROUP CREATE` even when the group exists.

The job stream has no `MAXLEN`: trimming removes entries that no worker has read, and those jobs would be lost. Instead the worker deletes an entry when it acknowledges it, with `XACK` and `XDEL` in one transaction. The stream therefore holds only unfinished jobs, and the group's lag is the number of jobs waiting, which autoscaling reads (milestone 9).

The **dead-letter stream** `slm-ocr:jobs:dead` arrives with the worker's retries (milestone 8). Each entry holds at least the `job_id`, and the stream is trimmed with `MAXLEN ~`.

## What a worker does

Delivery is at least once ([ADR 0003](adr/0003-redis-streams-for-job-delivery.md)): an entry may be delivered again, to the same worker or another. A worker handed a job that has finished acknowledges and deletes the entry and writes nothing else.

### Transitions

The allowed transitions are the contract's (`x-transitions` in [`openapi.yaml`](../contracts/openapi.yaml)):

| From | To | The worker writes |
|---|---|---|
| `queued` | `running` | `status`, `started_at` |
| `queued` | `failed` | `status`, `finished_at`, `error_code`, `error_message` |
| `running` | `succeeded` or `partial` | `status`, `finished_at` |
| `running` | `failed` | `status`, `finished_at`, `error_code`, `error_message` |

A finished job (`succeeded`, `partial` or `failed`) never changes. A job handed over again while it is `running`, as after its worker died, stays `running` and keeps its `started_at`.

A worker changes a record only if the record is still as it read it: it `WATCH`es the record's key, reads the status, and writes inside `MULTI`/`EXEC`. It never creates a record, because a record written after the old one expired would have no `created_at` and no expiry. `HSET` on a record leaves its expiry as it is.

### Finishing a job

One `MULTI`/`EXEC` transaction holds all of it, so that a result exists whenever the status says it does:

1. for `succeeded` and `partial`, `SET` the result, with the job TTL;
2. `HSET` the record;
3. `EXPIRE` the record with the job TTL;
4. `DEL` the document;
5. `XACK` and `XDEL` the entry.

### When a job's keys have expired

- **No record:** the job is gone. The worker acknowledges and deletes the entry and writes nothing.
- **A record, `queued` or `running`, but no document:** the worker ends the job as `failed`, with `error_code` `processing_failed` and a message saying that the document expired before it was processed.

## Memory

The server has a `maxmemory` limit and the `noeviction` policy, so that a full server refuses a write instead of dropping a job, a document or a result. The API answers a refused write with 503 `service_unavailable`. In [`compose.yaml`](../compose.yaml) the limit is 512 MiB, or `SLM_OCR_VALKEY_MAXMEMORY`; the cluster's server gets its limit in milestone 9.

## Reading a job

A status read reads the record's key and nothing else. A result read reads the record, then the result's key. Neither reads the document.
