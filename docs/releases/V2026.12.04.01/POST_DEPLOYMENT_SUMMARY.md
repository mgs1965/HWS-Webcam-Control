# Harpenden Weather Station
## Post-Deployment Summary: Rainfall Recovery and Dashboard Enhancement

**Release:** V2026.12.04.01  
**Deployment date:** 4 December 2026  
**Project:** Harpenden Weather Station (HWS)  
**Database:** SQLite v3  
**Git commit:** `f6f5f13`  
**Deployment status:** Successfully completed and verified

### 1. Executive Summary

The December 2026 release successfully completed the recovery of historical rainfall data for 2026 and introduced enhanced rainfall reporting to the Harpenden Weather Station website.

The work addressed missing daily rainfall values in SQLite v3, established explicit rainfall provenance, introduced minute-resolution rainfall graphs and improved the presentation of incomplete historical records.

**Key achievements:**

- Reconstructed 258 historical rainfall days from January–November 2026.
- Preserved 76 unresolved days without introducing estimated or fabricated rainfall.
- Established provenance records for 337 days.
- Introduced dedicated minute-level and historical daily rainfall JSON feeds.
- Enhanced rainfall graphs and historical comparisons.
- Successfully deployed and verified the public website.
- Validated database backup, restoration and targeted rollback procedures.

All changes were tested against isolated environments and rehearsal databases before production deployment.

### 2. Historical Rainfall Recovery

The recovery used historical Meteobridge observations stored in SQLite.

A conservative validation process assessed observation coverage, rainfall anomalies, missing periods and differences between UTC and British local calendar dates.

#### Recovery results

| Classification | Days |
|---|---:|
| Reconstructed from minute observations | 258 |
| Unresolved | 76 |
| Total January–November days | 334 |

The reconstructed observations represent **388.4 mm of provisional known rainfall**.

This is not a complete annual rainfall total because 76 days remain unresolved.

#### Complete monthly rainfall totals

| Month | Rainfall |
|---|---:|
| January | 61.6 mm |
| February | 76.8 mm |
| August | 46.4 mm |

Other January–November monthly totals remain `NULL` because their underlying daily records are incomplete.

#### Historical preservation

The recovery preserved:

- The 19 previously unresolved dates from 2023–2025.
- Existing December 2026 authoritative rainfall.
- Original Meteobridge observations.
- Existing SQLite quality flags.
- All unrelated historical measurements.

### 3. Rainfall Data Validation

Historical rainfall was reconciled against the legacy weather archive using `Europe/London` calendar boundaries.

**All 326 available legacy archive dates matched the corresponding Meteobridge observations after timezone reconciliation.**

This confirmed consistent historical processing and explained previously identified differences between UTC and BST daily totals.

However, agreement between sources derived from the same observations does not independently establish physical rainfall accuracy.

The 28 July 2026 rainfall observation remains unresolved because a 25.6 mm reading occurred after an observation gap while the concurrent rainfall rate was zero.

### 4. Rainfall Provenance

A dedicated `rainfall_provenance` table was introduced as an additive SQLite v3 extension.

| Classification | Records | Confidence |
|---|---:|---|
| `RECONSTRUCTED_MINUTE` | 258 | Provisional |
| `UNRESOLVED` | 76 | Unknown |
| `AUTHORITATIVE_DAILY` | 3 | Authoritative |
| **Total** | **337** | |

The table records source information, reconstruction method, observation count, confidence, audit reference and explanatory notes.

Existing quality flags were preserved without modification.

### 5. Website Enhancements

The rainfall dashboard now supports:

- One-hour minute-resolution rainfall graphs.
- Twenty-four-hour minute-resolution rainfall graphs.
- Visible gaps where observations are missing.
- Seven-day and monthly rainfall charts.
- Historical rainfall records extending back to 2011.
- Annual rainfall comparisons.
- Cumulative rainfall graphs that stop at unresolved dates.
- Clear identification of incomplete rainfall periods.
- CSV export with unknown values preserved as blanks.

Two dedicated JSON feeds were introduced:

- `weather_rainfall_minute.json`
- `weather_rainfall_daily.json`

These are generated from canonical SQLite data and published alongside the dashboard.

### 6. Testing and Validation

The following tests completed successfully:

| Test | Result |
|---|---|
| Rainfall reconstruction audit | PASS |
| UTC/BST reconciliation | PASS |
| Clone-only recovery | PASS |
| Provenance migration | PASS |
| SQLite integrity | PASS |
| JSON publisher compatibility | PASS |
| Daily finaliser compatibility | PASS |
| Quality-control compatibility | PASS |
| Dashboard generation | PASS |
| Chromium browser testing | PASS |
| Database backup and restore | PASS |
| Guarded migration rehearsal | PASS |
| Targeted rollback rehearsal | PASS |
| Production migration | PASS |
| Public website verification | PASS |

The production database passed SQLite integrity checks following migration.

The Meteobridge collector and publication services were successfully restarted.

### 7. Backup and Recovery

A verified pre-migration backup was retained:

`rainfall-preproduction-20261204T100656Z.db`

**SHA-256:**

`ffbaee91eeda7bc9fb40b609674732ceb923018759bc032ddb11a670599f201c`

Backup and restoration were tested successfully.

A targeted rollback utility was also developed and validated against a full-size database clone.

This allows the rainfall migration to be reversed without restoring the entire database and potentially losing subsequently collected weather observations.

### 8. Production Deployment

**Previous release:** V2026.12.01.03  
**New release:** V2026.12.04.01

The new application release was created from the previous production version, incorporating only the validated rainfall changes.

The application release symlink was switched atomically.

The dashboard publisher subsequently reported:

- Publication completed successfully.
- Remote verification successful.
- Dashboard state: HEALTHY.

The public rainfall page was subsequently checked and confirmed operational.

### 9. Source Control

The completed source changes were committed to Git.

**Commit:** `f6f5f13`

**Message:** Add canonical rainfall history and minute rainfall graphs

Four files were committed:

1. SQLite weather JSON publisher.
2. Dashboard generator.
3. Rainfall HTML template.
4. Shared JavaScript chart renderer.

The commit contained 156 insertions and 38 deletions.

### 10. Outstanding Activities

The deployment is complete. The following operational activities remain:

1. Confirm the next unattended daily finaliser completes successfully.
2. Confirm the next unattended SQLite QC cycle completes successfully.
3. Continue monitoring minute-level rainfall collection.
4. Retain the recovery audit, migration proposal, manifest and verified backup.
5. Investigate unresolved rainfall dates if additional independent evidence becomes available.

The 76 unresolved dates should remain unknown unless supported by further validated observations.

### 11. Final Outcome

**Release V2026.12.04.01 was successfully deployed and publicly verified on 4 December 2026.**

The project has delivered a more complete, traceable and reliable historical rainfall dataset alongside improved minute-resolution rainfall visualisation.

The implementation preserves uncertainty where observations are insufficient, distinguishes provisional reconstructions from authoritative daily totals and provides a tested recovery mechanism.

**Overall status: COMPLETE**

*Operational follow-up: Verify the next unattended daily finaliser and QC runs.*
