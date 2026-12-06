"""Shared weekly/monthly storage safety; no automatic deletion or cloud writes.

The shared writer lock serializes canonical releases and retention operations.
APFS clones are independent copy-on-write files, never mutable hard links.
"""
from contextlib import contextmanager
import ctypes
import errno
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import time
import tempfile
import uuid

ROOT = Path(__file__).resolve().parents[2]
STORAGE_API_VERSION = 1
STATE = ROOT / '.cache' / 'report_storage'
LOCK = STATE / 'writer.lock'
GIB = 1024 ** 3
RESERVE = 30 * GIB
MIN_WORKING = 20 * GIB
RETIRED = '.report-storage-retired.json'


def no_symlinks(path):
    path = Path(os.path.abspath(path))
    for part in (path, *path.parents):
        if part.is_symlink():
            raise ValueError(f'Storage path cannot traverse a symlink: {part}')
    return path


def nearest_existing(path):
    path = no_symlinks(path)
    while not path.exists():
        path = path.parent
    return path


def deployable(path):
    path = no_symlinks(path)
    for parent in (path, *path.parents):
        if (parent / RETIRED).exists():
            raise ValueError(f'Retired/incomplete artifact cannot be used: {parent}')


def tree_bytes(root, *, exclude_build_cache=False):
    root = no_symlinks(root)
    if not root.exists():
        return 0
    total = 0
    for directory, dirs, names in os.walk(root, followlinks=False):
        if exclude_build_cache:
            dirs[:] = [n for n in dirs if n not in {'.git', '.vercel', 'node_modules', '__pycache__'} and not n.startswith('.env')]
            names = [n for n in names if not n.startswith('.env')]
        for name in dirs + names:
            path = Path(directory) / name
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                raise ValueError(f'Symlink in storage estimate: {path}')
            if stat.S_ISREG(info.st_mode):
                total += info.st_size
    return total


def preflight(paths, *, working_bytes=MIN_WORKING, reserved_bytes=0, reclaimable_bytes=0):
    for value in (working_bytes, reserved_bytes, reclaimable_bytes):
        if not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            raise ValueError('Storage estimates must be finite and nonnegative')
    working_bytes = max(MIN_WORKING, int(working_bytes))
    required = working_bytes + int(reserved_bytes) + RESERVE
    volumes = {}
    for path in [*paths, Path(tempfile.gettempdir()).resolve()]:
        existing = nearest_existing(path)
        device = existing.stat().st_dev
        if device not in volumes:
            free = shutil.disk_usage(existing).free
            volumes[device] = {'path': str(existing), 'free_bytes': free,
                               'required_bytes': required, 'reserve_bytes': RESERVE,
                               'working_bytes': working_bytes, 'reserved_bytes': int(reserved_bytes),
                               'estimated_verified_reclaimable_bytes': int(reclaimable_bytes),
                               'reclaimable_basis': 'supplied fresh verified estimate' if reclaimable_bytes else 'not assessed; no space credited',
                               'capacity_pass': free >= required}
    return {'capacity_pass': bool(volumes) and all(v['capacity_pass'] for v in volumes.values()),
            'volumes': list(volumes.values()), 'emergency_deletion': False}


def require_space(paths, *, working_bytes=MIN_WORKING):
    result = preflight(paths, working_bytes=working_bytes)
    if not result['capacity_pass']:
        raise RuntimeError('Disk-space preflight blocked before work; no files pruned. ' + json.dumps(result))
    return result


@contextmanager
def writer_lock(label, lock_path=None):
    path = no_symlinks(lock_path or LOCK)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError('Shared storage lock is not a regular file')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError('Another weekly/monthly/storage writer is active; stopped without changes') from exc
        # Never unlink the lock: every process must lock the same inode.
        os.ftruncate(fd, 0)
        os.write(fd, json.dumps({'pid': os.getpid(), 'operation': label, 'started_at': time.time()}).encode())
        os.fsync(fd)
        yield
    finally:
        os.close(fd)


@contextmanager
def release_guard(label, paths, *, baseline=None, stage=None, lock_path=None, audit=False):
    # Do not grant space savings for possible clones: estimate full copies.
    working = max(MIN_WORKING, tree_bytes(baseline, exclude_build_cache=True) * 3 if baseline else 0)
    require_space(paths, working_bytes=working)
    with writer_lock(label, lock_path):
        result = require_space(paths, working_bytes=working)
        if audit:
            result['retention_audit'] = record_retention_audit(label)
        record_capacity_observation(label, paths, baseline=baseline, stage=stage, phase='start')
        try:
            yield result
        finally:
            # Diagnostic only: never replace a release exception or claim that
            # provider success means delivery/closeout succeeded.
            record_capacity_observation(label, paths, baseline=baseline, stage=stage, phase='exit')


def capacity_forecast(free_bytes, baseline_bytes, stages):
    """Sequential scenario, never credit unmeasured pruning/CoW savings.

    Growth estimates are explicit caller inputs, not a permission to publish.
    The existing current-run disk gate remains authoritative and unchanged.
    """
    values = [free_bytes, baseline_bytes]
    for stage in stages:
        if stage.get('cadence') not in ('weekly', 'monthly'):
            raise ValueError('Capacity scenario requires a named report cadence')
        values += [stage['baseline_growth_bytes'], stage['retained_growth_bytes']]
    if any(not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0 for v in values):
        raise ValueError('Capacity scenario values must be finite and nonnegative')
    free, baseline, rows = int(free_bytes), int(baseline_bytes), []
    for stage in stages:
        baseline += math.ceil(stage['baseline_growth_bytes'])
        free -= math.ceil(stage['retained_growth_bytes'])
        required = max(MIN_WORKING, baseline * 3) + RESERVE
        rows.append({'cadence': stage['cadence'], 'projected_free_bytes': free,
            'projected_baseline_bytes': baseline, 'required_bytes': required,
            'margin_bytes': free - required, 'scenario_capacity_pass': free >= required})
    return {'schema': 'report-capacity-scenario/v1', 'stages': rows,
        'scenario_capacity_pass': bool(rows) and all(r['scenario_capacity_pass'] for r in rows),
        'estimated': True, 'release_authorized': False, 'reclaim_credited_bytes': 0,
        'physical_growth_note': 'Caller estimates; APFS logical size does not measure physical growth'}


def record_capacity_observation(label, paths, *, baseline=None, stage=None, phase):
    """Persist cross-cadence headroom at both ends of every shared writer.

    A forecast policy is optional; absent/invalid evidence is explicitly unknown.
    It is never used to lower the 30-GiB reserve or the 20-GiB working floor.
    """
    try:
        baseline_bytes = tree_bytes(baseline, exclude_build_cache=True) if baseline else None
        stage_bytes = tree_bytes(stage, exclude_build_cache=True) if stage else None
        forecast_baseline = max(baseline_bytes or 0, stage_bytes or 0)
        state = no_symlinks(STATE)
        report = {'schema': 'report-capacity-observation/v1', 'operation': label,
            'phase': phase, 'observed_at': time.time(), 'baseline': str(baseline) if baseline else None,
            'baseline_bytes': baseline_bytes, 'preflight': preflight(paths,
                working_bytes=max(MIN_WORKING, 3 * baseline_bytes) if baseline_bytes else MIN_WORKING),
            'stage': str(stage) if stage else None, 'stage_bytes': stage_bytes,
            'forecast_baseline_bytes': forecast_baseline,
            'forecast_status': 'unknown', 'release_completion_claimed': False}
        policy_path = no_symlinks(state / 'capacity-scenario.json')
        if policy_path.exists() and baseline_bytes is not None:
            policy = json.loads(policy_path.read_text())
            if policy.get('schema') != 'report-capacity-planning-model/v1' or not policy.get('evidence'):
                raise ValueError('Capacity model needs measured evidence')
            if not time.time() < policy.get('review_before', 0) <= time.time() + 14 * 86400:
                raise ValueError('Capacity planning model expired or has an invalid review window')
            for item in policy['evidence']:
                if sha256(no_symlinks(item['path'])) != item['sha256']:
                    raise ValueError('Capacity model evidence changed')
            free = min(v['free_bytes'] for v in report['preflight']['volumes'])
            report['forecast'] = capacity_forecast(free, forecast_baseline, policy['stages'])
            report['forecast']['basis'] = policy.get('basis')
            report['forecast_status'] = 'scenario_fits' if report['forecast']['scenario_capacity_pass'] else 'capacity_warning'
            if report['forecast_status'] == 'capacity_warning':
                report['local_notification'] = notify_capacity_warning(state)
        path = state / 'capacity' / (str(time.time_ns()) + '-' + uuid.uuid4().hex + '.json')
        _atomic_bytes(path, json.dumps(report, indent=2).encode())
        print('Shared report capacity: ' + json.dumps({'path': str(path), 'phase': phase,
            'forecast_status': report['forecast_status']}), flush=True)
        if report['forecast_status'] == 'capacity_warning':
            print('STORAGE WARNING: modeled weekly/monthly sequence exceeds safe headroom; '
                  'no cleanup credited and no reserve lowered. Review capacity receipt.', flush=True)
        return report
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print('Shared capacity evidence unavailable: ' + str(exc), flush=True)
        return {'forecast_status': 'unknown', 'error': str(exc)}


def notify_capacity_warning(state):
    """One best-effort Mac warning per UTC date; never change OS settings."""
    import subprocess
    day = time.strftime('%Y-%m-%d', time.gmtime())
    stamp = no_symlinks(state / 'capacity' / ('notification-' + day + '.json'))
    if stamp.exists():
        return {'attempted': False, 'reason': 'already attempted successfully today', 'delivery_confirmed': False}
    if os.environ.get('REPORT_DISABLE_NOTIFICATIONS') == '1' or not shutil.which('osascript'):
        return {'attempted': False, 'reason': 'notifications disabled or osascript unavailable', 'delivery_confirmed': False}
    try:
        result = subprocess.run(['osascript', '-e', 'on run argv', '-e',
            'display notification (item 1 of argv) with title "Report storage needs attention"',
            '-e', 'end run', 'Weekly/monthly capacity estimates exceed safe disk headroom. Open Codex.'],
            capture_output=True, timeout=5, check=False)
        receipt = {'attempted': True, 'exit_code': result.returncode, 'delivery_confirmed': False}
        if result.returncode == 0:
            _atomic_bytes(stamp, json.dumps(receipt).encode())
        return receipt
    except (OSError, subprocess.SubprocessError) as exc:
        return {'attempted': True, 'error': type(exc).__name__, 'delivery_confirmed': False}


def record_retention_audit(label):
    """Record a fresh diagnostic under the writer lock; never apply retention."""
    import importlib
    scripts = str(Path(__file__).parent)
    sys.path.insert(0, scripts)
    try:
        retention = importlib.import_module('storage_retention')
    finally:
        sys.path.pop(0)
    if Path(retention.__file__).resolve() != Path(__file__).with_name('storage_retention.py').resolve():
        raise RuntimeError('Retention auditor loaded from an unexpected release')
    payload = retention.audit_policy(STATE / 'retention-audit-policy.json')
    payload['operation'] = label
    payload['observed_at'] = time.time()
    directory = no_symlinks(STATE / 'audits')
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (str(time.time_ns()) + '-' + uuid.uuid4().hex + '.json')
    with path.open('x') as stream:
        json.dump(payload, stream, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    summary = {'path': str(path), 'status': payload['status'],
               'candidate_count': len(payload.get('candidates', [])),
               'eligible_count': sum(row.get('safe', False) for row in payload.get('candidates', [])),
               'deletion_enabled': False, 'blockers': payload.get('blockers', [])}
    print('Storage retention dry-run: ' + json.dumps(summary), flush=True)
    return summary


def stream_sha256(stream):
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(4 * 1024 * 1024), b''):
        digest.update(block)
    return digest.hexdigest()


def sha256(path):
    with open(path, 'rb') as f:
        return stream_sha256(f)


def _clone(source, target):
    if sys.platform != 'darwin':
        return False
    libc = ctypes.CDLL(None, use_errno=True)
    clone = getattr(libc, 'clonefile', None)
    if clone is None:
        return False
    clone.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
    clone.restype = ctypes.c_int
    if clone(os.fsencode(source), os.fsencode(target), 1) == 0:
        return True
    error = ctypes.get_errno()
    if error in (errno.ENOTSUP, errno.EXDEV, errno.ENOSYS, errno.EINVAL):
        return False
    raise OSError(error, os.strerror(error), str(target))


def copy_independent(source, target):
    """Atomic verified CoW copy; independent inode, full-copy fallback.

    Existing target replacement is permitted only because callers explicitly
    publish into their staging notebook. Never use for canonical source mutation.
    """
    source, target = no_symlinks(source), no_symlinks(target)
    if source == target:
        raise ValueError('Source and target must differ')
    before = source.stat()
    if not stat.S_ISREG(before.st_mode):
        raise ValueError('Only regular files may be copied')
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name('.storage-copy-' + uuid.uuid4().hex)
    try:
        cloned = _clone(source, temp)
        if not cloned:
            with source.open('rb') as src, temp.open('xb') as dst:
                shutil.copyfileobj(src, dst, 4 * 1024 * 1024)
            shutil.copystat(source, temp, follow_symlinks=False)
        after = source.stat()
        signature = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
        if signature(before) != signature(after) or sha256(source) != sha256(temp):
            raise ValueError('Source changed or copy hash mismatch')
        if (after.st_dev, after.st_ino) == (temp.stat().st_dev, temp.stat().st_ino):
            raise ValueError('Hard-link copy forbidden')
        with temp.open('rb') as f:
            os.fsync(f.fileno())
        os.replace(temp, target)
        directory = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        return 'clone' if cloned else 'copy'
    finally:
        if temp.exists():
            temp.unlink()  # Only our uniquely-created incomplete copy, never source.


def copy_notebook(source, target, *, ignore=None):
    """Fresh, independently writable staging tree; no secret/build-cache copying.

    Call inside the canonical shared release lock. Failure leaves staging for
    recovery; it is never made deployable by this helper alone.
    """
    source, target = no_symlinks(source), no_symlinks(target)
    deployable(source)
    deployable(target)
    if source == target or source in target.parents or target in source.parents:
        raise ValueError('Notebook copies must be separate non-nested paths')
    require_space([source, target], working_bytes=max(MIN_WORKING, tree_bytes(source, exclude_build_cache=True) * 3))
    return shutil.copytree(source, target, ignore=ignore, copy_function=copy_independent)


def _compress_new_payload(temp, data):
    """Use transparent compression only on a private, unpublished report write."""
    if sys.platform != 'darwin' or len(data) < 256 * 1024:
        return
    # Keep the original until the filesystem can read back the complete file.
    # Never compress an existing keeper, a cloned route or a published file.
    with tempfile.TemporaryDirectory(dir=temp.parent, prefix='.storage-pack-') as work:
        packed = Path(work) / 'report.html'
        try:
            subprocess.run(['/usr/bin/ditto', '--hfsCompression', str(temp), str(packed)],
                           check=True, timeout=60, capture_output=True)
        except (subprocess.SubprocessError, OSError):
            return  # Portable fallback to the already fsynced plain file.
        before, after = temp.stat(), packed.lstat()
        if not stat.S_ISREG(after.st_mode) or after.st_nlink != 1:
            raise ValueError('Unexpected compression output')
        if after.st_blocks >= before.st_blocks:
            return
        if (before.st_mode, before.st_uid, before.st_gid) != (
                after.st_mode, after.st_uid, after.st_gid):
            raise ValueError('Report compression changed permissions')
        if after.st_size != len(data) or sha256(packed) != hashlib.sha256(data).hexdigest():
            raise ValueError('Report compression failed read-back')
        with packed.open('rb') as stream:
            os.fsync(stream.fileno())
        os.replace(packed, temp)


def write_snapshot_bytes(path, data):
    """Store producer JSON without changing serialization or existing checkpoints."""
    path = no_symlinks(path)
    if not path.name.startswith('snapshot_') or path.suffix != '.json':
        raise ValueError('Expected a weekly snapshot path')
    _atomic_bytes(path, data, compress=True)


def _atomic_bytes(path, data, *, compress=False):
    """Durable replacement, preserving an existing file's permissions."""
    path = no_symlinks(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o644
    temp = path.with_name('.storage-write-' + uuid.uuid4().hex)
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if compress or path.suffix == '.html':
            _compress_new_payload(temp, data)
        os.replace(temp, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if temp.exists():
            temp.unlink()  # Only this writer's incomplete temporary file.


def write_text_shared(path, text, *, immutable=False, index_dir=None):
    """Store HTML derivatives without rewriting identical data.

    The index contains references, never another copy of the payload. A hit is
    only a hint: size and SHA-256 are rechecked before and after independent
    copying. Missing/changed keepers fall back to writing the requested bytes.
    No old artifact is deleted or changed to build this index. Canonical callers
    hold the shared release lock; concurrent index updates can only lose a hint.
    """
    path = no_symlinks(path)
    if path.suffix != '.html' or not isinstance(text, str):
        raise ValueError('Shared derivative writer accepts HTML text only')
    deployable(path)
    data = text.encode('utf-8')
    digest = hashlib.sha256(data).hexdigest()
    index = no_symlinks(index_dir if index_dir is not None else STATE / 'derivatives')
    row_path = no_symlinks(index / (digest + '.json'))
    if row_path.exists() and (not row_path.is_file() or row_path.stat().st_size > 128 * 1024):
        raise ValueError('Invalid derivative reference file')
    row = json.loads(row_path.read_text()) if row_path.exists() else {}
    if row and (row.get('schema') != 'report-html-reference/v1' or
                row.get('sha256') != digest or row.get('size') != len(data) or
                not isinstance(row.get('paths'), list)):
        raise ValueError('Invalid derivative reference; no output changed')
    result = None
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o644
    if path.exists():
        if not path.is_file():
            raise ValueError('HTML output must be a regular file')
        if path.stat().st_size == len(data) and sha256(path) == digest:
            result = 'unchanged'
        elif immutable:
            raise ValueError('Immutable HTML already exists with different bytes: ' + str(path))
    hints = row.get('paths', [])
    if result is None:
        for hint in hints:
            try:
                keeper = no_symlinks(hint)
                if keeper == path or not keeper.is_file():
                    continue
                deployable(keeper)
            except (FileNotFoundError, ValueError):
                continue  # Ignore an unsafe/retired hint; never traverse it.
            try:
                if keeper.stat().st_size != len(data) or sha256(keeper) != digest:
                    continue
                # Clone into a unique temporary name first. A keeper changing
                # between checks cannot replace the caller's previous output.
                temp = path.with_name('.storage-derivative-' + uuid.uuid4().hex)
                try:
                    method = copy_independent(keeper, temp)
                    if sha256(temp) != digest:
                        raise ValueError('Derivative keeper changed during reuse')
                    os.chmod(temp, mode)
                    os.replace(temp, path)
                    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                    try:
                        os.fsync(directory)
                    finally:
                        os.close(directory)
                    result = method
                finally:
                    if temp.exists():
                        temp.unlink()
                break
            except FileNotFoundError:
                continue  # Expired hint is not permission to remove anything.
        if result is None:
            _atomic_bytes(path, data)
            result = 'written'
    # Several hints survive a mutable latest route advancing to a new edition.
    paths = list(dict.fromkeys([str(path), *hints]))[:16]
    _atomic_bytes(row_path, json.dumps({'schema': 'report-html-reference/v1',
        'sha256': digest, 'size': len(data), 'paths': paths}, sort_keys=True).encode())
    return result
