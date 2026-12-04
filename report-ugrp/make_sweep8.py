"""Team-size sweep from per-episode records: success (Wilson 95%), output tokens per success
(all finished episodes' tokens / successes), median calls per episode.
Usage: make_sweep8.py per_episode_sweep.csv OUTDIR"""
import csv, math, os, sys, collections, statistics
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager as fm
fm.fontManager.addfont("/usr/share/fonts/truetype/nanum/NanumGothic.ttf")
plt.rcParams.update({"font.family": "NanumGothic", "font.size": 8, "axes.unicode_minus": False, "pdf.fonttype": 42,
                     "axes.spines.top": False, "axes.spines.right": False})
SRC, OUT = sys.argv[1], sys.argv[2]
ST30 = sys.argv[3] if len(sys.argv) > 3 else None  # optional per_episode_stall30 CSV: leader overlay
SC = {"CMAS": ("팀장 구조", "#257DE0", "o"), "GROUP": ("3대씩 나누기", "#F47230", "s"), "OWN": ("로봇별 작성", "#00B894", "^")}
A = collections.defaultdict(list)
for r in csv.DictReader(open(SRC)):
    A[(r["setting"], r["structure"], int(r["robots"]))].append((r["success"] == "True", int(r["output_tokens"]), int(r["api_calls"])))
def wil(k, n, z=1.959964):
    p = k / n; d = 1 + z * z / n; c = (p + z * z / (2 * n)) / d; h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return p, max(0, c - h), min(1, c + h)
rows = []
for (S, s, N), v in sorted(A.items()):
    k = sum(e[0] for e in v)
    rows.append((S, s, N, len(v), k, sum(e[1] for e in v) / k / 1000 if k else float("nan"), statistics.median(e[2] for e in v)))
with open(os.path.join(OUT, "sweep_table.csv"), "w") as f:
    w = csv.writer(f); w.writerow(["setting", "structure", "robots", "finished", "successes", "ktokens_per_success", "median_calls"]); w.writerows(rows)
fig, axs = plt.subplots(1, 3, figsize=(7.0, 2.3)); axs = axs.reshape(1, 3)
for i, (S, lab) in enumerate([("16k", "")]):
    for s, (name, c, m) in SC.items():
        pts = [r for r in rows if r[0] == S and r[1] == s]
        if not pts: continue
        off = {"CMAS": -0.3, "GROUP": 0.0, "OWN": 0.3}[s]
        X = [r[2] + off for r in pts]; ps = [wil(r[4], r[3]) for r in pts]
        axs[i, 0].errorbar(X, [p[0] for p in ps], yerr=[[max(0, p[0] - p[1]) for p in ps], [max(0, p[2] - p[0]) for p in ps]],
                           color=c, marker=m, ms=3.5, lw=1, capsize=1.5, label=name)
        for x, r in zip(X, pts):
            if r[3] < 12: axs[i, 0].annotate(f"{r[4]}/{r[3]}", (x, r[4] / r[3]), xytext=(2, -9), textcoords="offset points", fontsize=5.5, color=c)
        axs[i, 1].plot(X, [r[5] for r in pts], color=c, marker=m, ms=3.5, lw=1)
        axs[i, 2].plot(X, [r[6] for r in pts], color=c, marker=m, ms=3.5, lw=1)
    axs[i, 0].set_ylabel("성공률"); axs[i, 0].set_ylim(-0.03, 1.05); None
    axs[i, 1].set_ylabel("성공 판당 출력 토큰(천)"); axs[i, 2].set_ylabel("판당 호출 수(중앙값)")
    axs[i, 2].axhline(150, color="#999", lw=0.6, ls="--"); axs[i, 2].text(3, 153, "판당 150회", fontsize=6, color="#777")
if ST30:
    B = collections.defaultdict(list)
    for r in csv.DictReader(open(ST30)):
        if r["structure"] == "CMAS" and r["setting"] == "16k":
            B[int(r["robots"])].append((r["success"] == "True", int(r["output_tokens"]), int(r["api_calls"])))
    Ns = sorted(B); X = [n - 0.3 for n in Ns]
    ps = [wil(sum(e[0] for e in B[n]), len(B[n])) for n in Ns]
    axs[0, 0].errorbar(X, [p[0] for p in ps], yerr=[[max(0, p[0] - p[1]) for p in ps], [max(0, p[2] - p[0]) for p in ps]],
                       color="#257DE0", marker="o", mfc="white", ms=3.5, lw=1, ls="--", capsize=1.5, label="팀장 구조(멈춤 30번까지)")
    axs[0, 1].plot(X, [sum(e[1] for e in B[n]) / max(1, sum(e[0] for e in B[n])) / 1000 for n in Ns], color="#257DE0", marker="o", mfc="white", ms=3.5, lw=1, ls="--")
    axs[0, 2].plot(X, [statistics.median(e[2] for e in B[n]) for n in Ns], color="#257DE0", marker="o", mfc="white", ms=3.5, lw=1, ls="--")
for ax in axs.flat: ax.set_xticks([3, 6, 9, 12, 15, 18]); ax.grid(color="#E3E5E8", lw=0.5)
for ax in axs[0]: ax.set_xlabel("로봇 수")
axs[0, 0].legend(fontsize=6.5, frameon=False, loc="lower left")
fig.tight_layout(h_pad=0.6, w_pad=0.8)
fig.savefig(os.path.join(OUT, "fig7_sweep.pdf"), bbox_inches="tight"); fig.savefig(os.path.join(OUT, "fig7_sweep.png"), bbox_inches="tight", dpi=130)
for r in rows: print(r)
