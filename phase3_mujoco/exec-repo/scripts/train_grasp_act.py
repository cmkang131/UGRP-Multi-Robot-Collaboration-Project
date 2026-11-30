"""Finite GCP L4 pilot. JSON logs, fixed final step, resumable local checkpoints."""
from __future__ import annotations

import argparse
import importlib.metadata
import json
import math
import os
from pathlib import Path
import resource
import signal
import statistics
import time

import sys

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from harness.grasp_act_data import GraspDataset, assert_tensor_keys, sha256, write_json, write_summary
from scripts.grasp_act_training_guard import (COLAB_ALLOWED_ACCELERATORS, authorize_main,
                                              require_colab_gpu, require_cpu_dev, require_gcp,
                                              source_sha)
from harness.grasp_act_loss import DONE_MODES, completion_priors, policy_loss
from harness.grasp_act_input import drop_command_history, validate_history_dropout


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--dataset', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--stage', choices=('smoke', 'main'), required=True)
    p.add_argument('--steps', type=int, required=True)
    p.add_argument('--max-wall-s', type=int, default=1800)
    p.add_argument('--seed', type=int, default=20261015)
    p.add_argument('--resume', type=Path)
    p.add_argument('--approval', type=Path)
    p.add_argument('--smoke-summary', type=Path)
    p.add_argument('--blank-images', action='store_true')
    p.add_argument('--run-class', choices=('dev', 'milestone'), default='milestone')
    p.add_argument('--profile-timing', action='store_true',
                   help='opt-in CUDA synchronization and pipeline timing; default off')
    p.add_argument('--checkpoint-every', type=int, default=0,
                   help='opt-in save interval; 0 keeps smoke100/main500; final always saved; no deletion')
    p.add_argument('--done-loss', choices=DONE_MODES, default='legacy_l1')
    p.add_argument('--done-loss-weight', type=float, default=1.)
    p.add_argument('--command-history-dropout', type=float, default=0.,
                   help='training only: replace whole normalized issued history with train mean; default off')
    p.add_argument('--history-causal-split-v1', choices=('off', 'wheel_pulse_train_mean'), default='off',
                   help='ACT16 wheel/pulse history mask, identical at train/deploy; default off')
    p.add_argument('--execution-host-profile', choices=('legacy', 'beamact1_gcp2', 'cpu_dev', 'colab_gpu'), default='legacy',
                   help='legacy=GCP L4 gate, beamact1_gcp2=beamact1 L4 gate, cpu_dev=dev graded plain CPU host, '
                        'colab_gpu=dev graded Google Colab GPU host (no GPU admission authority)')
    p.add_argument('--device', choices=('cuda', 'cpu'), default='cuda',
                   help='training device; default cuda (L4 path unchanged). cpu is the dev graded CPU profile only')
    p.add_argument('--batch-size', type=int, default=8,
                   help='training batch size; default 8, the original training value')
    p.add_argument('--beamact3-v1', choices=('off', 'A', 'B'), default='off',
                   help='opt-in three-class wheel head and compact five-command history')
    a = p.parse_args()
    if a.device == 'cpu' and a.execution_host_profile != 'cpu_dev':
        p.error('--device cpu requires --execution-host-profile cpu_dev')
    if a.device == 'cuda' and a.execution_host_profile == 'cpu_dev':
        p.error('--execution-host-profile cpu_dev requires --device cpu')
    if a.device == 'cpu' and a.run_class != 'dev':
        p.error('the CPU device is dev grade only; --run-class dev is required')
    if a.execution_host_profile == 'colab_gpu' and a.device != 'cuda':
        p.error('--execution-host-profile colab_gpu requires --device cuda')
    if a.execution_host_profile == 'colab_gpu' and a.run_class != 'dev':
        p.error('the Colab GPU profile is dev grade only; --run-class dev is required')
    if a.batch_size < 1:
        p.error('batch size must be positive')
    from harness.beamact_input import transform_batch
    if a.beamact3_v1 != 'off':
        expected_mask = 'off' if a.beamact3_v1 == 'A' else 'wheel_pulse_train_mean'
        if (a.blank_images or a.command_history_dropout != 0. or a.done_loss != 'balanced_bce_v1'
                or a.history_causal_split_v1 != expected_mask or a.execution_host_profile != 'beamact1_gcp2'):
            p.error('beamact3 requires matching A/B mask, dropout0, balanced BCE, own RGB and GCP2')
        from harness.beamact3 import transform_batch as compact_batch
        transform_batch = lambda batch, mode='off': compact_batch(batch, a.beamact3_v1)
    if a.history_causal_split_v1 != 'off' and a.blank_images:
        p.error('beamact1 history intervention requires own RGB')
    if a.checkpoint_every < 0:
        p.error('checkpoint interval must be nonnegative')
    checkpoint_every = a.checkpoint_every or (100 if a.stage == 'smoke' else 500)
    validate_history_dropout(a.command_history_dropout)
    if not math.isfinite(a.done_loss_weight) or a.done_loss_weight <= 0:
        p.error('completion loss weight must be finite and positive')
    if not 1 <= a.max_wall_s <= 7 * 3600 or not 1 <= a.steps <= 100000:
        p.error('finite steps and <=7h process budget required')
    if a.stage == 'smoke' and (a.steps > 500 or a.max_wall_s > 1800 or a.resume):
        p.error('smoke: <=500 steps, <=1800s, fresh initialization')
    if a.execution_host_profile == 'cpu_dev':
        host = require_cpu_dev(training=True)
    elif a.execution_host_profile == 'colab_gpu':
        host = require_colab_gpu(training=True)
    elif a.execution_host_profile == 'beamact1_gcp2':
        from scripts.beamact1_runtime import require_gcp2
        host = require_gcp2(training=True)
    else:
        host = require_gcp(training=True)
    source = source_sha()
    dataset_hash = sha256(a.dataset / 'manifest.json')
    if a.stage == 'main':
        smoke_hash = sha256(a.smoke_summary) if a.smoke_summary else None
        smoke = json.loads(a.smoke_summary.read_text()) if a.smoke_summary else {}
        if (smoke.get('status') != 'complete' or smoke.get('stage') != 'smoke'
                or smoke.get('dataset_manifest_sha256') != dataset_hash
                or smoke.get('source_sha') != source or not smoke.get('readback_verified')
                or smoke.get('blank_images') != a.blank_images
                or smoke.get('done_loss', 'legacy_l1') != a.done_loss
                or smoke.get('done_loss_weight', 1.) != a.done_loss_weight
                or smoke.get('command_history_dropout', 0.) != a.command_history_dropout
                or smoke.get('history_causal_split_v1', 'off') != a.history_causal_split_v1
                or smoke.get('beamact3_v1', 'off') != a.beamact3_v1):
            raise ValueError('completed matching smoke with checkpoint readback required')
        authorize_main(a.approval, source=source, dataset_hash=dataset_hash,
                       smoke_hash=smoke_hash, steps=a.steps, blank=a.blank_images,
                       command_history_dropout=a.command_history_dropout,
                       history_causal_split_v1=a.history_causal_split_v1, beamact3_v1=a.beamact3_v1)
    a.output.mkdir(parents=True, exist_ok=False)
    report = {'status': 'running', 'complete': False, 'stage': a.stage,
        'class': a.run_class, 'research_result': False if a.run_class == 'dev' else None,
        'source_sha': source, 'dataset_manifest_sha256': dataset_hash, 'host': host,
        'steps_requested': a.steps, 'steps_completed': 0, 'seed': a.seed,
        'blank_images': a.blank_images, 'done_loss': a.done_loss, 'done_loss_weight': a.done_loss_weight,
        'command_history_dropout': a.command_history_dropout,
        'history_causal_split_v1': a.history_causal_split_v1,
        'beamact3_v1': a.beamact3_v1,
        'checkpoint_every': checkpoint_every,
        'batch_size': a.batch_size, 'readback_verified': False,
        'device': a.device, 'execution_host_profile': a.execution_host_profile,
        'gate_promotion_authorized_if_all_conditions_pass': False,
        'selection': 'fixed final step; validation never selects checkpoint'}
    write_summary(a.output / 'summary.json', report)
    write_json(a.output / 'RUN_META.json', {'class': a.run_class, 'sha': source,
        'pr': 545 if a.beamact3_v1 != 'off' else None if a.execution_host_profile == 'beamact1_gcp2' else 504,
        'branch': 'codex/beamact3' if a.beamact3_v1 != 'off' else 'codex/beamact1' if a.execution_host_profile == 'beamact1_gcp2' else 'claude/act-train',
        'batch': a.output.name})
    started, last_checkpoint = time.monotonic(), None
    stop = {'requested': False}
    def request_stop(signum, frame):
        stop['requested'] = True
    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    try:
        setup_started = time.monotonic()
        import torch
        from harness.act_training import checkpoint_encoder
        from harness.grasp_act_policy import GraspActor, make_policy, save_actor
        if a.history_causal_split_v1 != 'off':
            from functools import partial
            from harness.beamact_input import BeamActor as GraspActor, save_actor as save_masked_actor
            save_actor = partial(save_masked_actor, mode=a.history_causal_split_v1)
        loss_function = policy_loss
        if a.beamact3_v1 != 'off':
            from functools import partial
            from harness.beamact3 import Beam3Actor as GraspActor, save_actor as save_candidate, policy_loss as loss_function
            save_actor = partial(save_candidate, arm=a.beamact3_v1)
        device = a.device
        if device == 'cuda':
            if not torch.cuda.is_available():
                raise RuntimeError('CUDA device required')
            gpu_name = torch.cuda.get_device_name(0)
            if a.execution_host_profile == 'colab_gpu':
                # The Colab profile admits only the allow listed accelerators.
                # require_colab_gpu() already refused anything else, so this is
                # a second, independent statement of the same rule.
                if not any(tag in gpu_name for tag in COLAB_ALLOWED_ACCELERATORS):
                    raise RuntimeError('unexpected Colab accelerator: ' + gpu_name)
            elif 'L4' not in gpu_name:
                raise RuntimeError('CUDA NVIDIA L4 required')
        torch.manual_seed(a.seed)
        if device == 'cuda':
            torch.cuda.manual_seed_all(a.seed)
            # The GCP L4 path keeps its 4 threads.  A Colab runtime has 2 CPU
            # cores, so oversubscribing them would only slow the data side.
            torch.set_num_threads(4 if a.execution_host_profile != 'colab_gpu'
                                  else max(1, os.cpu_count() or 1))
            torch.backends.cudnn.benchmark = False
        else:
            # Dev graded CPU host: one thread per available core, no CUDA state.
            torch.set_num_threads(max(1, os.cpu_count() or 1))

        def sync():
            if device == 'cuda':
                torch.cuda.synchronize()

        def peak_rss_bytes():
            # Linux ru_maxrss is in kibibytes.
            return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss) * 1024
        data_started = time.monotonic()
        data = GraspDataset(a.dataset, 'train', blank=a.blank_images)
        data_load_s = time.monotonic() - data_started
        priors = completion_priors(data) if a.done_loss != 'legacy_l1' else None
        report['done_class_counts'] = priors
        policy = make_policy(pretrained=not bool(a.resume), device=device)
        if a.beamact3_v1 != 'off':
            from harness.beamact3 import install_head
            policy = install_head(policy, data.stats)
        optimizer = torch.optim.AdamW(policy.get_optim_params(), lr=1e-5, weight_decay=1e-4)
        generator = torch.Generator().manual_seed(a.seed)
        step = 0
        if a.resume:
            resume = json.loads((a.resume / 'resume.json').read_text())
            for k, v in {'source_sha': source, 'dataset_manifest_sha256': dataset_hash,
                         'blank_images': a.blank_images, 'seed': a.seed,
                         'command_history_dropout': a.command_history_dropout,
                         'history_causal_split_v1': a.history_causal_split_v1,
                         'beamact3_v1': a.beamact3_v1,
                         'done_loss': a.done_loss, 'done_loss_weight': a.done_loss_weight}.items():
                if resume.get(k, {'done_loss': 'legacy_l1', 'done_loss_weight': 1.,
                                  'command_history_dropout': 0., 'history_causal_split_v1': 'off', 'beamact3_v1': 'off'}.get(k)) != v:
                    raise ValueError('resume provenance mismatch: ' + k)
            if sha256(a.resume / 'optimizer.pt') != resume['optimizer_sha256']:
                raise ValueError('resume optimizer hash mismatch')
            if resume.get('device', device) != device:
                raise ValueError('resume device mismatch')
            actor = GraspActor.load(a.resume / 'actor', device=device)
            if actor.done_mode != a.done_loss:
                raise ValueError('resume completion output mismatch')
            policy.load_state_dict(actor.policy.state_dict(), strict=True)
            del actor
            state = torch.load(a.resume / 'optimizer.pt', map_location='cpu', weights_only=True)
            optimizer.load_state_dict(state['optimizer'])
            torch.set_rng_state(state['rng'])
            if device == 'cuda' and state.get('cuda_rng'):
                torch.cuda.set_rng_state_all(state['cuda_rng'])
            generator.set_state(state['sampler_rng'])
            step = resume['step']
        if step >= a.steps:
            raise ValueError('resume already reached requested steps')
        # Replacement sampler is regenerated per step: exact saved RNG, no
        # prefetched sampler positions to lose when resuming a finite session.
        report['environment'] = {k: importlib.metadata.version(k) for k in ('torch', 'torchvision', 'lerobot', 'numpy')}
        report['training_rows'] = len(data)
        report['gpu'] = torch.cuda.get_device_name(0) if device == 'cuda' else None
        report['cuda'] = torch.version.cuda if device == 'cuda' else None
        report['device'] = device
        report['torch_threads'] = torch.get_num_threads()
        report['peak_rss_bytes_setup'] = peak_rss_bytes()
        report['python'] = sys.version
        report['backbone_initialization'] = 'ResNet18_Weights.IMAGENET1K_V1; fine-tuned; no freeze/cache'
        report['activation_checkpointing'] = 'harness.act_training.checkpoint_encoder'
        initial_step = step
        if a.profile_timing:
            sync()
            report['timing'] = {'dataset_load_s': data_load_s,
                'setup_s': time.monotonic() - setup_started, 'checkpoints': [],
                'step_s': [], 'batch_load_s': [],
                'method': ('CUDA synchronized step including batch load, H2D, forward, backward, optimizer; excludes checkpoint/log'
                           if device == 'cuda' else
                           'CPU step including batch load, forward, backward, optimizer; excludes checkpoint/log')}

        def checkpoint():
            nonlocal last_checkpoint
            if last_checkpoint is not None and last_checkpoint.name == f'step-{step:06d}':
                return
            checkpoint_started = time.monotonic()
            folder = a.output / f'step-{step:06d}'
            folder.mkdir()
            provenance = {'source_sha': source, 'dataset_manifest_sha256': dataset_hash,
                          'blank_images': a.blank_images, 'seed': a.seed, 'step': step,
                          'command_history_dropout': a.command_history_dropout,
                          'history_causal_split_v1': a.history_causal_split_v1,
                          'beamact3_v1': a.beamact3_v1,
                          'done_loss': a.done_loss, 'done_loss_weight': a.done_loss_weight,
                          'done_class_counts': priors, 'device': device,
                          'batch_size': a.batch_size}
            if a.run_class == 'dev':
                provenance.update(run_class='dev', research_result=False)
            save_actor(policy, folder / 'actor', data.stats, provenance, blank=a.blank_images, done_mode=a.done_loss)
            torch.save({'optimizer': optimizer.state_dict(), 'rng': torch.get_rng_state(),
                        'cuda_rng': torch.cuda.get_rng_state_all() if device == 'cuda' else [],
                        'sampler_rng': generator.get_state()},
                       folder / 'optimizer.pt')
            write_json(folder / 'resume.json', {**provenance, 'optimizer_sha256': sha256(folder / 'optimizer.pt')})
            last_checkpoint = folder
            report['last_checkpoint'] = str(folder)
            if a.profile_timing:
                report['timing']['checkpoints'].append({'step': step,
                    'save_s': time.monotonic() - checkpoint_started,
                    'bytes': sum(f.stat().st_size for f in folder.rglob('*') if f.is_file())})

        with (a.output / 'progress.jsonl').open('x') as log:
            while step < a.steps:
                if stop['requested'] or time.monotonic() - started > a.max_wall_s:
                    break
                if (a.output / 'SUPERVISOR_STOP.json').exists():
                    stop['requested'] = True
                    break
                if a.profile_timing:
                    sync()
                    step_started = time.monotonic()
                indices = torch.randint(len(data), (a.batch_size,), generator=generator).tolist()
                batch = torch.utils.data.default_collate([data[i] for i in indices])
                assert_tensor_keys(batch, training=True)
                if a.profile_timing:
                    batch_load_s = time.monotonic() - step_started
                batch = {k: v.to(device) for k, v in batch.items()}
                batch = transform_batch(drop_command_history(batch, a.command_history_dropout), a.history_causal_split_v1)
                policy.train()
                optimizer.zero_grad(set_to_none=True)
                # Existing upstream-compatible activation checkpoint helper.
                with checkpoint_encoder(policy, enabled=True):
                    loss, metrics = loss_function(policy, batch, mode=a.done_loss,
                        stats=data.stats, priors=priors, weight=a.done_loss_weight)
                    if not torch.isfinite(loss):
                        raise ValueError('nonfinite training loss')
                    loss.backward()
                norm = torch.nn.utils.clip_grad_norm_(policy.parameters(), 1., error_if_nonfinite=True)
                optimizer.step()
                step += 1
                if a.profile_timing:
                    sync()
                    report['timing']['step_s'].append(time.monotonic() - step_started)
                    report['timing']['batch_load_s'].append(batch_load_s)
                if step == initial_step + 1 or step % 10 == 0:
                    elapsed = time.monotonic() - started
                    row = {'step': step, 'loss': loss.item(), **metrics, 'gradient_norm': float(norm),
                           'wall_s': elapsed, 'steps_per_s': (step - initial_step) / elapsed,
                           'peak_gpu_bytes': torch.cuda.max_memory_allocated() if device == 'cuda' else None,
                           'peak_rss_bytes': peak_rss_bytes()}
                    log.write(json.dumps(row, allow_nan=False) + '\n')
                    log.flush()
                    report.update(steps_completed=step, latest=row)
                    write_summary(a.output / 'summary.json', report)
                if step % checkpoint_every == 0:
                    checkpoint()
            checkpoint()
        report['peak_training_gpu_bytes'] = torch.cuda.max_memory_allocated() if device == 'cuda' else None
        report['peak_training_gpu_reserved_bytes'] = torch.cuda.max_memory_reserved() if device == 'cuda' else None
        report['peak_rss_bytes'] = peak_rss_bytes()
        # Verify saved weights load and reproduce a held TRAINING input chunk.
        readback_started = time.monotonic()
        restored = GraspActor.load(last_checkpoint / 'actor', device=device)
        if a.profile_timing:
            sync()
            report['timing']['checkpoint_load_s'] = time.monotonic() - readback_started
        probe = data[0]
        inputs = {k: torch.from_numpy(v.copy()).unsqueeze(0).to(device)
                  for k, v in probe.items() if k.startswith('observation.')}
        assert_tensor_keys(inputs)
        inputs = transform_batch(inputs, a.history_causal_split_v1)
        if a.profile_timing:
            report['input_audit'] = {'keys': sorted(inputs),
                'shapes': {k: list(v.shape) for k, v in inputs.items()},
                'whitelist_verified': True, 'teacher_input_fields': 0,
                'scope': 'saved training input; own RGB history and contract context only; not closed-loop validation'}
        policy.eval()
        with torch.inference_mode():
            expected = policy.predict_action_chunk(inputs)
            if a.profile_timing:
                sync()
                inference_started = time.monotonic()
            actual = restored.policy.predict_action_chunk(inputs)
            if a.profile_timing:
                sync()
                report['timing']['inference_s'] = time.monotonic() - inference_started
        if not torch.equal(expected, actual):
            raise ValueError('saved model prediction readback mismatch')
        report.update(status='complete' if step == a.steps else 'interrupted' if stop['requested'] else 'WALL_CAP',
                      complete=step == a.steps, steps_completed=step, readback_verified=True)
    except BaseException as exc:
        report.update(status='HOST_ERROR', complete=False, error_type=type(exc).__name__)
        raise
    finally:
        if a.profile_timing and report.get('timing', {}).get('step_s'):
            values = sorted(report['timing']['step_s'])
            report['timing'].update(step_mean_s=statistics.mean(values),
                step_median_s=statistics.median(values),
                step_p95_s=values[math.ceil(.95 * len(values)) - 1])
        report['wall_s'] = time.monotonic() - started
        try:
            report['peak_rss_bytes_final'] = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss) * 1024
        except Exception:
            pass
        report['artifacts'] = {str(f.relative_to(a.output)): sha256(f) for f in a.output.rglob('*')
                               if f.is_file() and f.name != 'summary.json'}
        write_summary(a.output / 'summary.json', report)


if __name__ == '__main__':
    main()
