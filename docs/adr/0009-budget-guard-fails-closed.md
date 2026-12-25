# The budget guard fails closed

Every command that spends on Modal goes through a launcher that asks a budget guard first. The guard adds the most the session can be billed for, its **ceiling**, to what the month has already cost, and refuses when the sum would pass the budget less a reserve ($50 and $5 by default, D16). Whatever it cannot find out refuses. This is choice C53 of the [milestone 4 breakdown](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/plans/milestone-04-inference-on-modal.md).

## What it rests on

- **The ceiling uses limits, not requests.** Without a limit a container may use, and is billed for, 16 cores above its request and any amount of memory, so a function without one has no ceiling and is refused (C54). The ceiling is every resource at its limit, in `max_containers` containers, for the whole session limit.
- **The ledger is written before the app starts.** It is a file on the owner's machine, outside the repository, so every clone and worktree shares it. A session is written under a lock before its app is started, so a launcher that is killed still counts, and two side by side cannot both take the last of the budget. No launch creates the ledger: one that is missing means the record of what was spent is missing.
- **The clock is checked against the ledger.** It picks the month that is read, so one more than five minutes behind the latest time in the ledger refuses, where it would otherwise find an earlier month's room.
- **One reader, fixed by configuration.** The month's cost comes from Modal's billing summary, which the workspace's plan was found to allow, plus the ceilings of the sessions the billing data may not hold yet (open, or ended less than 24 hours ago). On a plan that refuses the read, it comes from the ledger plus the owner's figure for the month's other spend, and no figure is not zero. A failed read never turns into a read of the other source.

## Considered options

- **Modal's workspace budget alone.** It is the hard stop, and stays. It acts once the money is spent, stops every app of the workspace at once, and cannot say before a launch that a session will not fit.
- **The billing figure alone.** Billing data arrives late, so two sessions in a row could both see room that only one of them has.
- **Falling back to the ledger when the billing read fails.** The ledger knows nothing of spend outside it, so the fallback would be most generous exactly when least is known.
- **Estimating from expected use.** Closer to the bill, but a figure that can be exceeded is not a bound.

## Consequences

- The guard refuses more than it strictly has to: a session counts at its ceiling until the billing data surely holds it, on top of what the data already holds of it.
- A session that a killed launcher left open counts until the owner ends it with `just modal-spend --end-session`.
- A raw `modal` command bypasses the guard, and costs outside the functions' containers are in no ceiling. [Running on Modal](../modal.md#what-the-guard-does-not-cover) lists what is not covered.
- The price table is in the code, with its source and date, and has to be kept current by hand.
