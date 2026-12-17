# Offline preparation software evidence — 2026-12-17

The [rollout checklist](../OFFLINE_DEVICE_ROLLOUT.md) and
[per-device record](../templates/OFFLINE_DEVICE_RECORD.md) close the missing
offline-device preparation instructions for V2.14.19. The scoring code,
service worker, replay rules and official mark authority are unchanged.

## Python 3.11.18 candidate

At `d1077f885872143a34d1cc25899a7c8386ebd5cf` the six-file suite passed
the same **50 tests** in 29.817 seconds with zero skips, failures or errors.
Both JavaScript commands exited 0 on Node.js 26.13.0. The [candidate
results](offline-preparation-python311-20261217.json) bind the source files
and the previous test list by SHA-256.

The [runtime prerequisite](../SECURITY_CONTROLS.md#application-runtime)
changes the application, recovery and CI build targets to address dependency
and verifier failures on 3.10. Before deployment, check the actual image
and repeat the per-device rehearsal against its final package.

## Cold browser rehearsal

Two runs from clean commit `29ec8ef6a12317516b4904aed57f43db45bcdbe5`
each passed **39 checks** and cleanup. The [sanitized R06 report](offline-chromium-20261217.json)
records Chromium 159.0.8154.58, Python 3.11.18 and disposable PostgreSQL 18.7.
Gunicorn served synthetic data with CSRF enabled and `TESTING=False`.
The network namespace had only loopback.

| Check | Observed result |
| --- | --- |
| Prepare, stop the origin and close Chromium | 15 package items verified. The same profile reopened 2 of 2 scheduled heats without the server. An uncached heat showed the fallback with no score button. |
| Queue, restart and sign back in | The original request survived the browser restart. It had no server receipt before synchronization. |
| Lose the response after commit | Reconciliation recovered the original receipt. The entry stayed queued until the client verified acceptance. |
| Export, import the unchanged file and retry | Chromium reported offline even after authenticated local HTTP resumed. Sync All retained the entry. Per-heat Sync received an accepted duplicate, leaving one receipt and one saved-heat audit. |
| Change account and restore the original judge | The other judge saw zero entries and could not replay the first judge's binding. The original judge recovered the same request and recomputed payload digest. |
| A newer score exists | Stale data stayed queued without overwriting the newer result. |

The original drill incorrectly expected another judge to see the first
judge's queue. The corrected drill checks account isolation and then proves
retention after the original judge signs back in. No scoring or authorization
code changed. The queue download and temporary browser profile are removed
during cleanup.

Follow the [Linux lab setup](../RECOVERY_DRILLS.md#setup-and-one-reproduction-route).
Install the optional test dependencies before entering the offline lab.
Use a matching PostgreSQL server and client and a new directory for each run.

```bash
python -m pip install -r requirements-recovery-drills.txt
R06_ROOT="$(mktemp -d /tmp/proam-r06.XXXXXX)"
python scripts/recovery_drills.py run --scenario browser-offline-replay \
  --pg-bin /path/to/postgresql/bin --output "$R06_ROOT/browser"
python scripts/recovery_drills.py report --run "$R06_ROOT/browser"
```

The published report has SHA-256
`b3a2ba9bc2eba06a05b4d63dcd6ad32cd82115b02a1052695a96df58ee496f59`.
Fresh runs generate new identifiers and timings. Compare the checked outcomes
and cleanup status. An online browser may use Sync All for the accepted retry.

## Original baseline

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
test names, source hashes, counts, and the original JUnit report hash. Runtime requirements were
installed from the repository, including the existing immutable STRATHMARK
`c382b3f4e719a8621a373e3fa2ec2400bdb9ecd4` pin. The original runtime target
was Python 3.10.13. This baseline used a newer 3.10 patch release.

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

This is **software preparation evidence**. The browser was a local Linux
test instance. No event phone or tablet was tested, no production tournament
scores were entered, and no actual device was declared ready. The
[device record](../templates/OFFLINE_DEVICE_RECORD.md) must be completed on the
intended hardware and final package before operational handoff. PostgreSQL,
backup/recovery, whole-application CI, and Windows deployment qualification are
separate existing gates; this focused result does not replace them.

STRATHMARK shadow recommendations remain separate from official marks and retain
their existing release/authority gates. This evidence does not enable shadow
authority or prove numeric model qualification.
