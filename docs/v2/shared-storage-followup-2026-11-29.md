# Shared weekly/monthly storage follow-up — 29 November 2026

This is storage work only. The BigQuery RCA scan issue is separate. Report
calculations, source definitions, buckets, URLs, HTML contents, Mini Audit data,
delivery semantics and the 80 GiB query limit do not change.

## Finding

The November 29 cache cleanup restored immediate headroom. It did not establish
that a weekly release followed by a monthly release will fit. The shared guard
still requires `max(20 GiB, 3 × notebook logical bytes) + 30 GiB`. The estimate
allows for full-copy fallback; possible clone savings do not lower that gate.

The retained production notebook is 7.156 GiB with 484 verified files. A fresh
check found 55.34 GiB free versus 51.47 GiB required. Free space changes with Mac
activity. An explicit planning scenario (0.5 GiB weekly / 0.75 GiB monthly live
notebook growth; 2 GiB / 1.5 GiB retained local growth) predicts that monthly may
be about 3.38 GiB short after weekly. These are rounded estimates based on recent
observations, not physical-growth guarantees or permission to release.

The model is diagnostic, evidence-hashed and time-limited. Every run still uses
the real disk gate. Recheck capacity after Monday and before monthly production.

## Why storage grows

| Layer | Current behavior | Action |
| --- | --- | --- |
| Legacy + V2 | Canonical weekly builds use `--renderer snapshots`, then one V2 gate. Monthly also uses V2. Explicit legacy compatibility paths remain. | Do not remove required compatibility code. Normal runs do not generate both HTML versions. |
| Latest + dated weekly routes | 19 producer pages become 38 latest/dated route files. Final identical pairs use independent APFS clones. | Keep both URLs. Keep independent inodes. No mutable hard links. |
| Complete notebooks | Initial weekly/monthly stage copies already use verified APFS clones. | Keep complete staging and existing preservation gates. |
| Retry derivatives | Identical render/injection/archive results were independently written in fresh attempts. | Reuse a verified identical derivative across attempts, and do not rewrite an identical existing file. |
| Interrupted monthly preparation | A new attempt repeated local rollover/archive preparation. | Resume only supported verified checkpoints with matching identities, hashes and fresh readiness. A partially run warehouse producer is not safe to replay or skip automatically. |
| Temporary retention | Canonical integration audits an October policy; it does not automatically close or prune later attempts. | Retention remains fail-closed. Do not renew old observations by merely changing a timestamp. |
| Genuine history | New dated reports, frozen snapshots and evidence add unique data. | Preserve them. Permanent local history is not a bounded cache. |

The new metadata/hash inventory covers 14,395 HTML files: 191.58 GiB logical,
34.82 GiB distinct content and 156.76 GiB repeated logical content. These figures
include producer and staging layers. **They do not measure physical reclaim.**
APFS may already share repeated blocks.

For the observed November 8 → November 15 weekly pair, notebook logical growth
was 0.406 GiB and new distinct notebook HTML was 0.396 GiB. Root snapshots for a
normal observed week were about 0.446 GiB; producer HTML was about 0.394 GiB.
The October monthly handoff measured 0.567 GiB winning-notebook growth,
0.283 GiB producer HTML and 0.178 GiB dated JSON. Do not sum these as physical
growth: some producer/published bytes share blocks, while derivations differ.

Monthly's five November 10 attempts total 30.907 GiB logical, but only 1.395 GiB
of distinct content beyond their shared baseline. All five seeds used verified
clones. Writes after seeding caused repeated archive materialization. Retry 4
is referenced by a weekly rollback and remains protected.

## Implemented prevention

`report_storage.write_text_shared(path, text, immutable=False)` is shared by the
weekly renderer, canonical V2 gate, Mini Audit HTML packager, matrix publisher
and monthly archive writer. It does not change how any HTML is calculated.

1. Encode the exact requested UTF-8 bytes and compute their SHA-256.
2. If the destination already contains those bytes, leave its inode and mtime.
3. For an immutable destination, reject different bytes.
4. Otherwise consult a small hash-to-file reference index outside notebooks.
5. Recheck keeper size/hash, independently copy/clone to a temporary file, verify
   the requested hash again and atomically replace only the requested output.
6. If a keeper is missing, changed or retired, write the requested bytes normally.

The index stores no HTML payload. It is not a backup, pin, deployability claim or
deletion authority. Losing it only loses an optimization. Keepers are never
modified. Symlink paths are never followed. Consumers remain independently
writable; full-copy fallback remains safe and receives no preflight discount.
The writer uses the existing shared release lock contract.

Both cadences now save capacity observations at shared-guard entry and exit,
including baseline/stage sizes, actual-volume free space and the unchanged
preflight. The exit estimate uses the larger of base and stage. An optional
`.cache/report_storage/capacity-scenario.json` names measured evidence and an
expiry (at most 14 days ahead). Missing, changed or expired evidence is unknown,
never a forecast pass. Estimates subtract retained growth and credit no pruning.
A capacity warning attempts a local Mac notification once per UTC day; its
receipt distinguishes successful command execution from confirmed delivery.
This does not mean continuous monitoring or completed release delivery.

Monthly commit `51cd179` adds verified local preparation checkpoints after
seeding, baseline rollover and artifact verification. It requires exact code,
curation, input/output, baseline, production-pointer and directory identities.
Readiness is checked again. Interrupted/ambiguous producers, partial archives,
and old attempts without checkpoint evidence still require review. Final
deployment/delivery resume remains tied to the frozen artifact.

## Retention boundary — not complete or activated

The existing 2,620-file / 27.06-GiB logical candidate set is still excluded from
deletion. Its policy remains disabled and unchanged. Current production, previous
two weekly releases, latest monthly baseline, explicit pins and active or
uncertain recovery work stay hot. Historical reports, snapshots, manifests,
journals, source provenance and unique rollback content stay protected.

The restricted Drive folder has a verified six-part backup/restore for the old
958-file first cleanup batch only. That is **not backup coverage for November
attempts**, the full production notebook, frozen snapshots or the Mini Audit
backend. A newer successful sibling does not close a failed sibling.

Before pruning any newly governed temporary payload, the shared lifecycle must:

1. Register its exact attempt/root/period and immutable hash manifest.
2. Record a verified closeout and any explicit successor. Deploy success alone
   does not close pending delivery, and an unfinished attempt is not disposable.
3. Freshly resolve current production and both cadences' rollback/baseline,
   recovery, delivery and explicit pin references under the shared writer lock.
4. Keep complete hot releases and the grace period. Unknown references block.
5. Verify a pinned retained equivalent and independent backup covering every
   candidate path. Download/restore and hash the actual remote objects.
6. Produce a dry-run exact-file plan. Immediately rehash before deletion; retain
   restoration mappings, fsynced intent/outcome journals and a retirement marker.

The existing deletion engine provides the final exact-plan safeguards. Automatic
cross-cadence registration, fresh reference/closure discovery and new independent
backup coverage are still outstanding. Do not enable the October policy as a
shortcut. Do not claim bounded storage until that lifecycle is operating.

## Capacity choice for a genuinely bounded local footprint

Even perfect deduplication and safe temporary retention cannot bound *permanent*
local history forever. The deployed notebook and conservative staging requirement
also grow as dated pages are added. A 60-GiB target cannot override preservation.

There are two viable longer-term capacity models:

* Keep complete history locally and provision more supported storage before the
  forecast threshold. This preserves the present complete-local-baseline model.
* Introduce a verified cold artifact tier and a manifest-driven historical
  deployment path, so old payloads can leave the hot Mac cache while canonical
  history and all URLs survive. This requires changing the present rule that
  canonical history never leaves local storage and extending the baseline,
  preservation, restore and deployment validators. A Drive backup by itself is
  not an online history-serving architecture.

No cold eviction, report-route rewrite or baseline-contract change is part of
this prevention patch. The previous no-deletion rule remains in force. Select
and verify that capacity model before describing the whole storage task as closed.

## Verification

Weekly and monthly offline suites cover no-op writes, independent inodes,
changed/missing/retired keepers, clone fallback, immutable conflicts, symlinks,
copy races, repeated archive bytes, exact checkpoint resume and mismatch refusal,
cross-cadence lock exclusion and sequential capacity warnings. The current
484-file production notebook was freshly rehashed against its retained receipt:
all files, including historical pages and Mini Audit assets, matched. No backend,
live deployment, Slack delivery or old report payload was changed.

Diagnostic evidence is in each repo's
`.cache/report_readiness/shared_storage_2026-11-29/`. Production use of these
local workflow changes means the next run reads the committed checkout; this is
not a deployment of a new report or Mini Audit version.
