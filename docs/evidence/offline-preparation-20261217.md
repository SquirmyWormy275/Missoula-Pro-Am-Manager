# Offline preparation software evidence — 2026-12-17

The [rollout checklist](../OFFLINE_DEVICE_ROLLOUT.md) and
[per-device record](../templates/OFFLINE_DEVICE_RECORD.md) close the missing
offline-device preparation instructions for V2.14.19. No application behavior,
security control, official mark, migration, or deployment configuration changed.

## Measured result

At application source `232ba4a979401d76c291585ace4d5548f5a0c7b1`, the focused
command in the rollout checklist completed on Linux with Python **3.10.21**,
pytest **9.2.0**, and Node.js **26.13.0**:

| Check | Observed result |
| --- | --- |
| Six-file Python preparation/security suite | **50 passed**, zero failures/errors/skips; 31.332 seconds |
| `node tests/js/offline_queue_shared.test.js` | Exit 0 |
| `node tests/js/service_worker_offline.test.js` | Exit 0; `service worker offline tests passed` |
| Default production database guard | Passed as part of pytest; disposable test database fixtures only |

[Machine-readable results](offline-preparation-20261217.json) include individual
test names, source hashes, counts, and the original JUnit report hash. The source
under test is unchanged by this documentation patch. Runtime requirements were
installed from the repository, including the existing immutable STRATHMARK
`c382b3f4e719a8621a373e3fa2ec2400bdb9ecd4` pin. The checked-in runtime target is
Python 3.10.13; this local run used a newer 3.10 patch release, not an exact
deployment-wheel certification.

## What the checks support

- Duplicate replay returns the accepted receipt without a second score/audit
  mutation; changed payloads and issuer rebinding are rejected.
- Stale scoring state, foreign locks, revoked receipts, deleted issuers, and
  entries outside the replay window cannot silently overwrite official results.
- Expired form CSRF can use the existing user-bound HMAC replay path; missing
  or forged replay authority remains blocked.
- Prepared manifests bind build, schedule, tournament, account, role, and cached
  page content. Schedule changes invalidate preparation; lock refresh alone
  does not unnecessarily stale it.
- Required runtime assets are local and checksum-verified. Service-worker
  regressions cover corrupt content, stale credentials, legacy queue renewal,
  account invalidation, and bounded offline fallbacks.
- Tournament-scoped staff are denied other tournaments before management-route
  dispatch; financial permissions and the completed-history publication boundary
  retain their existing enforcement.

## Gates deliberately still open

This is **software preparation evidence**, not a completed physical-device
record. No real phone/tablet/browser was cold-restarted, no production tournament
scores were entered, and no actual device was declared ready. The
[device record](../templates/OFFLINE_DEVICE_RECORD.md) must be completed on the
intended hardware and final package before operational handoff. PostgreSQL,
backup/recovery, whole-application CI, and Windows deployment qualification are
separate existing gates; this focused result does not replace them.

STRATHMARK shadow recommendations remain separate from official marks and retain
their existing release/authority gates. This evidence does not enable shadow
authority or prove numeric model qualification.
