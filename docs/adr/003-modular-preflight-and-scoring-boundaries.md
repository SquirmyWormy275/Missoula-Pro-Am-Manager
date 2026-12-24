# ADR 003: Modular Preflight and Scoring Boundaries with CI Typechecking

- **Status:** Accepted
- **Date:** 2026-12-24

## Context

Over rapid pre-show iteration, `services/preflight.py` grew to 1,468 LOC (with `build_preflight_report()` spanning 1,319 LOC in a single function) and `routes/scoring.py` grew to 2,167 LOC across 25 routes. Monolithic modules increased review risk, obscured check ordering and lock boundaries, and hid subtle type mismatches (`int | None` judge IDs, union-attribute accesses, and untyped accumulators) until runtime.

## Decision

1. **Cohesive `services/preflight/` package:** Decompose `build_preflight_report()` into a shared read-only `PreflightContext` (`context.py`), domain-grouped check modules (`roster_checks.py`, `partner_checks.py`, `gear_checks.py`, `scheduling_checks.py`), and a thin report assembler (`report.py`). Re-export all public and legacy symbols from `services/preflight/__init__.py` with zero change to report keys, issue codes, or ordering.
2. **Cohesive `routes/scoring/` package:** Mirror the established `routes/scheduling/` package pattern. Define `scoring_bp` and shared re-exports in `routes/scoring/__init__.py`, load route sub-modules (`heat_entry.py`, `results.py`, `scratch.py`, `payouts.py`, `sheets.py`, `offline_replay.py`, `repair.py`) via `importlib.import_module`, and preserve every URL, endpoint name (`scoring.<func>`), and `app.view_functions` CSRF exemption.
3. **CI `mypy` gate:** Enforce static typechecking in `.github/workflows/ci.yml` (`lint` job) via `[tool.mypy]` in `pyproject.toml`, starting with `services/preflight`, `routes/scoring`, `routes/auth.py`, `config.py`, and `database.py`.

## Consequences

- Individual check functions and route handlers stay focused and reviewable while preserving full backward compatibility for callers and test patches.
- Type regressions in core scoring, preflight, auth, and database boundaries now fail fast in CI before merge.
- Future modules can be opted into `[tool.mypy].files` incrementally without a disruptive big-bang rewrite.
