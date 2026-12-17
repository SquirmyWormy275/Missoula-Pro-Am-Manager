# Offline-device preparation and rollout

Use this checklist before assigning a browser/device to race-day score entry
on V2.14.19. It makes the existing offline controls operational; it adds no
authority, migration, scoring change, or deployment permission. The automated
evidence and its limits are recorded in
[the preparation evidence report](evidence/offline-preparation-20261217.md).

An offline package is specific to the application build, schedule, tournament,
issuing account, and role. **Ready** means the service worker verified the
package contents. Race-day readiness additionally requires a successful
cold-offline rehearsal on that actual device and browser profile.

## 1. Reconcile before updating

1. Keep the device online and sign in as the account that recorded its scores.
   Open the tournament's **Offline Ops** page from the event results screen.
2. Record the **Pending Heats** and **Legacy drain** counts. Export any pending
   queue using **Export Queue** and retain it in restricted tournament storage.
   The file can contain competitor results and replay credentials; it is not a
   public evidence attachment or a transferable grant of authority.
3. Use **Sync All** and **Drain legacy queue** while connected. Check the saved
   official results. A timeout, sign-in redirect, HTML page, or authorization
   error is not proof of acceptance. The client removes an entry only after a
   matching accepted receipt. On a local network the **Offline** badge can
   persist even when a fresh authenticated Offline Ops page loads from the
   server. If **Sync All** says the queue remains on the device, keep the
   export and use the individual heat's enabled **Sync** button. Verify the
   receipt and official result for each heat. Leave blocked entries intact.
4. If entries remain, preserve the browser profile and export. Resolve the
   reason in the table before retiring the device. Do not clear site data,
   uninstall the browser, remove the profile, or use **Clear Tournament Queue**
   as an update/recovery step. Unbound legacy entries need manual reconciliation.

Do not switch accounts to rescue a queue: another account cannot acquire its
authority by importing it. Return to the original account. A disabled/deleted
account or lost tournament/role authorization needs an authorized operational
review; bypassing those checks is not a recovery method.

## 2. Prepare the intended device

1. Complete the authorized application update and finalize the schedule first.
   Sign in with the intended active scorer/judge/admin account and confirm its
   tournament assignment. Use the same origin and browser profile on race day.
   Private/incognito profiles and profiles that clear storage on exit are
   unsuitable for retained offline work.
2. Confirm service-worker support and a secure application context (HTTPS for
   remote devices; localhost is suitable for an isolated local rehearsal).
   Plain HTTP on a remote LAN address does not provide this preparation path.
3. Open **Offline Ops** while connected. If the browser is still installing or
   updating its service worker, reload online until the page is controlled.
   Click **Prepare device** and wait for **Ready** and a complete item count.
   The count includes heat pages and required assets, not just heats.
4. Record the tournament, account/role, application revision, browser/version,
   package state/count, and preparation time in the
   [device record](templates/OFFLINE_DEVICE_RECORD.md). For exact package
   identity, an operator may inspect `window.ProAmOfflineContext` in the
   browser console and copy only its build, schedule fingerprint, tournament,
   issuer ID, and role fields into the restricted record. Do not copy cookies,
   page HTML, tokens, or the entire storage profile into a public report.
5. Save/bookmark the prepared heat-entry URLs while online. The package covers
   scheduled heat-entry pages and their assets; it does not promise that the
   dashboard, login, Offline Ops, or every management page opens offline.

An incomplete, failed, invalidated, or permanently preparing state blocks device
handoff. Restore connectivity, confirm the signed-in account and current
schedule, reload online, and prepare again. Never manually alter cache metadata
to make the badge say Ready.

## 3. Prove cold-offline behavior

Run score-entry experiments only in an isolated rehearsal tournament/database
with synthetic results. Do not enter invented scores into a real competition.
Use the actual devices, browser versions, and connection arrangement intended
for the event. A local JavaScript harness does not replace this exercise.

1. Prepare the rehearsal schedule and record every scheduled heat URL. Disconnect
   the device from the server, fully close the browser, then reopen the same
   browser profile while disconnected. Do not log out or clear its data.
2. Open every prepared heat-entry URL directly. Record `opened / expected`
   and confirm the score controls, labels, and local assets render. An offline
   fallback page or blank page is a failure, even if a previous tab still works.
3. Record a synthetic heat score offline. Reload/reopen that page and confirm
   the pending score remains. Local pending/provisional results are not proof
   that the server has committed official results.
4. While still disconnected, close all Pro-Am tabs; the queue stays in browser
   storage. Reconnect, authenticate again as the original account if necessary,
   and freshly open **Offline Ops**. Export the queue before clicking **Sync
   All**, and keep the heat-entry tabs closed until the export is saved. If
   the browser still reports **Offline**, follow step 3 in section 1. Existing
   heat-entry and Offline Ops tabs automatically try to sync on reconnection;
   leaving them open can consume an accepted queue before this rehearsal export.
   Verify the expected official result and that the accepted entry leaves the
   queue. Record the request ID and receipt outcome in restricted evidence.
5. Import the retained copy under the same account and retry its identical
   request. Confirm one stored result and one saved-score audit effect, then
   an accepted duplicate receipt, with no second score mutation. Never edit the
   exported payload to make the replay succeed.
6. In the rehearsal only, verify that logout/account change invalidates prepared
   pages while preserving pending entries for their original account. Return
   to that account online, reconcile, and prepare again. Confirm an account
   outside the tournament is denied access.

After the rehearsal, prepare the actual authorized tournament again online.
Verify its intended heat pages open offline without submitting synthetic scores.
Record that tournament's package identity and counts, then restore connectivity.
Do not infer that a rehearsal package is a package for the live tournament.

## 4. Handoff, invalidation, and recovery

The responsible operator may mark the device record ready only when all listed
checks passed, pending/legacy exceptions are resolved, and the final package
matches the intended tournament, account, and build. Any unchecked item leaves
the record **NOT READY**. Keep the record with the event's restricted evidence;
record a reviewer and timestamp rather than treating CI as operator approval.

| Trigger or symptom | Required response |
| --- | --- |
| Application build or schedule changes | Reconcile pending work; reload online and prepare the new package. Repeat the affected cold-offline checks and record its new identity. |
| Logout, account change, or role mismatch | Prepared pages are invalidated. Original pending entries remain account-bound; return to that account, reconcile, then prepare again. |
| Sign-in expiry or authorization rejection | Reauthenticate as the issuer. Role/tournament loss remains blocked. Never disable CSRF or authentication to replay. |
| Stale score, changed payload, or state conflict | Retain the queue and compare against the current authoritative result with a judge/admin. Do not force overwrite or change request IDs. |
| Old replay entry | The original reauthenticated user may renew eligible replay authority. Entries beyond the 30-day replay window require manual reconciliation. |
| Browser storage loss, missing asset/page, or corrupt package | Device is not ready. Preserve any surviving queue and use the event's approved paper/alternate-device procedure; prepare again online after recovery. |
| Rollback required | Preserve/export queues first and follow the authorized application rollback procedure. Reverting code alone does not restore a device package; recheck account/build/schedule bindings and prepare again. |

This preparation does not enable STRATHMARK shadow authority or copy a shadow
recommendation into official marks. Shadow monitoring/outcome delivery remains
the separate [shadow operations workflow](STRATHMARK_SHADOW_OPERATIONS.md).

## Reproduce the software evidence

Use an isolated checkout with Python 3.11.18 and Node.js installed.
The [software evidence](evidence/offline-preparation-20261217.md) records
both the original baseline and the runtime candidate.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt -r requirements-shadow-verifier.txt pytest
python -m pytest -q -p no:randomly \
  tests/test_offline_scoring_u2.py \
  tests/test_offline_replay_csrf.py \
  tests/test_offline_package_identity.py \
  tests/test_offline_race_day_assets.py \
  tests/test_service_worker_offline_contract.py \
  tests/test_security_final_validation.py \
  --junitxml=offline-preparation.xml
node tests/js/offline_queue_shared.test.js
node tests/js/service_worker_offline.test.js
```

The tests create disposable database state and protect the default production
database. Do not point them at production or provide production credentials.
The existing CI also exercises PostgreSQL and migration/recovery controls.
No physical-device, production-database, or full Windows acceptance follows
from this focused software evidence.
