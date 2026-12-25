# The job store's server is Valkey, not Redis

The Kubernetes target keeps documents and jobs in [Valkey](https://github.com/valkey-io/valkey) (BSD-3-Clause), a Redis-compatible server, pinned by digest. Where D7, D8 and [ADR 0003](0003-redis-streams-for-job-delivery.md) say "Redis", read the Redis protocol and its data structures: hashes, strings, streams and consumer groups. This is choice C31 of the [milestone 7 breakdown](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/plans/milestone-07-rust-api.md), agreed by the owner on 2026-12-23.

The reason is the licence. Redis Open Source 7.4 and later is under RSALv2 or SSPLv1, and Redis 8 adds AGPLv3 as a third choice. [ADR 0005](0005-licence-and-terms-constraints.md) permits none of them for what the project ships or defaults to. The reference's `redis:7-alpine` is a floating tag that had moved to Redis 7.4.12 by 2026-12-23.

## Considered options

- **Redis 7.2**, the last line under BSD-3-Clause. It is permitted, but it is an older branch than either Valkey 9 or Redis 8, and the minor version after it, 7.4, is not under that licence.
- **Redis 8** under AGPLv3. Excluded by ADR 0005.

## Consequences

- Clients are ordinary Redis clients, and nothing in the project's code is specific to Valkey. Another server that speaks the protocol can stand in, at the operator's choice and under its licence.
- The stream commands the project needs answered the same on Valkey 9.2.2 and Redis 8.12.2; the commands are in the breakdown's "The job-store check". `XACKDEL` and `XDELEX` exist on both but are newer than Redis 7.2, and are not relied on.
- Valkey reports `redis_version:7.2.4`. The breakdown noted that KEDA's `lagCount` (Redis 7 and later) accepts that. The autoscaler of milestone 9 no longer reads the lag ([ADR 0003](0003-redis-streams-for-job-delivery.md)'s amendment).
- The server's image, `valkey/valkey`, is built on Debian and carries GNU tools under the GPL beside Valkey. [ADR 0005](0005-licence-and-terms-constraints.md)'s amendment of 2026-12-24 allows it, pinned by digest, unmodified and never redistributed.
- The two projects are diverging. A newer feature of either is used only after checking that the project still runs on what it pins.
