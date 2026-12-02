"""Regime map: team size x per-episode call budget C -> best structure under the pre-stated rule.
Rule (report section 2): structures whose success is not significantly lower than the best (paired exact
McNemar on maps both finished, p>=0.05) are tied; a tie goes to fewer sequential calls per round
(leader 1 < split N/3 < per-robot N). Success at budget C = episode succeeded within the round cap AND used <= C calls.
Usage: make_regime.py per_episode_sweep.csv OUTDIR"""
import csv, os, sys, collections
from math import comb
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Patch
from matplotlib import font_manager as fm
fm.fontManager.addfont("/usr/share/fonts/truetype/nanum/NanumGothic.ttf")
plt.rcParams.update({"font.family": "NanumGothic", "font.size": 8, "axes.unicode_minus": False, "pdf.fonttype": 42})
SRC, OUT = sys.argv[1], sys.argv[2]
NAME = {"CMAS": "팀장 구조", "GROUP": "3대씩 나누기", "OWN": "로봇별 작성"}
COL = {"CMAS": "#257DE0", "GROUP": "#F47230", "OWN": "#00B894"}
LIGHT = {"CMAS": "#B9D6F7", "GROUP": "#FBD0B5", "OWN": "#A9E9DA"}
INF = 10 ** 6
Cs = list(range(20, 205, 5)) + [INF]
ALL = collections.defaultdict(lambda: collections.defaultdict(dict))
for r in csv.DictReader(open(SRC)):
    ALL[r["setting"]][(int(r["robots"]), r["structure"])][int(r["map"])] = (r["success"] == "True", int(r["api_calls"]))


def mcn(b, c):
    n = b + c
    return 1.0 if n == 0 else min(1.0, 2 * sum(comb(n, i) for i in range(min(b, c) + 1)) / 2 ** n)


def regime(E):
    Ns = sorted({k[0] for k in E}); rows = []
    for N in Ns:
        ss = [s for s in NAME if (N, s) in E]
        ok = lambda s, m, C: E[(N, s)][m][0] and E[(N, s)][m][1] <= C
        npair = min([len(set(E[(N, a)]) & set(E[(N, b)])) for a in ss for b in ss if a < b] or [0])
        for C in Cs:
            if len(ss) < 2:
                rows.append((N, C, "none", 0, {})); continue
            n_ok = {s: sum(ok(s, m, C) for m in E[(N, s)]) for s in ss}
            rate = {s: n_ok[s] / len(E[(N, s)]) for s in ss}
            best = max(ss, key=lambda s: rate[s])

            def pv(a, b):
                mm = set(E[(N, a)]) & set(E[(N, b)])
                return mcn(sum(ok(a, m, C) and not ok(b, m, C) for m in mm), sum(ok(b, m, C) and not ok(a, m, C) for m in mm))
            if rate[best] == 0:
                lab = "low"
            else:
                cand = [s for s in ss if s == best or pv(best, s) >= 0.05]
                ch = [s for s in NAME if s in cand][0]
                mm = set(E[(N, best)]) & set(E[(N, ch)])
                gap = sum(ok(best, m, C) for m in mm) - sum(ok(ch, m, C) for m in mm)
                # hold: the tie-break would pick a structure that trails the best by 3+ paired maps,
                # a gap that 12 paired maps cannot resolve (McNemar needs 6+ one-sided discordant maps)
                import math as _m
                if ch != best and gap >= min(3, _m.ceil(0.25 * len(mm))): lab = "hold"
                elif n_ok[ch] / len(E[(N, ch)]) < 0.5: lab = "low"  # floor: picked structure succeeds in under half
                else: lab = ch + ("" if len(cand) == 1 else "~")
            rows.append((N, C, lab, npair, {s: f"{n_ok[s]}/{len(E[(N, s)])}" for s in ss}))
    return Ns, rows


SETS = [("16k", "(a) 생각 길이 제한 없음"), ("think8k", "(b) 생각 8k 제한")]
fig, axs = plt.subplots(1, 2, figsize=(7.0, 2.7), sharey=True)
for ax, (S, title) in zip(axs, SETS):
    Ns, rows = regime(ALL[S])
    with open(os.path.join(OUT, f"regime_{S}.csv"), "w") as f:
        w = csv.writer(f); w.writerow(["robots", "C", "label", "min_paired_maps", "successes_within_C"])
        for N, C, lab, n, d in rows: w.writerow([N, "inf" if C == INF else C, lab, n, " ".join(f"{k}={v}" for k, v in d.items())])
    for N, C, lab, n, d in rows:
        x, y = Ns.index(N), Cs.index(C)
        fc = {"none": "white", "fail": "#EEEEEE", "low": "#EEEEEE", "hold": "#BBBBBB"}.get(lab) or (LIGHT[lab[:-1]] if lab.endswith("~") else COL[lab])
        ax.add_patch(plt.Rectangle((x - 0.5, y - 0.5), 1, 1, facecolor=fc, edgecolor="white", lw=0.3,
                                   hatch="////" if 0 < n < 8 and lab not in ("none", "fail", "hold", "low") else None))
    ax.set_xlim(-0.5, len(Ns) - 0.5); ax.set_ylim(-0.5, len(Cs) - 0.5)
    ax.set_xticks(range(len(Ns))); ax.set_xticklabels([f"{N}대" for N in Ns])
    ax.set_xlabel("로봇 수"); ax.set_title(title, fontsize=8, loc="left")
yt = [i for i, C in enumerate(Cs) if C in (20, 50, 100, 150, 200) or C == INF]
axs[0].set_yticks(yt); axs[0].set_yticklabels(["무제한" if Cs[i] == INF else str(Cs[i]) for i in yt]); axs[0].set_ylabel("판당 호출 상한 C")
h = [Patch(color=COL[s], label=f"{NAME[s]}: 성공이 유의하게 높음") for s in NAME]
h += [Patch(color=LIGHT[s], label=f"{NAME[s]}: 성공 차이 없어 호출 적은 쪽") for s in NAME]
h += [Patch(color="#BBBBBB", label="판정 보류(지도 수 부족)"), Patch(color="#EEEEEE", label="추천 없음(최선도 절반 미만 성공)"), Patch(facecolor="white", edgecolor="#999", label="비교할 구조 없음"),
      Patch(facecolor="white", edgecolor="#999", hatch="////", label="짝 지도 8개 미만(예비)")]
fig.legend(handles=h, fontsize=6.3, frameon=False, loc="lower center", ncol=3, bbox_to_anchor=(0.5, -0.2))
fig.tight_layout(w_pad=0.8)
fig.savefig(os.path.join(OUT, "fig9_regime.pdf"), bbox_inches="tight")
print("ok")
