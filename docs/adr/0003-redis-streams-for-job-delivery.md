# Redis Streams with consumer groups for job delivery on Kubernetes

The reference pushes job IDs onto a Redis list and pops them, so a worker that crashes or is scaled down mid-job loses that job for good. On the Kubernetes target we use Redis Streams with a consumer group: a job is acknowledged only when it finishes, jobs held by a dead worker are reclaimed, and a job that keeps failing moves to a dead-letter stream.

## Considered options

- **Redis list with a processing list (`LMOVE`).** Fixes loss but needs hand-built reclaim and retry counting, which Streams provide.
- **A dedicated broker (NATS, RabbitMQ, a cloud queue).** Stronger guarantees, but adds a component the reference does not have and that must also run in CI on kind.

## Consequences

- Delivery is at-least-once, so a worker may see a job twice; processing a job must be safe to repeat.
- Autoscaling reads consumer-group lag rather than list length.

## Amendment, 2026-12-24: autoscaling reads the jobs waiting, not the lag

The last consequence above no longer holds. Autoscaling reads the number of jobs waiting: the job stream's length less the consumer group's pending entries. The owner decided this after finding 2 of the review of [pull request #89](https://github.com/daharalabs/slm-ocr-pipeline/pull/89#discussion_r5037905083).

- The server reports a group's lag as null once an entry is deleted while an older one is still pending, as when a second worker finishes before the first, and it stays null until a consumer reads past the deleted entry. Seen on Valkey 9.2.2; a test in [`worker_scripts.rs`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/services/api/tests/worker_scripts.rs) holds it.
- An entry is deleted when its job is acknowledged, so the stream holds only unfinished jobs, and the subtraction is exact.
- An entry still pending for a worker that died is not counted as waiting. Milestone 9 must see that it is reclaimed even when no worker is running.
- How KEDA is given the figure is for milestone 9 to settle.

## Second amendment, 2026-12-25: autoscaling reads the jobs unfinished

The first amendment's signal no longer holds. Autoscaling reads the number of jobs unfinished: the job stream's length (`XLEN`), through KEDA's `redis-streams` trigger in its `streamLength` mode. The owner agreed this with the [milestone 9 breakdown](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/plans/milestone-09-kubernetes.md) (C100, owner question 1).

- The autoscaler computes the replicas wanted from the figure, so the figure has to count every job that needs a slot. The jobs waiting fall as soon as jobs are picked up, so the scaler would remove workers that are running jobs whenever fewer jobs wait than run, not only when a worker is idle. Each such worker's job finishes if it ends within `WORKER_SHUTDOWN_TIMEOUT`, and is otherwise handed back and run again.
- The stream holds only unfinished jobs, so its length is the jobs waiting plus those running, which is the number of slots wanted. A scale-down happens only when there are fewer unfinished jobs than workers.
- A scale-down may still remove a busy worker rather than an idle one.
- An entry whose job record has expired counts until a worker drops it, which a worker does at once.
