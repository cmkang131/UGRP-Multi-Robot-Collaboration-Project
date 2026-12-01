"""3D 시범 6판(2026-12-01, 6차, Super 생각 켬) 결과. 값은 3D 서버 스레드 보고(SUMMARY.txt)에서 옮김."""
import math, os, sys
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
OUT = sys.argv[1]
font_manager.fontManager.addfont("/usr/share/fonts/truetype/nanum/NanumGothic.ttf")
plt.rcParams.update({"font.family": "NanumGothic", "font.size": 7.5, "axes.labelsize": 7, "xtick.labelsize": 6.3,
    "ytick.labelsize": 6.5, "axes.unicode_minus": False, "axes.spines.top": False, "axes.spines.right": False, "pdf.fonttype": 42})
CL, CO, CI = "#257DE0", "#00B894", "#8E44AD"
runs = [("팀장 1", CL, 3, "완료", 1, 2345), ("팀장 2", CL, 1, "시간 한도", 1, 4320), ("로봇별 1", CO, 1, "시간 한도", 3, 5113),
        ("로봇별 2", CO, 3, "완료", 12, 21110), ("방침형 1", CI, 3, "완료", 16, 26109), ("방침형 2", CI, 1, "막힘", 16, 26571)]
def wil(k, n, z=1.959964):
    p = k/n; d = 1+z*z/n; c = (p+z*z/(2*n))/d; h = z*math.sqrt(p*(1-p)/n+z*z/(4*n*n))/d
    return p, min(p, c-h), max(p, c+h)
fig, axs = plt.subplots(1, 3, figsize=(6.4, 2.3), gridspec_kw={"width_ratios": [1.3, 1.3, 1]})
x = range(6)
ax = axs[0]
for i, (n, c, d, st, calls, tok) in enumerate(runs):
    ax.bar(i, d, 0.6, color=c, alpha=1 if st == "완료" else 0.45); ax.text(i, d+0.08, st, ha="center", fontsize=5.2)
ax.set_xticks(list(x)); ax.set_xticklabels([r[0] for r in runs], rotation=30); ax.set_ylim(0, 3.6); ax.set_yticks([0, 1, 2, 3])
ax.set_ylabel("배달한 상자 (3개 중)"); ax.set_title("(a) 판별 결과", fontsize=6.6)
ax = axs[1]
for i, r in enumerate(runs):
    ax.bar(i, r[5]/1000, 0.6, color=r[1], alpha=1 if r[3] == "완료" else 0.45); ax.text(i, r[5]/1000+0.5, f"{r[4]}회", ha="center", fontsize=5.2)
ax.set_xticks(list(x)); ax.set_xticklabels([r[0] for r in runs], rotation=30); ax.set_ylabel("출력 토큰 (천)"); ax.set_ylim(0, 31)
ax.set_title("(b) 판당 토큰 (막대 위는 LLM 호출 수)", fontsize=6.6)
ax = axs[2]
G = [("로봇1", 24, 26), ("로봇2", 33, 47), ("로봇3", 31, 99)]
for i, (n, k, m) in enumerate(G):
    p, lo, hi = wil(k, m); ax.bar(i, p, 0.6, color="#7F8C8D"); ax.errorbar(i, p, yerr=[[p-lo], [hi-p]], color="#333", lw=0.6, capsize=1.2)
    ax.text(i, hi+0.03, f"{k}/{m}", ha="center", fontsize=5.4)
ax.set_xticks(range(3)); ax.set_xticklabels([g[0] for g in G]); ax.set_ylim(0, 1.15); ax.set_ylabel("집기 성공률")
ax.set_title("(c) 로봇별 집기 (모든 판)", fontsize=6.6)
for a in axs: a.grid(axis="y", color="#E3E5E8", lw=0.5, zorder=0)
fig.tight_layout(w_pad=0.8); fig.savefig(os.path.join(OUT, "fig_demo3d.pdf"), bbox_inches="tight")
print("ok")
