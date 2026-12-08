"""[histmask variant of train_wide_inner.py: adds --history-mask wheel_pulse_train_mean = harness.beamact_input.transform_state applied to the
normalized state of every training sample (wheel+duration slots of all 16 history commands set to the TRAIN mean); the saved adapter carries the mask
and the patched GraspActor applies the same transform at inference.]
Fine-tune the solo ACT actor on the wide-start dataset. Adapted from claude-work/20261112-solo-green-train/kaggle/inner/train_green_inner.py
(the script that produced solo-act-model-gseg-step4000): same loop (AdamW wd 1e-4, grad clip 1.0, checkpoint_encoder, balanced_bce_v1,
done weight 0.1, batch 8, seed 20261015, fresh optimizer on the init weights). Additions: --photo-aug (photo_aug_v1 before seg5),
--max-wall-s, --resume (step dir with optimizer.pt), batches built by DataLoader workers from a per-step seeded RNG, normalization check
against the base adapter. Dev class: no approval file; checkpoints say run_class dev / research_result false.
"""
import argparse, json, os, signal, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np
import torch

from harness.act_training import checkpoint_encoder
from harness.grasp_act_data import GraspDataset, sha256, write_json, write_summary, history_image, IMAGE_KEYS, assert_tensor_keys
from harness.seg_frontend_v1 import apply_frontend
from harness.grasp_act_input import drop_command_history
from harness.grasp_act_loss import completion_priors, policy_loss
from harness.grasp_act_policy import GraspActor, make_policy, save_actor
from harness import photo_aug_v1
from harness.beamact_input import MODES as HISTORY_MASKS, transform_state
from safetensors.torch import load_file

DONE_MODE = 'balanced_bce_v1'
STAT_KEYS = ('state_mean', 'state_std', 'action_mean', 'action_std')


class StepBatches(torch.utils.data.Dataset):
    """Item t = the batch of training step t. Rows and augmentation come from default_rng([seed, t]): reproducible, any worker count."""
    def __init__(self, data, batch_size, seed, photo_aug, frontend, history_mask='off'):
        self.data, self.batch_size, self.seed, self.photo_aug, self.frontend = data, batch_size, seed, photo_aug, frontend
        self.history_mask = history_mask

    def __len__(self):
        return 10 ** 9

    def sample(self, index, rng):
        d = self.data
        j, i = d.index[index]
        s, stats = d.shards[j], d.stats
        frames = [s['images'][f] for f in s['image_index'][i]]
        if self.photo_aug:
            params = photo_aug_v1.draw(rng)
            frames = [photo_aug_v1.apply(f, params, rng) for f in frames]
        if self.frontend is not None:
            frames = [apply_frontend(f, s['object_kind'][i], self.frontend) for f in frames]
        out = {IMAGE_KEYS[0]: history_image(frames)}
        out['observation.state'] = (s['state'][i] - np.asarray(stats['state_mean'], np.float32)) / np.asarray(stats['state_std'], np.float32)
        out['observation.state'] = transform_state(out['observation.state'], self.history_mask)
        out['action'] = (s['action'][i] - np.asarray(stats['action_mean'], np.float32)) / np.asarray(stats['action_std'], np.float32)
        out['action_is_pad'] = s['action_is_pad'][i].copy()
        out['action'][out['action_is_pad']] = 0.
        assert_tensor_keys(out, training=True)
        return out

    def __getitem__(self, t):
        rng = np.random.default_rng([self.seed, int(t)])
        rows = rng.integers(0, len(self.data), self.batch_size)
        return torch.utils.data.default_collate([self.sample(int(r), rng) for r in rows])


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--dataset', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--init-weights', type=Path, required=True, help='actor folder (model.safetensors + adapter.json)')
    p.add_argument('--branch', required=True)
    p.add_argument('--image-frontend', choices=('none', 'seg5_v1'), required=True)
    p.add_argument('--steps', type=int, required=True)
    p.add_argument('--checkpoint-every', type=int, required=True)
    p.add_argument('--lr', type=float, required=True)
    p.add_argument('--done-loss-weight', type=float, required=True)
    p.add_argument('--batch-size', type=int, default=8)
    p.add_argument('--seed', type=int, default=20261015)
    p.add_argument('--device', choices=('cuda', 'cpu'), default='cuda')
    p.add_argument('--photo-aug', choices=('off', 'v1'), default='off')
    p.add_argument('--history-mask', choices=HISTORY_MASKS, default='off')
    p.add_argument('--max-wall-s', type=int, default=0)
    p.add_argument('--num-workers', type=int, default=8)
    p.add_argument('--resume', type=Path, help='step folder of this run (actor/ + optimizer.pt + resume.json)')
    args = p.parse_args()
    frontend = None if args.image_frontend == 'none' else args.image_frontend
    device = args.device
    torch.manual_seed(args.seed)
    if device == 'cuda':
        torch.cuda.manual_seed_all(args.seed)
    torch.backends.cudnn.benchmark = False
    torch.set_num_threads(4)

    data = GraspDataset(args.dataset, 'train', image_frontend=frontend)
    priors = completion_priors(data)
    dataset_hash = sha256(args.dataset / 'manifest.json')
    base_meta = json.loads((args.init_weights / 'adapter.json').read_text())
    for k in STAT_KEYS:   # the fine-tuned model must keep the base model's input/output scaling
        assert data.stats[k] == base_meta['stats'][k], f'normalization {k} differs from the base adapter'
    print('normalization equals base adapter stats', flush=True)

    policy = make_policy(pretrained=False, device=device)
    init_path = args.init_weights / 'model.safetensors'
    policy.load_state_dict(load_file(str(init_path)), strict=True)
    init_sha = sha256(init_path)
    print(f'Loaded initial weights {init_path} sha256={init_sha}', flush=True)
    optimizer = torch.optim.AdamW(policy.get_optim_params(), lr=args.lr, weight_decay=1e-4)
    step = 0
    if args.resume:
        meta = json.loads((args.resume / 'resume.json').read_text())
        assert sha256(args.resume / 'optimizer.pt') == meta['optimizer_sha256']
        actor = GraspActor.load(args.resume / 'actor', device=device)
        policy.load_state_dict(actor.policy.state_dict(), strict=True)
        del actor
        optimizer.load_state_dict(torch.load(args.resume / 'optimizer.pt', map_location='cpu', weights_only=True)['optimizer'])
        step = meta['step']
        print(f'Resumed at step {step}', flush=True)

    args.output.mkdir(parents=True, exist_ok=bool(args.resume))
    aug_cfg = {'name': photo_aug_v1.NAME, 'config': {k: (list(v) if isinstance(v, tuple) else v) for k, v in photo_aug_v1.DEFAULTS.items()}} if args.photo_aug == 'v1' else None
    report = {'status': 'running', 'complete': False, 'branch': args.branch, 'image_frontend': args.image_frontend,
              'steps_requested': args.steps, 'steps_completed': step, 'seed': args.seed, 'init_weights': str(args.init_weights),
              'init_weights_sha256': init_sha, 'learning_rate': args.lr, 'done_loss': DONE_MODE, 'done_loss_weight': args.done_loss_weight,
              'batch_size': args.batch_size, 'checkpoint_every': args.checkpoint_every, 'device': device,
              'training_rows': len(data), 'training_episodes': len(data.shards), 'readback_verified': False,
              'dataset_manifest_sha256': dataset_hash, 'photo_aug': aug_cfg, 'history_causal_split_v1': args.history_mask, 'max_wall_s': args.max_wall_s,
              'normalization': 'equals base adapter stats (verified)'}
    write_summary(args.output / 'summary.json', report)

    stop = {'requested': False}
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.update(requested=True))
    last = {'folder': None}

    def checkpoint():
        if last['folder'] is not None and last['folder'].name == f'step-{step:06d}':
            return
        t0 = time.monotonic()
        folder = args.output / f'step-{step:06d}'
        provenance = {'branch': args.branch, 'image_frontend': args.image_frontend, 'step': step, 'seed': args.seed,
                      'learning_rate': args.lr, 'init_weights': str(args.init_weights), 'init_weights_sha256': init_sha,
                      'done_loss': DONE_MODE, 'done_loss_weight': args.done_loss_weight, 'done_class_counts': priors,
                      'device': device, 'batch_size': args.batch_size, 'dataset_manifest_sha256': dataset_hash,
                      'source_sha': 'train-src snapshot (see RECORD.md); trainer=train_wide_inner.py adapted from train_green_inner.py',
                      'photo_aug': aug_cfg, 'history_causal_split_v1': args.history_mask, 'training_episodes': len(data.shards), 'training_rows': len(data),
                      'run_class': 'dev', 'research_result': False}
        save_actor(policy, folder / 'actor', data.stats, provenance, blank=False, done_mode=DONE_MODE, image_frontend=frontend,
                   history_mask=args.history_mask)
        torch.save({'optimizer': optimizer.state_dict()}, folder / 'optimizer.pt')
        write_json(folder / 'resume.json', {**provenance, 'optimizer_sha256': sha256(folder / 'optimizer.pt')})
        last['folder'] = folder
        report['last_checkpoint'] = str(folder)
        print(f'Saved checkpoint step-{step:06d} in {time.monotonic() - t0:.2f}s', flush=True)

    ds = StepBatches(data, args.batch_size, args.seed, args.photo_aug == 'v1', frontend, args.history_mask)
    loader = torch.utils.data.DataLoader(ds, batch_size=None, sampler=range(step, args.steps), num_workers=args.num_workers,
                                         prefetch_factor=4, persistent_workers=False)
    started, first_step = time.monotonic(), step
    reason = 'complete'
    with (args.output / 'progress.jsonl').open('a') as log:
        for batch in loader:
            if stop['requested']:
                reason = 'interrupted'; break
            if args.max_wall_s and time.monotonic() - started > args.max_wall_s:
                reason = 'WALL_CAP'; break
            batch = {k: v.to(device) for k, v in batch.items()}
            batch = drop_command_history(batch, 0.0)
            policy.train()
            optimizer.zero_grad(set_to_none=True)
            with checkpoint_encoder(policy, enabled=True):
                loss, metrics = policy_loss(policy, batch, mode=DONE_MODE, stats=data.stats, priors=priors, weight=args.done_loss_weight)
                if not torch.isfinite(loss):
                    raise ValueError('nonfinite training loss')
                loss.backward()
            norm = torch.nn.utils.clip_grad_norm_(policy.parameters(), 1.0, error_if_nonfinite=True)
            optimizer.step()
            step += 1
            if step == first_step + 1 or step % 10 == 0:
                elapsed = time.monotonic() - started
                row = {'step': step, 'loss': loss.item(), **metrics, 'gradient_norm': float(norm), 'wall_s': elapsed,
                       'steps_per_s': (step - first_step) / elapsed}
                log.write(json.dumps(row, allow_nan=False) + '\n'); log.flush()
                report.update(steps_completed=step, latest=row)
                write_summary(args.output / 'summary.json', report)
            if step % args.checkpoint_every == 0:
                checkpoint()
        checkpoint()
    restored = GraspActor.load(last['folder'] / 'actor', device=device)
    assert restored.image_frontend == frontend and restored.history_mask == args.history_mask
    probe = ds[10 ** 6 - 1]
    inputs = {k: v[:1].to(device) for k, v in probe.items() if k.startswith('observation.')}
    policy.eval()
    with torch.inference_mode():
        a, b = policy.predict_action_chunk(inputs), restored.policy.predict_action_chunk(inputs)
    if not torch.equal(a, b):
        raise ValueError('saved model prediction readback mismatch')
    report.update(status='complete' if step == args.steps else reason, complete=step == args.steps, steps_completed=step,
                  readback_verified=True, wall_s=time.monotonic() - started,
                  artifacts={str(f.relative_to(args.output)): sha256(f) for f in args.output.rglob('*') if f.is_file() and f.name != 'summary.json'})
    write_summary(args.output / 'summary.json', report)
    print(f'Training {report["status"]}: {step}/{args.steps} steps', flush=True)


if __name__ == '__main__':
    main()
