"""Append-only Weekly V2 Drive history. No local eviction or production writes."""
import argparse
import collections
import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile
import zipfile

import report_storage as storage

OWNER = 'aaradhya.rai@headout.com'
FOLDER = '1QFnIt0Kk6KX6tGjODwePUupIkxUzJtIF'
API = 'https://www.googleapis.com/drive/v3/files'
FIELDS = 'id,name,parents,trashed,mimeType,permissions(type,role,emailAddress),sha256Checksum,size,capabilities(canAddChildren)'
CACHE = storage.ROOT / '.cache/weekly_report'
STATE = storage.STATE / 'drive-history'
DATE = r'\d{4}-\d{2}-\d{2}'
HTML = re.compile(r'weekly-report-[a-z0-9-]+-(' + DATE + r')\.html')
SNAP = re.compile(r'snapshot_[a-z0-9_]+_(' + DATE + r')\.json')


def canonical(data):
    return json.dumps(data, sort_keys=True, separators=(',', ':')).encode()


def private(item):
    if item.get('trashed') is not False or item.get('permissions') != [
            dict(type='user', role='owner', emailAddress=OWNER)]:
        raise ValueError('Drive item is not verified owner-only')


def check(response):
    if response.status_code not in (200, 201):
        raise RuntimeError(f'Drive request failed HTTP {response.status_code}')
    return response


class Drive:
    def __init__(self):
        import google.auth
        from google.auth.transport.requests import AuthorizedSession
        self.http = AuthorizedSession(google.auth.default()[0])
        who = check(self.http.get(API.rsplit('/', 1)[0] + '/about',
                    params={'fields': 'user(emailAddress)'}, timeout=30)).json()
        if who['user']['emailAddress'] != OWNER:
            raise ValueError('Wrong Drive account')
        self.folder()

    def folder(self):
        folder = self.meta(FOLDER)
        if (folder['mimeType'] != 'application/vnd.google-apps.folder' or
                not folder['capabilities']['canAddChildren']):
            raise ValueError('Backup folder unavailable')

    def meta(self, fid):
        if not re.fullmatch('[a-zA-Z0-9_-]+', fid):
            raise ValueError('Invalid Drive id')
        data = check(self.http.get(API + '/' + fid, params={'fields': FIELDS}, timeout=30)).json()
        private(data)
        if fid != FOLDER and data['parents'] != [FOLDER]:
            raise ValueError('Unexpected archive location')
        return data

    def find(self, name):
        q = f"'{FOLDER}' in parents and name='{name}' and trashed=false"
        result = check(self.http.get(API, params={'q': q, 'fields':
            'files(id),nextPageToken,incompleteSearch'}, timeout=30)).json()
        if result.get('incompleteSearch') or result.get('nextPageToken') or len(result['files']) > 1:
            raise ValueError('Ambiguous archive lookup')
        return result['files'][0]['id'] if result['files'] else None

    def download(self, fid, path, digest, size):
        with self.http.get(API + '/' + fid, params={'alt': 'media'}, stream=True,
                           timeout=(20, 120)) as response, path.open('xb') as out:
            check(response)
            for block in response.iter_content(1024 * 1024):
                if out.tell() + len(block) > size:
                    raise ValueError('Archive larger than expected')
                out.write(block)
        if path.stat().st_size != size or storage.sha256(path) != digest:
            raise ValueError('Archive download differs')


def inventory():
    pointer = json.loads(storage.no_symlinks(storage.STATE / 'current_production.json').read_text())
    receipt = json.loads(storage.no_symlinks(pointer['receipt']).read_text())
    base = storage.no_symlinks(pointer['notebook'])
    if (receipt['status'] != 'verified' or receipt['deployment_id'] != pointer['deployment_id']
            or Path(receipt['notebook']) != base):
        raise ValueError('Unverified production receipt')
    groups = collections.defaultdict(dict)
    for name, digest in receipt['files'].items():
        match = HTML.fullmatch(name)
        if match:
            path = storage.no_symlinks(base / name)
            if storage.sha256(path) != digest:
                raise ValueError('History mismatch ' + name)
            groups[match[1]]['reports/' + name] = (path, digest)
    if not groups:
        raise ValueError('Empty report history')
    # A pointer rollback must never silently narrow the archive coverage.
    for file in storage.no_symlinks(STATE).glob('weekly-v1-*.json'):
        prior = json.loads(storage.no_symlinks(file).read_text())['manifest']
        if any(k.startswith('reports/') and k[8:] not in receipt['files']
               for k in prior['files']):
            raise ValueError('Previously archived route missing from baseline')
    for pattern in ('snapshot_*.json', 'recoveries/*/data/snapshot_*.json',
                    'source_correction_*/snapshots/snapshot_*.json'):
        for path in CACHE.glob(pattern):
            m = SNAP.fullmatch(path.name)
            if m and m[1] in groups:
                path = storage.no_symlinks(path)
                if not path.is_file():
                    raise ValueError('Expected regular snapshot')
                groups[m[1]]['cache/' + path.relative_to(CACHE).as_posix()] = (path, storage.sha256(path))
    return groups


def batches(week, entries):
    # Preserve existing names. Separate corrected facts from original inputs.
    parts = collections.defaultdict(dict)
    for name, record in sorted(entries.items()):
        if name.startswith('cache/') and name.count('/') > 1:
            part = name.rsplit('/', 1)[0]
        elif week > '2026-11-22':
            part = name.split('/')[0]
        else:
            part = 'base'
        parts[part][name] = record
    yield from parts.values()


def pack(path, entries, manifest):
    with zipfile.ZipFile(path, 'x', compression=zipfile.ZIP_DEFLATED, compresslevel=3) as z:
        z.writestr('manifest.json', manifest)
        for name, (src, _) in sorted(entries.items()):
            z.write(src, name)


def restore(path, manifest, destination=None):
    expected = json.loads(manifest)['files']
    with zipfile.ZipFile(path) as z:
        if (z.read('manifest.json') != manifest or
                sorted(z.namelist()) != sorted(['manifest.json', *expected])):
            raise ValueError('Archive manifest mismatch')
        for name, digest in expected.items():
            if not re.fullmatch(r'(reports|cache)/[A-Za-z0-9_./-]+', name) or '..' in name.split('/') or '//' in name:
                raise ValueError('Unsafe restore path')
            with z.open(name) as stream:
                if storage.stream_sha256(stream) != digest:
                    raise ValueError('Bad restored member ' + name)
        if destination is not None:
            storage.no_symlinks(destination).mkdir(parents=True, exist_ok=False)
            for name, digest in expected.items():
                target = storage.no_symlinks(destination / name)
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(name) as src, target.open('xb') as out:
                    shutil.copyfileobj(src, out)
                if storage.sha256(target) != digest:
                    raise ValueError('Restore readback failed')


def archive(drive, week, entries, state, drill=False, prepare=False):
    manifest = canonical({'version': 1, 'week': week,
                          'files': {k: v[1] for k, v in entries.items()}})
    key = 'weekly-v1-' + week + '-' + hashlib.sha256(manifest).hexdigest()
    name = key + '.zip'
    receipt = storage.no_symlinks(state / (key + '.json'))
    prior = json.loads(receipt.read_text()) if receipt.exists() else None
    fid = drive.find(name)
    if prior and (prior.get('download_verified') is not True or
                  canonical(prior.get('manifest')) != manifest):
        raise ValueError('Invalid local verification receipt')
    if prior and fid != prior['id']:
        raise ValueError('Missing or replaced Drive archive ' + week)
    size = sum(p.stat().st_size for p, _ in entries.values())
    if shutil.disk_usage(state).free < storage.RESERVE + 4 * size:
        raise RuntimeError('Insufficient temporary archive space')
    with tempfile.TemporaryDirectory(dir=state) as tmp:
        local = Path(tmp) / 'source.zip'
        downloaded = Path(tmp) / 'download.zip'
        pending = storage.no_symlinks(state / 'pending' / name)
        if not fid:
            if not prepare:
                raise ValueError('Missing Drive archive ' + week)
            pending.parent.mkdir(exist_ok=True)
            if not pending.exists():
                pack(local, entries, manifest)
                restore(local, manifest)
                local.rename(pending)
            restore(pending, manifest)
            if pending.stat().st_size > 100 * 1024**2:
                raise ValueError('Archive exceeds connector limit')
            drive.folder()
            return 'UPLOAD ' + str(pending)

        meta = drive.meta(fid)
        digest = meta['sha256Checksum']
        if meta['name'] != name or int(meta['size']) > 2 * size + 1048576 or (
                pending.exists() and storage.sha256(pending) != digest):
            raise ValueError('Upload identity mismatch')
        if prior and prior['sha256'] != digest:
            raise ValueError('Remote archive changed')
        if prior and not drill and not pending.exists():
            return 'rechecked'
        drive.download(fid, downloaded, digest, int(meta['size']))
        restore(downloaded, manifest, Path(tmp) / 'restore' if drill else None)
        if not prior:
            storage._atomic_bytes(receipt, canonical({'id': fid, 'sha256': digest,
                'bytes': int(meta['size']), 'manifest': json.loads(manifest), 'download_verified': True}))
        if pending.exists() and storage.sha256(pending) == digest:
            pending.unlink()  # Only our verified transfer spool, never an input.
        return 'restored' if drill else 'download-verified'


def recover(drive, receipt, destination):
    data = json.loads(storage.no_symlinks(receipt).read_text())
    manifest = canonical(data['manifest'])
    meta = drive.meta(data['id'])
    name = 'weekly-v1-' + data['manifest']['week'] + '-' + hashlib.sha256(manifest).hexdigest() + '.zip'
    if (meta['name'] != name or meta['sha256Checksum'] != data['sha256']
            or int(meta['size']) != data['bytes']):
        raise ValueError('Recovery identity mismatch')
    with tempfile.TemporaryDirectory(dir=STATE) as tmp:
        path = Path(tmp) / 'restore.zip'
        drive.download(data['id'], path, data['sha256'], data['bytes'])
        with zipfile.ZipFile(path) as z:
            storage.require_space([destination], working_bytes=sum(i.file_size for i in z.infolist()))
        restore(path, manifest, destination)


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--prepare', action='store_true')
    mode.add_argument('--verify', action='store_true')
    mode.add_argument('--restore', type=Path, metavar='RECEIPT')
    parser.add_argument('--destination', type=Path)
    parser.add_argument('--week')
    parser.add_argument('--drill', action='store_true')
    args = parser.parse_args()
    with storage.writer_lock('Weekly Drive history'):
        if args.restore:
            if not args.destination:
                parser.error('--destination required')
            return recover(Drive(), args.restore, args.destination)
        groups = inventory()
        weeks = [args.week] if args.week else sorted(groups)
        if args.prepare or args.verify:
            storage.no_symlinks(STATE).mkdir(parents=True, exist_ok=True)
            drive = Drive()
        for week in weeks:
            for entries in batches(week, groups[week]):
                print(week, len(entries), archive(drive, week, entries, STATE, args.drill, args.prepare)
                      if args.prepare or args.verify else 'plan', flush=True)
            if args.verify and args.drill and args.week:
                from archive_capacity import after_restore
                after_restore(week, groups[week])


if __name__ == '__main__':
    main()
