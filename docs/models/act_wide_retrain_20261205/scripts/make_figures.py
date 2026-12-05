"""Draws the six before/after figures from data/numbers.json, data/weights_diff.json and the training logs."""
import json
from pathlib import Path
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib import font_manager as fm
from matplotlib.patches import Patch, Rectangle

HERE = Path(__file__).resolve().parent.parent; FIG = HERE/'figures'; D = HERE/'data'
SW = Path('/home/ubuntu/projects/ugrp/sim2real-work'); M = SW/'models'
fm.fontManager.addfont('/usr/share/fonts/truetype/nanum/NanumGothic.ttf')
plt.rcParams.update({'font.family': 'NanumGothic', 'axes.unicode_minus': False, 'figure.dpi': 150, 'savefig.dpi': 150, 'font.size': 11,
                     'axes.spines.top': False, 'axes.spines.right': False, 'axes.edgecolor': '#888', 'axes.labelcolor': '#222', 'text.color': '#222',
                     'xtick.color': '#444', 'ytick.color': '#444', 'axes.grid': True, 'grid.color': '#e6e6e6', 'grid.linewidth': .8, 'axes.axisbelow': True})
N = json.load(open(D/'numbers.json')); Wd = json.load(open(D/'weights_diff.json'))
# one color per model, used in every figure
C = {'old': '#7a7f87', 'r1': '#257de0', 'r2': '#f47230', 'r2fix': '#6a4ce2', 'teacher': '#008a17'}
L = {'old': '기존\nstep4000', 'r1': '재학습1\n(넓은 시작)', 'r2': '재학습2\n(+바퀴 기록 가림)', 'r2fix': '재학습2\n+바퀴값 보정'}
L1 = {k: v.replace('\n', ' ') for k, v in L.items()}; L1['teacher'] = '교사(정답 명령 재생)'
ORDER = ['old', 'r1', 'r2', 'r2fix']
seeds = list(range(91000, 91040))
def save(fig, name): fig.savefig(FIG/name, bbox_inches='tight', facecolor='white'); plt.close(fig)

# ---------- 1. setup table
def fig1():
    rows = [
        ('학습 데모', '140개\n(좁은 시작)', '298개\n(넓은 시작 ±4cm/±20°)', '298개\n(넓은 시작 ±4cm/±20°)', '재학습2와 같은 가중치'),
        ('학습 행 수', '53,680', '82,958', '82,958', '-'),
        ('학습 스텝', '4,000\n(ft-c에서 시작)', '8,000\n(step4000에서 시작)', '8,000\n(step4000에서 시작)', '추가 학습 없음'),
        ('학습률 / 배치', '5e-5 / 8', '5e-5 / 8', '5e-5 / 8', '-'),
        ('바퀴 명령 기록 가림', '없음', '없음', '있음\n(입력 252칸 중 128칸 = 0)', '재학습2와 같음'),
        ('사진 흔들기\n(밝기·반사)', '없음', '있음 (photo_aug_v1)', '있음 (photo_aug_v1)', '-'),
        ('바퀴 출력 해석(디코드)', '기본', '기본', '기본', '0.155 이상은 전부 0.35로 고정'),
        ('학습 시간', '2,020초 (T4)', '1,335초 (L4)', '1,322초 (L4)', '학습 없음'),
    ]
    cols = ['', L['old'], L['r1'], L['r2'], L['r2fix']]
    fig, ax = plt.subplots(figsize=(14, 6.4)); ax.axis('off')
    cell = [[r[0]]+list(r[1:]) for r in rows]
    t = ax.table(cellText=cell, colLabels=cols, loc='center', cellLoc='center', colWidths=[.17, .17, .22, .24, .20])
    t.auto_set_font_size(False); t.set_fontsize(11); t.scale(1, 2.55)
    for (r, c), cl in t.get_celld().items():
        cl.set_edgecolor('#d5d5d5')
        if r == 0:
            cl.set_text_props(weight='bold', color='white'); cl.set_facecolor(C[ORDER[c-1]] if c else '#444')
        elif c == 0: cl.set_text_props(weight='bold'); cl.set_facecolor('#f3f3f3')
        else: cl.set_facecolor('white')
    # highlight the changed cells vs the previous model
    for (r, c) in [(1, 2), (1, 3), (2, 2), (2, 3), (3, 2), (3, 3), (5, 3), (6, 4), (7, 3)]:
        pass
    for r, c in [(1, 2), (1, 3), (1, 4), (2, 2), (2, 3), (3, 2), (3, 3), (3, 4), (5, 3), (5, 4), (6, 2), (6, 3), (7, 4)]: t[(r, c)].set_facecolor('#fff4d6')
    ax.set_title('학습 조건 비교 (노란 칸 = 기존 step4000과 달라진 곳)', fontsize=14, pad=14, weight='bold')
    fig.text(.5, .02, '출처: 각 모델 actor/adapter.json (provenance), run/train/summary.json, 기존 학습 로그 output-g-seg/train/summary.json, RECORD.md. 학습률·배치·seed는 네 모델 모두 같다.', ha='center', fontsize=9, color='#555')
    save(fig, 'fig1_setup.png')

# ---------- 2. sim results
def fig2():
    fig, ax = plt.subplots(figsize=(11, 6)); w = .36
    for i, m in enumerate(ORDER):
        v = N['models'][m]
        for j, (key, hatch, lab) in enumerate((('lift', None, '들어올리기 성공'), ('full', '///', '끝까지 성공 (들기+내려놓기)'))):
            k = v[key]; lo, hi = v[key+'_ci']; x = i+(j-.5)*w
            ax.bar(x, 100*k/40, w*.92, color=C[m], hatch=hatch, edgecolor='white' if hatch else C[m], alpha=1 if j == 0 else .75, linewidth=0)
            ax.errorbar(x, 100*k/40, yerr=[[100*(k/40-lo)], [100*(hi-k/40)]], color='#222', capsize=4, lw=1.4)
            ax.text(x, 100*hi+1.2, f'{k}/40', ha='center', fontsize=12, weight='bold')
    ax.set_xticks(range(4)); ax.set_xticklabels([L[m] for m in ORDER], fontsize=11); ax.set_ylim(0, 45); ax.set_ylabel('성공률 (%)')
    ax.legend(handles=[Patch(fc='#999', label='들어올리기 성공 (3초 이상 들고 있음)'), Patch(fc='#999', alpha=.75, hatch='///', ec='white', label='끝까지 성공 (들기 + 내려놓기)'), plt.Line2D([], [], color='#222', marker='_', ms=10, label='세로선 = Wilson 95% 구간')], loc='upper left', frameon=False)
    ax.set_title('시뮬 40개 시작 자세(시드 91000-91039)에서 모델별 결과', fontsize=14, weight='bold', loc='left')
    ax.text(.99, .97, '같은 40개, 모델당 1회 실행', transform=ax.transAxes, ha='right', va='top', fontsize=9.5, color='#555')
    fig.text(.5, -.03, '바퀴값 보정 = 재학습2 가중치 그대로, 출력 해석(디코드)만 바꿈. 들기 2→6→7→8은 구간이 크게 겹쳐 "좋아졌다"고 말할 수 없다. 끝까지 성공 0→7만 Fisher 검정으로 구분된다 (p=%.3f).' % N['fisher']['full_r2_vs_old'], ha='center', fontsize=9.5, color='#444')
    save(fig, 'fig2_sim_results.png')

# ---------- 3. behaviour at the same start poses
def fig3():
    FA = SW/'runs/ugrp1-act-wide-retrain/failure-analysis'; P0 = SW/'runs/ugrp1-act-wide-retrain/p0-decode/results'
    rows = json.load(open(FA/'pose_rows.json')); rows0 = json.load(open(P0/'pose_rows.json'))
    src = {'r2': [x for x in rows if x['tag'] == 'pwide'], 'r2fix': [x for x in rows0 if x['tag'] == 'p0fix-wide'], 'teacher': [x for x in rows if x['tag'] == 'preplay']}
    fig, axs = plt.subplots(2, 3, figsize=(15, 9.2), gridspec_kw={'height_ratios': [1.15, 1]})
    for c, m in enumerate(['r2', 'r2fix', 'teacher']):
        ax = axs[0, c]; R = [x for x in src[m] if 'left_c' in x]
        need = np.array([x['left0'] for x in R])*100; res = np.array([x['left_c'] for x in R])*100; ex = need-res
        ok = np.array([x['lift'] and x['release'] for x in R])
        ax.plot([-8, 8], [-8, 8], color='#aaa', lw=1.2, ls='--'); ax.text(7.7, -7.2, '점선 = 완벽한 보정 (기울기 1)', color='#777', fontsize=9, ha='right')
        ax.scatter(need[~ok], ex[~ok], s=44, color=C[m], alpha=.55, edgecolor='white', lw=.8, label='실패')
        ax.scatter(need[ok], ex[ok], s=70, color=C[m], edgecolor='#111', lw=1.4, marker='D', label='끝까지 성공')
        g = float(np.dot(need, ex)/np.dot(need, need)); ax.plot([-8, 8], [-8*g, 8*g], color=C[m], lw=3)
        ax.set_xlim(-8, 8); ax.set_ylim(-8, 8); ax.set_aspect('equal')
        ax.set_title(f'{L1[m]}\n기울기(보정 비율) {g:.2f},  n={len(R)}', fontsize=12, color='#111')
        ax.set_xlabel('필요한 옆 보정 (cm)'); 
        if c == 0: ax.set_ylabel('실제로 한 옆 보정 (cm)')
        if m != 'teacher': ax.legend(loc='upper left', frameon=False, fontsize=9)
        else: ax.legend(handles=[plt.Line2D([], [], marker='D', ls='', color=C[m], mec='#111', label='끝까지 성공 (8개 모두)')], loc='upper left', frameon=False, fontsize=9)
    ax = None
    bins = np.arange(.2925, .4225, .005)
    for c, m in enumerate(['r2', 'r2fix', 'teacher']):
        ax = axs[1, c]; V = np.array(N['wheel_entries'][m]['values'])
        ax.axvspan(.29, .3225, color='#d9d9d9', alpha=.8, lw=0); ax.legend(handles=[Patch(fc='#d9d9d9', label='시뮬에서 움직이지 않는 구간 (≤0.32)')], loc='upper right', frameon=False, fontsize=9.5)
        ax.hist(V, bins=bins, color=C[m], edgecolor='white'); ax.set_ylim(0, np.histogram(V, bins=bins)[0].max()*1.25)
        sh = 100*np.mean(V <= .32); ax.set_xlim(.29, .42)
        ax.set_title(f'바퀴 명령 크기, 닫기 전  (n={len(V):,}개)\n0.32 이하 {sh:.0f}%', fontsize=12)
        ax.set_xlabel('바퀴 명령 |값|')
        if c == 0: ax.set_ylabel('개수')
    fig.suptitle('같은 시작 자세에서 하는 행동: 보정은 얼마나 하나, 바퀴 명령은 움직이는 크기인가', fontsize=15, weight='bold', y=1.0)
    fig.text(.5, -.012, '기존 step4000과 재학습1은 자세·명령 기록(pose.jsonl, commands.jsonl)이 Oracle에 없어서 이 그림에 그릴 수 없다. 요약(summary.json)에 바퀴 행 수만 남아 있다.\n보정 비율 = 필요한 보정 대비 한 보정의 회귀 기울기 (FA/correction_gain.py와 같은 방법). n=39는 재학습2 기준 시드 91016이 한 번도 닫지 않아 뺀 것. 위 두 칸은 같은 40개 시작 자세, 교사는 학습 시드 8개(87000-87007)라 가로축 값이 다르다.', ha='center', va='top', fontsize=9.3, color='#444')
    fig.tight_layout(); save(fig, 'fig3_behavior.png')

# ---------- 4. per-seed grid
def fig4():
    OUTC = {'full': ('#0aac23', '끝까지 성공'), 'lifted_not_full': ('#f2a600', '들었지만 끝까지는 실패\n(놓기 실패·떨어뜨림)'), 'no_lift': ('#d9dbe0', '들지 못함')}
    CLS = {'success': ('#0aac23', '들기 성공\n(보정 쪽 1개는 이후 떨어뜨림)'), 'A_no_contact': ('#9aa3b2', 'A 닿지 못함'), 'B_one_finger': ('#f47230', 'B 한쪽 손가락만'), 'B2_weak_touch': ('#8a5a3c', 'B2 약하게 스침'),
           'C_both_no_lift': ('#ee7fac', 'C 양쪽 잡았지만 못 듦'), 'D_lifted_unstable': ('#6a4ce2', 'D 들었다 놓침')}
    fig, ax = plt.subplots(figsize=(17, 6.6)); ax.set_xlim(0, 40); y = 0; ylabels = []; ypos = []
    # kind strip
    for i, s in enumerate(seeds):
        k = N['per_seed']['old'][str(s)]['kind']; ax.add_patch(Rectangle((i+.12, y+.12), .76, .45, fc='#e5484d' if k == 'red' else '#12a5b8', ec='none'))
    ylabels.append('상자 색'); ypos.append(y+.35); y += .85
    for m in ORDER:
        for i, s in enumerate(seeds):
            e = N['per_seed'][m][str(s)]; ax.add_patch(Rectangle((i+.04, y+.04), .92, .92, fc=OUTC[e['outcome']][0], ec='white', lw=1))
            if m in ('old', 'r1') and (e['wheel_rows'] or 0) == 0: ax.plot(i+.5, y+.5, 'o', ms=5.5, color='#222')
        ylabels.append(L1[m]); ypos.append(y+.5); y += 1.05
    y += .6
    ax.text(0, y-.2, '아래: 재학습2의 실패 종류 (물리 측정으로 나눈 A~D, 기존·재학습1은 이 측정이 없다)', fontsize=11, weight='bold', va='center'); y += .45
    for m in ('r2', 'r2fix'):
        for i, s in enumerate(seeds):
            c = N['per_seed'][m][str(s)]['cls']; ax.add_patch(Rectangle((i+.04, y+.04), .92, .92, fc=CLS[c][0], ec='white', lw=1)); ax.text(i+.5, y+.52, {'success': 'OK', 'A_no_contact': 'A', 'B_one_finger': 'B', 'B2_weak_touch': 'B2', 'C_both_no_lift': 'C', 'D_lifted_unstable': 'D'}[c], ha='center', va='center', fontsize=10, weight='bold', color='white' if c in ('B2_weak_touch', 'D_lifted_unstable', 'success') else '#222')
        ylabels.append(L1[m]); ypos.append(y+.5); y += 1.05
    ax.set_ylim(y+.1, -.1); ax.set_yticks(ypos); ax.set_yticklabels(ylabels, fontsize=11)
    ax.set_xticks(np.arange(40)+.5); ax.set_xticklabels([str(s-91000) for s in seeds], fontsize=8); ax.set_xlabel('시드 번호 (91000 + 숫자)')
    ax.grid(False); ax.tick_params(length=0)
    for sp in ax.spines.values(): sp.set_visible(False)
    h1 = [Patch(fc=v[0], label=v[1]) for v in OUTC.values()]+[plt.Line2D([], [], marker='o', ls='', color='#222', ms=6, label='바퀴 명령이 한 번도 없음\n(기존·재학습1, 에피소드 전체)')]
    h2 = [Patch(fc=v[0], label=v[1]) for v in CLS.values()]; h3 = [Patch(fc='#e5484d', label='빨강 상자'), Patch(fc='#12a5b8', label='청록 상자')]
    l1 = ax.legend(handles=h1+h3, loc='upper center', bbox_to_anchor=(.3, -.09), ncol=3, frameon=False, fontsize=10); ax.add_artist(l1)
    ax.legend(handles=h2, loc='upper center', bbox_to_anchor=(.82, -.09), ncol=2, frameon=False, fontsize=10)
    ax.set_title('시드별 결과: 같은 40개 시작 자세, 모델 4개', fontsize=14, weight='bold', loc='left')
    save(fig, 'fig4_per_seed_grid.png')

# ---------- 5. weights
def fig5():
    names = [('backbone', '이미지\n백본'), ('inputs', '입력 투영\n·위치 임베딩'), ('encoder', '인코더\n(트랜스포머 4층)'), ('vae', 'VAE\n인코더'), ('decoder', '디코더\n(1층)'), ('head', '출력 머리\n(action_head)'), ('all_params', '전체')]
    pairs = [('old->r1', '기존 → 재학습1', C['r1']), ('old->r2', '기존 → 재학습2', C['r2']), ('r1->r2', '재학습1 → 재학습2', '#444')]
    fig, axs = plt.subplots(1, 2, figsize=(17, 6.6), gridspec_kw={'width_ratios': [1.15, 1]})
    ax = axs[0]; w = .26
    for j, (k, lab, col) in enumerate(pairs):
        v = [100*Wd[k][g]['rel_l2'] for g, _ in names]; x = np.arange(len(names))+(j-1)*w
        ax.bar(x, v, w*.94, color=col, hatch='///' if k == 'r1->r2' else None, edgecolor='white', label=lab)
        for xi, vi in zip(x, v): ax.text(xi, vi+.4, f'{vi:.1f}', ha='center', fontsize=8.5)
    ax.set_xticks(range(len(names))); ax.set_xticklabels([n for _, n in names], fontsize=10); ax.set_ylabel('상대 변화  ‖W_새 - W_옛‖ / ‖W_옛‖  (%)')
    ax.set_title('층 묶음별 가중치 변화', fontsize=13, weight='bold', loc='left'); ax.legend(frameon=False, loc='upper left')
    ax = axs[1]
    fine = ['backbone.conv1+bn1', 'backbone.layer1', 'backbone.layer2', 'backbone.layer3', 'backbone.layer4', 'encoder.layer0', 'encoder.layer1', 'encoder.layer2', 'encoder.layer3', 'decoder.layer0', 'state_proj(enc).other124cols', 'state_proj(enc).masked128cols']
    fl = ['백본 conv1·bn1', '백본 layer1', '백본 layer2', '백본 layer3', '백본 layer4', '인코더 1층', '인코더 2층', '인코더 3층', '인코더 4층', '디코더 1층', '상태 입력 투영:\n가리지 않은 124칸', '상태 입력 투영:\n가린 128칸']
    h = .36; y = np.arange(len(fine))
    for j, (k, lab, col) in enumerate(pairs[:2]):
        v = [100*Wd[k]['fine'][f] for f in fine]; ax.barh(y+(j-.5)*h, v, h*.94, color=col, label=lab)
        for yi, vi in zip(y+(j-.5)*h, v): ax.text(vi+.25, yi, f'{vi:.2f}' if vi < 0.01 else f'{vi:.1f}', va='center', fontsize=8.5)
    ax.set_yticks(y); ax.set_yticklabels(fl, fontsize=9.5); ax.invert_yaxis(); ax.set_xlabel('상대 변화 (%)'); ax.set_title('더 잘게 나눈 변화 (기존 → 새 모델)', fontsize=13, weight='bold', loc='left'); ax.set_xlim(0, 13.5)
    ax.legend(frameon=False, loc='lower right')
    fig.text(.5, -.02, '학습되는 값만 계산했다 (BatchNorm 이동평균은 두 모델 모두 변화 0). 기존 step4000의 sha256 01a819cb…는 두 재학습 모델의 시작 가중치와 같다(adapter.json의 init_weights_sha256 확인). 같은 파일끼리 비교하면 0이 나오는 것도 확인했다.\n"재학습2+바퀴값 보정"은 재학습2와 가중치가 같아서 따로 그리지 않았다. 기존 step4000이 그 앞 모델(ft-c)에서 얼마나 변했는지는 ft-c 가중치가 Oracle에 없어 알 수 없다.', ha='center', va='top', fontsize=9.5, color='#444')
    fig.suptitle('가중치는 얼마나 바뀌었나 (두 재학습 모두 step4000에서 시작)', fontsize=15, weight='bold', y=1.01); fig.tight_layout(); save(fig, 'fig5_weight_change.png')

# ---------- 6. training loss
def fig6():
    src = [('old', SW.parent/'claude-work/20261112-solo-green-train/output-g-seg/train/progress.jsonl', '기존 step4000\n(140개 데모, 4,000스텝, ft-c에서 시작)'),
           ('r1', M/'solo-act-model-wide1-seg-step8000/run/train/progress.jsonl', '재학습1\n(298개 데모, 8,000스텝, step4000에서 시작)'),
           ('r2', M/'solo-act-model-wide1-histmask-seg-step8000/run/train/progress.jsonl', '재학습2\n(+바퀴 기록 가림)')]
    fig, axs = plt.subplots(1, 3, figsize=(17, 5.2), sharey=True)
    def sm(a, k=15): 
        a = np.array(a); c = np.convolve(a, np.ones(k)/k, mode='valid'); return np.concatenate([np.full(k-1, np.nan), c])
    stats = {}
    for ax, (m, p, t) in zip(axs, src):
        Lg = [json.loads(l) for l in open(p)]; st = np.array([x['step'] for x in Lg]); lo = [x['loss'] for x in Lg]; mv = [x['movement_l1_loss'] for x in Lg]
        ax.plot(st, lo, color=C[m], alpha=.2, lw=.8); ax.plot(st, sm(lo), color=C[m], lw=2.4, label='전체 손실')
        ax.plot(st, mv, color='#333', alpha=.15, lw=.8); ax.plot(st, sm(mv), color='#333', lw=2, ls='--', label='움직임 L1')
        ax.set_title(t, fontsize=11.5); ax.set_xlabel('학습 스텝'); ax.set_xlim(0, 8000 if m != 'old' else 4000)
        ax.legend(frameon=False, loc='upper right'); stats[m] = dict(first200=float(np.mean(lo[:20])), last=float(np.mean(lo[-40:])), n=len(Lg))
    axs[0].set_ylabel('손실 (10스텝마다 기록, 한 배치 값)'); axs[0].set_ylim(0, .45)
    fig.suptitle('학습 손실 곡선 (옅은 선 = 기록값, 진한 선 = 15개 이동평균)', fontsize=14, weight='bold', y=1.03)
    fig.text(.5, -.02, '세 곡선은 데이터·시작점이 달라서 서로 높이를 비교할 수 없다. 재학습2는 입력 128칸을 가려서 재학습1보다 손실이 높게 남는 것이 정상이다(RECORD R2-2). 검증 손실은 없다(검증 데이터 없음).', ha='center', fontsize=9.5, color='#444')
    save(fig, 'fig6_training_loss.png'); json.dump(stats, open(D/'loss_stats.json', 'w'), indent=1); print(stats)
for f in (fig1, fig2, fig3, fig4, fig5, fig6): f()
