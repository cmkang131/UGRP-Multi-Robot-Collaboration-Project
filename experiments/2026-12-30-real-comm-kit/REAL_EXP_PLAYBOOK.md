# Dec 31 Fast-Track Runbook — Green-Room Multi-Robot `CMAS vs OWN`

> **Stack**: Live-Verified Green-Room Skills (`green_room_skill.py`: carpet doorway handover + AprilTag 36h11 final sign placement, `--color red|blue|yellow|green`) + NVIDIA NIM (`nvidia/nemotron-3-nano-omni-30b-a3b-reasoning`, live-healthy ~0.4–1.2 s) + Wrist Camera. No overhead camera required.

```bash
KIT="${KIT:-$(pwd)}"   # path to this experiment kit directory
PY="${PY:-python3}"
SSH_CFG="${SSH_CFG:-$HOME/.ssh/ugrp_robots.conf}"
RAS1_IP="${RAS1_IP:-<RAS1_IP>}"
RAS2_IP="${RAS2_IP:-<RAS2_IP>}"
```

---

## Step 0 — Physical Setup, Signs & NIM Healthcheck
1. **Wall signs (tape vertically, bottom edge ~5 cm above floor)**:
   - **AprilTag 36h11 (80 mm, recommended)**: print `markers/apriltag36h11_id0_1_2_80mm_A4.pdf` (3 pages: `ID 0 / 1 / 2`, 80 mm tag with 116 mm cut-guide box, A4 **100% actual size**; 120 mm version also in `markers/apriltag36h11_id0_1_2_120mm_A4.pdf`).
   - **2-robot (`ras1,ras2`, `--sign-ids 1,2`)**: Room 1 (`ras1`) → Doorway 1|2 handover (`sign1`) → Room 2 (`ras2`) → **`AprilTag ID 2`** destination (`sign2`).
   - **3-robot (`ras1,ras2,ugrp1`, `--sign-ids 0,1,2`)**: Room 1 → Doorway 1|2 (`sign0`) → Room 2 → Doorway 2|3 (`sign1`) → Room 3 → **`AprilTag ID 2`** destination (`sign2`).
2. **Power on robots** with charged 2S batteries (**`>= 6850 mV`** cutoff) and confirm Tailscale online.
3. **Quick NIM healthcheck**:
   ```bash
   $PY "$KIT/run_real_comm_exp.py" --check-nim
   ```

---

## Step 1 — Fleet Preflight, Sync & Server Startup
```bash
# Check-only first (zero writes, zero motion):
bash "$KIT/preflight_fleet.sh"

# Sync server files + green-room configs + Stage 2 bundle, stop ugrp-camera, restore Auto WB=1, start servers:
bash "$KIT/preflight_fleet.sh" --apply --start-servers
```
Confirm active robots show **`ONLINE | IDLE | BATTERY >= 6850 mV | AUTO_WB=1 | SERVER=UP | GO`**.

---

## Step 2 — Quick Skill Smoke Commands (`--color red` or `blue`)
*(Add `--dry-run` first for zero motion; remove `--dry-run` for live hardware.)*

```bash
# 1) Pick + Doorway Handover (ras1, carpet doorway detector)
$PY "$KIT/green_room_skill.py" pick-and-door-place --rig ras1 --color blue --door-detector carpet \
  --host "$RAS1_IP" --ssh-target ras1 --ssh-config "$SSH_CFG" \
  --calibration "$KIT/configs/ras1_green_20261223.json" --direction left \
  --min-battery-mv 6850 --out-dir "$KIT/runs/smoke_ras1_door"

# 2) Pick + AprilTag 36h11 Final Sign Place (ras2 -> ID 2, s4 <= 2400 enforced)
$PY "$KIT/green_room_skill.py" pick-and-sign-place --rig ras2 --color blue \
  --host "$RAS2_IP" --ssh-target ras2 --ssh-config "$SSH_CFG" \
  --calibration "$KIT/configs/ras2_green_oof_v2.json" --sign 2 --marker-dict apriltag36h11 \
  --min-battery-mv 6850 --out-dir "$KIT/runs/smoke_ras2_sign2"
```

---

## Step 3 — Live `CMAS vs OWN` Experiments (`--skill-mode mixed --marker-dict apriltag36h11`)
`--skill-mode mixed` (default) automatically runs **`pick-and-door-place --door-detector carpet`** on inter-room handovers and **`pick-and-sign-place --marker-dict apriltag36h11`** on the final destination step!

### A. 2-Robot (`ras1,ras2`, `--sign-ids 1,2`)
```bash
OUT="$KIT/runs/live_2r_20261231"
COMMON="--robots ras1,ras2 --sign-ids 1,2 --color blue --skill-backend green_room --skill-mode mixed --marker-dict apriltag36h11 --planner nemotron --out $OUT"

# Baseline (none)
$PY "$KIT/run_real_comm_exp.py" --mode cmas --fault none         $COMMON
$PY "$KIT/run_real_comm_exp.py" --mode own  --fault none         $COMMON

# Link Drop (drop_r2)
$PY "$KIT/run_real_comm_exp.py" --mode cmas --fault drop_r2      $COMMON
$PY "$KIT/run_real_comm_exp.py" --mode own  --fault drop_r2      $COMMON

# Mid-Trial Re-Tasking (order_change)
$PY "$KIT/run_real_comm_exp.py" --mode cmas --fault order_change $COMMON
$PY "$KIT/run_real_comm_exp.py" --mode own  --fault order_change $COMMON

# Build comparison table
$PY "$KIT/run_real_comm_exp.py" --aggregate "$OUT" && cat "$OUT/comparison_table.md"
```

### B. 3-Robot (`ras1,ras2,ugrp1`, `--sign-ids 0,1,2`)
```bash
OUT="$KIT/runs/live_3r_20261231"
COMMON="--robots ras1,ras2,ugrp1 --sign-ids 0,1,2 --color red --skill-backend green_room --skill-mode mixed --marker-dict apriltag36h11 --planner nemotron --out $OUT"

$PY "$KIT/run_real_comm_exp.py" --mode cmas --fault none         $COMMON
$PY "$KIT/run_real_comm_exp.py" --mode own  --fault none         $COMMON
$PY "$KIT/run_real_comm_exp.py" --mode cmas --fault drop_r2      $COMMON
$PY "$KIT/run_real_comm_exp.py" --mode own  --fault drop_r2      $COMMON
$PY "$KIT/run_real_comm_exp.py" --mode cmas --fault order_change $COMMON
$PY "$KIT/run_real_comm_exp.py" --mode own  --fault order_change $COMMON

$PY "$KIT/run_real_comm_exp.py" --aggregate "$OUT" && cat "$OUT/comparison_table.md"
```

---

## Safety Invariants (Non-Negotiable)
| Check | Limit / Rule |
|---|---|
| Battery floor | **`>= 6850 mV`** (hard abort below cutoff) |
| `ras2` / `ugrp1` `s4` | **`s4 <= 2400`** across ALL poses (`ras1` `offset_pwm=-100`, raw `s4 <= 2400`) |
| Carrying gripper | **Never call `init_servos`** while carrying (`s1 <= 1700` preserved) |
| White balance | `red` pick = `3800 K`; `blue`/`yellow` pick, doorway/sign search & `finally` = **`Auto WB=1`** |
| Secrets | `~/.config/nvidia/api_key` read per request, never printed or logged |
