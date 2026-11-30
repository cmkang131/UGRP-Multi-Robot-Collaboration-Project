"""Convert the dev/smoke-only Solo cargo export into a prepare_grasp_act_data dataset.

The source export (20261109-solo-cargo-export-v1/export/dev-smoke-only-86100)
carries 443 verbatim student observations and 443 teacher labels plus the
exported ACT windows, but no RGB pixels: the export is a research surface
that references the original frames instead of copying them.

This converter reads the ORIGINAL recorded frames from the pilot raw directory,
verifies every frame against the SHA256 recorded in the export, and writes the
exact directory layout that scripts/prepare_grasp_act_data.py produces:

    <output>/manifest.json         dataset manifest (schema, episodes, hashes)
    <output>/normalization.json    state/action normalization (fit_stats)
    <output>/<seed>-<robot>/images.npy          (N, 3, 240, 320) uint8
    <output>/<seed>-<robot>/tensors.npz          state/action/action_is_pad/image_index
    <output>/<seed>-<robot>/samples.json         per row metadata
    <output>/<seed>-<robot>/rgb-provenance.json  frame references in image order

so harness.grasp_act_data.GraspDataset loads it unchanged.

Scope: the source export is stamped teacher_admitted=false, data_admitted=false,
training_include=false, training_candidate=false. The produced dataset keeps
that dev/smoke-only scope in its manifest and is NOT admitted for a research or
milestone run. Teacher fields never enter the model input whitelist: only own
RGB history and the own issued command context reach the tensors.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
import sys

import numpy as np

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from harness import grasp_act_contract as c
from harness.grasp_act_data import (DATA_SCHEMA, IMAGE_HW, fit_stats, image_array,
                                    paired_segments, read_rows, sha256, write_json)


def read_export(export):
    export = Path(export)
    episode = json.loads((export / 'episode.json').read_text())
    if episode.get('schema') != 'ugrp.grasp_act.cargo_research_episode.v1':
        raise ValueError('unexpected export schema')
    # Every export file is hash pinned by the export itself.
    for name, meta in episode['files'].items():
        if sha256(export / name) != meta['sha256']:
            raise ValueError('export file hash mismatch: ' + name)
    students = sorted(export.glob('student-*.jsonl'))
    if len(students) != 1:
        raise ValueError('exactly one student export required')
    robot = students[0].name.split('.')[0].removeprefix('student-')
    teacher = export / students[0].name.replace('student-', 'teacher-', 1)
    if not teacher.is_file():
        raise ValueError('teacher export missing')
    observations = read_rows(students[0])
    labels = read_rows(teacher)
    if len(observations) != len(labels) or len(observations) != episode['rows']:
        raise ValueError('export row count mismatch')
    return episode, robot, observations, labels


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--export', type=Path, required=True)
    p.add_argument('--image-root', type=Path, required=True,
                   help='original recording raw directory that holds the referenced rgb/ frames')
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--seed', type=int, required=True)
    p.add_argument('--run-class', default='dev', choices=('dev', 'milestone'))
    a = p.parse_args()
    episode, robot, observations, labels = read_export(a.export)
    image_root = Path(a.image_root).resolve()
    output = Path(a.output)
    output.mkdir(parents=True, exist_ok=False)
    report = {'schema': DATA_SCHEMA, 'status': 'running', 'complete': False,
              'protocol': {'train_seeds': [a.seed], 'validation_seeds': [],
                           'done_label': 'teacher_v1', 'run_class': a.run_class,
                           'teacher_sha': episode.get('source_sha'),
                           'source': '20261109-solo-cargo-export-v1/export/dev-smoke-only-86100'},
              'done_label': 'teacher_v1', 'image_hw': list(IMAGE_HW), 'episodes': [],
              'input_keys': ['observation.images.own_history', 'observation.state'],
              'normalization': None,
              'input_audit': {'forbidden_input_fields': 0, 'teacher_input_fields': 0},
              'admission': 'dev/smoke-only research surface: teacher_admitted=false, '
                           'data_admitted=false, training_include=false; not admitted for a research run'}
    write_json(output / 'manifest.json', report)
    try:
        groups = paired_segments(observations, labels, done_label='teacher_v1')
        if not groups:
            raise ValueError('no local skill samples')
        selected = [pair for group in groups for pair in group]
        ids = [o['sample_id'] for o, _, _ in selected]
        if len(set(ids)) != len(ids):
            raise ValueError('duplicate sample id in export')
        refs = {}
        for obs, _, _ in selected:
            for ref in obs['rgb']:
                old = refs.setdefault(ref['path'], ref)
                if old != ref:
                    raise ValueError('conflicting RGB reference: ' + ref['path'])
        ordered = sorted(refs)
        frame_index = {name: i for i, name in enumerate(ordered)}
        folder = output / f'{a.seed}-{robot}'
        folder.mkdir()
        images = np.lib.format.open_memmap(folder / 'images.npy', mode='w+', dtype=np.uint8,
                                            shape=(len(ordered), 3, *IMAGE_HW))
        for i, name in enumerate(ordered):
            path = image_root / name
            if not path.is_file():
                raise ValueError('recorded frame missing: ' + name)
            if sha256(path) != refs[name]['sha256']:
                raise ValueError('raw RGB hash mismatch: ' + name)
            images[i] = image_array(path.read_bytes())
        images.flush()
        del images
        states, targets, pads, image_ids, metadata = [], [], [], [], []
        counts, done = Counter(), Counter()
        train_x, train_y, train_seeds = [], [], []
        for group in groups:
            windows = c.training_windows([p[0] for p in group], [p[1] for p in group])
            for (obs, label, _), window in zip(group, windows):
                states.append(c.context(obs))
                targets.append(window['action'])
                pads.append(window['action_is_pad'])
                image_ids.append([frame_index[r['path']] for r in obs['rgb']])
                metadata.append({k: obs[k] for k in
                                 ('sample_id', 'robot_id', 'role', 'object_kind', 'skill', 't')})
                counts[obs['skill']] += 1
                done[obs['skill']] += int(label['done'])
                train_x.append(states[-1])
                train_y.append(c.encode_action(label['clean_teacher_command'], done=label['done']))
                train_seeds.append(a.seed)
        np.savez_compressed(folder / 'tensors.npz', state=np.asarray(states, np.float32),
                            action=np.asarray(targets, np.float32),
                            action_is_pad=np.asarray(pads, bool),
                            image_index=np.asarray(image_ids, np.int64))
        write_json(folder / 'samples.json', metadata)
        write_json(folder / 'rgb-provenance.json', [refs[p] for p in ordered])
        stats = fit_stats(train_x, train_y, train_seeds)
        write_json(output / 'normalization.json', stats)
        report['normalization'] = {'path': 'normalization.json',
                                   'sha256': sha256(output / 'normalization.json')}
        report['episodes'].append({'path': folder.name, 'seed': a.seed, 'split': 'train',
            'robot_id': robot, 'source_root': str(a.export), 'source_hashes':
            {'episode.json': sha256(Path(a.export) / 'episode.json'),
             'student': sha256(Path(a.export) / f'student-{robot}.jsonl'),
             'teacher': sha256(Path(a.export) / f'teacher-{robot}.jsonl')},
            'rows_total': len(observations), 'rows_selected': len(states), 'frames': len(refs),
            'skill_counts': dict(counts), 'done_counts': dict(done),
            'missing_done_skills': sorted(k for k in counts if done[k] == 0),
            'files': {p.name: sha256(p) for p in sorted(folder.iterdir()) if p.is_file()}})
        report.update(status='complete', complete=True,
                      export_episode=episode.get('episode_id'),
                      export_scope=episode.get('split'),
                      export_teacher_admitted=episode.get('teacher_admitted'),
                      export_training_include=episode.get('training_include'))
        report['files'] = {str(p.relative_to(output)): sha256(p) for p in sorted(output.rglob('*'))
                           if p.is_file() and p.name != 'manifest.json'}
    except BaseException as exc:
        report.update(status='HOST_ERROR', complete=False, error_type=type(exc).__name__)
        raise
    finally:
        write_json(output / 'manifest.json', report)
    print(json.dumps({'status': report['status'], 'episodes': len(report['episodes']),
                      'rows': sum(e['rows_selected'] for e in report['episodes']),
                      'frames': sum(e['frames'] for e in report['episodes'])}))


if __name__ == '__main__':
    main()
