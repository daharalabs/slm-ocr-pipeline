# The Modal target keeps jobs in a Modal Dict

The Modal **target** keeps each **job**'s record, **document** and result in a Modal Dict, a named one for each **session**, and enforces their expiry itself. This is choice C174 of the [milestone 6 breakdown](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/plans/milestone-06-modal-target.md). How a job is delivered is a separate question: by Modal's function calls ([ADR 0001](0001-two-targets-one-contract.md)).

A job's record, document and result are read by key and have to disappear on time. A document is up to 10 MiB, and a result up to 16 MiB.

## What was compared

As Modal's documentation and its client, `modal` 1.7.1, say, read on 2026-12-26.

| Store | What it offers | What it lacks here |
|---|---|---|
| **Dict** | A key-value store. 100 MiB an object, recommended for objects under 5 MiB. Persisted. An object expires after 7 days with no read or write ([Dicts guide](https://modal.com/docs/guide/dicts)). `put(…, skip_if_exists=True)` writes only a key that is not there, and answers whether it wrote (`modal/dict.py`). No charge listed ([pricing](https://modal.com/pricing)). | No expiry per key, and no other conditional write. |
| **Volume** | Files. $0.09 a GiB a month past 1 TiB ([pricing](https://modal.com/pricing)). | No expiry. A writer has to `commit()` and every reader to `reload()` before a change is seen (`modal/volume.py`). |
| **Queue** | Items of up to 1 MiB, cleared 24 hours after the last write, held in memory: persistence "is likely, but not guaranteed" ([Queues guide](https://modal.com/docs/guide/queues)). | Not durable, and not read by key. |
| **Ephemeral Dict** | A Dict with no name. | It lives only as long as the process that opened it (`modal/dict.py`), so containers that opened their own would each get a different one. |

The Dict is chosen.

## What it decides

- **The keys**, each written by one process (C188), so that no two writes race where there is no compare-and-set:

  | Key | Holds | Written by |
  |---|---|---|
  | `job:<id>` | The record, as JSON: status, times, error, attempts and `expires_at` | `api` creates it with `skip_if_exists`; then `parse` alone, and the backstop once the job's call has ended |
  | `call:<id>` | The ID of the job's function call, never shown to a client | `api`, after the spawn |
  | `ending:<id>` | The backstop's claim: the `failed` record of a job whose call ended without one. Claimed with `skip_if_exists`, then copied to `job:<id>` | The first read that sees the call ended |
  | `document:<id>` | The document's bytes | `api`, before the spawn |
  | `result:<id>` | The result's bytes | `parse`, before the ending it belongs to |

- **Only `str` and `bytes` are stored.** The client pickles every key and value, these included, so this bounds what is stored, not whether pickle is used.
- **A value over 4 MiB is stored in parts** of at most 4 MiB, `<key>:<n>`, all written before the key that holds their count, so a reader never sees part of a value. This keeps every object under Modal's 5 MiB recommendation.
- **A status read reads the record**, and for an unfinished job the call's ID and the ending, never the document or the result (D8).
- **Expiry is the target's.** A job expires 24 hours after it was submitted, as the API's `API_JOB_TTL`, and that starts again when it finishes. A read after `expires_at` answers that there is no such job and deletes its keys; a sweep deletes those nothing reads; the Dict's 7-day expiry is the last backstop. An unfinished job past its expiry is deleted only once its call is seen to have ended, or by `parse` when it starts on it, so that no deletion races a write; the backstop, finding such a job, deletes it and ends nothing. The document is deleted when the job finishes. That delete is best effort: when it fails, the ending stands and the document can stay until the job expires.
- **A Dict for each session**, `slm-ocr-target-jobs-<session>`, created before the app runs and deleted after it stops, so that no document or result outlives its session.

## What a document could reach

A document is untrusted, and the process that reads it, the **parse process**, is the part to assume a crafted one can take over.

- The parse process holds the engine's proxy headers, which it needs to call the **engine**, and gets nothing else of its container's environment (C179).
- It runs as the container's user. A document that took over the process could therefore still read what that user can: its parent's environment and Modal's task credentials among it, and through them the session's Dict, with every other job in it.
- Write access to the Dict is more than access to the jobs: it is code execution in every container that reads it. The client's `get` and `pop` unpickle what they read, and `keys()` each key, with whatever code a pickle names (`modal/dict.py`, `_deserialize_dict_value`), before the store can check a type. A process that was taken over could therefore run code in `api`, `sweep` and later `parse` containers for as long as the session's Dict lives.
- What stands in the way is the pipeline's bounds on a document and the caps on the parse process (C178).
- The **checker** is a second process that reads an untrusted document: it runs in `api`, one for each submission, and `api`'s environment holds Modal's task credentials. It gets only an allowlist of that environment, which keeps the credentials out of its own. It runs as the container's user all the same, so by Linux's rules (not tested here) a document that took it over could read its parent's `/proc/<pid>/environ`, the same route as above, and reach the Dict through what is there. The allowlist and the checker's caps are what mitigate it.
- **Open:** running the parse process as an unprivileged user would narrow this, by closing its route to the container's credentials. C174 leaves it open, since it changes the worker's `Parser`, which both targets use.

## Consequences

- Hard to reverse: `api`, `parse` and the sweep all depend on the keys and on which of them writes each.
- The store has no transaction. A `parse` that read its record just before the job was deleted could write it again, as a record that expires 24 hours later. That race is accepted.
- A Dict has no delete that does not return the value (`modal/dict.py`), so deleting a part downloads it.
- The store's rules are tested with a stand-in for the Dict that behaves as the client's source says. Its limits and its serialisation on a value near 16 MiB are first exercised on Modal.
- The store is written against a small interface of four operations, so another key-value store with a write that cannot overwrite could take the Dict's place without a second set of rules.
