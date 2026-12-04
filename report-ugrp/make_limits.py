"""Limits map: for each realistic limit (calls/episode, output tokens/episode, decision time/round) x team size,
which structure holds up, under the pre-stated rule of report section 2 (same as make_regime.py).
Success under a limit = episode finished within the round cap AND stayed within the limit.
Decision time of a round = generation time of that round's calls (successful calls only, no rate-limit waits).
Usage: make_limits.py per_episode_sweep.csv decision_time.csv OUTDIR"""
import csv, os, sys, math, collections
from math import comb
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Patch
from matplotlib import font_manager as fm
fm.fontManager.addfont("/usr/share/fonts/truetype/nanum/NanumGothic.ttf")
plt.rcParams.update({"font.family": "NanumGothic", "font.size": 8, "axes.unicode_minus": False, "pdf.fonttype": 42})
SRC, DT, OUT = sys.argv[1:4]
NAME = {"CMAS": "팀장 구조", "GROUP": "3대씩 나누기", "OWN": "로봇별 작성"}
SHORT = {"CMAS": "팀장", "GROUP": "나누기", "OWN": "로봇별"}
COL = {"CMAS": "#257DE0", "GROUP": "#F47230", "OWN": "#00B894"}
LIGHT = {"CMAS": "#B9D6F7", "GROUP": "#FBD0B5", "OWN": "#A9E9DA"}
dt = {(r["folder"], r["map"]): float(r["max_round_seconds"] or 0) for r in csv.DictReader(open(DT))}
E = collections.defaultdict(lambda: collections.defaultdict(dict))
for r in csv.DictReader(open(SRC)):
    E[r["setting"]][(int(r["robots"]), r["structure"])][int(r["map"])] = dict(
        ok=r["success"] == "True", calls=int(r["api_calls"]), tok=int(r["output_tokens"]), dec=dt[(r["folder"], r["map"])])
LIMITS = [("제한 없음", None, None),
          ("판당 호출 150", "calls", 150), ("판당 호출 100", "calls", 100), ("판당 호출 50", "calls", 50),
          ("판당 출력 400k", "tok", 400_000), ("판당 출력 200k", "tok", 200_000), ("판당 출력 100k", "tok", 100_000),
          ("한 라운드 10분", "dec", 600), ("한 라운드 5분", "dec", 300)]


def mcn(b, c):
    n = b + c
    return 1.0 if n == 0 else min(1.0, 2 * sum(comb(n, i) for i in range(min(b, c) + 1)) / 2 ** n)


def decide(D, N, key, lim):
    ss = [s for s in NAME if (N, s) in D]
    ok = lambda s, m: D[(N, s)][m]["ok"] and (key is None or D[(N, s)][m][key] <= lim)
    n_ok = {s: sum(ok(s, m) for m in D[(N, s)]) for s in ss}
    tot = {s: len(D[(N, s)]) for s in ss}
    cnt = {s: f"{n_ok[s]}/{tot[s]}" for s in ss}
    if len(ss) < 2: return "none", cnt, 0
    rate = {s: n_ok[s] / tot[s] for s in ss}
    best = max(ss, key=lambda s: rate[s])
    pair = lambda a, b: set(D[(N, a)]) & set(D[(N, b)])
    pv = lambda a, b: mcn(sum(ok(a, m) and not ok(b, m) for m in pair(a, b)), sum(ok(b, m) and not ok(a, m) for m in pair(a, b)))
    if rate[best] == 0: return "low", cnt, 0
    cand = [s for s in ss if s == best or pv(best, s) >= 0.05]
    ch = [s for s in NAME if s in cand][0]
    mm = pair(best, ch)
    gap = sum(ok(best, m) for m in mm) - sum(ok(ch, m) for m in mm)
    npair = min(len(pair(ch, s)) for s in ss if s != ch)
    if ch != best and gap >= min(3, math.ceil(0.25 * len(mm))): return "hold", cnt, npair
    if rate[ch] < 0.5: return "low", cnt, npair
    return ch + ("" if len(cand) == 1 else "~"), cnt, npair


SETS = [("16k", "(a) 멈춘 라운드 3번 연속이면 판 종료"), ("st30", "(b) 멈춘 라운드 30번까지 기다림")]
Ns = [3, 6, 9, 12, 15, 18]
fig, axs = plt.subplots(1, 2, figsize=(7.0, 3.3), sharey=True)
rows_out = []
for ax, (S, title) in zip(axs, SETS):
    for y, (lname, key, lim) in enumerate(LIMITS):
        for x, N in enumerate(Ns):
            lab, cnt, npair = decide(E[S], N, key, lim)
            rows_out.append([S, lname, N, lab, npair, " ".join(f"{k}={v}" for k, v in cnt.items())])
            fc = {"none": "white", "low": "#EEEEEE", "hold": "#BBBBBB"}.get(lab) or (LIGHT[lab[:-1]] if lab.endswith("~") else COL[lab])
            ax.add_patch(plt.Rectangle((x - 0.5, y - 0.5), 1, 1, facecolor=fc, edgecolor="white", lw=1.2,
                                       hatch="////" if 0 < npair < 8 and lab not in ("none", "hold", "low") else None))
            if lab not in ("none",):
                s = lab.rstrip("~") if lab not in ("hold", "low") else None
                txt = cnt[s] if s else ""
                if txt and key is None and N == 15 and s != "CMAS": txt += "†"
                hat = 0 < npair < 8
                ax.text(x, y, txt, ha="center", va="center", fontsize=6,
                        color="white" if (s and not lab.endswith("~") and not hat) else "#333",
                        bbox=dict(boxstyle="round,pad=0.15", fc="white", ec="none", alpha=0.85) if hat and txt else None)
    for yy in (0.5, 3.5, 6.5): ax.axhline(yy, color="#555", lw=0.6)
    ax.set_xlim(-0.5, len(Ns) - 0.5); ax.set_ylim(len(LIMITS) - 0.5, -0.5)
    ax.set_xticks(range(len(Ns))); ax.set_xticklabels([f"{N}대" + ("*" if S == "st30" and N in (6, 9) else "") for N in Ns])
    ax.tick_params(length=0); [sp.set_visible(False) for sp in ax.spines.values()]
    ax.set_xlabel("로봇 수"); ax.set_title(title, fontsize=8, loc="left")
axs[0].set_yticks(range(len(LIMITS))); axs[0].set_yticklabels([l[0] for l in LIMITS])
h = [Patch(color=COL[s], label=f"{NAME[s]}: 유의하게 높음") for s in ("CMAS", "GROUP")]
h += [Patch(color=LIGHT[s], label=f"{NAME[s]}: 차이 없어 호출 적은 쪽") for s in ("CMAS", "GROUP")]
h += [Patch(color="#BBBBBB", label="판정 보류(지도 수 부족)"), Patch(color="#EEEEEE", label="추천 없음(절반 미만 성공)")]
if any(0 < r[4] < 8 and r[3] not in ("none", "hold", "low") for r in rows_out):
    h.append(Patch(facecolor="white", edgecolor="#999", hatch="////", label="짝 지도 8개 미만(예비)"))
fig.legend(handles=h, fontsize=7, frameon=False, loc="lower center", ncol=3, bbox_to_anchor=(0.5, -0.2))
fig.tight_layout(w_pad=0.8)
fig.savefig(os.path.join(OUT, "fig10_limits.pdf"), bbox_inches="tight")
fig.savefig(os.path.join(OUT, "fig10_limits.png"), bbox_inches="tight", dpi=150)
with open(os.path.join(OUT, "limits_map.csv"), "w") as f:
    w = csv.writer(f); w.writerow(["setting", "limit", "robots", "label", "min_paired_maps", "successes_within_limit"]); w.writerows(rows_out)
print("ok")
