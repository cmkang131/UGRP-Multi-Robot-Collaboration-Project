import csv, math, os, sys
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager as fm

FIG = sys.argv[1]
fm.fontManager.addfont("/usr/share/fonts/truetype/nanum/NanumGothic.ttf")
plt.rcParams.update({"font.family": "NanumGothic", "font.size": 8, "axes.unicode_minus": False, "pdf.fonttype": 42,
                     "axes.spines.top": False, "axes.spines.right": False})
CL, CT, CO = "#257DE0", "#F47230", "#00B894"
SC = {"팀장 구조": CL, "3대씩 나누기": CT, "로봇별 작성": CO}


def wil(k, n, z=1.959964):
    p = k / n; d = 1 + z * z / n; c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return p, max(0, min(p, c - h)), min(1, max(p, c + h))


def bar(ax, x, k, n, color, w):
    p, lo, hi = wil(k, n)
    ax.bar(x, p, w, color=color, zorder=2)
    ax.errorbar(x, p, yerr=[[p - lo], [hi - p]], color="#333", lw=0.6, capsize=1.2, zorder=3)
    ax.text(x, hi + 0.03, f"{k}/{n}", ha="center", fontsize=6, rotation=90, va="bottom")


# ---------- Fig: scale (grouped bars) ----------
rows = list(csv.DictReader(open(os.path.join(FIG, "fig_scale.csv"))))
models = ["Super (120B-A12B)", "Ultra (550B-A55B)", "Gemma 4 31B", "Gemma 4 26B-A4B", "Bolt E4B"]
short = {"Super (120B-A12B)": "Super", "Ultra (550B-A55B)": "Ultra", "Gemma 4 31B": "Gemma 4 31B",
         "Gemma 4 26B-A4B": "Gemma 4 26B-A4B", "Bolt E4B": "Bolt E4B"}
extra = {  # Nano, Lightning (all_results 12/02 00:50, map set scaled:1, maps 0-11)
    "Nano": {("팀장 구조", 3): (9, 12), ("로봇별 작성", 3): (5, 12), ("팀장 구조", 12): (0, 12),
             ("3대씩 나누기", 12): (0, 12), ("로봇별 작성", 12): (0, 9)},
    "Lightning": {("팀장 구조", 3): (2, 12), ("로봇별 작성", 3): (3, 12), ("팀장 구조", 12): (0, 12),
                  ("3대씩 나누기", 12): (0, 12), ("로봇별 작성", 12): (3, 7)},
}
data = {}
for r in rows:
    data.setdefault(short[r["model"]], {})[(r["structure"], int(r["robots"]))] = (int(r["successes"]), int(r["episodes_used"]))
data.update(extra)
add = {"Bolt E4B": {("3대씩 나누기", 6): (10, 12), ("로봇별 작성", 6): (12, 12)},
       "Gemma 4 26B-A4B": {("3대씩 나누기", 6): (12, 12), ("로봇별 작성", 6): (12, 12)},
       "Nano": {("팀장 구조", 6): (0, 12), ("3대씩 나누기", 6): (0, 12), ("로봇별 작성", 6): (1, 12),
                ("팀장 구조", 9): (0, 12), ("3대씩 나누기", 9): (0, 12), ("로봇별 작성", 9): (0, 11)}}
for m, d in add.items():
    data[m].update(d)
order = ["Super", "Ultra", "Gemma 4 31B", "Gemma 4 26B-A4B", "Bolt E4B", "Nano", "Lightning"]
fig, axs = plt.subplots(2, 4, figsize=(7.0, 3.9), sharey=True)
Ns = [3, 6, 9, 12]
w = 0.26
for ax, m in zip(axs.flat, order):
    for i, N in enumerate(Ns):
        for j, s in enumerate(SC):
            v = data[m].get((s, N))
            if v:
                bar(ax, i + (j - 1) * w, v[0], v[1], SC[s], w)
    ax.set_xticks(range(4)); ax.set_xticklabels([f"{N}대" for N in Ns])
    ax.set_ylim(0, 1.45); ax.set_yticks([0, 0.5, 1]); ax.set_title(m, fontsize=8)
    ax.grid(axis="y", color="#E3E5E8", lw=0.5, zorder=0)
axs[0, 0].set_ylabel("성공률"); axs[1, 0].set_ylabel("성공률")
ax = axs[1, 3]; ax.axis("off")
for s, c in SC.items():
    ax.bar(0, 0, color=c, label=s)
ax.legend(loc="center", frameon=False, fontsize=8)
fig.tight_layout(h_pad=0.6, w_pad=0.4)
fig.savefig(os.path.join(FIG, "fig6_scale.pdf"), bbox_inches="tight"); plt.close(fig)

# ---------- Fig: truncation (grouped) ----------
tr = list(csv.DictReader(open(os.path.join(FIG, "fig_trunc.csv"))))
fig, axs = plt.subplots(1, 2, figsize=(6.4, 2.2))
for i, N in enumerate(Ns):
    for j, s in enumerate(SC):
        rr = [r for r in tr if r["structure"] == s and int(r["robots"]) == N]
        if not rr: continue
        r = rr[0]; k, n = int(r["truncated_attempts"]), int(r["attempts"])
        p, lo, hi = wil(k, n); x = i + (j - 1) * w
        axs[0].bar(x, p, w, color=SC[s], zorder=2)
        axs[0].errorbar(x, p, yerr=[[p - lo], [hi - p]], color="#333", lw=0.6, capsize=1.2, zorder=3)
        axs[0].text(x, hi + 0.02, f"{round(100*p)}%", ha="center", fontsize=5.5)
        axs[1].bar(x, float(r["median_output_tokens"]) / 1000, w, color=SC[s], zorder=2)
axs[1].axhline(16.384, color="#C0392B", lw=0.8, ls="--"); axs[1].text(3.45, 16.8, "한도 16k", fontsize=6, ha="right", color="#C0392B")
for ax in axs:
    ax.set_xticks(range(4)); ax.set_xticklabels([f"{N}대" for N in Ns]); ax.grid(axis="y", color="#E3E5E8", lw=0.5, zorder=0)
axs[0].set_ylim(0, 1.05); axs[0].set_ylabel("잘린 호출 비율"); axs[0].set_title("(a) 한도에 걸려 잘린 호출", fontsize=8)
axs[1].set_ylim(0, 19); axs[1].set_ylabel("호출당 출력 토큰 중앙값 (천)"); axs[1].set_title("(b) 호출당 출력 길이", fontsize=8)
for s, c in SC.items():
    axs[0].bar(0, 0, color=c, label=s)
axs[0].legend(fontsize=6, frameon=False, loc="upper left")
fig.tight_layout(w_pad=1.0)
fig.savefig(os.path.join(FIG, "fig6_trunc.pdf"), bbox_inches="tight"); plt.close(fig)

# ---------- Fig: Super 12, same 16k setting, all variants ----------
# (label, color, succ, n, tokens per success in k)
V = [("팀장\n16k", CL, 3, 12, 818), ("팀장\n16k 반복", CL, 1, 12, 2532),
     ("팀장 16k\n생각 8k", CL, 12, 12, 149), ("팀장 16k\n한 걸음", CL, 12, 12, 196),
     ("팀장\n24k", "#7FB3EE", 12, 12, 180),
     ("팀장\n32k", "#0B4F9C", 12, 12, 151),
     ("나누기\n16k", CT, 12, 12, 736), ("로봇별\n16k", CO, 12, 12, 950), ("방침형\n16k", "#8E44AD", 12, 12, 604)]
# map-bootstrap 95% CI of tokens per success (per_episode_super12-20261202-0157.csv); None = no per-episode data
CI = {0: (358, 2780), 2: (116, 182), 3: (174, 220), 5: (121, 181), 6: (597, 875), 7: (834, 1076), 8: (498, 720)}
fig, axs = plt.subplots(1, 2, figsize=(7.0, 2.4), gridspec_kw={"width_ratios": [1, 1]})
for i, (lab, c, k, n, t) in enumerate(V):
    p, lo, hi = wil(k, n)
    axs[0].bar(i, p, 0.62, color=c, zorder=2)
    axs[0].errorbar(i, p, yerr=[[p - lo], [hi - p]], color="#333", lw=0.6, capsize=1.2, zorder=3)
    axs[0].text(i, hi + 0.02, f"{k}/{n}", ha="center", fontsize=6)
    axs[1].bar(i, t, 0.62, color=c, zorder=2)
    ci = CI.get(i)
    if ci: axs[1].errorbar(i, t, yerr=[[t - ci[0]], [ci[1] - t]], color="#333", lw=0.6, capsize=1.2, zorder=3)
    axs[1].text(i, min((ci[1] if ci else t), 2700) + 40, f"{t}k", ha="center", fontsize=6)
for ax in axs:
    ax.set_xticks(range(len(V))); ax.set_xticklabels([v[0].replace("\n"," ") for v in V], fontsize=7, rotation=35, ha="right")
    ax.grid(axis="y", color="#E3E5E8", lw=0.5, zorder=0)
axs[0].set_ylim(0, 1.1); axs[0].set_yticks([0, 0.5, 1]); axs[0].set_ylabel("성공률"); axs[0].set_title("(a) 성공 (지도 0–11)", fontsize=8)
axs[1].set_ylim(0, 2800); axs[1].set_ylabel("성공 판당 출력 토큰 (천)"); axs[1].set_title("(b) 비용", fontsize=8)
fig.tight_layout(w_pad=1.0)
fig.savefig(os.path.join(FIG, "fig6_super12.pdf"), bbox_inches="tight"); plt.close(fig)

# ---------- Fig: containment ----------
C = [("(a) 실제 실패, 지도 0–11", [("블록만 멈춤", CT, 12, 12), ("전원 정지", "#999", 6, 12)]),
     ("(b) 넣은 실패, 지도 0–5", [("블록만 멈춤", CT, 6, 6), ("전원 정지", "#999", 3, 6)])]
fig, axs = plt.subplots(1, 2, figsize=(4.2, 2.0), sharey=True)
for ax, (t, arms) in zip(axs, C):
    for i, (lab, c, k, n) in enumerate(arms):
        p, lo, hi = wil(k, n)
        ax.bar(i, p, 0.55, color=c, zorder=2)
        ax.errorbar(i, p, yerr=[[p - lo], [hi - p]], color="#333", lw=0.6, capsize=1.2, zorder=3)
        ax.text(i, hi + 0.02, f"{k}/{n}", ha="center", fontsize=6.5)
    ax.set_xticks([0, 1]); ax.set_xticklabels([a[0] for a in arms]); ax.set_title(t, fontsize=7.5)
    ax.set_ylim(0, 1.15); ax.set_yticks([0, 0.5, 1]); ax.grid(axis="y", color="#E3E5E8", lw=0.5, zorder=0)
fig.tight_layout(w_pad=0.6)
fig.savefig(os.path.join(FIG, "fig6_contain.pdf"), bbox_inches="tight"); plt.close(fig)
print("ok")
