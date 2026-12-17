# Shadow delivery survives sender crashes and client restore

The [sanitized R08 report](shadow-delivery-20261217.json) records **12 checks passed,
scenario PASS and cleanup PASS** on December 17. The first attempt correctly
stopped at tournament authorization: the synthetic judge belonged to the primary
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
digest and stable payload. It is still a controlled double: **remote STRATHMARK
delivery and production recovery are not qualified**. The separate installed
producer contract rehearsal remains necessary.

The report records clean source commit `90ec6756729a1cad01ab3ae0105e0e8ece40ad3d`.
The tested source and retained report bytes are:

| File | SHA-256 |
| --- | --- |
| `recovery_drills/shadow.py` | `5c92f639782b267e284649ec4efd4eb5bae388816f1c4a4602829a346bfd1f7a` |
| `tests/test_recovery_shadow_fixture.py` | `0e9b16db7f8ae2ee464179db163ff15827fbcb3f965f6326f443b32959056933` |
| `shadow-delivery-20261217.json` | `9922cd1994e7191196b14148646fd06c1379e422fc48bab6c770d61a88ab5b4c` |

The focused fixture and existing harness-guard suite passed **23 tests**. These
include exact tournament scope, unchanged other-user assignments and refusal of
an unexpected actor. Ruff and `git diff --check` passed. Reproduce in the prepared
[recovery environment](../RECOVERY_DRILLS.md), always choosing a new output path:

```bash
python -m pytest tests/test_recovery_shadow_fixture.py tests/test_recovery_drill_guards.py -q
R08_RUN_ROOT="$(mktemp -d /tmp/proam-r08.XXXXXX)"
python scripts/recovery_drills.py run --scenario shadow-delivery \
  --pg-bin /path/to/postgresql/bin --output "$R08_RUN_ROOT/shadow"
python scripts/recovery_drills.py report --run "$R08_RUN_ROOT/shadow"
```
