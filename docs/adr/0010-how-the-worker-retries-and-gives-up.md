# How the worker retries and gives up

A job that fails can be tried again, which may succeed, or be given up on, which stops it costing more. The **worker** decides by what the failure says about the document. A fault that depends on the document and the parse process alone is given up on after one attempt. A failure that something else can cause is retried a limited number of times. A failure that comes with an engine that has gone is not counted at all. These are choices C74 to C77 of the [milestone 8 breakdown](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/plans/milestone-08-worker.md), and [the job store layout](../job-store.md#attempts) says how each is written.

## What it decides

- **An attempt is a delivery.** The consumer group's delivery count of the entry is the number of attempts, so it survives the death of the worker that made one. Touching an entry and handing it back leave the count as it is. A job has `WORKER_MAX_ATTEMPTS` of them, 3 by default, and an entry delivered once more than that is given up on without being run.
- **The document's fault is given up on at once** (C74 c): the parse process ended by a crash signal, or refused an allocation under its memory cap. The job becomes `failed` and goes to the dead-letter stream as `crashed` or `memory_limit`.
- **What is not known to be the document's fault counts** (C74 d): the time limit or the CPU cap, another signal, no usable answer, a worker that died. The entry stays pending and is taken back after `WORKER_CLAIM_IDLE`; after the last attempt the job is given up on as `attempts_exhausted`.
- **An engine that went away costs nothing** (C74 e). After an attempt that answers `failed` or `partial`, or runs out of time, the worker asks the engine's `/health` again. If the engine is not ready, the job is handed back uncounted, and nothing is read until it is.
- **A fault of the worker's own costs nothing** (C74 f): a parse process that cannot be started, or a job store that refuses what every job needs or refuses the worker's user a permission, stops the worker and leaves the job.
- **A reply that refuses one job is that job's** (C74 g): an unknown status, or a key of another type, gives the job up as `store_refused`. A server that cannot answer now is asked again.
- **The dead-letter stream is a record, not a queue** (C76). Nothing reads it back. A client whose job failed submits it again.

## Considered options

- **Count every ending without an answer, crashes included.** One rule, at the cost of two more crashes for each poisoned document. A crash signal under the same code and bytes comes again.
- **Give a time-out up at once as well.** Quicker for a document that hangs the parser, but a slow or hung engine also runs out the time, and under load it would give up on good documents.
- **No question to the engine after a failure.** Simpler, but a short outage, longer than the pipeline's own 3.5 to 7 s of retries, would end the jobs in hand `failed` or `partial`.
- **Retry until a job's keys expire.** No job is lost to a passing fault, but a poisoned document would take a slot for as long as the job TTL.

## Consequences

- Hard to reverse: the dead-letter entry's fields and the meaning of an attempt are what operators, and the scaling of milestone 9, come to rely on.
- A document that never ends spends `WORKER_MAX_ATTEMPTS` time limits, 90 minutes at the defaults, before it is given up on.
- A document that itself brings the engine down is handed back uncounted each time, until its record expires.
- Delivery stays at least once ([ADR 0003](0003-redis-streams-for-job-delivery.md)). Finishing a job twice is harmless: the first outcome stands.
- A dead-letter stream that cannot be written to is a fault of the deployment. The worker does not start over it, and one that meets it while running stops, naming the key, with the job still in the stream.
