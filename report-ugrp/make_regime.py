"""Regime map: team size x per-episode call budget C -> which structure succeeds most (paired by map).
Usage: make_regime.py per_episode_sweep.csv OUTDIR [setting=16k]"""
import csv, os, sys, collections
from math import comb
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Patch
from matplotlib import font_manager as fm
fm.fontManager.addfont("/usr/share/fonts/truetype/nanum/NanumGothic.ttf")
plt.rcParams.update({"font.family": "NanumGothic", "font.size": 8, "axes.unicode_minus": False, "pdf.fonttype": 42})
SRC, OUT = sys.argv[1], sys.argv[2]
SET = sys.argv[3] if len(sys.argv) > 3 else "16k"
NAME = {"CMAS": "팀장 구조", "GROUP": "3대씩 나누기", "OWN": "로봇별 작성"}
COL = {"CMAS": "#257DE0", "GROUP": "#F47230", "OWN": "#00B894"}
LIGHT = {"CMAS": "#B9D6F7", "GROUP": "#FBD0B5", "OWN": "#A9E9DA"}
E = collections.defaultdict(dict)  # (N, s) -> map -> (success, calls)
for r in csv.DictReader(open(SRC)):
    if r["setting"] != SET: continue
    E[(int(r["robots"]), r["structure"])][int(r["map"])] = (r["success"] == "True", int(r["api_calls"]))
def mcn(b, c):
    n = b + c
    return 1.0 if n == 0 else min(1.0, 2 * sum(comb(n, i) for i in range(min(b, c) + 1)) / 2 ** n)
Ns = sorted({k[0] for k in E}); Cs = list(range(20, 205, 5)) + [10 ** 6]
rows = []
for N in Ns:
    ss = [s for s in NAME if (N, s) in E]
    if len(ss) < 2:
        for C in Cs: rows.append((N, C, "none", len(E[(N, ss[0])]) if ss else 0, {}))
        continue
    maps = sorted(set.intersection(*[set(E[(N, s)]) for s in ss]))
    for C in Cs:
        win = {s: {m for m in maps if E[(N, s)][m][0] and E[(N, s)][m][1] <= C} for s in ss}
        best = max(ss, key=lambda s: len(win[s]))
        if len(win[best]) == 0: lab = "fail"
        else:
            # pre-stated rule: structures not significantly worse than the best are tied; the tie goes to fewer calls per round
            cand = [s for s in ss if s == best or mcn(len(win[best] - win[s]), len(win[s] - win[best])) >= 0.05]
            w_ = [s for s in NAME if s in cand][0]
            lab = w_ + ("" if len(cand) == 1 else "~")
        rows.append((N, C, lab, len(maps), {s: len(win[s]) for s in ss}))
with open(os.path.join(OUT, f"regime_{SET}.csv"), "w") as f:
    w = csv.writer(f); w.writerow(["robots", "C", "label", "paired_maps", "successes"])
    for N, C, lab, n, d in rows: w.writerow([N, "inf" if C > 10 ** 5 else C, lab, n, " ".join(f"{k}={v}" for k, v in d.items())])
fig, ax = plt.subplots(figsize=(5.2, 2.8))
for N, C, lab, n, d in rows:
    x = Ns.index(N); y = Cs.index(C)
    if lab == "none": fc, hatch = "white", None
    elif lab == "fail": fc, hatch = "#EEEEEE", None
    elif lab.endswith("~"): fc, hatch = LIGHT[lab[:-1]], None
    else: fc, hatch = COL[lab], None
    ax.add_patch(plt.Rectangle((x - 0.5, y - 0.5), 1, 1, facecolor=fc, edgecolor="white", lw=0.3, hatch="////" if 0 < n < 8 and lab != "none" else None))
ax.set_xlim(-0.5, len(Ns) - 0.5); ax.set_ylim(-0.5, len(Cs) - 0.5)
ax.set_xticks(range(len(Ns))); ax.set_xticklabels([f"{N}대" for N in Ns])
yt = [i for i, C in enumerate(Cs) if C in (20, 50, 100, 150, 200) or C > 10 ** 5]
ax.set_yticks(yt); ax.set_yticklabels(["무제한" if Cs[i] > 10 ** 5 else str(Cs[i]) for i in yt])
ax.set_xlabel("로봇 수"); ax.set_ylabel("판당 호출 상한 C")
h = [Patch(color=COL[s], label=f"{NAME[s]} (성공이 유의하게 높음)") for s in NAME] + [Patch(color=LIGHT[s], label=f"{NAME[s]} (유의하지 않음)") for s in NAME]
h += [Patch(color="#DDDDDD", label="동률"), Patch(facecolor="white", edgecolor="#999", label="비교할 구조 없음"), Patch(facecolor="white", edgecolor="#999", hatch="////", label="짝 지도 8개 미만(예비)")]
ax.legend(handles=h, fontsize=6, frameon=False, loc="upper left", bbox_to_anchor=(1.01, 1))
fig.tight_layout()
fig.savefig(os.path.join(OUT, f"fig9_regime_{SET}.pdf"), bbox_inches="tight")
for N in Ns: print(N, [(C if C < 10 ** 5 else "inf", lab) for (n_, C, lab, _, _) in rows if n_ == N and C in (50, 80, 100, 115, 150, 200, 10 ** 6)])
