"""Contact sheets of the student's own camera frames (what the robot sees) with the evaluator's physical readout per frame."""
import json, sys, cv2, numpy as np
from pathlib import Path
root = Path(__file__).resolve().parent
IDX = [0, 15, 30, 40, 45, 50, 55, 60, 65, 80, 107]
def eo(tag, seed):
    return [json.loads(l) for l in open(root / f'fa/eval/{tag}/{seed}/eval-only.jsonl')]
def sheet(tag, seed, title, out):
    rows = eo(tag, seed); ims = []
    for i in IDX:
        p = root / f'frames/{tag}/{seed}/{i:06d}.jpg'
        if not p.exists(): continue
        im = cv2.imread(str(p)); im = cv2.resize(im, (320, 240))
        r = rows[min(i, len(rows) - 1)]
        cv2.rectangle(im, (0, 0), (320, 38), (0, 0, 0), -1)
        cv2.putText(im, f't={r["t"]:.1f}s  tick {i}', (4, 15), cv2.FONT_HERSHEY_SIMPLEX, .45, (255, 255, 255), 1)
        cv2.putText(im, f'F={r["forces"][0]:.1f}/{r["forces"][1]:.1f}N clr={r["clearance"]*100:.1f}cm', (4, 32), cv2.FONT_HERSHEY_SIMPLEX, .45, (0, 255, 255), 1)
        ims.append(im)
    while len(ims) % 4: ims.append(np.zeros_like(ims[0]))
    grid = np.concatenate([np.concatenate(ims[r*4:(r+1)*4], axis=1) for r in range(len(ims)//4)], axis=0)
    bar = np.zeros((28, grid.shape[1], 3), np.uint8)
    cv2.putText(bar, title, (6, 20), cv2.FONT_HERSHEY_SIMPLEX, .6, (255, 255, 255), 1)
    cv2.imwrite(str(out), np.concatenate([bar, grid], axis=0))
if __name__ == '__main__':
    (root / 'sheets').mkdir(exist_ok=True)
    spec = json.load(open(sys.argv[1]))
    for tag, seed, title, name in spec:
        sheet(tag, seed, title, root / 'sheets' / name); print('wrote', name)
