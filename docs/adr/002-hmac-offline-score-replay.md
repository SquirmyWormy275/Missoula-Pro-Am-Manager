# ADR 002: User-Bound HMAC Offline Score Replay

- **Status:** Accepted
- **Date:** 2026-04-23

## Context

Field judges score heats in areas with unreliable cellular or Wi-Fi coverage. The PWA service worker (`static/sw.js`) and IndexedDB queue (`static/offline_queue.js`) buffer heat submissions offline and replay them once connectivity returns. Because Flask-WTF CSRF tokens rotate or expire across sessions and reboots, replaying queued POSTs against standard form routes can fail with HTTP 400 (`CSRFError`). Exempting a replay endpoint from CSRF without cryptographic binding would open a cross-site request forgery vector against logged-in scorers.

## Decision

1. **Explicit offline preparation:** Judges prepare heat pages from `/scoring/<tournament_id>/offline-ops`, capturing a manifest bound to the application build ID, tournament schedule fingerprint, and static asset SHA-256 hashes.
2. **User-bound HMAC replay tokens:** `/scoring/api/replay-token` issues a `{timestamp}.{hmac_sha256[:32]}` token keyed with `SECRET_KEY` over `f"{user_id}:{ts}"`, valid for 7 days.
3. **Defense-in-depth replay validation:** `/scoring/api/replay` is CSRF-exempt via `csrf.exempt(app.view_functions['scoring.replay_offline_score'])`, but enforces an active Flask-Login session, constant-time HMAC verification (`hmac.compare_digest`), matching `issuer_user_id` and `issuer_role`, tournament scoring authorization, 30-day queue staleness cutoff, heat/state digest validation, and durable idempotency receipts (`request_id`).

## Consequences

- Queued field scores survive CSRF expiration and network drops without duplicate writes or silent overwrites.
- Cross-user or cross-site replay attempts are rejected with HTTP 403/409 and never mutate scoring state.
- Any schedule edit invalidates the offline schedule fingerprint, forcing explicit reconciliation before stale scores can apply.
