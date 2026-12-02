"""Success at an equal per-episode call budget C (16k). Usage: make_budget.py call_budget.csv OUTDIR"""
import csv, os, sys
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager as fm
fm.fontManager.addfont("/usr/share/fonts/truetype/nanum/NanumGothic.ttf")
plt.rcParams.update({"font.family": "NanumGothic", "font.size": 8, "axes.unicode_minus": False, "pdf.fonttype": 42,
                     "axes.spines.top": False, "axes.spines.right": False})
SC = {"CMAS": ("팀장 구조", "#257DE0"), "GROUP": ("3대씩 나누기", "#F47230"), "OWN": ("로봇별 작성", "#00B894")}
rows = [r for r in csv.DictReader(open(sys.argv[1])) if r["setting"] == "16k" and r["C"] not in ("unlimited", "inf")]
fig, axs = plt.subplots(1, 3, figsize=(7.0, 2.3), sharey=True)
for ax, N in zip(axs, ["9", "12", "15"]):
    for s, (lab, c) in SC.items():
        pts = sorted((int(r["C"]), float(r["rate"]), float(r["wilson_lo"]), float(r["wilson_hi"]), r["n"]) for r in rows if r["robots"] == N and r["structure"] == s and r["rate"])
        pts = [p for p in pts if p[0] <= 200]
        if not pts: continue
        x = [p[0] for p in pts]
        ax.fill_between(x, [p[2] for p in pts], [p[3] for p in pts], color=c, alpha=0.12, lw=0)
        ax.plot(x, [p[1] for p in pts], color=c, lw=1.3, label=f"{lab}")
    ax.set_title(f"로봇 {N}대", fontsize=8); ax.set_xlabel("판당 호출 상한 C"); ax.grid(color="#E3E5E8", lw=0.5)
    ax.set_ylim(-0.02, 1.05); ax.set_xlim(10, 200)
axs[0].set_ylabel("C 안에 끝낸 판의 비율"); axs[2].legend(fontsize=6.5, frameon=False, loc="lower right")
fig.tight_layout(w_pad=0.6)
fig.savefig(os.path.join(sys.argv[2], "fig8_budget.pdf"), bbox_inches="tight")
print("ok")
