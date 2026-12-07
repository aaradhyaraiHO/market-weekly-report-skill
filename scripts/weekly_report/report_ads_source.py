"""Immutable, read-only Ads view/dependency version for a weekly attempt.

Retain the warehouse view's exact expressions. Only its four reviewed native
table scans receive a common time-travel timestamp. No warehouse writes or
producer-result cache substitutes for independent source verification.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re

from report_source import TOKENS, CLAUSES, timestamp

TABLE = 'headout-analytics.analytics_reporting.ads_campaign_stats'
ENV = 'REPORT_ADS_CONTEXT'
# Reviewed 2026-12-07: campaign_target_ce_label_latest is additive.
# All four underlying schemas and all paid operands matched across W0/W-1
# and their weekday-aligned LY windows. Any later SQL drift still blocks.
VIEW_SHA256 = '1cde4edb7023cf95126d09e46f13c1ad89c0105e1bed869c2bce8323dd7633a1'
DEPENDENCIES = (
    'headout-analytics.analytics_reporting.meta_ads_campaign_stats',
    'headout-analytics.analytics_reporting.google_ads_campaign_stats',
    'headout-analytics.analytics_reporting.microsoft_ads_campaign_stats',
    'headout-analytics.analytics_intermediate.int_google_ads_campaign_conversion_predictions',
)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def safe_path(path):
    path = Path(path)
    if not path.is_absolute() or any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError('Ads source context requires an absolute nonsymlink path')
    return path


def rewrite(sql, replacements, *, require_all=False):
    """Replace reviewed FROM/JOIN scans; preserve literals, aliases and SQL.

    Accept both fully backticked and dbt's separately backticked three-part
    names. Unknown physical scans in a captured view fail closed.
    """
    tokens = TOKENS.findall(sql)
    code = [i for i, t in enumerate(tokens) if not t.isspace() and not t.startswith(('--', '/*'))]
    edits, seen = [], set()
    for n, i in enumerate(code):
        if n == 0 or tokens[code[n-1]].upper() not in ('FROM', 'JOIN', ','):
            continue
        token = tokens[i]
        if not token.startswith('`'):
            continue
        name = token[1:-1]
        end_n = n
        if '.' not in name and n + 4 < len(code):
            parts = [tokens[code[n+j]] for j in range(5)]
            if parts[1] == parts[3] == '.' and all(parts[j].startswith('`') for j in (0, 2, 4)):
                name = '.'.join(parts[j][1:-1] for j in (0, 2, 4))
                end_n = n + 4
        if name not in replacements:
            if require_all and '.' in name:
                raise ValueError('Unreviewed Ads view dependency: ' + name)
            continue
        after = tokens[code[end_n+1]] if end_n+1 < len(code) else ''
        if after.upper() == 'FOR':
            raise ValueError('Existing Ads source version clause requires review')
        alias = after.upper() == 'AS' or re.fullmatch(r'`[^`]+`', after) or (re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*', after)
                                           and after.upper() not in CLAUSES)
        replacement = replacements[name] + ('' if alias else ' AS ' + name.rsplit('.', 1)[-1])
        edits.append((i, code[end_n], replacement)); seen.add(name)
    if require_all and seen != set(replacements):
        raise ValueError('Ads view dependency set changed')
    # Do not silently leave a supported source live due to unsupported spelling.
    # Mask recognized original scans first: introduced physical AS OF scans are
    # valid and must not be mistaken for unhandled source references.
    masked = list(tokens)
    for begin, end, _ in reversed(edits):
        masked[begin:end+1] = ['__PINNED_TABLE_SCAN__']
    stripped = ''.join(t for t in masked
                       if not t.startswith(("'", '"', '--', '/*')))
    stripped = re.sub(r'\s*\.\s*', '.', stripped.replace('`', ''))
    for name in replacements:
        if re.search(r'\b(?:FROM|JOIN)\s+' + re.escape(name) + r'\b', stripped, re.I):
            raise ValueError('Unsupported unquoted Ads source reference')
    for begin, end, replacement in reversed(edits):
        tokens[begin:end+1] = [replacement]
    return ''.join(tokens)


def expanded_view(row):
    if row.get('schema') != 'report-ads-source/v1' or row.get('table') != TABLE:
        raise ValueError('Invalid Ads source context')
    stamp = timestamp(row['as_of'])
    if set(row['dependencies']) != set(DEPENDENCIES):
        raise ValueError('Ads dependency set changed')
    if hashlib.sha256(row['view_sql'].encode()).hexdigest() != row['view_sha256']:
        raise ValueError('Captured Ads view definition changed')
    if row['view_sha256'] != VIEW_SHA256:
        raise ValueError('Unreviewed Ads metric/view definition')
    for name, info in row['dependencies'].items():
        if info['table_type'] != 'TABLE':
            raise ValueError('Ads time travel requires native dependencies')
    replacements = {name: f"(SELECT * FROM `{name}` FOR SYSTEM_TIME AS OF TIMESTAMP('{stamp}'))"
                    for name in DEPENDENCIES}
    return rewrite(row['view_sql'], replacements, require_all=True)


def context():
    path = os.environ.get(ENV)
    if not path:
        return None
    row = json.loads(safe_path(path).read_text())
    expanded_view(row)
    expected = row.get('version_sha256')
    if expected != digest({k: v for k, v in row.items() if k != 'version_sha256'}):
        raise ValueError('Ads source context identity changed')
    return row


def pin_sql(sql, row=None):
    row = row if row is not None else context()
    if row is None:
        return sql
    return rewrite(sql, {TABLE: '(' + expanded_view(row) + ')'})


def metadata(table):
    return {'table_type': table.table_type, 'modified': table.modified.isoformat(),
            'created': table.created.isoformat(),
            'schema_sha256': digest([field.to_api_repr() for field in table.schema]),
            'view_sql': table.view_query if table.table_type == 'VIEW' else None}


def verify_authority(row, bq):
    """Data refreshes are safe at the cutoff; definition/schema drift is not."""
    view = metadata(bq.get_table(TABLE, timeout=30))
    if view['table_type'] != 'VIEW' or hashlib.sha256((view['view_sql'] or '').encode()).hexdigest() != row['view_sha256']:
        raise ValueError('Ads authority view definition changed after capture')
    for name, expected in row['dependencies'].items():
        current = metadata(bq.get_table(name, timeout=30))
        if current['table_type'] != 'TABLE' or current['schema_sha256'] != expected['schema_sha256']:
            raise ValueError('Ads dependency schema/type changed after capture: ' + name)


def capture(path):
    from google.cloud import bigquery
    from bq import client
    from report_runtime import atomic, cap_config
    path = safe_path(path)
    if path.exists():
        raise ValueError('Ads context already exists; preserve its immutable attempt')
    bq = client()
    names = [TABLE, *DEPENDENCIES]
    before = {name: metadata(bq.get_table(name, timeout=30)) for name in names}
    if before[TABLE]['table_type'] != 'VIEW':
        raise ValueError('Reviewed Ads authority must remain a view')
    cfg = cap_config(bigquery.QueryJobConfig(use_query_cache=False))
    now = list(bq.query('SELECT CURRENT_TIMESTAMP() AS stamp', job_config=cfg,
                        timeout=30).result(timeout=120))[0]['stamp']
    after = {name: metadata(bq.get_table(name, timeout=30)) for name in names}
    if before != after or any(info['modified'] > now.isoformat() for info in after.values()):
        raise ValueError('Ads source refreshed while selecting its version')
    sql = after[TABLE]['view_sql']
    row = {'schema': 'report-ads-source/v1', 'table': TABLE,
           'as_of': timestamp(now.isoformat()), 'view_sql': sql,
           'view_sha256': hashlib.sha256(sql.encode()).hexdigest(),
           'dependencies': {name: after[name] for name in DEPENDENCIES},
           'view_metadata': after[TABLE]}
    expanded = expanded_view(row)
    # Compile the exact preserved view against all physical versions before
    # generation. Full-window/value verification remains a separate gate.
    bq.query('SELECT * FROM (' + expanded + ') LIMIT 0',
             job_config=cap_config(bigquery.QueryJobConfig(dry_run=True, use_query_cache=False)), timeout=30)
    row['version_sha256'] = digest(row)
    atomic(path, row)
    return row


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--out', required=True, type=Path); args = p.parse_args()
    row = capture(args.out)
    print(json.dumps({k: row[k] for k in ('schema', 'table', 'as_of', 'version_sha256')}))


if __name__ == '__main__':
    main()
