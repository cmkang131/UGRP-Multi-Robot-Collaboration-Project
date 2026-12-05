#!/usr/bin/env python3
"""Build the wide-start training dataset from the wide1 recordings (VM).

Same path as claude-work/20261112-solo-green-train/checks/build_dataset_green2.py: harness.grasp_act_data.convert() with
done_label last_local_row_v1 + include_initial_approach_v1, then normalization.json is overwritten with the VALUES of the
base model (original-48 dataset) taken from the base adapter.json, so the fine-tuned model keeps the same input scaling.
Result files are read, never edited. convert() is run per seed chunk in parallel processes and the chunk outputs are merged
(same per-episode folders and hashes); the merged manifest is a normal complete manifest.
"""
from __future__ import annotations
import argparse, json, os, shutil, sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

SRC = Path('/home/ubuntu/train/src')
sys.path.insert(0, str(SRC))
RUNS = Path('/home/ubuntu/ugrp-sim/runs')
TEACHER_SHA = '5bb44f39275eb3f243e9a1a863d2da6359f68042'
BASE_ADAPTER = Path('/home/ubuntu/train/models/solo-act-model-gseg-step4000/actor/adapter.json')


def convert_part(args):
    seeds, protocol, out = args
    from harness.grasp_act_data import convert
    rep = convert(RUNS, protocol, out, seeds=seeds)
    return str(out), rep['status'], len(rep['episodes'])


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--seeds-file', type=Path, default=Path('/home/ubuntu/train/good_seeds.json'))
    p.add_argument('--limit', type=int, default=0, help='use only the first N seeds (smoke)')
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--workers', type=int, default=1)
    a = p.parse_args()
    from harness.grasp_act_data import convert, sha256, write_json
    seeds = sorted(json.loads(a.seeds_file.read_text()))
    if a.limit:
        seeds = seeds[:a.limit]
    protocol = {'teacher_sha': TEACHER_SHA, 'run_pattern': 'wide1-{seed}', 'train_seeds': seeds, 'validation_seeds': [],
                'run_class': 'dev', 'done_label': 'last_local_row_v1', 'include_initial_approach_v1': True,
                'admission': 'wide1 recordings (claude/act-wide-start 46eaa9594 snapshot, teacher claude/act-solo-teacher); '
                             'physical_success true only; recorded with --recording-stage pilot, result flags untouched; '
                             'dev-class fine-tuning, not a research result'}
    assert not a.output.exists(), a.output
    work = a.output.with_name(a.output.name + '.parts')
    chunks = [seeds[i::a.workers] for i in range(a.workers)]
    chunks = [c for c in chunks if c]
    if len(chunks) == 1:
        rep = convert(RUNS, protocol, a.output, seeds=None)
        parts = None
    else:
        work.mkdir(parents=True)
        jobs = [(c, protocol, work / f'part{i}') for i, c in enumerate(chunks)]
        with ProcessPoolExecutor(len(jobs)) as ex:
            results = list(ex.map(convert_part, jobs))
        print(results, flush=True)
        reps = [json.loads((j[2] / 'manifest.json').read_text()) for j in jobs]
        assert all(r['status'] == 'partial_audit' for r in reps), [r['status'] for r in reps]
        assert all(r['camera'] == reps[0]['camera'] and r['input_audit'] == reps[0]['input_audit'] for r in reps)
        a.output.mkdir(parents=True)
        episodes = []
        for j, r in zip(jobs, reps):
            for ep in r['episodes']:
                os.rename(j[2] / ep['path'], a.output / ep['path'])
                episodes.append(ep)
        episodes.sort(key=lambda e: e['seed'])
        rep = dict(reps[0])
        rep.update(episodes=episodes, status='complete', complete=True)
        write_json(a.output / 'RUN_META.json', {'class': 'dev', 'scope': 'student tensors and teacher targets', 'raw_source_retained': True})
        # per-part normalization.json is dropped: the base-model values are written below
        parts = work
    base = json.loads(BASE_ADAPTER.read_text())['stats']
    values = {k: base[k] for k in ('state_mean', 'state_std', 'action_mean', 'action_std')}
    rows = sum(e['rows_selected'] for e in rep['episodes'])
    values.update({'schema': base['schema'], 'train_seeds': sorted(seeds), 'rows': rows,
                   'fit_scope': 'VALUES of the original 48-episode dataset (copied from the base step4000 adapter.json); seeds name the episodes of this shard',
                   'normalization_source': 'original-48-dataset'})
    write_json(a.output / 'normalization.json', values)
    shutil.copyfile(BASE_ADAPTER, a.output / 'base-adapter-step4000.json')
    rep['normalization'] = {'path': 'normalization.json', 'sha256': sha256(a.output / 'normalization.json')}
    rep['normalization_origin'] = {'path': 'base-adapter-step4000.json', 'sha256': sha256(a.output / 'base-adapter-step4000.json')}
    rep['files'] = {str(q.relative_to(a.output)): sha256(q) for q in sorted(a.output.rglob('*')) if q.is_file() and q.name != 'manifest.json'}
    write_json(a.output / 'manifest.json', rep)
    if parts and parts.exists():
        shutil.rmtree(parts)
    print(json.dumps({'status': rep['status'], 'complete': rep['complete'], 'episodes': len(rep['episodes']), 'rows_selected': rows,
                      'manifest_sha256': sha256(a.output / 'manifest.json')}))


if __name__ == '__main__':
    main()
