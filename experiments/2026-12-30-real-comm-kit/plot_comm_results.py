#!/usr/bin/env python3
"""Generate presentation-ready CMAS vs OWN comparison charts from run_real_comm_exp.py outputs.

Reads all `trial_metrics.json` files under an output directory and saves `comparison_charts.png`
(2x2 grouped bar chart across `none`, `drop_r2`, `order_change`: Delivery Success Rate R0,
LLM Calls, Prompt Tokens, and Wall Time + Invalid Actions).

Usage:
  python3 plot_comm_results.py <results_dir> [--out <png_path>] [--planner auto|nemotron|replay|all]
                               [--robots auto|2|3|all] [--include-dry]
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
from pathlib import Path

# Auto-reexec under /usr/bin/python3 if invoked from a venv without matplotlib (e.g. .venv-ugrp).
try:
    import matplotlib  # noqa: F401
except ModuleNotFoundError:
    sys_py = '/usr/bin/python3'
    if os.path.exists(sys_py) and os.path.abspath(sys.executable) != os.path.abspath(sys_py):
        os.execv(sys_py, [sys_py, *sys.argv])
    raise

matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np


FAULTS = ('none', 'drop_r2', 'order_change')
FAULT_LABELS = {
    'none': 'No Fault\n(none)',
    'drop_r2': 'Link Drop\n(drop_r2)',
    'order_change': 'Order Change\n(order_change)',
}
# Okabe-Ito colorblind-safe palette
MODE_STYLE = {
    'cmas': {'label': 'CMAS (Centralized)', 'color': '#0072B2', 'edge': '#004C77'},
    'own': {'label': 'OWN (Decentralized)', 'color': '#E69F00', 'edge': '#9E6B00'},
}


def load_trials(root: Path) -> list[dict]:
    rows = []
    for p in sorted(root.rglob('trial_metrics.json')):
        try:
            d = json.loads(p.read_text())
            d['_path'] = str(p)
            rows.append(d)
        except Exception as e:
            print(f'[WARN] skipping unreadable {p}: {e}', file=sys.stderr)
    return rows


def filter_trials(
    rows: list[dict],
    *,
    planner: str = 'auto',
    robots: str = 'auto',
    include_dry: bool = False,
) -> tuple[list[dict], dict]:
    if not rows:
        return [], {}

    # 1. Live vs dry-run selection
    has_live = any(not r.get('dry_run', False) for r in rows)
    if has_live and not include_dry:
        selected = [r for r in rows if not r.get('dry_run', False)]
        is_dry_only = False
    else:
        selected = list(rows)
        is_dry_only = all(bool(r.get('dry_run', False)) for r in selected)

    # 2. Planner selection
    planners_present = sorted({str(r.get('planner', 'unknown')) for r in selected})
    if planner == 'auto':
        chosen_planner = 'nemotron' if 'nemotron' in planners_present else planners_present[0]
        selected = [r for r in selected if r.get('planner') == chosen_planner]
    elif planner != 'all':
        chosen_planner = planner
        selected = [r for r in selected if r.get('planner') == chosen_planner]
    else:
        chosen_planner = '+'.join(planners_present)

    # 3. Robot count selection
    n_present = sorted({int(r.get('n_robots', len(r.get('robots', [])))) for r in selected})
    if robots == 'auto':
        chosen_n = max(n_present) if n_present else 0
        selected = [r for r in selected if int(r.get('n_robots', len(r.get('robots', [])))) == chosen_n]
        robots_label = f'{chosen_n}-robot'
    elif robots != 'all':
        chosen_n = int(robots)
        selected = [r for r in selected if int(r.get('n_robots', len(r.get('robots', [])))) == chosen_n]
        robots_label = f'{chosen_n}-robot'
    else:
        robots_label = '/'.join(f'{n}r' for n in n_present)

    meta = {
        'n_trials': len(selected),
        'planner': chosen_planner,
        'robots_label': robots_label,
        'is_dry_only': is_dry_only,
        'any_dry': any(bool(r.get('dry_run', False)) for r in selected),
        'colors': sorted({str(r.get('color', 'red')) for r in selected}),
    }
    return selected, meta


def aggregate_by_mode_fault(rows: list[dict]) -> dict[tuple[str, str], dict]:
    buckets: dict[tuple[str, str], list[dict]] = {}
    for r in rows:
        key = (str(r.get('mode', '')).lower(), str(r.get('fault', 'none')))
        buckets.setdefault(key, []).append(r)

    stats: dict[tuple[str, str], dict] = {}
    for key, g in buckets.items():
        n = len(g)
        delivered = sum(1 for r in g if r.get('delivered'))
        walls = [float(r.get('wall_s') or 0.0) for r in g]
        calls = [float(r.get('llm_calls') or 0.0) for r in g]
        ptoks = [float(r.get('prompt_tokens') or 0.0) for r in g]
        ctoks = [float(r.get('completion_tokens') or 0.0) for r in g]
        invs = [float(r.get('invalid_entries') or 0.0) for r in g]
        stats[key] = {
            'n': n,
            'delivered': delivered,
            'r0_pct': float(100) * delivered / n if n else 0.0,
            'wall_med': statistics.median(walls) if walls else 0.0,
            'calls_mean': sum(calls) / n if n else 0.0,
            'ptok_mean': sum(ptoks) / n if n else 0.0,
            'ctok_mean': sum(ctoks) / n if n else 0.0,
            'inv_mean': sum(invs) / n if n else 0.0,
            'inv_sum': int(sum(invs)),
        }
    return stats


def _style_axis(ax, title: str, ylabel: str, x_pos: np.ndarray, x_labels: list[str]) -> None:
    ax.set_title(title, fontsize=11.5, fontweight='bold', pad=10, color='#1A1A1A')
    ax.set_ylabel(ylabel, fontsize=10, color='#2A2A2A')
    ax.set_xticks(x_pos)
    ax.set_xticklabels(x_labels, fontsize=9.5, color='#222222')
    ax.spines['top'].set_visible(False)
    ax.spines['right'].set_visible(False)
    ax.spines['left'].set_color('#888888')
    ax.spines['bottom'].set_color('#888888')
    ax.yaxis.grid(True, linestyle='--', alpha=0.28, color='#666666')
    ax.set_axisbelow(True)


def plot_comparison(rows: list[dict], meta: dict, out_png: Path) -> Path:
    stats = aggregate_by_mode_fault(rows)
    faults_present = [f for f in FAULTS if any((m, f) in stats for m in ('cmas', 'own'))]
    if not faults_present:
        faults_present = list(FAULTS)

    x = np.arange(len(faults_present), dtype=float)
    width = 0.34
    offsets = {'cmas': -width / 2.0, 'own': width / 2.0}
    x_labels = [FAULT_LABELS.get(f, f) for f in faults_present]

    plt.rcParams.update({
        'font.family': 'DejaVu Sans',
        'axes.edgecolor': '#888888',
        'figure.facecolor': 'white',
        'axes.facecolor': 'white',
    })

    fig, axes = plt.subplots(2, 2, figsize=(12.6, 8.4), dpi=200)
    (ax_r0, ax_calls), (ax_tok, ax_wall) = axes

    # Panel A: Delivery Success Rate (R0 %)
    for mode in ('cmas', 'own'):
        vals = [stats.get((mode, f), {}).get('r0_pct', 0.0) for f in faults_present]
        bars = ax_r0.bar(
            x + offsets[mode], vals, width,
            label=MODE_STYLE[mode]['label'],
            color=MODE_STYLE[mode]['color'],
            edgecolor=MODE_STYLE[mode]['edge'],
            linewidth=0.9,
        )
        for bar, f in zip(bars, faults_present):
            st = stats.get((mode, f))
            lbl = f"{st['r0_pct']:.0f}%\n({st['delivered']}/{st['n']})" if st else 'N/A'
            y_pos = bar.get_height() + 2.5
            ax_r0.text(
                bar.get_x() + bar.get_width() / 2.0, y_pos, lbl,
                ha='center', va='bottom', fontsize=8.5, fontweight='bold', color='#1A1A1A',
            )
    _style_axis(ax_r0, '(A) Delivery Success Rate (R0)', 'Delivered (%)', x, x_labels)
    ax_r0.set_ylim(0, 126)
    ax_r0.set_yticks([0, 25, 50, 75, 100])

    # Panel B: LLM Calls per Trial (mean)
    max_calls = 1.0
    for mode in ('cmas', 'own'):
        vals = [stats.get((mode, f), {}).get('calls_mean', 0.0) for f in faults_present]
        max_calls = max(max_calls, max(vals) if vals else 1.0)
        bars = ax_calls.bar(
            x + offsets[mode], vals, width,
            color=MODE_STYLE[mode]['color'],
            edgecolor=MODE_STYLE[mode]['edge'],
            linewidth=0.9,
        )
        for bar, f in zip(bars, faults_present):
            st = stats.get((mode, f))
            lbl = f"{st['calls_mean']:.1f}" if st else 'N/A'
            ax_calls.text(
                bar.get_x() + bar.get_width() / 2.0, bar.get_height() + max_calls * 0.025, lbl,
                ha='center', va='bottom', fontsize=9.0, fontweight='bold', color='#1A1A1A',
            )
    _style_axis(ax_calls, '(B) LLM Calls per Trial (Mean)', 'API Calls', x, x_labels)
    ax_calls.set_ylim(0, max_calls * 1.24)

    # Panel C: Prompt Tokens per Trial (mean)
    max_tok = float(100)
    for mode in ('cmas', 'own'):
        vals = [stats.get((mode, f), {}).get('ptok_mean', 0.0) for f in faults_present]
        max_tok = max(max_tok, max(vals) if vals else float(100))
        bars = ax_tok.bar(
            x + offsets[mode], vals, width,
            color=MODE_STYLE[mode]['color'],
            edgecolor=MODE_STYLE[mode]['edge'],
            linewidth=0.9,
        )
        for bar, f in zip(bars, faults_present):
            st = stats.get((mode, f))
            lbl = f"{st['ptok_mean']:,.0f}" if st else 'N/A'
            ax_tok.text(
                bar.get_x() + bar.get_width() / 2.0, bar.get_height() + max_tok * 0.025, lbl,
                ha='center', va='bottom', fontsize=8.8, fontweight='bold', color='#1A1A1A',
            )
    _style_axis(ax_tok, '(C) Prompt Tokens per Trial (Mean)', 'Prompt Tokens', x, x_labels)
    ax_tok.set_ylim(0, max_tok * 1.24)

    # Panel D: Wall Time (median s) + Invalid Action Count badge
    max_wall = 1.0
    for mode in ('cmas', 'own'):
        vals = [stats.get((mode, f), {}).get('wall_med', 0.0) for f in faults_present]
        max_wall = max(max_wall, max(vals) if vals else 1.0)
        bars = ax_wall.bar(
            x + offsets[mode], vals, width,
            color=MODE_STYLE[mode]['color'],
            edgecolor=MODE_STYLE[mode]['edge'],
            linewidth=0.9,
        )
        for bar, f in zip(bars, faults_present):
            st = stats.get((mode, f))
            if st:
                inv_txt = f"inv={st['inv_mean']:.0f}" if st['inv_mean'].is_integer() else f"inv={st['inv_mean']:.1f}"
                lbl = f"{st['wall_med']:.1f}s\n({inv_txt})"
            else:
                lbl = 'N/A'
            ax_wall.text(
                bar.get_x() + bar.get_width() / 2.0, bar.get_height() + max_wall * 0.025, lbl,
                ha='center', va='bottom', fontsize=8.4, fontweight='bold', color='#1A1A1A',
            )
    wall_title = (
        '(D) Planning Wall Time & Invalid Actions'
        if meta.get('is_dry_only')
        else '(D) End-to-End Wall Time & Invalid Actions'
    )
    _style_axis(ax_wall, wall_title, 'Median Wall Time (s)', x, x_labels)
    ax_wall.set_ylim(0, max_wall * 1.30)

    # Title, honest dry-run vs live subtitle, and shared legend
    run_kind = 'DRY-RUN Planning Benchmark (no robot motion)' if meta.get('is_dry_only') else (
        'Mixed Live + Dry-Run' if meta.get('any_dry') else (
            meta.get('live_label') or 'LIVE Physical Real-Robot ACT Trials')
    )
    colors_str = '/'.join(meta.get('colors') or ['red'])
    fig.suptitle(
        f"CMAS vs OWN — {meta.get('robots_label', '')} Multi-Robot Communication Comparison",
        fontsize=14.5, fontweight='bold', y=0.975, color='#111111',
    )
    fig.text(
        0.5, 0.935,
        f"Planner: {meta.get('planner', '?')}  |  Cube: {colors_str}  |  Trials plotted: {meta.get('n_trials', 0)}  |  {run_kind}",
        ha='center', va='top', fontsize=10.0, color='#444444',
    )
    handles, labels = ax_r0.get_legend_handles_labels()
    fig.legend(
        handles, labels, loc='upper center', bbox_to_anchor=(0.5, 0.902),
        ncol=2, frameon=False, fontsize=10.5, handlelength=1.8, columnspacing=2.2,
    )

    fig.subplots_adjust(left=0.075, right=0.975, top=0.825, bottom=0.085, hspace=0.38, wspace=0.22)
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png, dpi=200)
    plt.close(fig)
    return out_png


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('results_dir', type=Path, help='Directory containing run_real_comm_exp.py trial subdirectories')
    ap.add_argument('--out', type=Path, default=None, help='Output PNG path (default: <results_dir>/comparison_charts.png)')
    ap.add_argument('--planner', choices=('auto', 'nemotron', 'replay', 'all'), default='auto',
                    help='Filter planner (default: auto = prefer nemotron over replay)')
    ap.add_argument('--robots', choices=('auto', '2', '3', 'all'), default='auto',
                    help='Filter robot count (default: auto = largest robot count present)')
    ap.add_argument('--sim-twin', action='store_true', help='label the figure as MuJoCo digital-twin trials (real ACT + real NIM) instead of physical robots')
    ap.add_argument('--include-dry', action='store_true', help='Include dry-run trials even when live trials exist')
    args = ap.parse_args(argv)

    root = args.results_dir.resolve()
    if not root.exists():
        print(f'[ERROR] results_dir does not exist: {root}', file=sys.stderr)
        return 1

    all_rows = load_trials(root)
    if not all_rows:
        print(f'[ERROR] no trial_metrics.json found under {root}', file=sys.stderr)
        return 1

    rows, meta = filter_trials(all_rows, planner=args.planner, robots=args.robots, include_dry=args.include_dry)
    if args.sim_twin:
        meta['live_label'] = 'MuJoCo 1:1 Digital-Twin Trials (real ACT step8000 + real NIM)'
    if not rows:
        print(f'[ERROR] 0 trials matched filters planner={args.planner} robots={args.robots}', file=sys.stderr)
        return 1

    out_png = args.out.resolve() if args.out else (root / 'comparison_charts.png')
    plot_comparison(rows, meta, out_png)
    print(json.dumps({
        'ok': True,
        'out_png': str(out_png),
        'total_found': len(all_rows),
        **meta,
    }))
    return 0


if __name__ == '__main__':
    sys.exit(main())
