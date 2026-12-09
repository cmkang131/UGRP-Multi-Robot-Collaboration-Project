"""P0 report: lift counts, paired transitions, correction gain (+bootstrap CI), wheel-entry effectiveness, failure classes.
Run from this folder after pose_analysis.py wrote pose_rows.json for the tags below.
usage: p0_report.py <fix_wide_tag> <base_wide_tag> <fix_train_tag> <base_train_tag>"""
import json, sys, math, random, statistics as st, collections
from pathlib import Path
import numpy as np
root = Path(__file__).resolve().parent
fw, bw, ft, bt = sys.argv[1:5]
rows = json.load(open(root / 'pose_rows.json'))
def summ(tag):
    out = {}
    for d in sorted((root / 'pose' / tag).glob('*')):
        if (d / 'summary.json').exists():
            s = json.load(open(d / 'summary.json')); out[int(d.name)] = s
    return out
def wilson(k, n, z=1.96):
    p = k / n; den = 1 + z * z / n; c = (p + z * z / (2 * n)) / den; h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return c - h, c + h
def counts(S):
    n = len(S); lift = sum(1 for s in S.values() if s['lift_success']); full = sum(1 for s in S.values() if s['physical_success'])
    rel = sum(1 for s in S.values() if s['release_success'])
    return n, lift, rel, full
for name, a, b in (('WIDE-EVAL (91000-91039)', fw, bw), ('TRAIN SEEDS (87000-87009)', ft, bt)):
    A, B = summ(a), summ(b)
    print('=====', name)
    for tag, S in ((a, A), (b, B)):
        n, lift, rel, full = counts(S); lo, hi = wilson(full, n)
        print(f'{tag:14s} episodes {n}  lift {lift}/{n}  release {rel}  physical_success(lift+release) {full}/{n}  Wilson95 [{lo:.2f},{hi:.2f}]  not complete: {sum(1 for s in S.values() if not s.get("complete"))}')
        bk = collections.defaultdict(lambda: [0, 0])
        for s in S.values(): bk[s['object_kind']][0] += 1; bk[s['object_kind']][1] += int(s['physical_success'])
        print('               by kind', {k: f'{v[1]}/{v[0]}' for k, v in sorted(bk.items())}, ' failure reasons', dict(collections.Counter(s.get('failure_reason') for s in S.values() if not s['physical_success'])))
    common = sorted(set(A) & set(B))
    f2s = [s for s in common if A[s]['physical_success'] and not B[s]['physical_success']]; s2f = [s for s in common if B[s]['physical_success'] and not A[s]['physical_success']]
    print(f'paired on {len(common)} seeds: fail->success {len(f2s)} {f2s}; success->fail {len(s2f)} {s2f}; success in both {sum(1 for s in common if A[s]["physical_success"] and B[s]["physical_success"])}; fail in both {sum(1 for s in common if not A[s]["physical_success"] and not B[s]["physical_success"])}')
def gains(tag, seed=0, boot=2000):
    R = [r for r in rows if r['tag'] == tag and 'fwd_c' in r]
    res = {}
    for name, k0, kc, tgt in (('lateral', 'left0', 'left_c', 0.0), ('forward', 'fwd0', 'fwd_c', 0.200), ('yaw', 'yaw0', 'yaw_c', 0.0)):
        need = np.array([r[k0] - tgt for r in R]); left = np.array([r[kc] - tgt for r in R]); corr = need - left
        g = float(np.dot(need, corr) / np.dot(need, need))
        rng = np.random.default_rng(seed); idx = rng.integers(0, len(R), (boot, len(R)))
        gb = [float(np.dot(need[i], corr[i]) / np.dot(need[i], need[i])) for i in idx]
        res[name] = (len(R), g, float(np.percentile(gb, 2.5)), float(np.percentile(gb, 97.5)), float(np.sqrt(np.mean(left ** 2))), float(np.sqrt(np.mean((corr - g * need) ** 2))))
    return res
print('===== CORRECTION GAIN (slope of executed vs needed correction before the close; FA/correction_gain.py method; bootstrap 95% CI over episodes)')
for tag in (fw, bw, ft, bt):
    g = gains(tag)
    print(f'{tag:14s}', '  '.join(f'{k}: n={v[0]} gain {v[1]:.2f} [{v[2]:.2f},{v[3]:.2f}] residual rms {v[4]*(1 if k=="yaw" else 100):.1f}{"deg" if k=="yaw" else "cm"}, scatter about the fitted line {v[5]*(1 if k=="yaw" else 100):.1f}{"deg" if k=="yaw" else "cm"}' for k, v in g.items()))
print('===== WHEEL ENTRIES before the close command (all non-zero issued wheel entries)')
def wheel_stats(tag):
    V = []; D = []; rowsn = []; eps = 0
    for f in sorted((root / 'pose' / tag).glob('*/commands.jsonl')):
        cm = [json.loads(l) for l in open(f)]; eps += 1
        ic = next((i for i, r in enumerate(cm) if r['command']['pwm']['1'] < 1700), len(cm)); n = 0
        for r in cm[:ic]:
            w = r['command']['wheels']; du = r['command']['duration_s']
            if any(abs(a) > 0 for a in w): n += 1
            for a, b in zip(w, du):
                if abs(a) > 0: V.append(abs(a)); D.append(b)
        rowsn.append(n)
    return eps, V, D, rowsn
for tag in (fw, bw, ft, bt):
    eps, V, D, rn = wheel_stats(tag)
    print(f'{tag:14s} episodes {eps}  moving-wheel rows before close: median {st.median(rn):.1f} (zero in {sum(1 for x in rn if x==0)}), total {sum(rn)}  | entries {len(V)}: share > .32 (moves in sim) {sum(v>.32 for v in V)/len(V):.2f}, |value| median {st.median(V):.3f}; duration median {st.median(D):.3f} s, entries with duration < .05 s {sum(d<.05 for d in D)/len(D):.2f}')
print('===== FAILURE CLASSES (pose_analysis.cls)')
for tag in (fw, bw, ft, bt):
    R = [r for r in rows if r['tag'] == tag]; print(f'{tag:14s}', dict(collections.Counter(r['cls'] for r in R)))
print('===== MOTION BEFORE CLOSE (base displacement m / yaw change deg, median over episodes with a close)')
for tag in (fw, bw):
    R = [r for r in rows if r['tag'] == tag and 'base_moved' in r]
    print(f'{tag:14s} n={len(R)} base_moved median {st.median(r["base_moved"] for r in R)*100:.1f} cm, |yaw change| median {st.median(abs(r["base_yaw_change"]) for r in R):.1f} deg; finger-midline lateral offset at close: median |{st.median(abs(r["fmid_left_off"]) for r in R)*1000:.1f}| mm, share within 4 mm {sum(abs(r["fmid_left_off"])<=.004 for r in R)/len(R):.2f}')
