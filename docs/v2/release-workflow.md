# Weekly V2 release procedure

This is the operator contract for `run_v2_release.py`, `release_integrity.py`,
`prepare_delivery.py` and `safe_delivery.py`. For latest observed deployment and
activation evidence, consult `recurring-run-closeout-2026-09-15.md`;
`unattended-release-readiness-2026-09-11.md` is historical evidence.
Implementation and local tests are not a supervised live-run pass.

## Prepare

1. Resolve the exact checked-out commit and latest remote state without discarding
   unrelated changes. Use a completed Sunday–Saturday week, explicitly its Sunday
   start in Asia/Kolkata. Data maturity inside buckets is not permission to shift
   the report headline to an older week.
2. Identify the verified complete production notebook artifact and its deployment
   as the preservation/rollback base. Stage into a separate empty directory. The
   seed includes notebook/auth/API/archive files but excludes credentials and build
   caches. Only this week's current/dated report files and weekly index/state may
   change; unrelated added files also fail the gate.
   The canonical weekly and monthly release entrypoints share a nonblocking
   writer lock and a disk preflight. Free space must cover at least 20 GiB of
   working allocation plus a 30 GiB reserve; a larger base raises the estimate.
   Staging uses independent APFS copy-on-write files where supported, with a
   verified full-copy fallback. Retired/incomplete staging payloads are rejected.
   See `storage-reliability.md` for retention, fallback and recovery boundaries.
   Each canonical run saves a retention dry-run receipt before generation under
   the same writer lock. Expired references/missing backup proof leave candidates
   blocked; this diagnostic never enables deletion. Read its printed receipt path
   for candidate counts and blockers. The remaining October 5 duplicate batch
   stays protected pending separate backup/reference checks and deletion approval.
3. Check read-only BigQuery access and approved target sources. Google/Bing raw
   evidence, including TY/LY comparisons, follows the existing metric definitions;
   missing source fields stay unavailable. See `future-platform-history-2026-09-11.md`.
   The recurring source-anomaly preflight blocks extreme negative CE/day revenue
   and missing/non-finite required economics. Source reconciliation runs before
   staging and again before deployment: W0/W−1/weekday-aligned LY revenue,
   business CM1, marketing cost and ROI must match fresh source operands.
   Attached monthly forecasts must match the warehouse's full-month predicted
   revenue, the same authority as Revenue Goals, rather than weekly extrapolation.
   Preserve failed receipts and notify; do not clamp suspect values or bypass a
   gate. New weekly attempts capture one immutable CES source timestamp before
   generation; independent source checks read that same version with fresh BQ
   jobs. Existing attempts are never overwritten. See
   [source-version-recovery-2026-11-23.md](source-version-recovery-2026-11-23.md)
   for cutoff scope and isolated recovery boundaries. See `source-correction-2026-11-10.md` for thresholds and the separate
   in-place correction procedure for an already-sent edition.
   The pipeline uses Application Default Credentials (ADC), not just the browser
   login. For the Drive-backed target table, renew with
   `gcloud auth login aaradhya.rai@headout.com --enable-gdrive-access --update-adc --force`.
   A later plain `gcloud auth login --update-adc` can replace those credentials
   without Drive scope; do not run it during a release. Verify the actual target
   source after renewal. On October 19, CLI command logs established that a plain
   login at 11:03 IST replaced the successful Drive-enabled 10:58 login; the
   initiating person/process was not established. Never print credential files,
   tokens or OAuth request/response logs when checking this boundary.
   The October 2026 source cutover uses `fct_orders_lambda` and
   `fct_bookings_lambda`; neither retired name is an automatic fallback.
   Booking CE/market/TGID/variant dimensions come from orders via `order_id`.
   Booking dates retain the old `America/New_York` creation-date boundary and
   the old Uncaptured exclusion, including NULL-status behavior. Order dates,
   economic allocations, report formulas, bucket rules and the 80 GiB cap are
   unchanged. `verify_lambda_sources.py --week YYYY-MM-DD` dry-runs all market
   and Headout order/booking consumers. Add `--reconcile` for read-only key-grain,
   variant/TGID and W0/W-1/LY history checks on a completed week. Never treat a
   dry run as value parity, or a partial current week as a completed report.
   Variants retain known order-owned economics when eligible booking context is
   absent, without inventing booking IDs/counts or lead-time shares. The
   verifier labels matching null facts `passed_with_source_gaps`, never a clean
   value-parity pass or a substituted zero; inspect its unavailable examples.
   That diagnostic status does not waive missing required release evidence.
   Old tables are no longer available for a live old/new comparison; frozen
   reports remain untouched, and source restatements must not be relabelled as
   proven equality to an old publication.
   October 24 source verification: 199 dry runs passed for all 17 markets plus
   Headout. Completed-week (October 11–17) reconciliation covered 12 TY/LY weeks:
   2,514,386 unique orders, 3,485,853 unique bookings and 5,398 reconciled TGID
   parent/variant groups. Two pre-existing source gaps were retained and flagged:
   CE 5809 / week September 27 has one order with NULL actual revenue; Amsterdam
   CE 1019 / October 4 / 5–7-day lead time has one booking with NULL net value
   (the legacy period SUM/CASE showed zero, while its history was NULL). Both
   patterns also exist in the frozen October 19 snapshots. No historical data
   was rewritten. Full fixture verification passed 470 tests with disk capacity
   mocked only in the test process; real release preflight still required
   50 GiB and failed at approximately 43 GiB free. Do not bypass that guard.
   November 2: lambda bookings no longer expose `experience_id`. The variant
   query restores the old `COALESCE(component TGID, raw booking TGID)` lookup
   from `analytics_intermediate.components` and the latest update per booking in
   `analytics_staging.stg_database__bookings_logs`. Retain its existing combo
   exclusion, order economics/allocation and NULL lead-time semantics. Never
   remove the TGID predicate or replace booking TGID with order TGID to compile.
   Source reconciliation also checks component-key uniqueness to detect fan-out.
4. Before authorized deployment, run `python3 alert/v2/delivery_access.py`. All
   configured markets plus Headout must support Slack history/thread reads. The
   runtime token is `REVENUE_ALERT_SLACK_TOKEN`; never print or commit it. Private
   Headout requires `groups:history` and app membership. Only an authorized app
   collaborator/admin can change scopes and re-authorize the app.
5. Before preparing a **new** alert bundle, use the connected Headout Slack
   `slack_list_user_groups` read tool to verify the groups allowlisted in
   `alert/v2/market_growth_groups.json`. Save a fresh local observation to
   `.cache/weekly_report/slack_group_availability.json` with schema
   `weekly-slack-group-availability/v1`, `team_id: T029AQ5LB`, timezone-aware
   ISO `observed_at`, and `groups: [{id, handle, disabled, member_count}]`
   (`member_count` is Slack's `user_count` when available). Record actual tool
   results only; do not reuse old evidence or invent availability. This is a
   read-only check; the bot need not be granted additional scopes. The current
   bot cannot list user groups, but can mention verified IDs. If this read is
   unavailable, leave the observation absent: alerts retain mandatory verified
   individual BGM mentions. Missing/disabled/empty/renamed groups and observations
   older than 24 hours also fall back to individuals. Active verified Growth
   groups are added to the first parent alert; individual tags remain present
   even then. No global/regional group is inferred for an unmapped market.
   `prepare_delivery.py` freezes the result into `recipient_resolution.json`
   and the new bundle. Existing bundles, alerts and retries are never rebuilt
   to change recipients; no separate follow-up notification is needed next run.

```sh
python3 scripts/weekly_report/run_v2_release.py --week YYYY-MM-DD \
  --base-notebook /absolute/path/to/verified-complete-notebook --plan
```

Review the plan. Omit `--plan` for local package generation with read-only source
queries; no deployment, Slack posts or Sheet writes occur by default. Do not run
the build twice into the same package: the immutable bundle and nonempty-stage
guards intentionally stop accidental regeneration.

## Authorized release

For a newly approved release, add `--deploy --post-alerts` to that command only
when the user has authorized both. The sequence is baseline/access gates → seed
complete notebook → all markets + true-global Headout → goals/OKRs/parity → shared
CSEE/Nordics page → readiness/staging → frozen alert/RCA bundle → preservation
manifest → explicit Vercel deployment → live verification → frozen delivery.

All Top/Bottom CE RCA is prepared before delivery. The preparation deduplicates CE
queries and constrains batches; byte-cap failures split the batch without raising
the cap. Missing/failed RCA stops the batch before any parent is posted. The
shared CSEE/Nordics page continues to contain separate datasets, not combined
totals; aggregation remains paused.

The canonical generator builds snapshots first, then renders V2 once after
goals/OKRs. It does not generate legacy HTML. Explicit V1/`both` fallback commands
remain available for deliberate compatibility work. Do not invoke fallback or
low-level publish scripts concurrently with a canonical release or retention.

Never substitute `run_weekly.py --alert-version v2 --post` or the V1 poster. The
staged V2 command is dry-run-only; V1 code remains the explicit fallback, not an
automatic retry path.

## Deployment transport and recovery

As of 17 November, new attempts use the shared incremental transport, bounded
BQ runtime, market/query checkpoints and common baseline finalizer described in
[shared-release-reliability-2026-11-17.md](shared-release-reliability-2026-11-17.md).
The archive adapter described below remains the recorded mode for old attempts
and an explicit reviewed recovery option. New incremental attempts use the same
pinned CLI/runtime and guarded retries, but stream hashes without retaining all
historical HTML in memory. A missing-byte budget stops unexpected provider-cache
misses; never switch modes or reupload automatically after an uncertain attempt.


The recurring `deploy-vercel` step calls `vercel_upload.py`; do not replace it
with a raw `vercel deploy` retry. The transport preflight runs before generation
and reads the verified base's project link. It requires the reviewed Vercel CLI
52.0.0 upload module and Node 24 LTS (already installed on the release Mac).
`WEEKLY_VERCEL_CLI` and `WEEKLY_VERCEL_NODE` may select their installed paths;
unreviewed versions/module hashes stop before expensive work. No software is
automatically installed or globally patched during a release.

The separately authorized November 16 tool restoration installed the unchanged
52.0.0 package under `.cache/vercel_upload/vendor-52.0.0/`, with lifecycle scripts
disabled. Selection order is explicit `WEEKLY_VERCEL_CLI`, this restored local
entry, then PATH. Every selected entry still passes the exact version/module
hash checks and uses reviewed Node 24; a bad override does not silently fall
back. This prevents unrelated global CLI upgrades from changing the release
runtime. Restoring a missing local copy is a maintenance action, never an
automatic install during a scheduled run. The upload adapter/limits are unchanged.

The helper copies only CLI tool files into `.cache/vercel_upload`, outside the
notebook. A version/hash-guarded adapter uses 8 MiB compressed archive parts,
original byte-buffer request bodies, fresh HTTPS connections and bounded retries
for EPIPE and actual server 5xx responses, including plain-text error bodies.
Each part gets at most three retries with 1–5 second backoff. Authorization and
other non-transient failures stop. Configured proxy/custom TLS settings are
preserved. TLS verification, credentials, project scope,
notebook bytes and all report/alert logic remain unchanged. The adapted upload
module is byte-identical to the November 9 successful supervised recovery.

The complete preserved notebook is about 560 MiB compressed. The overall upload
budget is bounded at 90 minutes; a slow uplink exceeded the former 30-minute
budget during the November 10 correction. This changes transport waiting only,
not report bytes, retries, source caps or delivery gates. A timeout without an
identity still stops for reconciliation. Never start another upload merely
because the progress display is slow. Preserve the failed attempt receipt/logs;
an operator must establish that no deployment was created and production did not
advance before authorizing a separate recovery attempt from the same artifact.

Uploads use `--no-wait --format=json`. The helper then records and inspects the
created deployment instead of relying on the CLI's long-running build watcher.
`deployment_transport.json` binds the deployment reference to the artifact hash
and verified base. Its stdout/stderr logs are retained alongside it. A monitor
timeout resumes the same ID; it must never create a second deployment. If an
interruption lost the receipt update, a retained CLI acknowledgement can recover
the reference. Unknown upload outcomes without a confirmed reference stop for
reconciliation. Never remove these receipts/logs to force a fresh upload.

To resume a known deployment from its prepared package, use the receipt's exact
transport command without `--under-release-lock`; the standalone helper acquires
the shared weekly/monthly writer guard. Keep the same notebook, base, manifest
and transport receipt. Do not rerun `run_v2_release.py` into the populated package.
The internal `--under-release-lock` flag only accepts a canonical child whose
parent actually owns the shared guard. Return status `ready_for_browser_verification`
means deployment only: the exact-artifact browser and frozen Slack delivery
gates below are still mandatory. This helper never queries data or sends alerts.

Changing CLI/runtime pins requires review of the vendor adapter contract and
rerunning its fault-injection tests. The guards do not promise Vercel/network
availability; exhausted retries stop with recovery state intact and require a
failure notification.

## Browser verification handoff

Browser mode is the default because the user selected their signed-in browser.
The run pauses with `awaiting_browser_verification` after deploying when no
observations exist. Its receipt's `planned_steps` retains the exact verification
and delivery commands; `steps` records only attempted work. Neither a pause nor
deployment means alert completion. Do not rerun generation/deployment to resume.

Use CUA to freshly visit every route in `artifact.json.browser_files`. For each:

- Confirm the canonical final URL and inspect the displayed market/week and UI.
- Read each `browser_components` selector/index individually using DOM text
  access; bulk array evaluation can truncate large report-data strings.
- Compute SHA-256 of each UTF-8 script/style text, then SHA-256 of JSON.stringify
  of the ordered objects `{tag,sha256,src}`. Use the manifest's original components;
  do not include browser-extension-injected nodes or fabricate observations.
- Record `{file,url,sha256,visible_text,observed_at}`. Do not access cookies,
  storage, authentication codes or session tokens.

Save the observation array into the package's `browser_observations.json`, then
execute the receipt's planned `verify-live-reports` command. Coverage, canonical
URLs, data/UI fingerprints and timestamps are checked. Evidence must be under
one hour old; collect it again on expiry or deployment change. Optional HTTP mode
requires an approved externally supplied session and verifies exact file hashes;
it is not a workaround for browser authentication.

## Delivery and recovery

New weekly parent alerts omit the feedback Canvas link by default (approved
30 November 2026). The report link, recipients, metrics and second alert/RCA
remain unchanged. `--feedback-canvas-url` is an explicit opt-in only. In-place
edits to an already delivered edition retain its original bundle/ledger and
use a separate correction plan, journal and fresh Slack verification receipt;
do not replay the original frozen delivery after such an edit.

Run the receipt's planned `post-alerts` command only after successful live proof.
It binds the frozen bundle's headline hashes to the verified artifact, preflights
all Slack destinations, locks delivery and reconciles existing parent/reply state.
The only supported retry is that same command with the same immutable bundle,
existing `alert/posted_ledger.json` and persistent delivery journal.

- Never clear, replace or rebuild a ledger/journal to retry.
- Never repost existing parents or overwrite matching complete RCA threads.
- Lost acknowledgements are reconciled by deterministic IDs and Slack read-back.
  Ambiguous absence, deleted messages, changed content or duplicate matches stop
  for review; they are not permission to send another message.
- Final fresh Slack reads must verify every parent and RCA chunk. A post API
  acknowledgement, local ledger or no-new-replies smoke alone is insufficient.
- Report market-by-market parent/RCA/missing status. If a later market fails,
  retain earlier completed state and resume the frozen bundle after diagnosis.

## Activation

Commit/push does not deploy or enable scheduling. Activation requires working
access, a supervised completed-week release with every report link and Slack
thread verified, and explicit user authorization. The September 14 run met the
live verification gates after recovery; the user authorized recurring operation
on September 15. See `recurring-run-closeout-2026-09-15.md` for the verified base
and the schedule's operating contract. Preserve comments, Mini Audit, CE memory,
historical pages, Sheets and OKRs. The Monday 11 AM IST deadline remains a target,
not a proven guarantee; record actual runtime and upstream availability.
# Predicted Paid ROI (approved 29 November 2026)

New weekly releases must use the additive predicted Paid ROI contract and pass
the source, snapshot and pre-deploy checks described in
[`predicted-paid-roi-2026-11-29.md`](predicted-paid-roi-2026-11-29.md). All 17
markets plus true-global Headout require W0/W-1/weekday-aligned LY reconciliation.
An old reported-only snapshot or stale prepared package must not be presented
as predicted ROI. Existing reported bucket inputs and the 80 GiB cap remain.

As of November 30, new attempts also capture `ads_source_epoch.json` before
generation. All weekly Ads reads and independent predicted-ROI checks use its
reviewed view definition and one timestamp for the four native dependencies.
Snapshots must carry the matching cutoff/version. Missing operands, changed
view/schema authority, unavailable time-travel history and mismatched versions
fail closed. Monthly is not pinned by this weekly context. Preserve the original
November 30 failed attempt and use a separate named recovery workspace; never
relabel or overwrite its mixed-version output.
