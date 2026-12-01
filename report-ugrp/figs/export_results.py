#!/usr/bin/env python3
"""One row per run folder: results export for the paper v2 thread.

Reads RUN read-only (standard library only). The only file written is all_results.csv
next to this script. Nothing under RUN is touched.

Counting rules follow make_figs.py (cell, attempts, truncation, wilson, copied verbatim):
- A counted episode is an episodes.csv row with finished == "True" and no "model service"
  text in success_failure. Model-service rows are excluded and reported in
  excluded_model_service.
- open_runs = planned_runs - finished_runs - excluded_model_service. Planned runs are the
  entries of assignments.json. Open runs are in progress or not yet written to episodes.csv.
- total_calls = client-calls.jsonl "finish" events of counted episodes. Each finish event
  is one API call, including failed ones. calls_transport_error counts status
  "transport_error" (no output received). "response_error" finishes are almost all
  finish_reason "length" cuts. The totals equal episode.json api_calls (checked per episode).
- truncation_cut: an attempt (finish event with output_tokens) is cut when
  output_tokens >= max_tokens - 5, as make_figs.py. truncation_calls is the attempt count.
  truncation_finish_length counts finish_reason == "length" over the same episodes; it is
  the counter episode.json truncated_attempts uses. The two differ where a recorded
  max_tokens is not the cap actually hit (nano runs stop at 32768 with max_tokens 65536).
- total_output_tokens = sum of episodes.csv completion_tokens over counted episodes. When
  that field is blank (24 rfd2-nano-1x3 rows), the sum of finish-event output_tokens is used;
  the finish events that lack output_tokens are transport errors with no output.
- median_env_steps_success uses episodes.csv steps. It equals max_env_steps on every
  "environment step ceiling" row, so it is the env-step counter.

Settings come from run.json, assignments.json, invocations/*.json (envs selector) and the
sidecars think_budget.json, observation.json, intent.json, intent_controls.json,
far_maps.json, role_models.json, sensitivity.json. A setting with no record is written as
its code default, named in the cell: observation "full (default)" (obs_launch.py),
intent_mode "advised (default)" (intent_launch.py), containment "stock (no containment
overlay)" for a GROUP folder without a containment record (contain_launch.py adds the
overlay only with UGRP_BLOCK_FAILURE or injection), door_priority "off" and receiver_pause
"0" (sensitivity_launch.py is the only reader of those settings and writes sensitivity.json
when it runs; no run folder has one).

Robots = rows x cols of the size token (1x3=3 ... 6x3=18, and the same product rule for
the repro sizes 2x2, 2x4, 4x4, 4x8).

Run: python3 -I -B export_results.py
"""
import collections
import csv
import datetime
import glob
import json
import math
import os
import re
import statistics

HERE = os.path.dirname(os.path.abspath(__file__))
RUN = "/home/ubuntu/projects/ugrp/claude-work/20261127-colab/run/ugrp-b1h/runs"
OUT = os.path.join(HERE, "all_results.csv")
Z95 = 1.959963984540054
KST = datetime.timezone(datetime.timedelta(hours=9))

STRUCTURE = {
    "CMAS": "팀장 구조 (CMAS)",
    "GROUP": "3대씩 나누기 (GROUP)",
    "OWN": "로봇별 작성 (OWN)",
    "HMAS-2": "팀장+확인 (HMAS-2)",
    "GROUP-HMAS2": "3대씩 나누기+확인 (GROUP-HMAS2)",
    "DMAS": "대화형 (DMAS)",
    "INTENT": "방침형 지휘 (INTENT)",
    "HMAS-1": "팀장+대화 (HMAS-1)",
}
GROUP_FRAMEWORKS = {"GROUP", "GROUP-HMAS2"}
MODEL_LABEL = {
    "nemotron-3.5-super-vl-120b-a12b": "Super",
    "nemotron-3-ultra-550b-a55b": "Ultra",
    "gemma-4-31b-it": "Gemma 31B",
    "gemma-4-26b-a4b-it": "Gemma 26B",
    "nemotron-3.5-bolt-e4b": "Bolt",
    "nemotron-3-nano-omni-30b-a3b-reasoning": "Nano",
    "nemotron-3.5-lightning-30b-a3b": "Lightning",
    "nemotron-3.5-super-vl:free": "Super (OpenRouter free)",
    "fake": "fake (scripted)",
}
# episodes.csv "providers" labels. The model-id prefix (nim/, gai/, or/, fake) is the
# primary source; a label that disagrees with it is counted as a parse note.
PROVIDER_LABEL = {"nvidia-nim": "nim", "google-ai-studio": "gai", "Nvidia": "or"}
COLUMNS = [
    "snapshot_kst", "folder", "model", "model_label", "provider", "model_note",
    "size", "robots", "framework_code", "structure", "map_set", "boxes_per_robot", "boxes_note",
    "handoff_capacity", "max_output_tokens", "reasoning_budget", "horizon", "observation",
    "stall_rounds", "containment_block_failure", "injected_failure", "intent_mode",
    "intent_cap_tokens", "door_priority", "receiver_pause", "envs_requested",
    "env_seed_range_planned", "planned_runs", "finished_runs", "excluded_model_service",
    "open_runs", "successes", "success_rate", "wilson95_lo", "wilson95_hi",
    "truncation_cut", "truncation_calls", "truncation_rate", "truncation_finish_length",
    "total_calls", "calls_transport_error", "median_calls_per_finished_episode",
    "total_output_tokens", "output_tokens_per_success", "median_env_steps_success",
    "failure_reasons", "scripted_episodes", "episode_json_files", "notes",
]


def wilson(k, n):
    """Copied from make_figs.py."""
    if n == 0:
        return float("nan"), float("nan")
    p = k / n
    z2 = Z95 * Z95
    den = 1 + z2 / n
    centre = (p + z2 / (2 * n)) / den
    half = Z95 * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / den
    lo, hi = max(0.0, centre - half), min(1.0, centre + half)
    return min(lo, p), max(hi, p)


def fmt(x, nd=4):
    """Same as make_figs.fmt_rate for nd=4; NaN and None print as blank."""
    if x is None or x != x:
        return ""
    return f"{x:.{nd}f}"


def load_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def sidecar(base, name):
    path = os.path.join(base, name)
    return load_json(path) if os.path.isfile(path) else None


def expand_seeds(spec):
    seeds = set()
    for part in str(spec).split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            lo, hi = part.split("-", 1)
            seeds.update(range(int(lo), int(hi) + 1))
        else:
            seeds.add(int(part))
    return seeds


def robots_of(size):
    m = re.fullmatch(r"(\d+)x(\d+)", size or "")
    return int(m.group(1)) * int(m.group(2)) if m else None


def model_tail(model):
    return (model or "").split("/")[-1]


def model_label(model):
    return MODEL_LABEL.get(model_tail(model), model or "")


def provider_of(model):
    model = model or ""
    return model.split("/")[0] if "/" in model else model


def scan_calls(path):
    """Counts make_figs.attempts() uses, plus finish-event totals.

    Returns (finish_events, attempts, no_output_events, bad_json_lines, length_events,
    transport_error_events). attempts is a list of (output_tokens, max_tokens) for finish
    events that carry output_tokens. length_events counts finish_reason == "length";
    transport_error_events counts status == "transport_error".
    """
    finishes, attempts, no_output, bad, length, transport = 0, [], 0, 0, 0, 0
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                bad += 1
                continue
            if d.get("event") != "finish":
                continue
            finishes += 1
            if d.get("finish_reason") == "length":
                length += 1
            if d.get("status") == "transport_error":
                transport += 1
            if d.get("output_tokens") is None:
                no_output += 1
                continue
            attempts.append((int(d["output_tokens"]), int(d["max_tokens"])))
    return finishes, attempts, no_output, bad, length, transport


def export_folder(folder, snapshot, problems):
    base = os.path.join(RUN, folder)
    notes = []
    rj = load_json(os.path.join(base, "run.json"))

    asg_path = os.path.join(base, "assignments.json")
    asg_raw = load_json(asg_path) if os.path.isfile(asg_path) else {}
    entries = list(asg_raw.values()) if isinstance(asg_raw, dict) else list(asg_raw)
    if not entries:
        notes.append("no assignments.json entries")
    planned = len(entries)
    sizes = sorted({e.get("size") for e in entries if e.get("size")})
    fws = sorted({e.get("framework") for e in entries if e.get("framework")})
    hzs = sorted({e.get("horizon") for e in entries if e.get("horizon") is not None})
    seeds = sorted({int(e["env_seed"]) for e in entries if e.get("env_seed") is not None})
    size = sizes[0] if len(sizes) == 1 else ";".join(sizes)
    fw = fws[0] if len(fws) == 1 else ";".join(fws)
    if len(sizes) != 1:
        notes.append(f"assignments sizes {sizes}")
    if len(fws) != 1:
        notes.append(f"assignments frameworks {fws}")
    m = re.search(r"(?:^|-)(\d+x\d+)(?=-)", folder)
    if m and size and m.group(1) != size:
        notes.append(f"folder size {m.group(1)} != assignments size {size}")
    if fw and not folder.endswith("-" + fw):
        notes.append(f"folder name lacks framework {fw}")
    if len(hzs) == 1 and rj.get("horizon") is not None and hzs[0] != rj.get("horizon"):
        notes.append("run.json horizon != assignments horizon")
    if seeds and len(set(seeds)) != seeds[-1] - seeds[0] + 1:
        notes.append("non-contiguous assignment seeds")
    env_range = f"{seeds[0]}-{seeds[-1]}" if seeds else ""
    seed_set = set(seeds)
    robots = robots_of(size)
    if robots is None:
        problems.append((folder, f"size {size!r} not parsed"))
    elif size not in ("1x3", "2x3", "3x3", "4x3", "5x3", "6x3"):
        notes.append(f"size {size} outside request list, robots by product rule")

    # requested seed selector from invocations (one value per folder, checked against assignments)
    env_sel = set()
    for path in glob.glob(os.path.join(base, "invocations", "*.json")):
        try:
            j = load_json(path)
        except (OSError, json.JSONDecodeError):
            problems.append((folder, f"bad invocation json {os.path.basename(path)}"))
            continue
        sel = j.get("selectors") if isinstance(j, dict) else None
        if isinstance(sel, dict) and sel.get("envs") is not None:
            env_sel.add(str(sel["envs"]))
    envs_requested = "|".join(sorted(env_sel))
    if len(env_sel) == 1 and seeds and expand_seeds(next(iter(env_sel))) != seed_set:
        notes.append("requested envs != assignment seeds")
    elif len(env_sel) > 1:
        notes.append(f"several envs selectors {sorted(env_sel)}")

    # map set and boxes per robot
    mapset = rj.get("map_set") or ""
    bpr = rj.get("boxes_per_robot")
    boxes_note = ""
    if mapset in ("scaled:far1", "scaled:far2"):
        boxes_note = f"{mapset.split(':')[1]} map (far_maps.json)"
        if sidecar(base, "far_maps.json") is None:
            notes.append("far map without far_maps.json")
    elif mapset == "legacy":
        boxes_note = "legacy map set"
    bpr_value = bpr
    if bpr is None and robots:
        box_counts = set()
        for p in sorted(glob.glob(os.path.join(base, "episodes", "*", "episode.json"))):
            ej0 = load_json(p)
            bc = ej0.get("box_count")
            if bc is None:
                bc = (ej0.get("map_assignment") or {}).get("box_count")
            if bc is not None:
                box_counts.add(bc)
        counts = sorted(box_counts)
        if len(counts) == 1:
            bpr_value = counts[0] / robots
            boxes_note = (boxes_note + "; " if boxes_note else "") + "boxes/robot = box_count/robots"
        elif counts:
            boxes_note = (boxes_note + "; " if boxes_note else "") + (
                f"box_count {counts[0]}-{counts[-1]} per map over {robots} robots "
                f"({counts[0] / robots:.2f}-{counts[-1] / robots:.2f} per robot, varies by seed; no single value)")

    # reasoning budget, observation, containment, injection, intent, door priority, pause
    tb = sidecar(base, "think_budget.json")
    reasoning_budget = str(tb.get("reasoning_budget")) if tb else "default"
    oj = sidecar(base, "observation.json")
    observation = oj.get("observation") if oj else "full (default)"
    cont = rj.get("containment")
    if fw in GROUP_FRAMEWORKS:
        contain_val = (cont or {}).get("block_failure") if cont else "stock (no containment overlay)"
    else:
        contain_val = "n/a (not GROUP)"
    if cont and cont.get("inject_block_failure"):
        inj = f"yes (round {cont.get('injection', {}).get('round')}, first block, empty reply)"
    else:
        inj = "no"
    if fw == "INTENT":
        ic = sidecar(base, "intent_controls.json")
        intent_mode = ic.get("intent_mode") if ic else "advised (default)"
        intent_cap = ic.get("intent_max_visible_tokens") if ic else None
        intent_cap = "" if intent_cap is None else intent_cap
        ij = sidecar(base, "intent.json")
        if ij and ij.get("writer_framework") not in (None, "OWN"):
            notes.append(f"intent writer_framework={ij.get('writer_framework')}")
    else:
        intent_mode, intent_cap = "n/a (not INTENT)", ""
    sens = sidecar(base, "sensitivity.json")
    if sens:
        door = sens.get("door_priority") or "off"
        pause = str(sens.get("receiver_pause", 0))
    else:
        door, pause = "off", "0"
    rm = sidecar(base, "role_models.json")
    model_note = ""
    if rm:
        model_note = f"mixed: leader={model_label(rm.get('leader'))}; member={model_label(rm.get('member'))}"
        notes.append("mixed-model run (role_models.json)")

    # episodes.csv
    csv_path = os.path.join(base, "episodes.csv")
    has_csv = os.path.isfile(csv_path)
    header, rows = [], []
    if has_csv:
        with open(csv_path, newline="", encoding="utf-8") as fh:
            rd = csv.DictReader(fh)
            header = rd.fieldnames or []
            rows = list(rd)
        if "env" not in header:
            notes.append("legacy episodes.csv schema (no env/handoff columns)")
    else:
        notes.append("no episodes.csv yet")
    ep_json_files = len(glob.glob(os.path.join(base, "episodes", "*", "episode.json")))
    if has_csv and ep_json_files != len(rows):
        notes.append(f"episode.json files {ep_json_files} != csv rows {len(rows)}")

    checks = collections.Counter()
    reasons = collections.Counter()
    seen_ids, seen_seeds = set(), collections.Counter()
    calls_per_ep, steps_ok = [], []
    cut_total = att_total = calls_total = length_total = transport_total = 0
    comp_total = successes = excluded = counted = scripted = unfinished = 0
    for r in rows:
        ep = (r.get("episode_id") or "").strip()
        if ep in seen_ids:
            checks["duplicate episode_id"] += 1
            continue
        seen_ids.add(ep)
        sf = r.get("success_failure") or ""
        if "model service" in sf:
            excluded += 1
            continue
        if r.get("finished") != "True":
            unfinished += 1
            continue
        try:
            succ = r.get("success") == "True"
            cblank = (r.get("completion_tokens") or "").strip() == ""
            comp = None if cblank else int(float(r["completion_tokens"]))
            steps_v = int(float(r["steps"])) if succ else None
            seed = int(r["env_seed"])
            mo_csv = int(r["max_output_tokens"]) if r.get("max_output_tokens") else None
        except (KeyError, TypeError, ValueError) as exc:
            checks[f"unparsable csv field ({type(exc).__name__})"] += 1
            problems.append((folder, f"{ep}: unparsable csv field {exc}"))
            continue
        counted += 1
        successes += succ
        if succ != (sf == "success"):
            checks["success flag disagrees with success_failure"] += 1
        if succ:
            steps_ok.append(steps_v)
        else:
            reasons[sf] += 1
        seen_seeds[seed] += 1
        if seed not in seed_set:
            checks["csv seed not in assignments"] += 1
        if r.get("usage_source") == "scripted":
            scripted += 1
        if mo_csv is not None and mo_csv != rj.get("max_output_tokens"):
            checks["csv max_output_tokens != run.json"] += 1
        if r.get("model") != rj.get("model"):
            checks["csv model != run.json model"] += 1
        label = r.get("providers") or ""
        if label and PROVIDER_LABEL.get(label, label) != provider_of(r.get("model")):
            checks[f"providers label {label!r} != model prefix"] += 1

        cpath = os.path.join(base, "episodes", ep, "client-calls.jsonl")
        if os.path.isfile(cpath):
            fin, atts, no_out, bad, length_n, transport = scan_calls(cpath)
        else:
            fin, atts, no_out, bad, length_n, transport = 0, [], 0, 0, 0, 0
            checks["counted episode without client-calls.jsonl"] += 1
        if bad:
            checks["bad json lines in client-calls"] += bad
        if no_out:
            checks["finish events without output_tokens (error calls)"] += no_out
        cut_here = sum(1 for o, mx in atts if o >= mx - 5)
        calls_per_ep.append(fin)
        calls_total += fin
        att_total += len(atts)
        cut_total += cut_here
        length_total += length_n
        transport_total += transport
        if cut_here != length_n:
            checks["truncation rules differ (output>=max-5 vs finish_reason=length)"] += 1
        if cblank:
            checks["completion_tokens blank in csv (filled from finish output_tokens)"] += 1
            comp = sum(o for o, _ in atts)
        comp_total += comp

        epath = os.path.join(base, "episodes", ep, "episode.json")
        if os.path.isfile(epath):
            ej = load_json(epath)
            if ej.get("api_calls") != fin:
                checks["api_calls != finish events"] += 1
            if ej.get("truncated_attempts") != length_n:
                checks["episode.json truncated_attempts != finish_reason=length"] += 1
            if not cblank and ej.get("completion_tokens") != comp:
                checks["episode.json completion_tokens != csv"] += 1
            if ej.get("success_failure") != sf:
                checks["episode.json success_failure != csv"] += 1
        else:
            checks["counted episode without episode.json"] += 1

    for seed, c in seen_seeds.items():
        if c > 1:
            checks["duplicate env seed among counted rows"] += 1
    for name, c in sorted(checks.items()):
        notes.append(f"{name}={c}")
        problems.append((folder, f"{name}={c}"))

    open_runs = planned - counted - excluded
    if open_runs < 0:
        notes.append(f"csv counts exceed plan by {-open_runs}")
    if unfinished:
        notes.append(f"unfinished csv rows={unfinished}")
    if scripted:
        notes.append(f"scripted (fake model) episodes counted={scripted}")
    if fw not in STRUCTURE:
        notes.append(f"framework {fw} has no structure name")

    n = counted
    lo, hi = wilson(successes, n)
    rate = successes / n if n else float("nan")
    trunc_rate = cut_total / att_total if att_total else float("nan")
    med_calls = statistics.median(calls_per_ep) if calls_per_ep else float("nan")
    per_success = comp_total / successes if successes else float("nan")
    med_steps = statistics.median(steps_ok) if steps_ok else float("nan")
    if bpr_value is None:
        bpr_out = ""
    elif float(bpr_value).is_integer():
        bpr_out = f"{float(bpr_value):.1f}"
    else:
        bpr_out = f"{bpr_value:.4f}"

    return {
        "snapshot_kst": snapshot,
        "folder": folder,
        "model": rj.get("model", ""),
        "model_label": model_label(rj.get("model", "")),
        "provider": provider_of(rj.get("model", "")),
        "model_note": model_note,
        "size": size,
        "robots": robots if robots is not None else "",
        "framework_code": fw,
        "structure": STRUCTURE.get(fw, f"unmapped ({fw})"),
        "map_set": mapset,
        "boxes_per_robot": bpr_out,
        "boxes_note": boxes_note,
        "handoff_capacity": rj.get("handoff_capacity", ""),
        "max_output_tokens": rj.get("max_output_tokens", ""),
        "reasoning_budget": reasoning_budget,
        "horizon": rj.get("horizon", hzs[0] if len(hzs) == 1 else ""),
        "observation": observation,
        "stall_rounds": rj.get("max_stalled_rounds", ""),
        "containment_block_failure": contain_val,
        "injected_failure": inj,
        "intent_mode": intent_mode,
        "intent_cap_tokens": intent_cap,
        "door_priority": door,
        "receiver_pause": pause,
        "envs_requested": envs_requested,
        "env_seed_range_planned": env_range,
        "planned_runs": planned,
        "finished_runs": n,
        "excluded_model_service": excluded,
        "open_runs": open_runs,
        "successes": successes,
        "success_rate": fmt(rate),
        "wilson95_lo": fmt(lo),
        "wilson95_hi": fmt(hi),
        "truncation_cut": cut_total,
        "truncation_calls": att_total,
        "truncation_rate": fmt(trunc_rate),
        "truncation_finish_length": length_total,
        "total_calls": calls_total,
        "calls_transport_error": transport_total,
        "median_calls_per_finished_episode": "" if med_calls != med_calls else (
            int(med_calls) if float(med_calls).is_integer() else f"{med_calls:.1f}"),
        "total_output_tokens": comp_total,
        "output_tokens_per_success": fmt(per_success, 1),
        "median_env_steps_success": "" if med_steps != med_steps else (
            int(med_steps) if float(med_steps).is_integer() else f"{med_steps:.1f}"),
        "failure_reasons": "; ".join(f"{k}={v}" for k, v in reasons.most_common()),
        "scripted_episodes": scripted,
        "episode_json_files": ep_json_files,
        "notes": " | ".join(notes),
    }


def main():
    snapshot = datetime.datetime.now(KST).strftime("%Y-%m-%d %H:%M KST")
    entries = sorted(os.listdir(RUN))
    run_dirs = [d for d in entries if os.path.isfile(os.path.join(RUN, d, "run.json"))]
    skipped = [d for d in entries if os.path.isdir(os.path.join(RUN, d)) and d not in run_dirs]
    problems = []
    rows = [export_folder(d, snapshot, problems) for d in run_dirs]

    tmp = OUT + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=COLUMNS)
        w.writeheader()
        for row in rows:
            w.writerow(row)
    os.replace(tmp, OUT)

    def total(key):
        return sum(int(r[key]) for r in rows if str(r[key]).strip() != "")

    print(f"snapshot {snapshot}")
    print(f"run folders (with run.json): {len(run_dirs)}")
    print(f"skipped dirs without run.json: {len(skipped)} "
          f"(*.lock {sum(d.endswith('.lock') for d in skipped)}, "
          f"failed-launch {'failed-launch' in skipped}, lanes48 {'lanes48' in skipped}, "
          f"other {[d for d in skipped if not d.endswith('.lock') and d not in ('failed-launch', 'lanes48')]})")
    print(f"planned {total('planned_runs')}  finished {total('finished_runs')}  "
          f"excluded model service {total('excluded_model_service')}  open {total('open_runs')}  "
          f"successes {total('successes')}  total_calls {total('total_calls')}  "
          f"calls_transport_error {total('calls_transport_error')}  "
          f"truncation(output rule) {total('truncation_cut')}/{total('truncation_calls')}  "
          f"truncation(finish_reason=length) {total('truncation_finish_length')}")
    print(f"folders without episodes.csv: {sum('no episodes.csv yet' in r['notes'] for r in rows)}")
    kinds, where = collections.Counter(), collections.defaultdict(set)
    for folder, text in problems:
        kind = re.sub(r"^\S+: ", "", text)
        kind = re.sub(r"\d+", "N", re.sub(r"=\d+$", "", kind))
        kinds[kind] += 1
        where[kind].add(folder)
    for kind, c in kinds.most_common():
        print(f"note [{c}] {kind}: {len(where[kind])} folders, e.g. {sorted(where[kind])[:5]}")
    lagging = [r["folder"] for r in rows if "episode.json files" in r["notes"]]
    print(f"folders where episode.json count != csv rows: {len(lagging)}")
    print(f"wrote {OUT} ({len(rows)} rows)")


if __name__ == "__main__":
    main()
