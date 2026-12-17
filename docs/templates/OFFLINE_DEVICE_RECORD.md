# Offline device record — NOT READY

Copy one record per device/browser profile/tournament. Store completed records
with restricted event evidence. Leave unknown fields blank and checks unchecked;
this template is not a completed acceptance report. Follow the
[rollout checklist](../OFFLINE_DEVICE_ROLLOUT.md).

| Identity | Recorded value |
| --- | --- |
| Device asset label / OS | |
| Browser version / profile label | |
| Application origin / release commit | |
| Application build / schedule fingerprint | |
| Tournament ID / package schema version | |
| Issuing account ID / role / tournament assignment | |
| Preparation time, including timezone | |
| Package state / verified items / expected items | |
| Rehearsal tournament / isolated database evidence reference | |
| Cold-offline heat pages opened / expected | |
| Pending queue count / legacy count before and after reconciliation | |
| Reconciliation control used (Sync All or per-heat Sync) and accepted receipt verified | |
| Restricted export / receipt / audit evidence references | |
| Exceptions and resolution evidence | |

- [ ] Original-account pending scores and legacy entries reconciled; surviving exports protected.
- [ ] Final intended tournament, account, schedule and application build verified online.
- [ ] Service worker controls this profile; preparation says Ready with all items verified.
- [ ] Actual device/browser cold restart opens every prepared heat URL with local assets.
- [ ] Synthetic rehearsal score survives offline reload/restart.
- [ ] Reconnect/re-authentication as issuer delivers an accepted receipt and the expected result.
- [ ] Identical replay has one stored result and no second saved-score audit effect.
- [ ] Rehearsal logout/account change preserves pending work and invalidates prepared pages.
- [ ] Wrong-tournament access is denied; no security control disabled.
- [ ] Final actual tournament package prepared and cold-opened; no synthetic scores submitted there.
- [ ] No unresolved queue/legacy entries or preparation failures; fallback procedure assigned.

**Disposition:** NOT READY / READY FOR THE RECORDED DEVICE, ACCOUNT, BUILD AND SCHEDULE

**Responsible operator / timestamp:**

**Reviewer / timestamp:**

**Changes that require re-preparation:** application build, schedule,
account/role, logout, missing/corrupt browser storage. Record the new identity
and repeated checks in a new dated record; retain this original record.
