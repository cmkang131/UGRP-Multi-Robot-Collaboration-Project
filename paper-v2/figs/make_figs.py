#!/usr/bin/env python3
"""Figures and audit CSVs for paper v2 (Korean labels).

Reads finished run folders under RUN, read-only: episodes.csv, assignments.json, episodes/<id>/client-calls.jsonl,
episodes/<id>/episode.json (round_log), episodes/<id>/pg_state/*.json, episodes/<id>/calls/*.json.
Writes only into this folder: fig_scale.pdf, fig_trunc.pdf, fig_budget.pdf, fig_cost.pdf, fig_contain.pdf,
fig_env.pdf, one CSV per figure (fig_*.csv), fig_structure.csv and text_vs_data.csv.

Rules: a row is used only if episodes.csv says finished == True; rows whose success_failure contains
"model service" are dropped; one row per (cell, env seed), and a repeated seed is an error. Rates carry
95% Wilson intervals. Every point or bar shows its count. Missing cells are not drawn and not interpolated.

Run: MPLCONFIGDIR=<scratch> /home/ubuntu/projects/mds_stats/.venv/bin/python3 -B make_figs.py
"""
import csv
import json
import logging
import math
import os
import re
import statistics
import sys
import textwrap
from datetime import datetime

import matplotlib

matplotlib.use("pdf")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib import font_manager  # noqa: E402
from matplotlib.lines import Line2D  # noqa: E402
from matplotlib.patches import Circle, FancyArrowPatch, Rectangle  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
RUN = "/home/ubuntu/projects/ugrp/claude-work/20261127-colab/run/ugrp-b1h/runs"
FONT_FILE = "/usr/share/fonts/truetype/nanum/NanumGothic.ttf"
Z95 = 1.959963984540054
C_LEADER, C_TEAM, C_OWN, C_HMAS, C_GREY = "#257DE0", "#F47230", "#00B894", "#8E44AD", "#7F8C8D"
BOX_COL = {"blue": "#2F5DA8", "red": "#D1453B", "green": "#3A9D5D", "orange": "#F09A2E", "purple": "#7E57C2"}
BOX_KO = {"blue": "파", "red": "빨", "green": "초", "orange": "주", "purple": "보"}
SNAPSHOT = datetime.now().strftime("%Y-%m-%d %H:%M")
AUDIT = []


class GlyphWatch(logging.Handler):
    """Collects matplotlib missing-glyph warnings; any hit makes the run fail."""

    def __init__(self):
        super().__init__(level=logging.WARNING)
        self.hits = []

    def emit(self, record):
        text = record.getMessage()
        if "missing from" in text:
            self.hits.append(text)


GLYPHS = GlyphWatch()
logging.getLogger().addHandler(GLYPHS)

font_manager.fontManager.addfont(FONT_FILE)
plt.rcParams.update({
    "font.family": "NanumGothic", "font.size": 7.5, "axes.titlesize": 7.5, "axes.labelsize": 7,
    "xtick.labelsize": 6.5, "ytick.labelsize": 6.5, "legend.fontsize": 6.5, "axes.unicode_minus": False,
    "axes.spines.top": False, "axes.spines.right": False, "pdf.fonttype": 42, "ps.fonttype": 42,
})


def audit(msg):
    AUDIT.append(msg)
    print(msg, flush=True)


def wilson(k, n):
    if n == 0:
        return float("nan"), float("nan")
    p = k / n
    z2 = Z95 * Z95
    den = 1 + z2 / n
    centre = (p + z2 / (2 * n)) / den
    half = Z95 * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / den
    # floating-point rounding can leave the bound a hair inside p at k = 0 or k = n; clamp so p stays inside
    lo, hi = max(0.0, centre - half), min(1.0, centre + half)
    return min(lo, p), max(hi, p)


def load_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def cell(name, folders, *, model, max_tokens, horizon, seeds=None):
    """Finished episodes of one cell, one row per env seed."""
    rows, owner = [], {}
    for folder in folders:
        csv_path = os.path.join(RUN, folder, "episodes.csv")
        if not os.path.isfile(csv_path):
            audit(f"[{name}] {folder}: no episodes.csv, 0 rows used")
            continue
        asg = load_json(os.path.join(RUN, folder, "assignments.json"))
        used = dropped_ms = dropped_open = 0
        with open(csv_path, newline="", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                if "model service" in r["success_failure"]:
                    dropped_ms += 1
                    continue
                if r["finished"] != "True":
                    dropped_open += 1
                    continue
                if model not in r["model"]:
                    raise SystemExit(f"[{name}] {folder}: model {r['model']!r} is not {model!r}")
                if int(r["max_output_tokens"]) != max_tokens:
                    raise SystemExit(f"[{name}] {folder}: max_output_tokens {r['max_output_tokens']} != {max_tokens}")
                if int(asg[r["episode_id"]]["horizon"]) != horizon:
                    raise SystemExit(f"[{name}] {folder}: horizon is not {horizon}")
                seed = int(r["env_seed"])
                if seeds is not None and seed not in seeds:
                    continue
                if seed in owner:
                    raise SystemExit(f"[{name}] env seed {seed} is in both {owner[seed]} and {folder}")
                owner[seed] = folder
                used += 1
                rows.append({"cell": name, "folder": folder, "episode_id": r["episode_id"], "seed": seed,
                             "success": r["success"] == "True", "success_failure": r["success_failure"],
                             "completion_tokens": int(float(r["completion_tokens"])),
                             "dir": os.path.join(RUN, folder, "episodes", r["episode_id"])})
        audit(f"[{name}] {folder}: planned {len(asg)}, used {used}, "
              f"dropped model-service {dropped_ms}, dropped unfinished {dropped_open}")
    return sorted(rows, key=lambda e: e["seed"])


def planned(folders):
    return sum(len(load_json(os.path.join(RUN, f, "assignments.json"))) for f in folders)


def summary(eps, folders):
    k = sum(1 for e in eps if e["success"])
    n = len(eps)
    lo, hi = wilson(k, n)
    return {"k": k, "n": n, "rate": k / n if n else float("nan"), "lo": lo, "hi": hi,
            "folders": ";".join(folders), "planned": planned(folders),
            "seeds": " ".join(str(e["seed"]) for e in eps)}


def attempts(eps):
    out, no_output = [], 0
    for e in eps:
        with open(os.path.join(e["dir"], "client-calls.jsonl"), encoding="utf-8") as fh:
            for line in fh:
                if '"finish"' not in line:
                    continue
                d = json.loads(line)
                if d.get("event") != "finish":
                    continue
                if d.get("output_tokens") is None:
                    no_output += 1
                    continue
                out.append((int(d["output_tokens"]), int(d["max_tokens"])))
    return out, no_output


def truncation(eps, folders):
    att, no_output = attempts(eps)
    cut = sum(1 for o, m in att if o >= m - 5)
    n = len(att)
    lo, hi = wilson(cut, n)
    return {"cut": cut, "n": n, "rate": cut / n if n else float("nan"), "lo": lo, "hi": hi,
            "median": statistics.median([o for o, _ in att]) if att else float("nan"),
            "episodes": len(eps), "no_output_events": no_output, "folders": ";".join(folders),
            "planned": planned(folders)}


def cost_of(eps, folders):
    total = sum(e["completion_tokens"] for e in eps)
    k = sum(1 for e in eps if e["success"])
    return {"episodes": len(eps), "k": k, "total": total,
            "per_success": total / k if k else float("nan"), "folders": ";".join(folders),
            "seeds": " ".join(str(e["seed"]) for e in eps)}


# ---------------------------------------------------------------- cell definitions (from the run folder names)
MODELS = [
    dict(key="super", title="Super (120B-A12B)", model="nemotron-3.5-super",
         leader={3: ["rd1-super-1x3-CMAS", "rdx-super-1x3-CMAS"], 6: ["rd1-super-2x3-CMAS", "rdx-super-2x3-CMAS"],
                 9: ["rd1-super-3x3-CMAS", "rdx-super-3x3-CMAS"], 12: ["rd1-super-4x3-CMAS"]},
         group={9: ["rd1-super-3x3-GROUP"], 12: ["rd1-super-4x3-GROUP"]},
         own={9: ["rd1-super-3x3-OWN"], 12: ["rd1-super-4x3-OWN"]}),
    dict(key="ultra", title="Ultra (550B-A55B)", model="nemotron-3-ultra",
         leader={3: ["rd1-ultra-1x3-CMAS"], 6: ["rd1-ultra-2x3-CMAS"], 9: ["rd1-ultra-3x3-CMAS"],
                 12: ["rd1-ultra-4x3-CMAS"]},
         group={12: ["rd1-ultra-4x3-GROUP"]}, own={12: ["rd1-ultra-4x3-OWN"]}),
    dict(key="gemma31b", title="Gemma 4 31B", model="gemma-4-31b",
         leader={3: ["rd1-gemma31b-1x3-CMAS"], 6: ["rd1-gemma31b-2x3-CMAS"], 9: ["rd1-gemma31b-3x3-CMAS"],
                 12: ["rd1-gemma31b-4x3-CMAS"]},
         group={12: ["rd1-gemma31b-4x3-GROUP"]}, own={12: ["rd1-gemma31b-4x3-OWN"]}),
    dict(key="gemma26b", title="Gemma 4 26B-A4B", model="gemma-4-26b",
         leader={3: ["rd1-gemma26b-1x3-CMAS"], 6: ["rd1-gemma26b-2x3-CMAS"], 9: ["rd1-gemma26b-3x3-CMAS"],
                 12: ["rd1-gemma26b-4x3-CMAS"]},
         group={9: ["rd1-gemma26b-3x3-GROUP"], 12: ["rd1-gemma26b-4x3-GROUP"]},
         own={9: ["rd1-gemma26b-3x3-OWN"], 12: ["rd1-gemma26b-4x3-OWN"]}),
    dict(key="bolt", title="Bolt E4B", model="nemotron-3.5-bolt",
         leader={3: ["rd1-bolt-1x3-CMAS"], 6: ["rd1-bolt-2x3-CMAS"], 9: ["rd1-bolt-3x3-CMAS"],
                 12: ["rd1-bolt-4x3-CMAS"]},
         group={9: ["rd1-bolt-3x3-GROUP"], 12: ["rd1-bolt-4x3-GROUP"]},
         own={9: ["rd1-bolt-3x3-OWN"], 12: ["rd1-bolt-4x3-OWN"]}),
]
SUPER = MODELS[0]
SUPER_TRUNC_12 = ["rd1-super-4x3-CMAS", "rd1m-super-4x3-CMAS"]          # maps 0-29 for the 12-robot leader point
BUDGET = [  # (label, output limit in tokens, folders, seeds)
    ("8k", 8192, ["rdo8-super-4x3-CMAS"]),
    ("16k", 16384, ["rd1-super-4x3-CMAS"]),
    ("24k", 24576, ["rdo24-super-4x3-CMAS"]),
    ("32k", 32768, ["rdo32b-super-4x3-CMAS", "rd1o32-super-4x3-CMAS"]),
]
BUDGET_EXTRA = [  # (label, output limit, folders, horizon)
    ("생각 예산 8k", 16384, ["rltb8k-super-4x3-CMAS"], 5),
    ("한 걸음 계획 (H=1)", 16384, ["rlh1-super-4x3-CMAS"], 1),
]
COST = [  # (label, output limit, folders, horizon, colour style)
    ("팀장\n16k", 16384, ["rd1-super-4x3-CMAS"], 5, "leader16"),
    ("팀장\n24k", 24576, ["rdo24-super-4x3-CMAS"], 5, "leader24"),
    ("팀장\n32k", 32768, ["rdo32b-super-4x3-CMAS", "rd1o32-super-4x3-CMAS"], 5, "leader32"),
    ("생각 예산\n8k", 16384, ["rltb8k-super-4x3-CMAS"], 5, "think8k"),
    ("한 걸음\n계획", 16384, ["rlh1-super-4x3-CMAS"], 1, "h1"),
    ("3대씩\n나누기", 16384, ["rd1-super-4x3-GROUP"], 5, "group"),
    ("로봇별\n작성", 16384, ["rd1-super-4x3-OWN"], 5, "own"),
]
CONTAIN = {
    "natural": ("자연 발생 블록 실패 (판 12개)", [
        ("블록만 멈춤\n(ctn-control)", ["ctn-control-super-4x3-GROUP"]),
        ("전원 정지\n(ctn-allidle)", ["ctn-allidle-super-4x3-GROUP"])]),
    "injected": ("주입한 블록 실패 (판 6개)", [
        ("블록만 멈춤\n(rfu-local)", ["rfu-local-super-4x3-GROUP"]),
        ("전원 정지\n(rfu-all-idle)", ["rfu-all-idle-super-4x3-GROUP"])]),
}
ENV_FOLDER, ENV_EPISODE = "rd1-super-4x3-GROUP", "4x3_GROUP-g3_static_env0"


# ---------------------------------------------------------------- data
def build_data():
    D = {"scale": {}, "trunc": {}, "budget": {}, "budget_extra": {}, "cost": {}, "contain": {}}
    for m in MODELS:
        for robots, folders in sorted(m["leader"].items()):
            eps = cell(f"fig1 {m['key']} leader {robots}", folders, model=m["model"], max_tokens=16384, horizon=5)
            D["scale"][(m["key"], "팀장 구조", robots)] = summary(eps, folders)
        for struct, table in (("3대씩 나누기", m["group"]), ("로봇별 작성", m["own"])):
            for robots, folders in sorted(table.items()):
                eps = cell(f"fig1 {m['key']} {struct} {robots}", folders, model=m["model"], max_tokens=16384, horizon=5)
                D["scale"][(m["key"], struct, robots)] = summary(eps, folders)
    # fig 2: Super 16k truncation and median output tokens per attempt
    for robots, folders in sorted(SUPER["leader"].items()):
        use = SUPER_TRUNC_12 if robots == 12 else folders
        eps = cell(f"fig2 super leader {robots}", use, model=SUPER["model"], max_tokens=16384, horizon=5)
        D["trunc"][("팀장 구조", robots)] = truncation(eps, use)
    for struct, table in (("3대씩 나누기", SUPER["group"]), ("로봇별 작성", SUPER["own"])):
        for robots, folders in sorted(table.items()):
            eps = cell(f"fig2 super {struct} {robots}", folders, model=SUPER["model"], max_tokens=16384, horizon=5)
            D["trunc"][(struct, robots)] = truncation(eps, folders)
    # fig 3: Super 12 robots, leader success vs per-call output limit (maps 0-11)
    for label, limit, folders in BUDGET:
        eps = cell(f"fig3 {label}", folders, model="nemotron-3.5-super", max_tokens=limit, horizon=5, seeds=set(range(12)))
        D["budget"][label] = dict(summary(eps, folders), limit=limit)
    for label, limit, folders, hz in BUDGET_EXTRA:
        eps = cell(f"fig3 {label}", folders, model="nemotron-3.5-super", max_tokens=limit, horizon=hz, seeds=set(range(12)))
        D["budget_extra"][label] = dict(summary(eps, folders), limit=limit, horizon=hz)
    # fig 4: total output tokens per success, maps 0-11 (failures included)
    for label, limit, folders, hz, style in COST:
        eps = cell(f"fig4 {label.replace(chr(10), ' ')}", folders, model="nemotron-3.5-super", max_tokens=limit,
                   horizon=hz, seeds=set(range(12)))
        D["cost"][label] = dict(cost_of(eps, folders), limit=limit, style=style, folders_list=folders)
    # fig 5: containment pairs
    for key, (title, arms) in CONTAIN.items():
        D["contain"][key] = {"title": title, "arms": []}
        for arm_label, folders in arms:
            eps = cell(f"fig5 {key} {arm_label.splitlines()[-1]}", folders, model="nemotron-3.5-super",
                       max_tokens=16384, horizon=5)
            D["contain"][key]["arms"].append((arm_label, summary(eps, folders)))
    D["env"] = env_round()
    return D


def load_state(base, step):
    return load_json(os.path.join(base, "pg_state", f"pg_state{step}.json"))


def env_round():
    base = os.path.join(RUN, ENV_FOLDER, "episodes", ENV_EPISODE)
    ep = load_json(os.path.join(base, "episode.json"))
    rl = ep["round_log"][0]
    assert rl["planning_round"] == 1 and rl["first_step"] == 1, rl["planning_round"]
    k = rl["effective_steps"]
    assert rl["plans_executed"] == k
    plan = rl["proposed_plans"][:k]
    before = {s: load_state(base, s) for s in range(1, k + 1)}
    start, after = before[1], load_state(base, k + 1)
    checks = {c["call"]: c for c in rl["checks"]}
    calls = []
    for n in range(1, 6):
        d = load_json(os.path.join(base, "calls", f"{n:05d}.json"))
        assert d["planning_round"] == 1
        ok = [a for a in d["attempts"] if a.get("kind") == "ok"]
        raw = ok[-1]["raw_output"] if ok else None
        calls.append({"number": n, "speaker": d["speaker"], "attempt_kinds": [a.get("kind") for a in d["attempts"]],
                      "status": checks[n]["status"], "group_dropped": bool(checks[n].get("group_dropped")),
                      "repair": bool(checks[n].get("repair")), "rejected": checks[n].get("rejected_actions", {}),
                      "raw_accepted": raw})
    arrows = []
    for s, joint in enumerate(plan, start=1):
        state = before[s]
        for actor, act in joint.items():
            ar, ac = (float(v) for v in re.match(r"Agent\[([\d.]+), ([\d.]+)\]$", actor).groups())
            actor_key = f"{ar:.1f}_{ac:.1f}"
            m = re.match(r"move\((box_\w+), (door|square)\[([\d.]+), ([\d.]+)\]\)$", act)
            t = re.match(r"move\((box_\w+), (target_\w+)\)$", act)
            if m:
                box, dr, dc = m.group(1), float(m.group(3)), float(m.group(4))
                dst, kind = (dc, dr), m.group(2)
            elif t:
                box, dst, kind = t.group(1), (ac, ar), "target"
            else:
                raise SystemExit(f"unparsed action {act!r}")
            if box in state.get(actor_key, []):
                src, src_key = (ac, ar), actor_key
            else:
                hits = [key for key, items in state.items() if not is_room(key)
                        and any(i.split("@")[0] == box and i.endswith("@" + actor_key) for i in items)]
                if len(hits) != 1:
                    raise SystemExit(f"step {s}: source of {box} for {actor} not found")
                src, src_key = plot_xy(hits[0]), hits[0]
            arrows.append({"step": s, "actor": actor, "action": act, "box": box, "kind": kind,
                           "src": src, "src_key": src_key, "dst": dst})
    return {"k": k, "start": start, "after": after, "plan": plan, "calls": calls, "arrows": arrows,
            "rounds_meta": {"planning_round": 1, "first_step": 1, "effective_steps": k, "plans_executed": rl["plans_executed"],
                            "stop_reason": rl["stop_reason"]}}


def is_room(key):
    r, c = key.split("_")
    return r.endswith(".5") and c.endswith(".5")


def plot_xy(key):
    r, c = (float(v) for v in key.split("_"))
    return c, r


# ---------------------------------------------------------------- CSV outputs
def write_csv(name, header, rows):
    path = os.path.join(HERE, name)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(list(header) + ["snapshot"])
        for row in rows:
            w.writerow(list(row) + [SNAPSHOT])
    audit(f"wrote {name} ({len(rows)} rows)")


def fmt_rate(x):
    return "" if x != x else f"{x:.4f}"


def write_csvs(D):
    rows = []
    for (mk, struct, robots), s in sorted(D["scale"].items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][2])):
        rows.append(("fig_scale", dict((m["key"], m["title"]) for m in MODELS)[mk], struct, robots, s["k"], s["n"],
                     s["planned"], fmt_rate(s["rate"]), fmt_rate(s["lo"]), fmt_rate(s["hi"]), s["folders"], s["seeds"]))
    write_csv("fig_scale.csv", ["figure", "model", "structure", "robots", "successes", "episodes_used", "episodes_planned",
                                "rate", "wilson95_lo", "wilson95_hi", "folders", "env_seeds"], rows)
    rows = []
    for (struct, robots), t in sorted(D["trunc"].items(), key=lambda kv: (kv[0][0], kv[0][1])):
        rows.append(("fig_trunc", struct, robots, t["cut"], t["n"], fmt_rate(t["rate"]), fmt_rate(t["lo"]),
                     fmt_rate(t["hi"]), f"{t['median']:.1f}", t["episodes"], t["no_output_events"], t["folders"]))
    write_csv("fig_trunc.csv", ["figure", "structure", "robots", "truncated_attempts", "attempts", "share_truncated",
                                "wilson95_lo", "wilson95_hi", "median_output_tokens", "episodes_used",
                                "finish_without_output", "folders"], rows)
    rows = []
    for label, s in D["budget"].items():
        rows.append(("fig_budget", "팀장 구조", label, s["limit"], s["k"], s["n"], fmt_rate(s["rate"]),
                     fmt_rate(s["lo"]), fmt_rate(s["hi"]), s["folders"], s["seeds"]))
    for label, s in D["budget_extra"].items():
        rows.append(("fig_budget", label, label, s["limit"], s["k"], s["n"], fmt_rate(s["rate"]),
                     fmt_rate(s["lo"]), fmt_rate(s["hi"]), s["folders"], s["seeds"]))
    write_csv("fig_budget.csv", ["figure", "series", "label", "output_limit_tokens", "successes", "episodes_used",
                                 "rate", "wilson95_lo", "wilson95_hi", "folders", "env_seeds"], rows)
    rows = []
    for label, c in D["cost"].items():
        rows.append(("fig_cost", label.replace("\n", " "), c["limit"], c["episodes"], c["k"], c["total"],
                     f"{c['per_success']:.0f}", c["folders"], c["seeds"]))
    write_csv("fig_cost.csv", ["figure", "label", "output_limit_tokens", "episodes_used", "successes",
                               "total_completion_tokens", "completion_tokens_per_success", "folders", "env_seeds"], rows)
    rows = []
    for key, block in D["contain"].items():
        for arm_label, s in block["arms"]:
            rows.append(("fig_contain", key, arm_label.replace("\n", " "), s["k"], s["n"], s["planned"],
                         fmt_rate(s["rate"]), fmt_rate(s["lo"]), fmt_rate(s["hi"]), s["folders"]))
    write_csv("fig_contain.csv", ["figure", "panel", "arm", "successes", "episodes_used", "episodes_planned", "rate",
                                  "wilson95_lo", "wilson95_hi", "folders"], rows)
    env = D["env"]
    rows = []
    for key in sorted(env["start"], key=lambda x: (not is_room(x), x)):
        rows.append(("fig_env", "board_before_step1", key, "|".join(env["start"][key]), "", "", ""))
    for key in sorted(env["after"], key=lambda x: (not is_room(x), x)):
        rows.append(("fig_env", f"board_after_step{env['k']}", key, "|".join(env["after"][key]), "", "", ""))
    for a in env["arrows"]:
        rows.append(("fig_env", "executed_action", f"step{a['step']}", a["actor"], a["action"], a["src_key"],
                     f"{a['kind']}:{a['dst'][0]:g},{a['dst'][1]:g}"))
    for c in env["calls"]:
        rows.append(("fig_env", "round1_call", f"call{c['number']}", c["speaker"], c["status"],
                     "|".join(c["attempt_kinds"]), json.dumps(c["raw_accepted"], ensure_ascii=False)))
    write_csv("fig_env.csv", ["figure", "kind", "key", "detail_1", "detail_2", "detail_3", "detail_4"], rows)
    write_csv("fig_structure.csv", ["structure", "robots_per_call_g", "calls_per_round_formula", "calls_N6", "calls_N12",
                                    "note"], [
        ("팀장 구조", "N", "1", 1, 1, "one writer plans for all N robots"),
        ("3대씩 나누기", "3", "N/3", 6 // 3, 12 // 3, "one writer per block of 3 robots; later blocks see earlier plans"),
        ("로봇별 작성", "1", "N", 6, 12, "one writer per robot; later robots see earlier plans"),
        ("팀장+확인", "N", "1+N (+1 revision on objection)", 1 + 6, 1 + 12,
         "robots with an action in the plan check it once; check calls are at most N"),
        ("대화형", "1 (turns)", "up to 4N (4 sweeps over N robots)", 4 * 6, 4 * 12,
         "sweeps stop early when a robot submits EXECUTE"),
    ])


# ---------------------------------------------------------------- figures
LABEL_MODE = {"팀장 구조": "above", "3대씩 나누기": "below_left", "로봇별 작성": "above_right"}


def place_label(ax, x, y, text, color, mode, fontsize=4.9):
    offset, ha, va = {"above": ((0, 3), "center", "bottom"),
                      "below_left": ((-4, -3), "right", "top"),
                      "above_right": ((4, 3), "left", "bottom")}[mode]
    ax.annotate(text, (x, y), xytext=offset, textcoords="offset points", ha=ha, va=va,
                fontsize=fontsize, color=color)


def draw_rate(ax, pts, color, marker, struct, dx=0.0, with_line=True, fs=5.6):
    """pts: list of (robots, summary). Lines join only adjacent measured sizes; no gap is bridged."""
    pts = sorted(pts, key=lambda p: p[0])
    xs = [r + dx for r, _ in pts]
    if with_line:
        for i in range(len(pts) - 1):
            (r1, s1), (r2, s2) = pts[i], pts[i + 1]
            if r2 == r1 + 3:
                ax.plot([xs[i], xs[i + 1]], [s1["rate"], s2["rate"]], color=color, lw=0.9, zorder=2)
    for x, (r, s) in zip(xs, pts):
        ax.errorbar([x], [s["rate"]], yerr=[[s["rate"] - s["lo"]], [s["hi"] - s["rate"]]], fmt=marker, color=color,
                    ms=3.6, elinewidth=0.8, capsize=1.6, capthick=0.8, zorder=3)
        anchor = s["lo"] if LABEL_MODE[struct] == "below_left" else s["hi"]
        place_label(ax, x, anchor, f"{s['k']}/{s['n']}", color, LABEL_MODE[struct], fontsize=fs)


def fig_scale(D, path):
    fig, axes = plt.subplots(3, 2, figsize=(6.3, 7.0))
    fig.subplots_adjust(left=0.09, right=0.99, top=0.95, bottom=0.06, wspace=0.28, hspace=0.42)
    for ax, m in zip(axes.flat, MODELS):
        leader = [(r, D["scale"][(m["key"], "팀장 구조", r)]) for r in sorted(m["leader"])]
        draw_rate(ax, leader, C_LEADER, "o", "팀장 구조", dx=0.0)
        for struct, color, marker, dx, table in (("3대씩 나누기", C_TEAM, "s", -0.9, m["group"]),
                                                  ("로봇별 작성", C_OWN, "^", 0.9, m["own"])):
            pts = [(r, D["scale"][(m["key"], struct, r)]) for r in sorted(table)]
            if pts:
                draw_rate(ax, pts, color, marker, struct, dx=dx)
        ax.set_title(m["title"], fontsize=7.2)
        ax.set_xlim(1.0, 15.4)
        ax.set_ylim(-0.03, 1.16)
        ax.set_xticks([3, 6, 9, 12])
        ax.set_yticks([0, 0.5, 1.0])
        ax.set_yticklabels(["0%", "50%", "100%"])
        ax.grid(axis="y", color="#E3E5E8", lw=0.5, zorder=0)
    for ax in axes[:, 0]:
        ax.set_ylabel("성공률")
    for ax in axes[-1, :]:
        ax.set_xlabel("로봇 수 N")
    leg = axes.flat[5]
    leg.axis("off")
    handles = [Line2D([], [], color=C_LEADER, marker="o", ms=3.6, lw=0.9, label="팀장 구조"),
               Line2D([], [], color=C_TEAM, marker="s", ms=3.6, lw=0.9, label="3대씩 나누기"),
               Line2D([], [], color=C_OWN, marker="^", ms=3.6, lw=0.9, label="로봇별 작성")]
    leg.legend(handles=handles, loc="upper left", frameon=False, fontsize=6.8)
    leg.text(0.0, 0.42, "점: 끝난 판의 성공률. 막대: 95% 윌슨 구간.\n"
             "라벨: 성공/끝난 판 수. 3대씩 나누기와 로봇별 작성은\n"
             "9대와 12대의 칸만 그렸고, 가로로 조금 밀어 그렸다.\n"
             "측정하지 않은 칸은 그리지 않았다.", fontsize=6.3, va="top", transform=leg.transAxes)
    fig.savefig(path, bbox_inches="tight", pad_inches=0.02)
    plt.close(fig)


def fig_trunc(D, path):
    fig, (ax_a, ax_b) = plt.subplots(1, 2, figsize=(6.3, 2.75))
    fig.subplots_adjust(left=0.10, right=0.99, top=0.88, bottom=0.17, wspace=0.28)
    series = (("팀장 구조", C_LEADER, "o", 0.0, [3, 6, 9, 12]),
              ("3대씩 나누기", C_TEAM, "s", -0.9, [9, 12]),
              ("로봇별 작성", C_OWN, "^", 0.9, [9, 12]))
    for struct, color, marker, dx, robots in series:
        pts = [(r, D["trunc"][(struct, r)]) for r in robots if (struct, r) in D["trunc"]]
        xs = [r + dx for r, _ in pts]
        if len(pts) > 1:
            ax_a.plot(xs, [t["rate"] for _, t in pts], color=color, lw=0.9, zorder=2)
            ax_b.plot(xs, [t["median"] for _, t in pts], color=color, lw=0.9, zorder=2)
        for x, (r, t) in zip(xs, pts):
            ax_a.errorbar([x], [t["rate"]], yerr=[[t["rate"] - t["lo"]], [t["hi"] - t["rate"]]], fmt=marker,
                          color=color, ms=3.6, elinewidth=0.8, capsize=1.6, capthick=0.8, zorder=3)
            anchor = t["lo"] if LABEL_MODE[struct] == "below_left" else t["hi"]
            place_label(ax_a, x, anchor, f"{t['cut']}/{t['n']}", color, LABEL_MODE[struct], fontsize=5.6)
            ax_b.plot([x], [t["median"]], marker=marker, color=color, ms=3.6, zorder=3)
            place_label(ax_b, x, t["median"], f"{t['median']:,.0f}\n(n={t['n']})", color, LABEL_MODE[struct],
                        fontsize=5.0)
    ax_a.set_title("(a) 잘린 호출의 비율", fontsize=7.2)
    ax_a.set_ylabel("잘린 호출 비율")
    ax_a.set_ylim(-0.03, 1.12)
    ax_a.set_yticks([0, 0.5, 1.0])
    ax_a.set_yticklabels(["0%", "50%", "100%"])
    ax_b.set_title("(b) 호출당 출력 토큰의 중앙값", fontsize=7.2)
    ax_b.set_ylabel("출력 토큰 (중앙값)")
    ax_b.axhline(16384, color="#444444", lw=0.8, ls="--", zorder=1)
    ax_b.text(1.25, 16384 + 450, "출력 한도 16,384", fontsize=5.8, color="#444444", ha="left", va="bottom")
    ax_b.set_ylim(0, 19500)
    ax_b.set_yticks([0, 4000, 8000, 12000, 16384])
    ax_b.set_yticklabels(["0", "4k", "8k", "12k", "16k"])
    for ax in (ax_a, ax_b):
        ax.set_xlim(1.0, 15.4)
        ax.set_xticks([3, 6, 9, 12])
        ax.set_xlabel("로봇 수 N")
        ax.grid(axis="y", color="#E3E5E8", lw=0.5, zorder=0)
    handles = [Line2D([], [], color=C_LEADER, marker="o", ms=3.6, lw=0.9, label="팀장 구조 (Super 16k)"),
               Line2D([], [], color=C_TEAM, marker="s", ms=3.6, lw=0.9, label="3대씩 나누기"),
               Line2D([], [], color=C_OWN, marker="^", ms=3.6, lw=0.9, label="로봇별 작성")]
    ax_b.legend(handles=handles, loc="lower right", frameon=False, fontsize=6.0)
    fig.savefig(path, bbox_inches="tight", pad_inches=0.02)
    plt.close(fig)


def fig_budget(D, path):
    fig, ax = plt.subplots(figsize=(4.9, 2.9))
    fig.subplots_adjust(left=0.13, right=0.98, top=0.93, bottom=0.22)
    labels = [b[0] for b in BUDGET]
    xs = list(range(len(BUDGET)))
    for x, (label, _, _) in zip(xs, BUDGET):
        s = D["budget"][label]
        ax.errorbar([x], [s["rate"]], yerr=[[s["rate"] - s["lo"]], [s["hi"] - s["rate"]]], fmt="o", color=C_LEADER,
                    ms=4.2, elinewidth=0.9, capsize=2, capthick=0.9, zorder=3)
        ax.annotate(f"{s['k']}/{s['n']}", (x, s["hi"]), xytext=(0, 3), textcoords="offset points", ha="center",
                    va="bottom", fontsize=6.0, color=C_LEADER)
    ax.plot(xs, [D["budget"][l]["rate"] for l in labels], color=C_LEADER, lw=0.9, zorder=2)
    extra = [("생각 예산 8k", 4.6, "D"), ("한 걸음 계획 (H=1)", 5.7, "s")]
    for label, x, marker in extra:
        s = D["budget_extra"][label]
        ax.errorbar([x], [s["rate"]], yerr=[[s["rate"] - s["lo"]], [s["hi"] - s["rate"]]], fmt=marker, color=C_LEADER,
                    ms=4.0, elinewidth=0.9, capsize=2, capthick=0.9, zorder=3, mfc="white")
        ax.annotate(f"{s['k']}/{s['n']}", (x, s["hi"]), xytext=(0, 3), textcoords="offset points", ha="center",
                    va="bottom", fontsize=6.0, color=C_LEADER)
    ax.axvline(3.9, color="#999999", ls=":", lw=0.8)
    ax.set_xticks(xs + [x for _, x, _ in extra])
    ax.set_xticklabels(labels + ["생각 예산\n8k (출력 16k)", "한 걸음 계획\nH=1 (출력 16k)"], fontsize=6.0)
    ax.set_xlim(-0.5, 6.2)
    ax.set_ylim(-0.03, 1.14)
    ax.set_yticks([0, 0.5, 1.0])
    ax.set_yticklabels(["0%", "50%", "100%"])
    ax.set_ylabel("팀장 구조 성공률")
    ax.set_xlabel("결정당 출력 한도 (토큰)")
    ax.grid(axis="y", color="#E3E5E8", lw=0.5, zorder=0)
    ax.set_title("Super 12대, 지도 0-11 (끝난 12판)", fontsize=7.2)
    fig.savefig(path, bbox_inches="tight", pad_inches=0.02)
    plt.close(fig)


def fig_cost(D, path):
    style_col = {"leader16": (C_LEADER, 0.40, None), "leader24": (C_LEADER, 0.68, None),
                 "leader32": (C_LEADER, 1.0, None), "think8k": (C_LEADER, 0.85, "//"),
                 "h1": (C_LEADER, 0.85, ".."), "group": (C_TEAM, 1.0, None), "own": (C_OWN, 1.0, None)}
    fig, ax = plt.subplots(figsize=(6.3, 2.9))
    fig.subplots_adjust(left=0.09, right=0.99, top=0.90, bottom=0.25)
    items = list(D["cost"].items())
    for i, (label, c) in enumerate(items):
        color, alpha, hatch = style_col[c["style"]]
        val = c["per_success"] / 1000
        ax.bar(i, val, width=0.62, color=color, alpha=alpha, hatch=hatch, edgecolor=color if hatch else "none", lw=0.4,
               zorder=2)
        ax.text(i, val + 18, f"{val:,.0f}k", ha="center", va="bottom", fontsize=6.3)
    ax.set_xticks(range(len(items)))
    ax.set_xticklabels([f"{label}\n성공 {c['k']}/{c['episodes']}" for label, c in items], fontsize=6.0)
    ax.set_ylim(0, 1080)
    ax.set_ylabel("성공 한 번당 출력 토큰 (천)")
    ax.grid(axis="y", color="#E3E5E8", lw=0.5, zorder=0)
    ax.set_title("지도 0-11, 실패한 판 포함 총 출력 토큰 / 성공 판 수 (Super 12대)", fontsize=7.2)
    fig.savefig(path, bbox_inches="tight", pad_inches=0.02)
    plt.close(fig)


def fig_contain(D, path):
    fig, axes = plt.subplots(1, 2, figsize=(6.3, 2.7), gridspec_kw=dict(wspace=0.42))
    fig.subplots_adjust(left=0.11, right=0.99, top=0.88, bottom=0.25)
    colors = [C_TEAM, C_GREY]
    for ax, key in zip(axes, ("natural", "injected")):
        block = D["contain"][key]
        for i, (arm_label, s) in enumerate(block["arms"]):
            ax.bar(i, s["rate"], width=0.55, color=colors[i], zorder=2)
            ax.errorbar([i], [s["rate"]], yerr=[[s["rate"] - s["lo"]], [s["hi"] - s["rate"]]], fmt="none",
                        ecolor="#222222", elinewidth=0.9, capsize=2.2, capthick=0.9, zorder=3)
            ax.text(i, s["hi"] + 0.03, f"{s['k']}/{s['n']}", ha="center", va="bottom", fontsize=6.4)
        ax.set_xticks([0, 1])
        ax.set_xticklabels([a[0] for a in block["arms"]], fontsize=6.0)
        ax.set_ylim(0, 1.17)
        ax.set_yticks([0, 0.5, 1.0])
        ax.set_yticklabels(["0%", "50%", "100%"])
        ax.set_title(block["title"], fontsize=7.0)
        ax.grid(axis="y", color="#E3E5E8", lw=0.5, zorder=0)
    axes[0].set_ylabel("성공률")
    fig.savefig(path, bbox_inches="tight", pad_inches=0.02)
    plt.close(fig)


def draw_board(ax, state, rows=4, cols=3, arrows=None, rounded_title=None):
    ax.set_xlim(-0.1, cols + 0.1)
    ax.set_ylim(rows + 0.1, -0.1)
    ax.set_aspect("equal")
    ax.axis("off")
    for r in range(rows):
        for c in range(cols):
            ax.add_patch(Rectangle((c, r), 1, 1, fc="#F3F4F6", ec="#7B808A", lw=0.6, zorder=1))
            ax.text(c + 0.05, r + 0.05, f"{r + 0.5:.1f},{c + 0.5:.1f}", fontsize=4.5, color="#4A4F57",
                    ha="left", va="top", zorder=5)
            ax.add_patch(Circle((c + 0.5, r + 0.5), 0.06, fc="#1E1E1E", ec="none", zorder=4))
            items = state[f"{r + 0.5:.1f}_{c + 0.5:.1f}"]
            n = len(items)
            span = 0.19 * (n - 1)
            for i, it in enumerate(items):
                x = c + 0.5 - span / 2 + 0.19 * i
                y = r + 0.80
                if it.startswith("box_"):
                    colour = it[4:]
                    ax.add_patch(Rectangle((x - 0.08, y - 0.08), 0.16, 0.16, fc=BOX_COL[colour], ec="white", lw=0.3, zorder=3))
                    ax.text(x, y, BOX_KO[colour], fontsize=5.2, color="white", ha="center", va="center", zorder=6)
                elif it.startswith("target_"):
                    colour = it[7:]
                    ax.add_patch(Circle((x, y), 0.07, fc="white", ec=BOX_COL[colour], lw=0.9, zorder=3))
                else:
                    raise SystemExit(f"unknown room item {it!r}")
    for r in range(rows):
        for c in range(cols):
            doors = []
            if r + 1 < rows:
                doors.append((f"{r + 1.0:.1f}_{c + 0.5:.1f}", c + 0.5, r + 1.0))
            if c + 1 < cols:
                doors.append((f"{r + 0.5:.1f}_{c + 1.0:.1f}", c + 1.0, r + 0.5))
            for key, x, y in doors:
                if key not in state:
                    raise SystemExit(f"door key {key} missing from board state")
                items = state[key]
                if not items:
                    ax.add_patch(Rectangle((x - 0.1, y - 0.1), 0.2, 0.2, fc="white", ec="#666666", lw=0.5,
                                           ls=(0, (2, 1)), zorder=2))
                for it in items:
                    base, _, recip = it.partition("@")
                    colour = base[4:]
                    rr, cc = (float(v) for v in recip.split("_"))
                    ax.plot([x, cc], [y, rr], ls=":", lw=0.6, color="#555555", zorder=2)
                    ax.add_patch(Rectangle((x - 0.1, y - 0.1), 0.2, 0.2, fc=BOX_COL[colour], ec="white", lw=0.3, zorder=3))
                    ax.text(x, y, BOX_KO[colour], fontsize=5.2, color="white", ha="center", va="center", zorder=6)
    for a in arrows or []:
        colour = BOX_COL[a["box"][4:]]
        if a["kind"] == "target":
            ax.plot([a["dst"][0]], [a["dst"][1]], marker="*", ms=6.5, color=colour, mec="white", mew=0.4, zorder=8)
            mx, my = a["dst"][0] + 0.25, a["dst"][1] - 0.25
        else:
            ax.add_patch(FancyArrowPatch(a["src"], a["dst"], arrowstyle="-|>", mutation_scale=6, lw=1.1, color=colour,
                                         shrinkA=2.5, shrinkB=2.5, zorder=7))
            mx, my = (a["src"][0] + a["dst"][0]) / 2, (a["src"][1] + a["dst"][1]) / 2
        ax.text(mx, my, str(a["step"]), fontsize=4.8, ha="center", va="center", zorder=9,
                bbox=dict(boxstyle="circle,pad=0.12", fc="white", ec="none", alpha=0.9))


def fig_env(D, path):
    env = D["env"]
    fig = plt.figure(figsize=(6.3, 3.9))
    ax_a = fig.add_axes([0.005, 0.06, 0.265, 0.84])
    ax_b = fig.add_axes([0.305, 0.0, 0.385, 1.0])
    ax_c = fig.add_axes([0.725, 0.06, 0.265, 0.84])
    ax_a.set_title("(a) 시작 보드 (단계 1 전)", fontsize=7)
    draw_board(ax_a, env["start"])
    ax_c.set_title(f"(c) 라운드 실행 후 (단계 1-{env['k']} 실행)", fontsize=7)
    draw_board(ax_c, env["after"], arrows=env["arrows"])
    ax_b.set_xlim(0, 1)
    ax_b.set_ylim(0, 1)
    ax_b.axis("off")
    ax_b.text(0.0, 0.995, "(b) 한 라운드의 계획", fontsize=7, va="top")
    y = 0.955
    order = [
        ("호출 1 · 팀 1 (행 0.5)", C_TEAM),
        ("호출 2 · 팀 2 (행 1.5)", C_TEAM),
        ("호출 3 · 팀 3 (행 2.5)", C_TEAM),
        ("호출 4 · 팀 4 (행 3.5)", C_TEAM),
    ]
    calls = {c["number"]: c for c in env["calls"]}

    def block(title, body_lines, colour, top):
        lines = [title] + body_lines
        txt = "\n".join(lines)
        t = ax_b.text(0.0, top, txt, fontsize=5.9, va="top", ha="left", linespacing=1.25,
                      bbox=dict(boxstyle="round,pad=0.42", fc="white", ec=colour, lw=0.9))
        return top - (len(lines) * 0.026 + 0.045)

    def plan_lines(raw):
        compact = json.dumps(json.loads(raw), ensure_ascii=False)
        return textwrap.wrap(compact, width=52, break_long_words=True, break_on_hyphens=False)

    c1, c2, c3, c4, c5 = calls[1], calls[2], calls[3], calls[4], calls[5]
    y = block("호출 1 · 팀 1 (행 0.5): 1회 시도에 승인",
              ["원문 계획 (공백만 줄임):"] + plan_lines(c1["raw_accepted"]), C_TEAM, y)
    y = block("호출 2 · 팀 2 (행 1.5): 출력 한도 3회 잘림",
              ["시도 3회 모두 잘림. 이 팀은 이번 라운드 행동 없음."], C_TEAM, y)
    y = block("호출 3 · 팀 3 (행 2.5): 출력 한도 3회 잘림",
              ["시도 3회 모두 잘림. 이 팀은 이번 라운드 행동 없음."], C_TEAM, y)
    rej = ", ".join(f"{k}: {v}" for k, v in c4["rejected"].items())
    y = block("호출 4 · 팀 4 (행 3.5): 실행 불가 행동",
              [f"계획의 행동이 실행 불가: {rej}",
               "수정 호출 5 승인. 원문 계획:"] + plan_lines(c5["raw_accepted"]), C_TEAM, y)
    block("실행: 단계 1-5 전부 (5/5). 호출 2와 3의 행은 행동 없이 쉼.", [], C_GREY, y - 0.005)
    fig.savefig(path, bbox_inches="tight", pad_inches=0.02)
    plt.close(fig)
    audit(f"env figure: {len(env['arrows'])} executed moves, {env['k']} steps, board after = pg_state{env['k'] + 1}")


# ---------------------------------------------------------------- text versus data
def text_checks(D):
    rows = []

    def add(where, claim, text_value, data_value, note=""):
        if data_value is None:
            status = "not computed"
            data_value = ""
        elif text_value == data_value:
            status = "match"
        else:
            status = "mismatch"
        rows.append((where, claim, text_value, data_value, status, note))

    def frac(s):
        return f"{s['k']}/{s['n']}"

    def pct(x):
        return f"{round(100 * x)}%"

    S = D["scale"]
    add("4.1 표 tab:leader-size", "Super 3대 팀장", "12/12", frac(S[("super", "팀장 구조", 3)]))
    add("4.1 표 tab:leader-size", "Super 6대 팀장", "10/12", frac(S[("super", "팀장 구조", 6)]))
    add("4.1 표 tab:leader-size", "Super 9대 팀장", "8/12", frac(S[("super", "팀장 구조", 9)]))
    add("4.1 표 tab:leader-size", "Super 12대 팀장", "3/12", frac(S[("super", "팀장 구조", 12)]))
    add("4.1 표 tab:leader-size", "Ultra 3대 팀장", "측정 안 함", frac(S[("ultra", "팀장 구조", 3)]),
        "rd1-ultra-1x3-CMAS has finished rows; the text says not measured")
    add("4.1 표 tab:leader-size", "Ultra 6대 팀장", "12/12", frac(S[("ultra", "팀장 구조", 6)]))
    add("4.1 표 tab:leader-size", "Ultra 9대 팀장", "9/11", frac(S[("ultra", "팀장 구조", 9)]),
        f"planned {S[('ultra', '팀장 구조', 9)]['planned']}")
    add("4.1 표 tab:leader-size", "Ultra 12대 팀장", "1/12", frac(S[("ultra", "팀장 구조", 12)]))
    add("4.1 표 tab:leader-size", "Gemma 31B 3/6/9/12대 팀장", "12/12, 12/12, 12/12, 10/12",
        ", ".join(frac(S[("gemma31b", "팀장 구조", r)]) for r in (3, 6, 9, 12)))
    add("4.1 표 tab:twelve", "Super 12대 팀장/3대씩/로봇별", "3/12, 12/12, 12/12",
        ", ".join(frac(S[("super", s, 12)]) for s in ("팀장 구조", "3대씩 나누기", "로봇별 작성")))
    add("4.1 표 tab:twelve", "Ultra 12대 팀장/3대씩/로봇별", "1/12, 9/9, 3/3",
        ", ".join(frac(S[("ultra", s, 12)]) for s in ("팀장 구조", "3대씩 나누기", "로봇별 작성")),
        "GROUP and OWN here are the rd1-ultra-4x3 folders")
    add("4.1 표 tab:twelve", "Gemma 26B 12대 팀장/3대씩/로봇별", "8/12, 10/10, 9/9",
        ", ".join(frac(S[("gemma26b", s, 12)]) if (("gemma26b", s, 12) in S) else "-"
                  for s in ("팀장 구조", "3대씩 나누기", "로봇별 작성")))
    add("4.1 표 tab:twelve", "Gemma 31B 12대 팀장/3대씩/로봇별", "10/12, 10/10, 4/4",
        ", ".join(frac(S[("gemma31b", s, 12)]) if (("gemma31b", s, 12) in S) else "-"
                  for s in ("팀장 구조", "3대씩 나누기", "로봇별 작성")))
    add("4.1 표 tab:twelve", "Bolt 12대 팀장/3대씩/로봇별", "3/12, 5/6, 3/3",
        ", ".join(frac(S[("bolt", s, 12)]) for s in ("팀장 구조", "3대씩 나누기", "로봇별 작성")))
    # Table tab:supermaps (folders rd1m, rfu-confirm)
    m_cmap = cell("check 12-29 leader", ["rd1m-super-4x3-CMAS"], model="nemotron-3.5-super", max_tokens=16384, horizon=5)
    m_grp = cell("check 12-29 GROUP", ["rd1m-super-4x3-GROUP"], model="nemotron-3.5-super", max_tokens=16384, horizon=5)
    c16 = cell("check 30-41 leader 16k", ["rfu-confirm-16k-super-4x3-CMAS"], model="nemotron-3.5-super", max_tokens=16384, horizon=5)
    c32 = cell("check 30-41 leader 32k", ["rfu-confirm-32k-super-4x3-CMAS"], model="nemotron-3.5-super", max_tokens=32768, horizon=5)
    c3 = cell("check 30-41 GROUP", ["rfu-confirm-team3-super-4x3-GROUP"], model="nemotron-3.5-super", max_tokens=16384, horizon=5)
    s_m_cmap, s_m_grp = summary(m_cmap, ["rd1m-super-4x3-CMAS"]), summary(m_grp, ["rd1m-super-4x3-GROUP"])
    s_c16, s_c32 = summary(c16, ["rfu-confirm-16k-super-4x3-CMAS"]), summary(c32, ["rfu-confirm-32k-super-4x3-CMAS"])
    s_c3 = summary(c3, ["rfu-confirm-team3-super-4x3-GROUP"])
    add("4.1 표 tab:supermaps", "지도 12-29 팀장 16k", "5/18", frac(s_m_cmap))
    add("4.1 표 tab:supermaps", "지도 12-29 3대씩 나누기", "7/7", frac(s_m_grp),
        "text says only 7 finished at the time")
    add("4.1 표 tab:supermaps", "지도 0-29 누적 팀장 16k", "8/30",
        f"{SUPER_CUM(D)[0]}/{SUPER_CUM(D)[1]}")
    add("4.1 표 tab:supermaps", "지도 0-29 누적 3대씩 나누기", "19/19",
        f"{SUPER_CUM(D, group=True)[0]}/{SUPER_CUM(D, group=True)[1]}")
    add("4.1 표 tab:supermaps", "지도 30-41 팀장 16k", "3/12", frac(s_c16))
    add("4.1 표 tab:supermaps", "지도 30-41 팀장 32k", "12/12", frac(s_c32))
    add("4.1 표 tab:supermaps", "지도 30-41 3대씩 나누기", "10/10", frac(s_c3))
    # 4.2 truncation
    T = D["trunc"]
    add("4.2 본문", "3대 팀장 호출 출력 중앙값", "5.6k", f"{T[('팀장 구조', 3)]['median'] / 1000:.1f}k")
    add("4.2 본문", "3대 팀장 잘림", "4%", pct(T[("팀장 구조", 3)]["rate"]))
    add("4.2 본문", "6대 팀장 잘림", "60%", pct(T[("팀장 구조", 6)]["rate"]))
    add("4.2 본문", "9대 팀장 잘림", "65%", pct(T[("팀장 구조", 9)]["rate"]))
    add("4.2 본문", "12대 팀장 잘림 (호출 427회)", "84%", pct(T[("팀장 구조", 12)]["rate"]),
        f"attempts {T[('팀장 구조', 12)]['n']} (maps 0-29)")
    add("4.2 본문", "12대 팀장 호출 수", "427", str(T[("팀장 구조", 12)]["n"]))
    rd1_only = truncation(cell("check rd1-only 12", ["rd1-super-4x3-CMAS"], model="nemotron-3.5-super",
                               max_tokens=16384, horizon=5), ["rd1-super-4x3-CMAS"])
    add("4.2 표 tab:trunc", "Super 12대 잘림 (표; 본문 84%와 같은 양)", "85%", pct(T[('팀장 구조', 12)]['rate']),
        f"pooled maps 0-29 ({T[('팀장 구조', 12)]['n']} attempts). 85% reproduces only with rd1 alone ({rd1_only['n']} attempts, {pct(rd1_only['rate'])})")
    for model, label, folders in (("ultra", "Ultra 12대 잘림 (표)", ["rd1-ultra-4x3-CMAS"]),
                                  ("gemma26b", "Gemma 26B 12대 잘림 (표)", ["rd1-gemma26b-4x3-CMAS"]),
                                  ("gemma31b", "Gemma 31B 12대 잘림 (표)", ["rd1-gemma31b-4x3-CMAS"])):
        mm = next(x for x in MODELS if x["key"] == model)
        t = truncation(cell(f"check {model} trunc 12", folders, model=mm["model"], max_tokens=16384, horizon=5), folders)
        text = {"ultra": "97%", "gemma26b": "5%", "gemma31b": "0%"}[model]
        add("4.2 표 tab:trunc", label, text, pct(t["rate"]), f"attempts {t['n']}")
    g_rd1 = T[("3대씩 나누기", 12)]
    g_pool = truncation(cell("check GROUP 12 pooled", ["rd1-super-4x3-GROUP", "rd1m-super-4x3-GROUP"],
                             model="nemotron-3.5-super", max_tokens=16384, horizon=5),
                        ["rd1-super-4x3-GROUP", "rd1m-super-4x3-GROUP"])
    add("4.2 본문", "12대 블록장 잘림 (3대씩 나누기)", "37%",
        f"{pct(g_rd1['rate'])} (rd1 only, {g_rd1['n']} attempts); "
        f"{pct(g_pool['rate'])} (rd1+rd1m, {g_pool['n']} attempts)")
    # 4.4 containment and injected
    C = D["contain"]
    inj_idle = C["injected"]["arms"][1][1]
    inj_local = C["injected"]["arms"][0][1]
    add("4.4 본문 (주입)", "주입 판: 전원 정지", "3/6", frac(inj_idle))
    add("4.4 본문 (주입)", "주입 판: 블록만 멈춤 (기준)", "6/6", frac(inj_local))
    nat_idle = C["natural"]["arms"][1][1]
    nat_ctrl = C["natural"]["arms"][0][1]
    add("4.4 본문 (자연)", "자연 실패 판: 전원 정지", "4/9", frac(nat_idle),
        "folder counts are all 12 maps; a 9-episode subset rule is not in the text or the folder")
    add("4.4 본문 (자연)", "자연 실패 판: 블록만 멈춤 (기준)", "7/7", frac(nat_ctrl), "same note")
    h2 = cell("check HMAS-2 12", ["rd1-super-4x3-HMAS-2"], model="nemotron-3.5-super", max_tokens=16384, horizon=5)
    add("4.4 본문", "팀장+확인 12대", "1/10", frac(summary(h2, ["rd1-super-4x3-HMAS-2"])),
        "folder planned 12, finished rows shown")
    # 4.5 costs
    K = D["cost"]
    for label, text in (("팀장\n16k", "818k"), ("팀장\n24k", "180k"), ("팀장\n32k", "151k"),
                        ("생각 예산\n8k", "149k"), ("한 걸음\n계획", "196k"), ("3대씩\n나누기", "736k"),
                        ("로봇별\n작성", "950k")):
        add("4.5 표 tab:costs", f"성공당 출력 토큰 {label.replace(chr(10), ' ')}", text,
            f"{round(K[label]['per_success'] / 1000)}k", f"successes {K[label]['k']}/{K[label]['episodes']}")
    for label, text in (("팀장\n16k", "3/12"), ("팀장\n24k", "12/12"), ("팀장\n32k", "12/12"),
                        ("생각 예산\n8k", "12/12"), ("한 걸음\n계획", "12/12"), ("3대씩\n나누기", "12/12"),
                        ("로봇별\n작성", "12/12")):
        add("4.5 표 tab:costs", f"성공 {label.replace(chr(10), ' ')}", text,
            f"{K[label]['k']}/{K[label]['episodes']}")
    add("4.5 표 tab:costs", "팀장 8k 성공 (rdo8)", "0/12",
        frac(summary(cell("check 8k", ["rdo8-super-4x3-CMAS"], model="nemotron-3.5-super", max_tokens=8192, horizon=5,
                          seeds=set(range(12))), ["rdo8-super-4x3-CMAS"])))
    # 4.1 abstract statements about 12-robot Team-3 and 32k
    add("초록", "32k 팀장 12대 성공", "12/12", frac(D["budget"]["32k"]))
    add("초록", "3대씩 나누기 12대 성공 (지도 0-11 짝)", "12/12", frac(S[("super", "3대씩 나누기", 12)]))
    path = os.path.join(HERE, "text_vs_data.csv")
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["where", "claim", "text_value", "data_value", "status", "note", "snapshot"])
        for row in rows:
            w.writerow(list(row) + [SNAPSHOT])
    mismatches = [r for r in rows if r[4] == "mismatch"]
    audit(f"wrote text_vs_data.csv: {len(rows)} claims, {len(mismatches)} mismatches, "
          f"{sum(1 for r in rows if r[4] == 'match')} matches, {sum(1 for r in rows if r[4] == 'not computed')} not computed")
    for r in mismatches:
        audit(f"  MISMATCH {r[0]} | {r[1]} | text {r[2]} | data {r[3]} | {r[5]}")


def SUPER_CUM(D, group=False):
    """0-29 cumulative for Super 12 robots, leader 16k or GROUP (rd1 0-11 plus rd1m 12-29)."""
    if group:
        a = D["scale"][("super", "3대씩 나누기", 12)]
        b = summary(cell("check cum group", ["rd1m-super-4x3-GROUP"], model="nemotron-3.5-super",
                         max_tokens=16384, horizon=5), ["rd1m-super-4x3-GROUP"])
    else:
        a = D["scale"][("super", "팀장 구조", 12)]
        b = summary(cell("check cum leader", ["rd1m-super-4x3-CMAS"], model="nemotron-3.5-super",
                         max_tokens=16384, horizon=5), ["rd1m-super-4x3-CMAS"])
    return a["k"] + b["k"], a["n"] + b["n"]


def main():
    D = build_data()
    write_csvs(D)
    fig_scale(D, os.path.join(HERE, "fig_scale.pdf"))
    audit("wrote fig_scale.pdf")
    fig_trunc(D, os.path.join(HERE, "fig_trunc.pdf"))
    audit("wrote fig_trunc.pdf")
    fig_budget(D, os.path.join(HERE, "fig_budget.pdf"))
    audit("wrote fig_budget.pdf")
    fig_cost(D, os.path.join(HERE, "fig_cost.pdf"))
    audit("wrote fig_cost.pdf")
    fig_contain(D, os.path.join(HERE, "fig_contain.pdf"))
    audit("wrote fig_contain.pdf")
    fig_env(D, os.path.join(HERE, "fig_env.pdf"))
    audit("wrote fig_env.pdf")
    text_checks(D)
    if GLYPHS.hits:
        for h in GLYPHS.hits:
            print("GLYPH:", h)
        sys.exit(3)
    audit(f"done at {SNAPSHOT}")


if __name__ == "__main__":
    main()
