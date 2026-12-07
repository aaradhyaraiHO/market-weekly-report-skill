"""Forecast after a verified weekly restore. Never grant release or eviction authority."""
import json
import time

import report_storage as storage


def project(free, current, previous, payload):
    # Never credit clones, compression, Drive uploads or prospective pruning.
    growth = max(storage.GIB // 2, current - previous, payload['reports'])
    retained = max(2 * storage.GIB, growth + sum(payload.values()))
    stage = dict(cadence='weekly', baseline_growth_bytes=growth, retained_growth_bytes=retained)
    return storage.capacity_forecast(free, current, [stage, stage])


def after_restore(week, entries):
    """Caller holds writer lock. Only the current verified weekly edition qualifies."""
    state = storage.STATE
    pointer = json.loads(storage.no_symlinks(state / 'current_production.json').read_text())
    receipt = storage.no_symlinks(pointer['receipt'])
    record = json.loads(receipt.read_text())
    if record.get('cadence') != 'weekly' or record.get('period') != week:
        return
    if record['status'] != 'verified' or record['deployment_id'] != pointer['deployment_id']:
        raise ValueError('Production identity changed')
    current = storage.no_symlinks(record['notebook'])
    previous = storage.no_symlinks(record['base_notebook'])
    if not previous.is_dir() or not current.is_dir():
        raise ValueError('Missing baseline')
    payload = {k: sum(p.stat().st_size for name, (p, _) in entries.items()
                      if name.startswith(k + '/')) for k in ('reports', 'cache')}
    if not all(payload.values()):
        raise ValueError('Incomplete weekly archive evidence')
    size = storage.tree_bytes(current, exclude_build_cache=True)
    old = storage.tree_bytes(previous, exclude_build_cache=True)
    check = storage.preflight([current], working_bytes=3 * size)
    free = check['volumes'][0]['free_bytes']
    forecast = project(free, size, old, payload)
    data = dict(week=week, deployment_id=record['deployment_id'], measured_at=time.time(),
                baseline_bytes=size, previous_bytes=old, payload=payload, preflight=check,
                forecast=forecast, receipt_sha256=storage.sha256(receipt))
    target = state / 'capacity' / ('weekly-restore-' + str(time.time_ns()) + '.json')
    storage._atomic_bytes(target, json.dumps(data, indent=2).encode())
    print('Weekly capacity:', target, 'projected margins GiB:',
          [round(s['margin_bytes']/storage.GIB, 2) for s in forecast['stages']], flush=True)
    if not check['capacity_pass'] or not forecast['scenario_capacity_pass']:
        storage.notify_capacity_warning(state)
        raise RuntimeError('Weekly capacity warning. Review forecast before next release.')
    # Update only the measured weekly component of the existing shared scenario.
    # Retain all monthly assumptions and their original evidence.
    policy_path = storage.no_symlinks(state / 'capacity-scenario.json')
    if policy_path.is_file():
        policy = json.loads(policy_path.read_text())
        if policy['schema'] != 'report-capacity-planning-model/v1' or not policy['evidence']:
            raise ValueError('Invalid capacity model')
        for item in policy['evidence']:
            if storage.sha256(storage.no_symlinks(item['path'])) != item['sha256']:
                raise ValueError('Changed capacity evidence')
        for stage in policy['stages']:
            if stage['cadence'] == 'weekly':
                stage['baseline_growth_bytes'] = forecast['stages'][0]['projected_baseline_bytes'] - size
                stage['retained_growth_bytes'] = free - forecast['stages'][0]['projected_free_bytes']
        policy['evidence'] = [e for e in policy['evidence'] if e.get('kind') != 'weekly-restore']
        policy['evidence'].append(dict(kind='weekly-restore', path=str(target), sha256=storage.sha256(target)))
        policy['review_before'] = time.time() + 10 * 86400
        storage._atomic_bytes(policy_path, json.dumps(policy, indent=2).encode())
        storage.record_capacity_observation('weekly-restore', [current], baseline=current, phase='exit')
    return data
