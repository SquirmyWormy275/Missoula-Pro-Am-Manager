# Missoula Pro-Am Manager

A production Flask and PostgreSQL tournament operations platform built for the annual **Missoula Pro-Am** timbersports competition in Missoula, Montana. It manages end-to-end race-day workflows for Friday college and Saturday professional divisions—covering Excel entry imports, gear-sharing conflict separation, constraint-aware heat and flight scheduling, dual-stopwatch offline-resilient scoring, payouts, live spectator/competitor portals, and Virtual Woodboss timber inventory planning.

> **Looking for the operator manual?** Tournament directors, judges, scorers, and registrars should start with **[USER_GUIDE.md](USER_GUIDE.md)** (also available in-app at `/portal/guide`) and the **[Judge Pre-Show Checklist](docs/SCHEDULING_VERIFICATION.md)**.

---

## Architecture & Ecosystem

Missoula Pro-Am Manager is the web operations hub in a four-repository timbersports software suite:

| Repository | Role |
|---|---|
| **[Missoula-Pro-Am-Manager](https://github.com/akaper275/Missoula-Pro-Am-Manager)** *(this repo)* | Production Flask + PostgreSQL web platform for registration, scheduling, scoring, payouts, wood planning, and portals |
| **[STRATHMARK](https://github.com/akaper275/STRATHMARK)** | Core timbersports handicapping engine (empirical Bayes + ML start-mark prediction and race simulation) |
| **[STRATHEX](https://github.com/akaper275/STRATHEX)** | Offline judge CLI for field handicapping and standalone mark calculation |
| **[BMIS-365-Fall-2025-Project](https://github.com/akaper275/BMIS-365-Fall-2025-Project)** | Archived Fall 2025 University of Montana academic origin prototype |

```mermaid
flowchart LR
    subgraph Field["Race-Day Clients"]
        Judge["Judges & Scorers\n(Online + Offline PWA)"]
        Public["Spectators, Kiosks &\nCompetitor Portals"]
    end

    subgraph Platform["Missoula-Pro-Am-Manager (Flask / Gunicorn)"]
        Routes["RBAC Blueprints\n(Registration, Scheduling,\nScoring, Reporting, Woodboss)"]
        Services["Domain Services\n(Heat Gen, Flight Builder,\nScoring Engine, Audit Log)"]
        Outbox["Shadow Outbox Worker\n(PostgreSQL SKIP LOCKED)"]
    end

    subgraph Data["Persistence & External"]
        PG[("PostgreSQL\n(SQLite in local dev)")]
        SM["STRATHMARK\nHandicapping Service"]
        Backup["Encrypted Backups\n(pg_dump + age 1.3.2)"]
    end

    Judge -->|"HMAC-signed offline replay\n& dual-timer forms"| Routes
    Public -->|"Cached polling API\n(/api/public & /api/v1/public)"| Routes
    Routes --> Services
    Services --> PG
    Services -->|"Transactional enqueue"| Outbox
    Outbox -->|"SKIP LOCKED claim\n+ signed attestation"| SM
    PG --> Backup
```

---

## Key Engineering Highlights

- **PostgreSQL `SKIP LOCKED` Shadow Outbox:** Handicap mark requests to [STRATHMARK](https://github.com/akaper275/STRATHMARK) are enqueued transactionally and delivered asynchronously using `FOR UPDATE SKIP LOCKED` with explicit operator preflight review, checksummed sheets, and strict isolation from official scoring ([`docs/STRATHMARK_SHADOW_OPERATIONS.md`](docs/STRATHMARK_SHADOW_OPERATIONS.md)).
- **Race-Day Offline Scoring & Replay:** Authorized staff explicitly prepare heat pages for offline use (`static/sw.js`, `static/offline_queue.js`). Queued dual-stopwatch entries are bound to the issuing account, role, tournament, heat version, and state digest, signed with a user-bound HMAC, and replayed idempotently with durable server-side receipts.
- **Constraint-Aware Scheduling, Preflight & Material Planning:** The [preflight package](services/preflight/) validates roster, partner, gear, and Saturday flight invariants before generation; the [heat generator](services/heat_generator.py) groups ranked competitors by ability, enforces gear-sharing separation, and assigns Stock Saw stands; the [flight builder](services/flight_builder.py) optimizes Saturday running order for athlete rest and course resets; [Virtual Woodboss](services/woodboss.py) calculates chopping block and saw-log quantities directly from enrollment data.
- **Modular Scoring Blueprint:** [`routes/scoring/`](routes/scoring/) isolates heat entry & locking, event finalization & throw-offs, scratch cascades, payouts & settlement, printable sheets, HMAC-verified offline replay, and admin cache repair into focused sub-modules.
- **Encrypted Backups & Crash-Window Recovery Drills:** Scheduled PostgreSQL backups verify pinned `age` 1.3.2 binaries and official Postgres image digests before encrypting ciphertext-only artifacts. CI continuously rehearses backup restoration and dual score-commit crash windows using owned processes ([`docs/RECOVERY_DRILLS.md`](docs/RECOVERY_DRILLS.md)).

---

## Developer Quickstart

Python **3.11** (pinned in `.python-version` / `runtime.txt`) is required.

```bash
# 1. Create and activate a virtual environment
python3.11 -m venv .venv
source .venv/bin/activate

# 2. Install runtime and dev dependencies
python -m pip install -r requirements.txt
python -m pip install -e ".[dev]"

# 3. Apply database migrations (local SQLite by default; set DATABASE_URL for PostgreSQL)
python -m flask --app app db upgrade

# 4. Provision the initial administrator from the console
python -m flask --app app auth create-admin

# 5. Start the local server at http://localhost:5000
python app.py
```

For environment variables, deployment configuration (`railway.toml`, `Procfile`), and module layout, see **[DEVELOPMENT.md](DEVELOPMENT.md)**.

---

## Security & Access Control

- **7-Role RBAC with Tournament Scoping:** Centralized `before_request` enforcement in [`app.py`](app.py) governs `admin`, `judge`, `scorer`, `registrar`, `competitor`, `spectator`, and `viewer` accounts. Read-only roles cannot invoke state-mutating routes, financial controls require explicit fee/payout capabilities, and tournament-scoped staff accounts are restricted to their assigned tournament across reads, mutations, headshots, and woodboss operations.
- **Defense-in-Depth Web Controls:** Strict per-request nonce CSP (`script-src 'self' 'nonce-...'`, `form-action 'self'`, `frame-ancestors 'none'`), Flask-WTF CSRF protection with safe local redirect validation, Flask-Limiter source + credential-target rate limits, hardened XLSX upload/export validation (zip-bomb, XML entity, and spreadsheet formula-injection guards), and console-only admin bootstrapping.
- Full threat model, operational limits, and verification history live in **[docs/SECURITY_CONTROLS.md](docs/SECURITY_CONTROLS.md)**.

---

## Testing, Linting & CI

```bash
# Run the test suite (isolated temporary SQLite DBs; never touches production)
pytest

# Run targeted suites
pytest tests/test_security*.py tests/test_scoring*.py
pytest -m smoke

# Run Ruff linter (E, F, W, I including F401, F811, E722)
ruff check .

# Run Mypy static typecheck on configured core modules
python -m mypy
```

GitHub Actions ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) runs a multi-lane gate on pushes and pull requests to `main`:

1. **lint** — bytecode compilation check + `ruff check .` + `python -m mypy`
2. **test** — fast isolated SQLite unit & integration suite
3. **postgres-smoke** & **unit-postgres** — full migrations, runtime smoke, and concurrent PostgreSQL shadow-delivery tests
4. **migration-safety** — Alembic migration integrity and PostgreSQL upgrade/downgrade safety checks
5. **recovery-core** — synthetic PostgreSQL backup restore + score-commit crash-window recovery drills
6. **pip-audit** & **tournament-audit** — dependency advisory scanning and read-only workflow verification

Production deploys automatically from `main` on Railway with `flask db upgrade` configured as `preDeployCommand`.

---

## Documentation Index

- **[USER_GUIDE.md](USER_GUIDE.md)** — End-to-end tournament operator manual (roles, imports, scoring, portals, troubleshooting)
- **[DEVELOPMENT.md](DEVELOPMENT.md)** — Architecture, models, routes, configuration reference, and changelog
- **[docs/SCHEDULING_VERIFICATION.md](docs/SCHEDULING_VERIFICATION.md)** — Pre-show heat, stand-assignment, and flight verification checklist
- **[docs/SECURITY_CONTROLS.md](docs/SECURITY_CONTROLS.md)** — Account provisioning, RBAC boundaries, rate limits, and security controls
- **[docs/STRATHMARK_SHADOW_OPERATIONS.md](docs/STRATHMARK_SHADOW_OPERATIONS.md)** — Shadow handicap workflow and outbox operations
- **[docs/RECOVERY_DRILLS.md](docs/RECOVERY_DRILLS.md)** — Crash-window, backup restore, and offline replay drills
- **[docs/RELEASE_CHECKLIST.md](docs/RELEASE_CHECKLIST.md)** & **[docs/ROLLBACK_SOP.md](docs/ROLLBACK_SOP.md)** — Release and rollback procedures
- **Architecture Decision Records (`docs/adr/`):**
  - **[ADR 001: PostgreSQL `SKIP LOCKED` Shadow Outbox](docs/adr/001-postgres-skip-locked-shadow-outbox.md)**
  - **[ADR 002: User-Bound HMAC Offline Score Replay](docs/adr/002-hmac-offline-score-replay.md)**
  - **[ADR 003: Modular Preflight and Scoring Boundaries](docs/adr/003-modular-preflight-and-scoring-boundaries.md)**

---

## License

Released under the [MIT License](LICENSE). Copyright &copy; 2026 Alex Kaper.
