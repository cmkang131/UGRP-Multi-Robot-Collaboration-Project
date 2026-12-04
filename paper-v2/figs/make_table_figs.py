"""표를 그래프로: 본문 표 값(08:26 스냅샷 데이터와 대조 완료)을 그림으로 그린다."""
import csv, math, os, sys
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
OUT = sys.argv[1]
font_manager.fontManager.addfont("/usr/share/fonts/truetype/nanum/NanumGothic.ttf")
plt.rcParams.update({"font.family": "NanumGothic", "font.size": 7.5, "axes.labelsize": 7,
    "xtick.labelsize": 6.5, "ytick.labelsize": 6.5, "legend.fontsize": 6.5, "axes.unicode_minus": False,
    "axes.spines.top": False, "axes.spines.right": False, "pdf.fonttype": 42})
CL, CT, CO, CH, CG = "#257DE0", "#F47230", "#00B894", "#8E44AD", "#7F8C8D"
C32 = "#0B3D91"
def wil(k, n, z=1.959964):
    if n == 0: return (0, 0, 0)
    p = k/n; d = 1+z*z/n; c = (p+z*z/(2*n))/d; h = z*math.sqrt(p*(1-p)/n+z*z/(4*n*n))/d
    return p, min(p, max(0, c-h)), max(p, min(1, c+h))
rows = []
def save(fig, name):
    fig.savefig(os.path.join(OUT, name + ".pdf"), bbox_inches="tight"); plt.close(fig)

def bars(ax, groups, series, data):
    w = 0.8/len(series)
    for j, (s, col) in enumerate(series):
        for i, g in enumerate(groups):
            v = data.get((g, s))
            x = i - 0.4 + w*(j+0.5)
            if v is None:
                ax.text(x, 0.02, "–", ha="center", fontsize=6, color="#999"); continue
            k, n = v; p, lo, hi = wil(k, n)
            ax.bar(x, p, w*0.9, color=col, zorder=2)
            ax.errorbar(x, p, yerr=[[p-lo], [hi-p]], color="#333", lw=0.6, capsize=1.2, zorder=3)
            ax.text(x, hi+0.03, f"{k}/{n}", ha="center", fontsize=5.2, rotation=90 if len(series) > 3 else 0)
            rows.append([ax.get_title() or "", g, s, k, n, f"{p:.4f}", f"{lo:.4f}", f"{hi:.4f}"])
    ax.set_xticks(range(len(groups))); ax.set_xticklabels(groups)
    ax.set_ylim(0, 1.32); ax.set_yticks([0, .25, .5, .75, 1]); ax.set_ylabel("성공률")
    ax.grid(axis="y", color="#E3E5E8", lw=0.5, zorder=0)

# 1. Super 12대 지도 묶음별
fig, ax = plt.subplots(figsize=(5.6, 2.3))
G = ["0–11\n(짝 비교)", "12–29", "0–29 누적", "30–41\n(확인용 새 지도)"]
S = [("팀장 16k", CL), ("팀장 32k", C32), ("3대씩 나누기", CT), ("로봇별 작성", CO)]
D = {(G[0], "팀장 16k"): (3, 12), (G[0], "3대씩 나누기"): (12, 12), (G[0], "로봇별 작성"): (12, 12),
     (G[1], "팀장 16k"): (5, 18), (G[1], "팀장 32k"): (18, 18), (G[1], "3대씩 나누기"): (17, 18),
     (G[2], "팀장 16k"): (8, 30), (G[2], "3대씩 나누기"): (29, 30),
     (G[3], "팀장 16k"): (3, 12), (G[3], "팀장 32k"): (12, 12), (G[3], "3대씩 나누기"): (12, 12)}
bars(ax, G, S, D)
ax.legend(handles=[plt.Rectangle((0, 0), 1, 1, color=c) for _, c in S], labels=[s for s, _ in S],
          ncol=4, loc="upper center", bbox_to_anchor=(0.5, 1.2), frameon=False)
save(fig, "fig_supermaps")

# 2. 모델별 잘림 vs 성공 (12대 팀장 16k)
fig, ax = plt.subplots(figsize=(3.4, 2.4))
M = [("Ultra (550B-A55B)", .97, 1, 12, 116, (-8, -16)), ("Super (120B-A12B)", .84, 3, 12, 427, (-8, 14)),
     ("Gemma 4 26B-A4B", .05, 8, 12, 484, (8, -14)), ("Gemma 4 31B", .00, 10, 12, 145, (8, 6))]
for name, t, k, n, att, off in M:
    p, lo, hi = wil(k, n)
    ax.errorbar(t*100, p, yerr=[[p-lo], [hi-p]], fmt="o", color=CL, ms=4, lw=0.7, capsize=1.5)
    ax.annotate(f"{name}\n잘림 {t*100:.0f}%, 성공 {k}/{n}", (t*100, p), xytext=off,
                textcoords="offset points", ha="left" if t < .5 else "right", fontsize=5.6)
    rows.append(["잘림-성공", name, f"{t:.2f}", k, n, f"{p:.4f}", att, ""])
ax.set_xlim(-8, 108); ax.set_ylim(-0.15, 1.1); ax.set_xlabel("팀장 호출의 잘림 비율 (%)"); ax.set_ylabel("12대 판 성공률")
ax.grid(color="#E3E5E8", lw=0.5, zorder=0)
save(fig, "fig_trunc_model")

# 3. 해결책 비용 (팀장 32k 대비 짝 비교)
C = [("팀장 8k", 0, 12, None, None, None, CL), ("팀장 16k", 3, 12, -1, 4, 35, CL), ("팀장 24k", 12, 12, -1, 1, 16, CL),
     ("팀장 32k (기준)", 12, 12, 0, 0, 0, C32), ("생각 예산 8k", 12, 12, 3, 8, -3, CH), ("한 걸음 계획 (H=1)", 12, 12, -2, 14, 52, CG),
     ("3대씩 나누기", 12, 12, 7.5, 55.5, 557, CT), ("로봇별 작성", 12, 12, 1.5, 112.5, 757, CO),
     ("종료 규칙 3→30라운드*", 4, 7, -0.5, 36.5, 557, "#B0B0B0")]
fig, axs = plt.subplots(1, 4, figsize=(6.4, 2.6), sharey=True, gridspec_kw={"width_ratios": [1.1, 1, 1, 1]})
y = list(range(len(C)))[::-1]
for (name, k, n, ds, dc, dt, col), yy in zip(C, y):
    p, lo, hi = wil(k, n)
    axs[0].barh(yy, p, color=col, height=.65); axs[0].text(min(p, 1)+0.03, yy, f"{k}/{n}", va="center", fontsize=5.6)
    for ax, v, fmt in ((axs[1], ds, "{:+g}"), (axs[2], dc, "{:+g}"), (axs[3], dt, "{:+g}k")):
        if v is None: ax.text(0, yy, "성공 없음", va="center", fontsize=5.4, color="#888"); continue
        ax.barh(yy, v, color=col, height=.65)
        ax.text(v + (0.02 if v >= 0 else -0.02)*ax.get_xlim()[1] if False else v, yy, " "+fmt.format(v)+" " , va="center",
                ha="left" if v >= 0 else "right", fontsize=5.4)
    rows.append(["비용", name, k, n, ds, dc, dt, ""])
axs[0].set_yticks(y); axs[0].set_yticklabels([c[0] for c in C]); axs[0].set_xlim(0, 1.35); axs[0].set_xlabel("성공률")
axs[1].set_xlim(-4.5, 11); axs[1].set_xlabel("Δ 걸음 수")
axs[2].set_xlim(-25, 150); axs[2].set_xlabel("Δ 호출 수")
axs[3].set_xlim(-150, 1000); axs[3].set_xlabel("Δ 출력 토큰 (천)")
for ax in axs[1:]: ax.axvline(0, color="#555", lw=0.6)
for ax in axs: ax.grid(axis="x", color="#E3E5E8", lw=0.5, zorder=0)
fig.tight_layout(w_pad=0.6)
save(fig, "fig_costs_paired")

# 4. 3대 판 판당 호출 수 범위
fig, ax = plt.subplots(figsize=(3.6, 1.3))
R = [("팀장 구조", 4, 10, CL), ("로봇별 작성", 15, 50, CO), ("대화형", 30, 122, CG)]
for i, (s, a, b, col) in enumerate(R[::-1]):
    ax.plot([a, b], [i, i], color=col, lw=5, solid_capstyle="butt"); ax.text(b*1.08, i, f"{a}–{b}", va="center", fontsize=6)
    rows.append(["3대 호출", s, a, b, "", "", "", ""])
ax.set_yticks(range(3)); ax.set_yticklabels([r[0] for r in R[::-1]]); ax.set_xscale("log")
ax.set_xlim(3, 250); ax.set_xticks([3, 5, 10, 20, 50, 100, 200]); ax.set_xticklabels(["3", "5", "10", "20", "50", "100", "200"])
ax.set_xlabel("판당 호출 수 (로그 축)"); ax.set_ylim(-0.6, 2.6); ax.grid(axis="x", color="#E3E5E8", lw=0.5)
save(fig, "fig_three")

# 5. 부록급: Chen 설정 재현, 주변만 보는 나누기, 방침형 지휘
fig, axs = plt.subplots(1, 3, figsize=(6.4, 2.3), gridspec_kw={"width_ratios": [1.6, 1.4, 1.1]})
G = ["4대", "8대"]; S = [("팀장 구조", CL), ("팀장+확인", CH), ("팀장+대화", "#C39BD3"), ("대화형", CG)]
D = {("4대", "팀장 구조"): (10, 10), ("4대", "팀장+확인"): (3, 9), ("4대", "팀장+대화"): (4, 5), ("4대", "대화형"): (1, 4),
     ("8대", "팀장 구조"): (8, 8), ("8대", "팀장+확인"): (0, 7), ("8대", "팀장+대화"): (0, 6), ("8대", "대화형"): (0, 2)}
axs[0].set_title("(a) Chen 설정 재현 (Super, H=1, 8k)", fontsize=6.8); bars(axs[0], G, S, D)
axs[0].legend(handles=[plt.Rectangle((0, 0), 1, 1, color=c) for _, c in S], labels=[s for s, _ in S], ncol=4, frameon=False, loc="upper center", bbox_to_anchor=(0.5, -0.16), fontsize=5.6)
axs[1].set_title("(b) 주변만 보는 3대씩 나누기", fontsize=6.8)
bars(axs[1], ["Super", "Gemma 26B", "Bolt"], [("자기 블록만", "#F9B98F"), ("넘김 상대까지", CT)],
     {("Super", "자기 블록만"): (0, 4), ("Super", "넘김 상대까지"): (3, 6), ("Gemma 26B", "자기 블록만"): (0, 2), ("Gemma 26B", "넘김 상대까지"): (1, 2),
      ("Bolt", "자기 블록만"): (0, 7), ("Bolt", "넘김 상대까지"): (1, 11)})
axs[1].legend(handles=[plt.Rectangle((0, 0), 1, 1, color=c) for c in ("#F9B98F", CT)], labels=["자기 블록만", "넘김 상대까지"], ncol=2, frameon=False, loc="upper center", bbox_to_anchor=(0.5, -0.16), fontsize=5.6)
axs[2].set_title("(c) 방침형 지휘 (Super 12대)", fontsize=6.8)
bars(axs[2], ["그대로", "256\n상한", "보내지\n않음"], [("방침형 지휘", CL)], {("그대로", "방침형 지휘"): (6, 6), ("256\n상한", "방침형 지휘"): (6, 6), ("보내지\n않음", "방침형 지휘"): (6, 6)})
for ax in axs[1:]: ax.set_ylabel("")
fig.tight_layout(w_pad=0.8)
save(fig, "fig_appendix")

# 6. 어려운 설정: 로봇당 상자 2개(12대), 15·18대
fig, axs = plt.subplots(1, 2, figsize=(6.4, 2.4), gridspec_kw={"width_ratios": [1, 1]})
S6 = [("팀장 16k", CL), ("팀장 32k", C32), ("3대씩 나누기", CT), ("로봇별 작성", CO)]
axs[0].set_title("(a) 12대, 로봇당 상자 2개 (상자 24개)", fontsize=6.8)
bars(axs[0], ["Super", "Bolt E4B"], S6, {("Super", "팀장 16k"): (1, 12), ("Super", "팀장 32k"): (12, 12), ("Super", "3대씩 나누기"): (3, 3), ("Super", "로봇별 작성"): (5, 5),
     ("Bolt E4B", "팀장 16k"): (0, 12), ("Bolt E4B", "3대씩 나누기"): (5, 6), ("Bolt E4B", "로봇별 작성"): (4, 4)})
axs[1].set_title("(b) Super 15대와 18대 (로봇당 상자 1개)", fontsize=6.8)
bars(axs[1], ["15대", "18대"], S6[:3], {("15대", "팀장 16k"): (1, 6), ("15대", "팀장 32k"): (11, 11), ("15대", "3대씩 나누기"): (5, 5),
     ("18대", "팀장 16k"): (1, 5), ("18대", "팀장 32k"): (8, 8), ("18대", "3대씩 나누기"): (3, 3)})
axs[1].set_ylabel("")
fig.legend(handles=[plt.Rectangle((0, 0), 1, 1, color=c) for _, c in S6], labels=[s for s, _ in S6], ncol=4, loc="lower center", bbox_to_anchor=(0.5, -0.04), frameon=False)
fig.tight_layout(rect=(0, 0.06, 1, 1), w_pad=1)
save(fig, "fig_hard")

with open(os.path.join(OUT, "table_figs.csv"), "w", newline="") as f:
    w = csv.writer(f); w.writerow(["panel", "group", "series", "k_or_a", "n_or_b", "rate_or_d1", "lo_or_d2", "hi_or_d3"]); w.writerows(rows)
print("ok")
