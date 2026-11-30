"""Independent, bounded predicted Paid ROI source/release reconciliation.

Reads Ads directly, never the producer's query results. A source refresh that
changes a frozen release fails reconciliation and requires operator review.
It does not regenerate, repair, deploy, or send anything.
"""
import argparse
import datetime as dt
import json
import math
from pathlib import Path

import config
import paid_roi
from bq import query_df


def read_source(week):
    start = dt.date.fromisoformat(week)
    if start.weekday() != 6:
        raise ValueError('week must start on Sunday')
    params, conditions = {}, []
    for i, offset in enumerate((0, -7, -config.YOY_LAG_DAYS)):
        a = start + dt.timedelta(days=offset)
        params.update({f's{i}': a.isoformat(), f'e{i}': (a+dt.timedelta(days=6)).isoformat()})
        conditions.append(f'report_date BETWEEN @s{i} AND @e{i}')
    return query_df(f'''
        SELECT report_date, campaign_target_business_market AS market, ad_platform,
          COUNT(*) AS source_rows,
          COUNTIF((sum_contribution_margin_one_predicted IS NULL
              AND (COALESCE(count_conversions_online,0) != 0
                OR COALESCE(count_conversions_offline_contribution_margin,0) != 0
                OR COALESCE(sum_conversion_value_offline_contribution_margin,0) != 0
                OR COALESCE(sum_conversion_value_calculated_contribution_margin,0) != 0))
            OR IS_NAN(sum_contribution_margin_one_predicted)
            OR IS_INF(sum_contribution_margin_one_predicted)
            OR sum_spend IS NULL OR IS_NAN(sum_spend) OR IS_INF(sum_spend)
            OR IS_NAN(sum_coupon_and_wallet_credits) OR IS_INF(sum_coupon_and_wallet_credits)) AS missing_rows,
          SUM(COALESCE(sum_contribution_margin_one_predicted,0)) AS cm1_predicted,
          SUM(sum_spend) AS spend, SUM(COALESCE(sum_coupon_and_wallet_credits,0)) AS coupon_wallet
        FROM {config.ADS_STATS}
        WHERE ({' OR '.join(conditions)})
          AND ad_platform IN ('Google Ads', 'Microsoft Ads')
          AND campaign_advertising_channel_type = 'SEARCH'
        GROUP BY 1, 2, 3
    ''', 'predicted_paid_roi_guard', params).to_dict('records')


def close(a, b):
    a, b = paid_roi.finite(a), paid_roi.finite(b)
    return a is not None and b is not None and math.isclose(a, b, rel_tol=1e-7, abs_tol=.001)


def check(week, snapshots=(), source=None):
    from report_ads_source import context
    pinned = context()
    if pinned and source is None:
        from report_ads_source import verify_authority
        from bq import client
        verify_authority(pinned, client())
    source = read_source(week) if source is None else source
    failures, evidence = [], {}
    for row in source:
        if row.get('missing_rows') or any(paid_roi.finite(row.get(k)) is None for k in ('cm1_predicted','spend','coupon_wallet')):
            failures.append(f"{row.get('market')} {row.get('report_date')}: incomplete predicted ROI source")
    if not source:
        failures.append('No predicted Paid ROI source rows')
    by_slug = {}
    for path in snapshots:
        snapshot = json.loads(Path(path).read_text())
        slug = snapshot['meta']['market_slug']
        if slug in by_slug:
            failures.append(f'{slug}: duplicate snapshot'); continue
        by_slug[slug] = snapshot
    if snapshots and set(by_slug) != {*config.MARKETS, 'headout'}:
        failures.append('Reconciliation requires exactly all configured markets plus Headout')
    start = dt.date.fromisoformat(week)
    for slug, market in {**config.MARKETS, 'headout':None}.items():
        scope = [r for r in source if market is None or r['market'] == market]
        facts = []
        snap = by_slug.get(slug)
        if snap and pinned and (snap['meta'].get('ads_source_as_of') != pinned['as_of'] or
                                snap['meta'].get('ads_source_version') != pinned['version_sha256']):
            failures.append(f'{slug}: snapshot Ads source version differs')
            continue
        if snap and (snap['meta']['week_start'] != week or (slug != 'headout' and snap['meta']['market'] != market)):
            failures.append(f'{slug}: wrong snapshot period/scope'); continue
        for label, offset, key in (('W0',0,'weekly'),('W-1',-7,'weekly'),('LY',-config.YOY_LAG_DAYS,'weekly_ly')):
            a = start+dt.timedelta(days=offset); b = a+dt.timedelta(days=6)
            rows = [r for r in scope if a <= dt.date.fromisoformat(str(r['report_date'])[:10]) <= b]
            days = {str(r['report_date'])[:10] for r in rows}
            if len(days) != 7:
                failures.append(f'{slug} {label}: expected 7 source dates, found {len(days)}')
                continue
            if any(r.get('missing_rows') or any(paid_roi.finite(r.get(k)) is None for k in ('cm1_predicted','spend','coupon_wallet')) for r in rows):
                continue
            totals = {k:sum(float(r[k]) for r in rows) for k in ('cm1_predicted','spend','coupon_wallet')}
            roi = paid_roi.ratio(totals['cm1_predicted'],totals['spend'],totals['coupon_wallet'])
            facts.append({'period':label,'start':str(a),'end':str(b),**totals,'roi_predicted_pct':roi})
            if not snap:
                continue
            aligned = start if key == 'weekly_ly' else a
            found = [r for r in snap['market_summary'][key] if r['week'] == str(aligned)]
            if len(found) != 1:
                failures.append(f'{slug} {label}: missing unique frozen week'); continue
            actual = found[0]
            if actual.get('paid_roi_basis') != paid_roi.VERSION:
                failures.append(f'{slug} {label}: missing approved predicted ROI basis')
            for field, expected in {**totals,'roi_predicted_pct':roi}.items():
                if not (expected is None and actual.get(field) is None) and not close(actual.get(field),expected):
                    failures.append(f'{slug} {label}: {field} differs from independent source')
            # Ratios must reconcile independently for Google and Bing too.
            for platform, name in (('google','Google Ads'),('bing','Microsoft Ads')):
                subset = [r for r in rows if r['ad_platform'] == name]
                if not subset:
                    continue
                p = {k:sum(float(r[k]) for r in subset) for k in totals}
                observed = actual.get('paid_platforms',{}).get(platform,{})
                for field, expected in {**p,'roi_predicted_pct':paid_roi.ratio(p['cm1_predicted'],p['spend'],p['coupon_wallet'])}.items():
                    if not (expected is None and observed.get(field) is None) and not close(observed.get(field),expected):
                        failures.append(f'{slug} {label} {platform}: {field} differs from independent source')
        if snap:
            metric = snap['market_summary']['headlines']['key_metrics'].get('paid_roi',{})
            if metric.get('field') != 'roi_predicted_pct' or metric.get('ly_field') != 'roi_predicted_pct':
                failures.append(f'{slug}: headline is not using predicted TY/LY')
            for period, field in (('W0','w0'),('W-1','wm1')):
                expected = next((r['roi_predicted_pct'] for r in facts if r['period']==period),None)
                if not (expected is None and metric.get(field) is None) and not close(metric.get(field),expected):
                    failures.append(f'{slug}: headline {field} differs from independent source')
        evidence[slug] = facts
    return {'schema':'weekly-predicted-paid-roi-guard/v1','basis':paid_roi.VERSION,'week':week,
            'ads_source_as_of':pinned['as_of'] if pinned else None,
            'ads_source_version':pinned['version_sha256'] if pinned else None,
            'checked_at':dt.datetime.now(dt.timezone.utc).isoformat(),
            'scope':'Google Ads + Microsoft Ads; SEARCH; campaign-target business market; Headout unfiltered',
            'status':'failed' if failures else 'passed','failures':failures,
            'snapshot_reconciliation':bool(snapshots),'source_daily_groups':len(source),'markets':evidence}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--week',required=True); parser.add_argument('--snapshots',nargs='*',default=[])
    parser.add_argument('--out',type=Path,required=True); args=parser.parse_args()
    from report_runtime import atomic
    try:
        result=check(args.week,args.snapshots)
    except Exception as exc:
        atomic(args.out,{'status':'failed','week':args.week,'error_type':type(exc).__name__})
        raise
    atomic(args.out,result)
    print(json.dumps({'status':result['status'],'failures':result['failures'],'receipt':str(args.out)}))
    if result['status'] != 'passed':
        raise SystemExit('Predicted Paid ROI gate failed; do not publish')


if __name__ == '__main__':
    main()
