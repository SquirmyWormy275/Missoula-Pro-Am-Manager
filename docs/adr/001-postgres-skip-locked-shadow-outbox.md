# ADR 001: PostgreSQL `SKIP LOCKED` Shadow Outbox for STRATHMARK

- **Status:** Accepted
- **Date:** 2026-04-21

## Context

Missoula Pro-Am Manager integrates with STRATHMARK for empirical Bayes / ML handicap mark predictions and post-event result synchronization. Making synchronous HTTP requests to STRATHMARK inside race-day scoring or scheduling transactions risks blocking judges during network hiccups, creating partial commits if remote delivery fails after local writes, or letting shadow predictions leak into official standings.

## Decision

1. **Transactional outbox:** Shadow mark calculations and settlement deliveries are written into PostgreSQL outbox tables inside the same database transaction as the operator action.
2. **Concurrent claiming with `FOR UPDATE SKIP LOCKED`:** Background workers claim pending deliveries using PostgreSQL row-level `SKIP LOCKED` semantics so multiple workers never double-deliver the same settlement row.
3. **Strict scoring isolation:** Shadow runs carry explicit lifecycle transitions (`prepared` → `preflight-approved` → `calculated`) and never mutate official `EventResult` positions, payouts, or points.
4. **Operator attestation:** Deliveries are bound to the authenticated operator and verified against checksummed sheets before finalization.

## Consequences

- Official scoring remains fast and completely insulated from STRATHMARK outages or latency.
- Concurrent PostgreSQL delivery safety is continuously enforced in CI (`unit-postgres` job).
- Operators must explicitly review and approve shadow runs (`docs/STRATHMARK_SHADOW_OPERATIONS.md`), adding one intentional checkpoint before external sync.
