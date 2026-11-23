# CES source version and isolated recovery — 23 November 2026

The 15–21 November attempt stopped before local publication/deployment/delivery.
CES refreshed at 04:52:10 UTC during its build. Nine early market snapshots
matched the prior warehouse version; nine later snapshots, including Headout,
matched the newer one. A historical read confirmed all 18 W0/W-1 revenue
comparisons for the nine early markets. The failed attempt and its query/build
journals remain intact; its output must not be silently overwritten or adopted.

## Consistent CES reads

Canonical weekly releases now capture one server-selected UTC timestamp after
dependency readiness and before source anomaly checks/generation. The immutable
`source_epoch.json` records the physical CES table and its modification time.
Capture stops if the table changes while the timestamp is selected. It performs
metadata reads and a server-clock SELECT, never a warehouse write.

The report-process BQ runtime replaces only exact physical CES scan references
with a `SELECT *` time-travel relation at that timestamp. It preserves aliases,
columns, expressions, predicates and joins. Strings/comments and other tables
are unchanged; unsupported/pre-existing time-travel references fail closed.
The unchanged 80 GiB cap and bounded requests apply. Source verification still
submits independent queries with query-result caching disabled; it does not
reuse producer jobs. Those queries verify the same recorded CES version rather
than mix an older snapshot with a newly refreshed source. Snapshot metadata and
checkpoint identity record the cutoff; a different cutoff fails reconciliation.

This pins **CES**, not every warehouse table or the Drive-backed targets. It
changes source consistency, not metric/bucket definitions. Data observed after
the cutoff belongs to a later source version and must not be described as exact
parity with this edition. Standalone and monthly processes without this context
retain their current behavior; monthly canonical pinning is not activated here.

## Preserve failed attempts

An existing run receipt or nonempty notebook stage is rejected before any run
receipt is rewritten. Existing prepared packages resume their immutable
transport/verification/delivery commands; never rerun the producer into them.

For this reviewed new recovery use an explicitly named isolated workspace:

```sh
REPORT_WORKSPACE="$PWD/.cache/weekly_report/recoveries/2026-11-15-source-version-2026-11-23" \
python3 scripts/weekly_report/run_v2_release.py --week 2026-11-15 \
  --base-notebook "$PWD/.cache/weekly_report/v2_package_2026-11-08/notebook" \
  --deploy --post-alerts --plan
```

The workspace must be an absolute nonsymlink path under the canonical recovery
root. Its `data/` and `reports/` contain new outputs, package, query journal and
receipt. The delivery journal/ledger and both writer/release locks keep their
original shared locations; isolation never creates a separate duplicate ledger.
Prior published snapshots/correction evidence and existing Slack
context remain read-only inputs from their original paths. The complete current
production notebook remains the preservation seed. No failed snapshot, rendered
report, goals file, journal or checkpoint is overwritten. Topline equality alone
does not justify adopting a snapshot whose nested source reads are unproven.

Inspect the no-write plan, reverify production/base, source access, disk/lock and
browser sign-in, then omit `--plan` once. After deployment, collect fresh exact
browser observations for all manifest routes, verify, retain the new production
baseline and deliver only the immutable alert package. Do not bypass any of
those gates or overwrite historical reports, Mini Audit state or protected data.

## Verification

Evidence is under `.cache/report_readiness/release_2026-11-23/`:

- 591 weekly tests and the baseline gate; 127 monthly regressions.
- All 62 recorded unique query shapes inspected; 22 CES shapes pass real pinned
  BQ dry runs, largest estimate 11.85 GiB, below the unchanged 80 GiB cap.
- Independent current/pinned value comparison for 172 market/week groups: source
  row counts, revenue, GBV, Google spend and Bing spend match while source
  metadata is unchanged. This proves the relation wrapper's value preservation,
  not a future release or all-source historical parity.
- Tests cover quoted literals/comments, explicit/implicit aliases, repeated
  scans, timestamp validation, refresh races, missing/wrong/symlink contexts,
  cache isolation, prior-history reads, existing-receipt protection, snapshot
  cutoff mismatch and unchanged runtime limits.
