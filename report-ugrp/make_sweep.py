"""Team-size sweep curves: N vs success / tokens per success / calls per episode.
Usage: python3 -I make_sweep.py RESULTS.csv OUTDIR"""
import csv, math, os, sys, collections
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager as fm
fm.fontManager.addfont("/usr/share/fonts/truetype/nanum/NanumGothic.ttf")
plt.rcParams.update({"font.family": "NanumGothic", "font.size": 8, "axes.unicode_minus": False, "pdf.fonttype": 42,
                     "axes.spines.top": False, "axes.spines.right": False})
SRC, OUT = sys.argv[1], sys.argv[2]
EP = sys.argv[3] if len(sys.argv) > 3 else None  # per_episode_sweep CSV (active_seconds)
import statistics
TIME = collections.defaultdict(list)
if EP:
    for r in csv.DictReader(open(EP)):
        b = "8192" if r["setting"] == "think8k" else "default"
        if r["active_seconds"] and r["success"] == "True": TIME[(b, r["structure"], int(r["robots"]))].append(float(r["active_seconds"]) / 60)
SC = {"CMAS": ("팀장 구조", "#257DE0", "o"), "GROUP": ("3대씩 나누기", "#F47230", "s"), "OWN": ("로봇별 작성", "#00B894", "^")}
EXCL = ("ctn", "rfu", "rlstall", "rep2", "rdg", "rcf", "rd1m", "h12", "rlo", "rlh", "rp32", "rt3", "rnb", "intent")
def in012(rng):
    try: a, b = map(int, rng.split("-")); return 0 <= a and b <= 11
    except Exception: return False
agg = collections.defaultdict(lambda: [0, 0, 0.0, []])  # finished, succ, tokens, calls
for r in csv.DictReader(open(SRC)):
    if r["model_label"] != "Super" or r["map_set"] != "scaled:1" or r["framework_code"] not in SC: continue
    if not r["observation"].startswith("full") or r["horizon"] != "5" or r["max_output_tokens"] != "16384": continue
    if r["injected_failure"] != "no" or r["folder"].startswith(EXCL) or not in012(r["env_seed_range_planned"]): continue
    if r["reasoning_budget"] not in ("default", "8192") or not r["finished_runs"] or int(r["finished_runs"]) == 0: continue
    k = (r["reasoning_budget"], r["framework_code"], int(r["robots"]))
    a = agg[k]; a[0] += int(r["finished_runs"]); a[1] += int(r["successes"]); a[2] += float(r["total_output_tokens"] or 0)
    if r["median_calls_per_finished_episode"]: a[3].append((float(r["median_calls_per_finished_episode"]), int(r["finished_runs"])))
def wil(k, n, z=1.959964):
    p = k / n; d = 1 + z * z / n; c = (p + z * z / (2 * n)) / d; h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return p, max(0, c - h), min(1, c + h)
rows = []
for (b, s, N), (n, k, t, cl) in sorted(agg.items()):
    calls = sum(c * w for c, w in cl) / sum(w for _, w in cl) if cl else float("nan")
    rows.append((b, s, N, n, k, t / k / 1000 if k else float("nan"), calls))
with open(os.path.join(OUT, "sweep_table.csv"), "w") as f:
    w = csv.writer(f); w.writerow(["reasoning_budget", "structure", "robots", "finished", "successes", "ktokens_per_success", "calls_per_episode"]); w.writerows(rows)
fig, axs = plt.subplots(2, 3, figsize=(7.0, 4.2), sharex=True)
for i, (b, lab) in enumerate([("8192", "생각 8k 제한"), ("default", "생각 제한 없음")]):
    for s, (name, c, m) in SC.items():
        pts = [r for r in rows if r[0] == b and r[1] == s]
        if not pts: continue
        off = {"CMAS": -0.3, "GROUP": 0.0, "OWN": 0.3}[s]
        Ns = [r[2] + off for r in pts]
        ps = [wil(r[4], r[3]) for r in pts]
        axs[i, 0].errorbar(Ns, [p[0] for p in ps], yerr=[[max(0, p[0] - p[1]) for p in ps], [max(0, p[2] - p[0]) for p in ps]], color=c, marker=m, ms=3.5, lw=1, capsize=1.5, label=name)
        axs[i, 1].plot(Ns, [r[5] for r in pts], color=c, marker=m, ms=3.5, lw=1)
        if EP:
            tp = [(r[2] + off, statistics.median(TIME[(b, s, r[2])])) for r in pts if TIME.get((b, s, r[2]))]
            if tp: axs[i, 2].plot([a for a, _ in tp], [v for _, v in tp], color=c, marker=m, ms=3.5, lw=1)
        else:
            axs[i, 2].plot(Ns, [r[6] for r in pts], color=c, marker=m, ms=3.5, lw=1)
    axs[i, 0].set_ylabel("성공률"); axs[i, 0].set_ylim(-0.03, 1.05); axs[i, 0].set_title(f"({'ab'[i]}) {lab}", loc="left", fontsize=8)
    axs[i, 1].set_ylabel("성공 판당 출력 토큰(천)"); axs[i, 2].set_ylabel("성공 판의 처리 시간 중앙값(분)" if EP else "판당 호출 수")
for ax in axs.flat:
    ax.set_xticks([3, 6, 9, 12, 15, 18]); ax.grid(color="#E3E5E8", lw=0.5)
for ax in axs[1]: ax.set_xlabel("로봇 수")
axs[0, 0].legend(fontsize=6.5, frameon=False, loc="lower left")
fig.tight_layout(h_pad=0.6, w_pad=0.8)
fig.savefig(os.path.join(OUT, "fig7_sweep.pdf"), bbox_inches="tight")
for r in rows: print(r)
