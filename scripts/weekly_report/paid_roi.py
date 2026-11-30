"""Weekly predicted Search ROI, separate from reported decision/bucket facts.

Omni Performance Marketing / Predicted ROI (verified 2026-11-29):
SUM(predicted CM1) / (SUM(ad spend) + SUM(coupon/wallet costs)).
The warehouse supplies mature reported values for dates/platforms without a
prediction. Existing report spend/range availability gates still apply. Never estimate an uplift here or substitute predicted conversions.
"""
import math

import config

VERSION = 'weekly-paid-roi/predicted-cm1-v1'
LABEL = 'Paid ROI (Predicted)'


def finite(value):
    try:
        return float(value) if value is not None and not isinstance(value, bool) and math.isfinite(float(value)) else None
    except (TypeError, ValueError):
        return None


def ratio(cm1, spend, coupon):
    values = [finite(v) for v in (cm1, spend, coupon)]
    if any(v is None for v in values):
        return None
    cm1, spend, coupon = values
    cost = spend + coupon
    if spend < config.WEEKLY_SPEND_FLOOR or cost <= 0:
        return None
    result = 100 * cm1 / cost
    return result if config.ROI_MIN_PCT <= result <= config.ROI_MAX_PCT else None


def attach(row, source):
    # Old frozen fixtures/snapshots keep their original reported contract.
    if 'cm1_predicted' not in source:
        return
    row['cm1_predicted'] = finite(source.get('cm1_predicted'))
    # Market/global summary constructors historically omitted this operand.
    # Preserve existing CE/LY values and all reported calculations verbatim.
    if 'coupon_wallet' not in row:
        row['coupon_wallet'] = finite(source.get('coupon_wallet'))
    row['paid_roi_basis'] = VERSION
    row['roi_predicted_pct'] = ratio(source.get('cm1_predicted'), source.get('spend'), source.get('coupon_wallet'))


def attach_frame(row, frame):
    if 'cm1_predicted' not in frame:
        return
    operands = {key: finite(frame[key].sum(min_count=len(frame))) if len(frame) else None
                for key in ('cm1_predicted', 'spend', 'coupon_wallet')}
    attach(row, operands)


def metric_spec(rows):
    if rows and rows[-1].get('paid_roi_basis') == VERSION:
        return ('paid_roi', LABEL, 'roi_predicted_pct', 'roi_predicted_pct')
    return ('paid_roi', 'Paid RoI', 'roi_pct', 'roi_pct')
