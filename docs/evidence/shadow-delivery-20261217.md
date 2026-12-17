# Shadow delivery survives sender crashes and client restore

The [sanitized R08 report](shadow-delivery-20261217.json) records **12 checks passed,
scenario PASS and cleanup PASS** on December 17. The first attempt correctly
stopped at tournament authorization because the synthetic judge belonged to the primary
tournament, while the reused shadow fixture created a third tournament. The lab
now assigns that judge to the exact new tournament before calling the unchanged
application service. It does not grant global access, patch a permission check,
change another user's scope or modify shared test fixtures.

The real Missoula outbox retained retryable intent when its receiver was absent.
Owned sender processes were killed before sending and after the controlled peer
accepted a request but before local acknowledgment. A competing worker skipped
the locked row. Restoring the older client backup and retrying produced one
receiver effect and a durable local acknowledgment of the exact duplicate.
Official results, marks, positions, points and payouts were unchanged.

This ran on Python 3.11.18, Gunicorn with `TESTING=False` and CSRF enabled, and a
disposable PostgreSQL 18.7 cluster with `fsync` and `synchronous_commit` enabled.
The peer verifies the reviewed schema, bearer token, actor signature, request
digest and stable payload. The receiver is a controlled double. **Remote STRATHMARK
delivery and production recovery remain unqualified**. The separate installed
producer contract rehearsal remains necessary.

The report records clean source commit `f947f6508b20b56eb24ae7d468b8b90dc8a809d0`.
The table binds the tested source and retained report by SHA-256.

| File | SHA-256 |
| --- | --- |
| `recovery_drills/shadow.py` | `5c92f639782b267e284649ec4efd4eb5bae388816f1c4a4602829a346bfd1f7a` |
| `tests/test_recovery_shadow_fixture.py` | `6e63da2006845bcb2e2b0e0e7aaaf3a837abb7f03a6c537481e4ae82f923576a` |
| `shadow-delivery-20261217.json` | `622e9379448398cdab570a2bee784c0a8ebef3e84be8fa96bedbacc66134e7b7` |

The focused fixture and harness guards passed **26 tests on SQLite and 26 on
PostgreSQL**. They check the judge’s exact tournament assignment, preserve other
users’ scopes and reject an unexpected name, elevated role, disabled account
or global scope. The PostgreSQL run left zero disposable unit databases.
Ruff and `git diff --check` passed.

Reproduce in the [recovery environment](../RECOVERY_DRILLS.md) with a new output
path. The first command uses SQLite by default. To exercise PostgreSQL, set
`PROAM_UNIT_PG=1` and the [isolated test connection](../RELEASE_CHECKLIST.md#required-local-validation)
only for that command.

```bash
python -m pytest tests/test_recovery_shadow_fixture.py tests/test_recovery_drill_guards.py -q
R08_RUN_ROOT="$(mktemp -d /tmp/proam-r08.XXXXXX)"
python scripts/recovery_drills.py run --scenario shadow-delivery \
  --pg-bin /path/to/postgresql/bin --output "$R08_RUN_ROOT/shadow"
python scripts/recovery_drills.py report --run "$R08_RUN_ROOT/shadow"
```
