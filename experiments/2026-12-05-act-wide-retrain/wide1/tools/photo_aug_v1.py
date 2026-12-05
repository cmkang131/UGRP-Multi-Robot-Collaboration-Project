"""photo_aug_v1: train-time lighting / reflection jitter on the RAW own RGB frames, applied BEFORE the seg5_v1 front end.

Input / output: uint8 RGB (3, 240, 320), the array harness.grasp_act_data.image_array returns. Training only; never used at inference.
One parameter draw per training sample, shared by the four frames of its history montage (the light changes slowly, and a
lamp reflection is fixed in the room; each frame only gets a few pixels of position jitter). A fraction of samples stays clean.

  global light  : y = clip(x * gain * rgb_gain + bias / 255) ** gamma
  specular blobs: 0..3 soft elliptical highlights (wider than tall, mostly on the lower floor part of the picture), added to all
                  channels with a slight colour tint; they can wash out a box face or a wall strip, which is the failure the
                  real robot shows when seg5 thresholds meet floor glare.
Nothing here reads object kind, pose or any simulator value.
"""
from __future__ import annotations

import numpy as np

NAME = 'photo_aug_v1'
H, W = 240, 320
DEFAULTS = {'p_clean': 0.30, 'gain': (0.75, 1.30), 'bias': (-20., 20.), 'gamma': (0.70, 1.40), 'rgb_gain': (0.92, 1.08),
            'blob_count': (0, 3), 'blob_amp': (50., 170.), 'blob_sx': (4., 18.), 'blob_sy': (3., 10.), 'blob_tint': 0.10,
            'blob_y': (0.30, 1.00), 'frame_jitter_px': 3}


def draw(rng, cfg=DEFAULTS):
    """Return None (clean sample) or a parameter dict."""
    if rng.random() < cfg['p_clean']:
        return None
    u = lambda lo_hi: float(rng.uniform(*lo_hi))
    blobs = []
    for _ in range(int(rng.integers(cfg['blob_count'][0], cfg['blob_count'][1] + 1))):
        blobs.append({'cx': float(rng.uniform(0.05, 0.95) * W), 'cy': float(rng.uniform(*cfg['blob_y']) * H),
                      'sx': u(cfg['blob_sx']), 'sy': u(cfg['blob_sy']), 'amp': u(cfg['blob_amp']),
                      'tint': [float(1. + rng.uniform(-cfg['blob_tint'], cfg['blob_tint'])) for _ in range(3)]})
    return {'gain': u(cfg['gain']), 'bias': u(cfg['bias']), 'gamma': float(np.exp(rng.uniform(np.log(cfg['gamma'][0]), np.log(cfg['gamma'][1])))),
            'rgb_gain': [u(cfg['rgb_gain']) for _ in range(3)], 'blobs': blobs}


def apply(frame_chw, params, rng, cfg=DEFAULTS):
    """Apply one drawn parameter set to one raw frame. params None = unchanged."""
    if params is None:
        return frame_chw
    x = frame_chw.astype(np.float32) / 255.
    x = x * (params['gain'] * np.asarray(params['rgb_gain'], np.float32))[:, None, None] + params['bias'] / 255.
    x = np.power(np.clip(x, 0., 1.), params['gamma'])
    j = cfg['frame_jitter_px']
    for b in params['blobs']:
        cx = b['cx'] + (rng.integers(-j, j + 1) if j else 0)
        cy = b['cy'] + (rng.integers(-j, j + 1) if j else 0)
        x0, x1 = max(0, int(cx - 4 * b['sx'])), min(W, int(cx + 4 * b['sx']) + 1)
        y0, y1 = max(0, int(cy - 4 * b['sy'])), min(H, int(cy + 4 * b['sy']) + 1)
        if x0 >= x1 or y0 >= y1:
            continue
        gx = np.exp(-0.5 * ((np.arange(x0, x1) - cx) / b['sx']) ** 2)
        gy = np.exp(-0.5 * ((np.arange(y0, y1) - cy) / b['sy']) ** 2)
        x[:, y0:y1, x0:x1] += (b['amp'] / 255.) * np.asarray(b['tint'], np.float32)[:, None, None] * (gy[:, None] * gx[None, :])[None]
    return np.clip(x * 255. + 0.5, 0., 255.).astype(np.uint8)
