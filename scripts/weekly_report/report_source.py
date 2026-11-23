"""Read-only, immutable CES time-travel context for one report attempt.

Only the physical CES table reference changes. Expressions, predicates, joins,
other source tables and the 80 GiB limit are unchanged. Verification still runs
independent queries, against the same explicitly recorded source version.
"""
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import re

TABLE = 'headout-analytics.analytics_reporting.combined_entity_stats'
ENV = 'REPORT_CES_CONTEXT'
# Tokenize before replacement: quoted text/comments must never become table scans.
TOKENS = re.compile(
    r"--[^\n]*(?:\n|$)|/\*[\s\S]*?\*/|"
    r"'''(?:\\[\s\S]|(?!''')[\s\S])*'''|"
    r'"""(?:\\[\s\S]|(?!""")[\s\S])*"""|'
    r"'(?:\\[\s\S]|[^'\\])*'|"
    r'"(?:\\[\s\S]|[^"\\])*"|'
    r'`(?:\\[\s\S]|[^`\\])*`|\s+|[A-Za-z_][A-Za-z_0-9]*|[\s\S]')
CLAUSES = {'WHERE','JOIN','LEFT','RIGHT','INNER','OUTER','FULL','CROSS',
           'ON','GROUP','ORDER','LIMIT','UNION','EXCEPT','INTERSECT','QUALIFY',
           'WINDOW','HAVING','FOR','TABLESAMPLE'}


def timestamp(value):
    parsed = dt.datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None or parsed.utcoffset() != dt.timedelta(0):
        raise ValueError('CES source timestamp must be explicitly UTC')
    return parsed.astimezone(dt.timezone.utc).isoformat(timespec='microseconds')


def context():
    path = os.environ.get(ENV)
    if not path:
        return None
    p = Path(path)
    if any(x.is_symlink() for x in (p, *p.parents)):
        raise ValueError('Symlink in CES source context')
    row = json.loads(p.read_text())
    if row.get('schema') != 'report-ces-source/v1' or row.get('table') != TABLE:
        raise ValueError('Invalid CES source context')
    timestamp(row['as_of'])
    return row


def pin_sql(sql, row=None):
    """Wrap an exact physical table scan, preserving explicit/implicit aliases."""
    if row is None and not os.environ.get(ENV):
        return sql
    tokens = TOKENS.findall(sql)
    relevant = [i for i,t in enumerate(tokens)
                if not t.isspace() and not t.startswith(('--','/*'))]
    scans = [n for n,i in enumerate(relevant) if tokens[i] == '`'+TABLE+'`']
    if not scans:
        # An unquoted or differently qualified reference is not silently left live.
        code = ''.join(t for t in tokens if not t.startswith(("'",'"','--','/*')))
        if re.search(r'\b(?:FROM|JOIN)\s+'+re.escape(TABLE), code, re.I):
            if row is not None or os.environ.get(ENV):
                raise ValueError('Unsupported unquoted CES reference')
        return sql
    row = row if row is not None else context()
    if row is None:
        return sql
    stamp = timestamp(row['as_of'])
    for n in scans:
        i = relevant[n]
        before = tokens[relevant[n-1]].upper() if n else ''
        if before not in ('FROM','JOIN',','):
            raise ValueError('Unsupported CES reference position')
        after = tokens[relevant[n+1]] if n+1 < len(relevant) else ''
        if after.upper() == 'FOR':
            raise ValueError('Existing CES time-travel clause requires review')
        alias = after.upper() == 'AS' or (re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*', after)
                                           and after.upper() not in CLAUSES)
        tokens[i] = (f"(SELECT * FROM `{TABLE}` FOR SYSTEM_TIME AS OF TIMESTAMP('{stamp}'))"
                     + ('' if alias else ' AS combined_entity_stats'))
    return ''.join(tokens)


def capture(path):
    from google.cloud import bigquery
    from bq import client
    from report_runtime import atomic, cap_config
    path = Path(path)
    if any(x.is_symlink() for x in (path, *path.parents)):
        raise ValueError('Symlink in CES source destination')
    if path.exists():
        raise ValueError('CES context already exists; resume its immutable attempt')
    bq = client()
    before = bq.get_table(TABLE, timeout=30)
    if before.table_type != 'TABLE':
        raise ValueError('CES time travel requires a native BigQuery table')
    cfg = cap_config(bigquery.QueryJobConfig(use_query_cache=False))
    now = list(bq.query('SELECT CURRENT_TIMESTAMP() AS stamp', job_config=cfg,
                        timeout=30).result(timeout=120))[0]['stamp']
    after = bq.get_table(TABLE, timeout=30)
    if before.modified != after.modified or after.modified > now:
        raise ValueError('CES refreshed while selecting source version; no report built')
    row = {'schema':'report-ces-source/v1','table':TABLE,
           'as_of':timestamp(now.isoformat()), 'table_modified_at':after.modified.isoformat(),
           'policy':'Independent source queries use this immutable CES timestamp; no warehouse writes'}
    atomic(path, row)
    return row


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--out', required=True, type=Path)
    args = p.parse_args()
    print(json.dumps(capture(args.out)))


if __name__ == '__main__':
    main()
