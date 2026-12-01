"""UGRP 보고서용 그림: 1단계(1차 3D), 2단계(2차 3D), 3단계 한계(설정 하나만 풀기, 작은 모델)."""
import math, os, sys, random
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
OUT = sys.argv[1]
font_manager.fontManager.addfont("/usr/share/fonts/truetype/nanum/NanumGothic.ttf")
plt.rcParams.update({"font.family": "NanumGothic", "font.size": 7.5, "axes.labelsize": 7,
    "xtick.labelsize": 6.5, "ytick.labelsize": 6.5, "legend.fontsize": 6.5, "axes.unicode_minus": False,
    "axes.spines.top": False, "axes.spines.right": False, "pdf.fonttype": 42})
CL, CT, CO, CH, CG, C32 = "#257DE0", "#F47230", "#00B894", "#8E44AD", "#7F8C8D", "#0B3D91"
def wil(k, n, z=1.959964):
    p = k/n; d = 1+z*z/n; c = (p+z*z/(2*n))/d; h = z*math.sqrt(p*(1-p)/n+z*z/(4*n*n))/d
    return p, min(p, max(0, c-h)), max(p, min(1, c+h))
def save(fig, name): fig.savefig(os.path.join(OUT, name + ".pdf"), bbox_inches="tight"); plt.close(fig)

# 1단계: 1차 보고서(2026-11-17) 표 4, 9의 값
fig, axs = plt.subplots(1, 3, figsize=(6.4, 2.3), gridspec_kw={"width_ratios": [1.5, 1, 1]})
labs = ["정답 계획\n(기준선)", "통신 없음", "동등 통신", "팀장 경유"]
cols = ["#B0B0B0", CG, CO, CL]
R = [(91.1, 81.1, 98.9), (38.3, 27.2, 49.4), (84.4, 75.6, 92.2), (75.0, None, None)]
R0 = [91.1, 65.0, 92.2, 82.8]
ax = axs[0]; x = range(4)
for i in x:
    m, lo, hi = R[i]
    ax.bar(i-0.18, m, 0.34, color=cols[i])
    if lo is not None: ax.errorbar(i-0.18, m, yerr=[[m-lo], [hi-m]], color="#333", lw=0.6, capsize=1.2)
    ax.text(i-0.18, (hi or m)+2, f"{m:.0f}", ha="center", fontsize=5.6)
    ax.bar(i+0.18, R0[i], 0.34, color=cols[i], alpha=0.45, hatch="////", edgecolor="white")
    ax.text(i+0.18, R0[i]+2, f"{R0[i]:.0f}", ha="center", fontsize=5.6)
ax.set_xticks(list(x)); ax.set_xticklabels(labs); ax.set_ylim(0, 110); ax.set_ylabel("주문 달성률 (%)")
ax.set_title("(a) 주문 달성률 R(진한 막대)과\n오배송 감점을 뺀 R0(빗금)", fontsize=6.6)
ax = axs[1]; S = [(26, 30), (12, 60), (44, 60), (35, 60)]
for i, (k, n) in enumerate(S):
    p, lo, hi = wil(k, n); ax.bar(i, p*100, 0.6, color=cols[i])
    ax.errorbar(i, p*100, yerr=[[100*(p-lo)], [100*(hi-p)]], color="#333", lw=0.6, capsize=1.2)
    ax.text(i, hi*100+2, f"{k}/{n}", ha="center", fontsize=5.4)
ax.set_xticks(range(4)); ax.set_xticklabels(["기준선", "없음", "동등", "팀장"]); ax.set_ylim(0, 110); ax.set_ylabel("물리 성공 (%)")
ax.set_title("(b) 세 상자 모두 성공한 판", fontsize=6.6)
ax = axs[2]; C = [18.9, 79.6, 74.1]
for i, c in enumerate(C):
    ax.bar(i, c, 0.6, color=cols[i+1]); ax.text(i, c+2, f"{c:.0f}", ha="center", fontsize=5.6)
ax.set_xticks(range(3)); ax.set_xticklabels(["없음", "동등", "팀장"]); ax.set_ylabel("판당 LLM 호출 수"); ax.set_ylim(0, 95)
ax.set_title("(c) 비용", fontsize=6.6)
for a in axs: a.grid(axis="y", color="#E3E5E8", lw=0.5, zorder=0)
fig.tight_layout(w_pad=0.8); save(fig, "fig_stage1")

# 2단계: 2차 결과 보고서(2026-11-23) 3.4절과 국소 15맵 점수
loc = {"S02": (1, 5, 1), "S03": (2, 3, 5), "S04": (2, 3, 2), "S06": (2, 5, 3), "S07": (-1, 3, 5), "S08": (2, 1, 1), "S09": (-1, 1, 3),
       "S10": (1, 2, 5), "S12": (1, 3, 3), "S14": (3, 4, 5), "S15": (1, 2, 5), "S18": (1, 2, 2), "S19": (1, 5, 3), "S20": (2, 3, 1), "S21": (1, 2, 3)}
fig, axs = plt.subplots(1, 2, figsize=(6.4, 2.5), gridspec_kw={"width_ratios": [1.2, 1]})
ax = axs[0]
means = {("모두 앎", "동등"): 2.80, ("모두 앎", "팀장 배정"): 2.87, ("모두 앎", "팀장 경유"): 3.00,
         ("한 대만 앎", "동등"): 1.20, ("한 대만 앎", "팀장 배정"): 2.93, ("한 대만 앎", "팀장 경유"): 3.13}
random.seed(2026111722)
def boot(vals):
    ms = sorted(sum(random.choice(vals) for _ in vals)/len(vals) for _ in range(4000)); return ms[100], ms[3899]
for gi, g in enumerate(["모두 앎", "한 대만 앎"]):
    for j, (s, c) in enumerate([("동등", CG), ("팀장 배정", CL), ("팀장 경유", C32)]):
        x = gi + (j-1)*0.26; m = means[(g, s)]
        ax.bar(x, m, 0.24, color=c, label=s if gi == 0 else None)
        if g == "한 대만 앎":
            lo, hi = boot([v[j] for v in loc.values()]); ax.errorbar(x, m, yerr=[[m-lo], [hi-m]], color="#333", lw=0.6, capsize=1.2); top = hi
        else: top = m
        ax.text(x, top+0.12, f"{m:.2f}", ha="center", fontsize=5.6)
ax.set_xticks([0, 1]); ax.set_xticklabels(["새 주문을 모두 앎", "새 주문을 한 대만 앎"]); ax.set_ylim(0, 4.6); ax.set_ylabel("팀 점수 (만점 5, 15맵 평균)")
ax.legend(frameon=False, ncol=3, loc="upper center", bbox_to_anchor=(0.5, 1.12))
ax.set_title("(a) 정보 조건과 구조별 평균 점수", fontsize=6.6, pad=14)
ax = axs[1]
for k, (p, lo_, ls) in loc.items():
    ax.plot([0, 1], [p, lo_], color=CL if lo_ > p else "#C0392B", lw=0.7, alpha=0.7, marker="o", ms=2.5)
ax.set_xticks([0, 1]); ax.set_xticklabels(["동등", "팀장 배정"]); ax.set_xlim(-0.3, 1.3); ax.set_ylabel("팀 점수")
ax.set_title("(b) 한 대만 앎: 맵별 짝 (15맵 중 14맵 상승)", fontsize=6.6)
for a in axs: a.grid(axis="y", color="#E3E5E8", lw=0.5, zorder=0)
fig.tight_layout(w_pad=1.2); save(fig, "fig_stage2")

# 한계 1: 설정 하나만 풀어도 회복 (Super 12대, 지도 0-11)
fig, axs = plt.subplots(1, 2, figsize=(6.4, 2.4), gridspec_kw={"width_ratios": [1.1, 1]})
ax = axs[0]
L = [("기준\n(16k·5걸음·생각 무제한\n·3라운드 종료)", 3, 12, CL), ("출력 한도\n32k", 12, 12, C32), ("생각 예산\n8k", 12, 12, CH),
     ("한 걸음\n계획", 12, 12, CG), ("종료 규칙\n30라운드", 9, 12, "#B0B0B0")]
for i, (s, k, n, c) in enumerate(L):
    p, lo, hi = wil(k, n); ax.bar(i, p, 0.6, color=c); ax.errorbar(i, p, yerr=[[p-lo], [hi-p]], color="#333", lw=0.6, capsize=1.2)
    ax.text(i, hi+0.03, f"{k}/{n}", ha="center", fontsize=5.6)
ax.set_xticks(range(5)); ax.set_xticklabels([l[0] for l in L], fontsize=5.4); ax.set_ylim(0, 1.2); ax.set_ylabel("팀장 구조 성공률")
ax.set_title("(a) Super 12대: 설정 하나만 바꾼 팀장 구조", fontsize=6.6)
ax = axs[1]
M = ["Bolt E4B", "Gemma 26B", "Gemma 31B"]
D = {("Bolt E4B", "팀장 16k"): (3, 12), ("Bolt E4B", "3대씩 나누기"): (10, 12),
     ("Gemma 26B", "팀장 16k"): (8, 12), ("Gemma 26B", "3대씩 나누기"): (11, 11),
     ("Gemma 31B", "팀장 16k"): (10, 12), ("Gemma 31B", "팀장 32k"): (4, 6), ("Gemma 31B", "3대씩 나누기"): (12, 12)}
SS = [("팀장 16k", CL), ("팀장 32k", C32), ("3대씩 나누기", CT)]
for i, m in enumerate(M):
    for j, (s, c) in enumerate(SS):
        x = i + (j-1)*0.26; v = D.get((m, s))
        if v is None: ax.text(x, 0.03, "–", ha="center", color="#999"); continue
        p, lo, hi = wil(*v); ax.bar(x, p, 0.24, color=c, label=s if i == 2 else None)
        ax.errorbar(x, p, yerr=[[p-lo], [hi-p]], color="#333", lw=0.6, capsize=1.2); ax.text(x, hi+0.03, f"{v[0]}/{v[1]}", ha="center", fontsize=5.2, rotation=90)
ax.set_xticks(range(3)); ax.set_xticklabels(M); ax.set_ylim(0, 1.35)
ax.legend(frameon=False, ncol=3, loc="upper center", bbox_to_anchor=(0.5, 1.13), fontsize=5.8)
ax.set_title("(b) 작은 모델 12대", fontsize=6.6, pad=14)
for a in axs: a.grid(axis="y", color="#E3E5E8", lw=0.5, zorder=0)
fig.tight_layout(w_pad=1); save(fig, "fig_limits")
print("ok")
