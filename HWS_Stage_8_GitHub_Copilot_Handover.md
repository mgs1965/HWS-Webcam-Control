# Harpenden Weather Station: GitHub Copilot CLI project handover

**Prepared:** 8 December 2026  
**Owner:** Mark Sanders  
**Host:** `juipter-1` (Raspberry Pi, aarch64)  
**Repository:** `/mnt/weathercam/HWS-Webcam-Control`  
**Last confirmed HEAD:** `1bedbb2` (`Stage 8: integrate guarded safety tests with CI`), published to `origin/main`  
**Purpose:** Enable a GitHub Copilot CLI session on the Raspberry Pi to continue the SQLite v3 Meteobridge recovery project from the current verified checkpoint, without repeating completed work or weakening operational safety.

> **Evidence status (8 December 2026):** Test-integration Stages A-D are complete. With explicit operator approval, exactly eight integration files were committed as `1bedbb2` and pushed with the ten previously unpublished commits. GitHub Actions run [48160077822](https://github.com/mgs1965/HWS-Webcam-Control/actions/runs/48160077822) passed on genuine UID/effective UID/GID/effective GID **1001**: **168 Stage 8 tests and 86 subtests passed**. General tests, Chrome smoke tests and release checks also passed. Stage A's original 17 tests passed in both orders; their files are now committed, not pending Stage B work. Reports and this handover remain untracked and are not part of that commit. Stage 8 authorisation remains absent. Production disablement is based on the operator's supplied `HWS_PRODUCTION_RECOVERY_ENABLED=0` confirmation; the assistant did not bypass the restricted configuration file. No production/original-clone database or Pi service was accessed.

## 1. Project overview

The Harpenden Weather Station has three weather stations feeding a SQLite v3 weather-data pipeline, with Meteobridge integration, missing-observation detection, recovery planning, guarded execution, checkpoint accounting, verification and finalisation. Related weather-camera and website-publishing services run on the same Pi; do not disrupt them during recovery development.

- **Station 0:** Davis VP2 Plus, including additional greenhouse, ground-level and soil sensors.
- **Station 1:** Ecowitt Wittboy. Last reported offline; do not assume live readings.
- **Station 2:** WeatherFlow Tempest. Last reported online.
- **Sensor mapping:** Davis greenhouse `th11temp`; Davis ground-level `t3temp`; Tempest outdoor temperature `th2!0temp` (and related `th2!` readings). Historical sensor channels may have been reassigned, so avoid assuming fixed historical identities.

The current development focus is **Stage 8**, production-readiness and isolated-clone recovery rehearsal, not broad dashboard or NAS troubleshooting. The NAS issue was explicitly set aside.

## 2. Absolute safety boundaries

1. **Production recovery must remain disabled:** last confirmed `/etc/weathercam/recovery-authorisation.conf` contained `HWS_PRODUCTION_RECOVERY_ENABLED=0`.
2. **Stage 8 clone authorisation was absent:** `/etc/weathercam/stage8-clone-authorisation.conf` did not exist at last check. Do not create it or enable execution/finalisation flags without a separate explicit approval.
3. **Original Stage 8 clone is evidence, not a test fixture.** Do not modify, reconcile by writing, reset, replace or reuse it for another execution.
4. Do not start/restart the Stage 8 service, execute recovery, call Meteobridge, change credentials, touch production databases, or alter the shared engine lock without specific approval.
5. Do not run GitHub Copilot CLI as root or grant automatic unrestricted shell permissions. Review proposed commands. Do not use `sudo` for routine coding/tests.
6. Use disposable, explicitly isolated fixtures for all mutation, interruption, locking and end-to-end tests. Audit hooks are defence in depth, **not** an operating-system sandbox.
7. Keep the existing Stage 7 and production identity, authorisation, lock, provenance, batch and finalisation guards intact. Fail closed when evidence is incomplete.
8. Do not automatically commit or deploy. Stage only approved paths; avoid `git add .` and `git clean` because many unrelated backup/untracked files exist.
9. Do not paste `|| exit 1` into an interactive terminal: a failed command can close the shell/window. Also avoid unnecessary CRLF/control-character paste artifacts.

## 3. Verified completed milestones

### Stage 7

- Controlled clone-only Davis VP2 Plus rehearsal completed on 7 December 2026.
- Recovered missing `th0temp` at 2026-12-03 02:04 UTC (7.6 C), verified batch 8175 and finalised the clone checkpoint.
- Stage 7 clone authorisation revoked; production recovery remained disabled.
- Stage 7 commit: `cfa731f`.

### Stage 8 installer security

- Replaced an overbroad filename check that rejected Python modules containing `lock` with protection for actual `.lock` files, unsafe paths and the named engine lock.
- Legitimate `sqlite_v3_recovery_production_lock.py` and `sqlite_v3_recovery_stage7_lock.py` are permitted as Python dependencies.
- 17 installer tests passed; `git diff --check` passed.
- Commit: `7385ac7` (`Stage 8: harden installer filename validation and tests`).

### Stage 8 reproducible release integrity

- Resolved validator disagreement over `sqlite_v3_recovery_stage8_installer.py`: installer is **source-only**, excluded only from initial runtime-root discovery, not from recursive import closure.
- Preserved the 44-file runtime manifest, 15 staged / 9 rollback / 29 preserved / 6 new contract, all destinations and historical rollback hashes.
- Added previously untracked evidence modules and deployment inventory to Git.
- Added 9 deployment tests; 9 deployment + 17 installer tests passed in working checkout and isolated candidate-source export (26 each).
- Export validated import closure, hashes and missing-evidence negative tests; no real deployment or database access.
- Commit: **`bcd5150`** (`Stage 8: complete reproducible deployment validation`), six files; index confirmed empty afterwards.

**Committed release-integrity paths:**
- `hws-stage8-deployment-manifest.txt`
- `sqlite_v3_recovery_production_evidence.py`
- `sqlite_v3_recovery_production_evidence_coordinator.py`
- `sqlite_v3_recovery_stage8_deployment.py`
- `stage8-deployment-inventory.txt`
- `test_stage8_deployment.py`

### Stage A: test-only isolation foundation

- **Completed successfully**, initially in a disposable 53-input source export.
- Added `hws_stage8_test_safety.py` and `test_stage8_test_isolation.py`.
- **17 isolation tests passed in normal order and 17 in reverse order**, in the same interpreter: 34 final executions, no failures/errors or unexpected independent-backstop violations.
- All 70 fixture/sentinel roots from the final run were removed; the disposable source export was also removed.
- Verified external database/file access rejection, descriptor-relative containment, SQLite attachment restrictions, network/process rejection, worker-thread enforcement, and setup/cleanup/state-restoration behaviour.
- Python audit hooks and the independent backstops remain cooperative safeguards, **not an OS sandbox**. Retain the limitations documented in the results report.
- Existing safety/preparation suites, CI, runtime code, engine, deployment contract, authorisation and execution flags were unchanged. Pytest and the existing suites were not run in Stage A.
- Initially uncommitted at the Stage A checkpoint; both Python files are now committed in **`1bedbb2`**. `stage8-test-isolation-stage-a-results.txt` remains untracked.
- Detailed historical evidence: `stage8-test-isolation-stage-a-results.txt`.

### Stage B: guarded discovery bootstrap

- Both existing suites now use per-case guarded unittest lifecycle; `main()` is a thin runner. Collection does not import recovery code or initialise fixture databases.
- All 89 safety and 23 preparation test methods retain their original assertions and AST bodies.
- Added fixture-local identity/account adapters without changing actual account getters or production policy.
- The explicitly approved AST-only engine adapter exposes three data constants, never executable engine APIs.
- All 134 then-selected tests passed normally and reversed; all 528 temporary roots were removed.
- Detailed evidence: `stage8-test-integration-stage-b-results.txt`.

### Stage C: automated runner and lifecycle validation

- Added eight failure-cleanup, constants-adapter and portable-observation regressions.
- All 168 selected methods passed under pytest in both orders and under unittest; the original direct entrypoints passed 89/23 tests.
- Simulated UID 23456/GID 34567 observations passed locally; actual non-1000 execution was subsequently verified in Stage D.
- Initial package-index inconsistency was stopped and explicitly approved for replacement using PyPI only. Disposable source exports/environments were removed.
- Detailed evidence: `stage8-test-integration-stage-c-results.txt`.

### Stage D: published CI integration

- Commit **`1bedbb2501fd6b316e38ad148ebb777b176d7657`** contains exactly five new test/helper files, the two repaired suites and `.github/workflows/test.yml`.
- Operator explicitly approved the eight-file commit and main push, including all ten previous commits. No reports or unrelated backups were committed.
- Stage 8 runs in its own clean pytest process with plugin autoload, bytecode and cache output disabled. Native account preflight requires non-root, non-1000 identities.
- Review found that Stage 7 collection imports the engine. The operator approved excluding exactly the seven separately executed Stage 8 suites from the general step, preventing duplicate execution against a preloaded engine without weakening Stage 8's fail-closed guard.
- Fresh disposable validation passed 168 methods and 86 subtests before publication.
- **GitHub Actions run 48160077822 / job 147809952748 succeeded**, ending 2026-12-08 21:00:55 UTC, for the exact published SHA.
- Actual runner UID/effective UID/GID/effective GID: **1001/1001/1001/1001**.
- Stage 8: **168 passed, 86 subtests passed** in 16.17 seconds. General suite: **127 passed, 1 skipped, 4 subtests passed**. Both Chrome smoke tests passed; shell parsing, release verification and release ZIP build succeeded.
- Detailed evidence: `stage8-test-integration-stage-d-results.txt`. Source is committed/published; reports and this handover remain uncommitted.

## 4. Original Stage 8 clone: last observed state

**Clone:** `/mnt/weathercam/meteobridge-analysis/hws-stage8-production-clone-20261207T162932Z`

- Databases: `weather.db`, `checkpoints.db`.
- Checkpoint 1: station 0, `th0temp`, one missing observation, `RUNNING`, attempt count 1, inserted total 0, terminal failure 0.
- Attempt 1: `STARTED`, `starting_batch_id=8337`, `recovery_batch_id=NULL`, verified inserted 0, no completion time.
- Latest `weather.db.import_batch.id` was **8337**, with no later batch observed.
- Stage 8 service last observed `ActiveState=inactive`, `SubState=dead`, `Result=success`.
- Stage 8 authorisation absent; production recovery disabled.

**Interpretation:** This is an **unresolved registered attempt**, not a completed recovery or a proven failure. An unchanged maximum batch ID is not sufficient alone to declare `NO_BATCH`: verification must also consider snapshot, observation coverage, provenance, worker termination and batch history integrity. Preserve the original clone unchanged.

## 5. Existing Stage 8 code and key findings

Stage 8 modules present at last inspection:

- `sqlite_v3_recovery_stage8_authorisation.py`
- `sqlite_v3_recovery_stage8_clone_adapter.py`
- `sqlite_v3_recovery_stage8_config.py`
- `sqlite_v3_recovery_stage8_coordinator.py`
- `sqlite_v3_recovery_stage8_deployment.py`
- `sqlite_v3_recovery_stage8_failure.py`
- `sqlite_v3_recovery_stage8_guarded_handoff.py`
- `sqlite_v3_recovery_stage8_installer.py`
- `sqlite_v3_recovery_stage8_lifecycle.py`
- `sqlite_v3_recovery_stage8_registered.py`
- `sqlite_v3_recovery_stage8_service_authorisation.py`
- `sqlite_v3_recovery_stage8_service.py`
- `sqlite_v3_recovery_stage8_subprocess.py`
- `sqlite_v3_recovery_stage8_verification.py`

`sqlite_v3_recovery_stage8_failure.py` has `TRANSITION_ENABLED = False`. Its read-only validator expects checkpoint `RUNNING`, attempt `STARTED` and no recovery batch. Its mutation path requires a lock lease, authorised mutation context and `NO_BATCH` re-verification; it reserves the weather writer and updates attempt/checkpoint/claim in a checkpoint transaction with rollback before commit. This is **not cross-database atomicity**. Do not enable transitions simply to close the original attempt.

The GitHub Copilot review identified these outstanding engineering concerns:

1. **Automated safety-test integration: resolved in `1bedbb2`.** All 112 original scenarios retain their assertions; guarded discovery, cleanup, fixture-only identity mapping and actual UID/GID-1001 CI execution are verified. Preserve the clean-process CI partition and cooperative-guard limitations.
2. **Reconciliation-only completion:** Interrupted registered attempts need a separately authorised path that verifies worker termination and evidence, then reconciles without invoking the recovery engine again.
3. **Batch-boundary regression:** A missing or regressed maximum batch ID must not be classified as `NO_BATCH`.
4. **Lock identity:** Pin/revalidate the lock pathname's device/inode against the held descriptor, reject hard-link/path replacement attacks.
5. **Rollback semantics:** Distinguish an evidenced, closed no-batch failure from an unexplained missing recovery batch.
6. **Installer hardening:** Directory ancestor/symlink/ownership policy, competing installers and interrupted multi-file installation recovery need attention.
7. **Lifecycle API clarity:** Distinguish pre-registration preparation, registered validation, reconciliation and execution; some 'validation-only' paths create a lock file.
8. **Offline end-to-end verification:** Exercise the real engine against representative isolated data/responses with no live Meteobridge access, then perform a separately authorised rehearsal on a **new** clone.

## 6. Current checkpoint and next development gate

The detailed integration design is recorded at:

`/mnt/weathercam/HWS-Webcam-Control/stage8-test-integration-plan.txt`

Its `PLAN ONLY - AWAITING APPROVAL` header is historical. A/B/C/D were approved
in stages, implemented, reviewed, tested and published as recorded above.
Do not repeat Stage B or treat its source files as untracked.

**Next development task: planning only.** Reassess the original review's
batch-boundary regression and held-lock pathname/inode findings against
current runtime source, then propose the smallest correction and disposable
negative tests. No runtime fix is authorised by the test-integration approval.

Before any further implementation:

- Verify current Git/remote state against `1bedbb2` and preserve unrelated untracked files.
- Recheck authorisation absence using metadata only; never query production/original-clone databases.
- Distinguish the operator-confirmed production-disabled flag from a fresh independent read; do not bypass permissions.
- Obtain explicit approval for the next scoped runtime change and its disposable validation plan.

The original registered attempt remains unresolved historical evidence.
Passing CI does not authorise recovery, reconciliation writes, deployment,
services, authorisation changes or production activation. No further commit
is authorised by the one completed eight-file publication approval.

## 7. Recommended remaining execution order

1. Test integration A-D is complete and published with genuine non-1000 CI evidence. Prepare and obtain approval for the next runtime-safety plan; do not repeat or silently extend the completed publication.
2. Harden batch boundary verification and lock inode identity; add focused negative regression tests.
3. Implement and validate reconciliation-only handling of interrupted attempts without worker replay; keep the original clone untouched.
4. Align no-batch rollback readiness and deployment/interrupted-install safeguards.
5. Run offline end-to-end tests with disposable fixtures and recorded Meteobridge responses.
6. Conduct a separately approved **new-clone** Davis recovery rehearsal, verify exactly one insertion, 60-minute coverage, checkpoint/attempt/claim consistency, no off-target inserts and retained evidence; revoke authorisation.
7. Review production readiness, monitoring, rollback/runbooks and operational acceptance. Production activation is a **separate approval**, not implied by Stage 8 completion.

**Planning-only estimate previously discussed:** roughly 8–15 hours active work for Stage 8 and 20–40 hours for the broader SQLite v3 recovery project using GitHub Copilot. These are uncertain forecasts, not verified progress measurements; safety defects may extend them.

## 8. Important project reports already on the Pi

- `stage8-copilot-review.txt` — broad read-only code review, risk inventory.
- `stage8-release-integrity-plan.txt` — approved reproducible-release plan.
- `stage8-release-integrity-results.txt` — reported successful implementation, test/export evidence and commit preparation.
- `stage8-test-integration-plan.txt` — original integration design; planning-only header is historical. A-D are now complete.
- `stage8-test-isolation-stage-a-results.txt` — historical Stage A evidence: 17 passes in each order, cleanup checks, limitations and then-uncommitted inventory.
- `stage8-test-integration-stage-b-results.txt` — guarded lifecycle/identity adapter and 134-test results.
- `stage8-test-integration-stage-c-results.txt` — pytest/unittest/direct-entrypoint and lifecycle validation.
- `stage8-test-integration-stage-d-results.txt` — approved CI partition, publication and genuine UID/GID-1001 GitHub Actions evidence.

Review these local documents and actual source/Git state; do not blindly trust summaries. Do not stage report files unless explicitly requested.

## 9. GitHub Copilot CLI working conventions

- Run under user `mgs` from `/mnt/weathercam/HWS-Webcam-Control`.
- Copilot CLI installed at `/home/mgs/.local/bin/copilot`, last reported version `1.0.123-2` on aarch64.
- `copilot --continue` resumes a recent CLI session; `copilot --resume` allows session selection.
- Start each task with a scoped plan, approved change list and clear non-goals. Save comprehensive results to a text report for review rather than requiring long terminal copy/paste.
- Inspect actual files before editing. Never weaken a guard merely to pass a test. Use small reviewable commits with explicit paths after approval.
- Keep terminal commands safe for interactive shells: avoid `|| exit 1`; avoid giant heredocs where possible; prefer concise commands and durable logs.
- Distinguish **read-only**, **disposable fixture mutation**, **original clone mutation**, and **production action** in every proposed operation.
- Do not claim success without actual test output and durable-state verification.

## 10. Suggested first instruction for the Raspberry Pi Copilot session

> Read this handover, `stage8-copilot-review.txt`, and the A-D integration results. Test integration is complete and published at `1bedbb2`; GitHub Actions run 48160077822 passed all 168 Stage 8 tests on genuine UID/GID 1001, plus the existing CI checks. Reports and this handover remain untracked. Verify current Git status and authorisation absence without accessing databases or services. The next task is a **plan only** for batch-boundary regression and held-lock inode/path validation, reassessed against actual source. No further runtime edit, recovery, original-clone/production database access, authorisation change, service operation, sudo or commit is authorised. Production disablement is operator-confirmed, not freshly read by the assistant; never bypass permissions.

---

**Handover principle:** Continue from the latest verified checkpoint, not from a fresh roadmap. Production stays fail-closed; the original Stage 8 clone is preserved; GitHub Copilot handles code/test iteration under explicit human approval.
