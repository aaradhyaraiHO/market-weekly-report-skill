# Weekly predicted Paid ROI

Approved by Aaradhya on 29 November 2026 for the next weekly release. The change
applies to the weekly V2 Paid ROI KPI. It does not migrate monthly metrics,
recalculate historical reports, change reported decision inputs, or edit alerts.

## Verified authority

Omni [Performance Marketing](https://headout.omniapp.co/dashboards/3ea6e96f),
Explore → Predicted ROI, resolves:

```text
Paid ROI (Predicted) = 100 × SUM(sum_contribution_margin_one_predicted)
                         / (SUM(sum_spend) + SUM(sum_coupon_and_wallet_credits))
```

The numerator is supplied by
`headout-analytics.analytics_reporting.ads_campaign_stats`. Its live view joins
`analytics_intermediate.int_google_ads_campaign_conversion_predictions` on
platform/account/campaign/click date. Recent Google click dates receive estimated
final CM1, floored at reported CM1. Older dates and Microsoft carry reported CM1.
Do not extrapolate this uplift locally or replace revenue with this numerator.

Omni's `marketing_cost` definition is `ifnull(ad_spend,0) +
ifnull(coupon_costs_raw,0)`. Its CM1 measure is a sum. The query therefore treats
absent coupon costs as zero and absent CM on campaign days with no conversions
or CM as a non-contributor. NULL predicted CM where conversions or CM exist,
non-finite operands, and missing source columns block generation. A missing
aggregate is not silently replaced with a reported ROI. Existing report spend
floors and ratio availability gates remain in force.

Scope is **Google Ads + Microsoft Ads, SEARCH only**. Group markets by
`campaign_target_business_market`. Headout has **no market/account exclusion**;
it is not the sum of only the 17 displayed markets. Dashboard defaults exclude
the Things To Do account and include other channels: remove that exclusion and
match platform/channel filters before comparing. Compare full Sunday–Saturday
weeks; LY is **364 days / 52 weeks earlier**, not the calendar-year default.

## Data contract and presentation

`paid_roi.py` owns the weekly ratio and basis
`weekly-paid-roi/predicted-cm1-v1`. New CE, market, global and LY rows carry
`cm1_predicted`, `roi_predicted_pct`, and `paid_roi_basis`; platform evidence
carries the same facts for Google and Bing. Country views sum operands before
dividing. The headline `key_metrics.paid_roi` points to `roi_predicted_pct` for
both TY and LY. Alerts identify this as **Paid ROI (Predicted)** and explain its
basis. CE drawers show predicted and reported ROI separately.

Existing `cm1`, `roi_pct`, `cm1_g`, `roi_g`, conversions, Paid CVR, revenue,
Overall ROI, buckets, movers, Shapley, targets, monthly engines and Mini Audit
remain on their existing definitions. Action/decision values remain reported.
Old snapshots without the additive contract retain their original basis. They
cannot pass the new release reconciliation as predicted snapshots.

## Mandatory release gates

The canonical `run_v2_release.py` plan now includes:

1. Dependency schema checks for predicted CM1 and its required operands.
2. `predicted-paid-source-preflight` before any notebook seed: independently read
   W0, W-1 and LY; require seven source dates for every configured market and
   Headout; reject missing/non-finite evidence.
3. `predicted-paid-reconciliation` before staging: compare all 18 actual snapshots
   to the independent source for the same periods. Check numerator, spend,
   coupon/wallet, ratio, Google/Bing components and headline field/values.
4. `pre-deploy-predicted-paid-reconciliation` before upload: repeat the independent
   check. A source refresh that changes the frozen package stops release for
   review. Never regenerate/replay a prepared package automatically.

`paid_roi_guard.py` does not read producer query journals or change report data.
It uses the existing bounded BigQuery helper and unchanged **80 GiB/query cap**.
Receipts stay with the release package. Failure prevents deployment and delivery.
This does not create a historical, point-in-time snapshot of the Ads view;
fresh reconciliation detects source drift instead of silently mixing versions.

## Supervised verification on 29 November

Read-only evidence is retained in
`.cache/report_readiness/paid_roi_migration_2026-11-29/`:

- `ads_schema_and_view.json`: live source schema and prediction view definition.
- `omni_w0_wm1.csv`, `omni_all_comparisons.csv`: raw exports downloaded through
  the user's signed-in Omni browser; no edited shared dashboard or model.
- `omni_full_reconciliation.json`: **54/54 matches** for predicted ROI and CM1:
  Headout + 17 markets × W0/W-1/LY, against the actual `ce_weekly_ads` producer
  and an independent daily market/platform query.
- `producer_reconciliation.json`: actual paid producer operands and platform
  totals independently reconcile. Diagnostic facts are separate from canonical
  snapshots; no full report generation or delivery package was run.
- `history_coverage.log`: global full 12-week TY and LY/forward query ranges
  pass the required prediction coverage check (30,475 / 30,549 CE-week rows).

Matched windows: W0 **22–28 November 2026**; W-1 **15–21 November 2026**;
LY **23–29 November 2025**. Exact financial observations remain in the local
receipts. They are not guaranteed values for tomorrow after a warehouse refresh.

The weekly suite and baseline checks use small temporary fixtures. Disk-limited
fixtures were run with a synthetic free-space observation in the test process;
the production guard was separately checked against real disk and remains
blocked. Monthly regression tests suppress OS notifications in the test process;
no monthly source files were changed. Neither fixture testing nor this paid-only
reconciliation is a full generation/deployment rehearsal. The next real release
still requires disk, source, preservation, browser and duplicate-safe delivery
gates. Live reports, historical snapshots, Mini Audit data and alerts were not
modified by this migration.
