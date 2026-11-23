"""Optional isolated recovery output roots; defaults retain established paths."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def workspace():
    value = os.environ.get('REPORT_WORKSPACE')
    if not value:
        return None
    path = Path(value)
    if not path.is_absolute() or any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError('Recovery workspace must be absolute and contain no symlinks')
    allowed = ROOT / '.cache' / 'weekly_report' / 'recoveries'
    if not path.is_relative_to(allowed) or path == allowed:
        raise ValueError('Recovery workspace must be a named attempt under report recoveries')
    return path


def cache_dir():
    root = workspace()
    return root / 'data' if root else ROOT / '.cache' / 'weekly_report'


def reports_dir():
    root = workspace()
    return root / 'reports' if root else ROOT / 'thoughts' / 'shared' / 'weekly-report-v2'


def history_dir(output):
    # Prior publications/correction evidence stay authoritative and read-only.
    return ROOT / '.cache' / 'weekly_report' if workspace() and Path(output) == cache_dir() else Path(output)


def context_file(path):
    path = Path(path)
    if path.exists() or not workspace() or not path.is_relative_to(cache_dir()):
        return path
    return ROOT / '.cache' / 'weekly_report' / path.relative_to(cache_dir())
