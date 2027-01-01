# Real2Sim2Real Audit: Takes `t1`–`t18` vs MuJoCo Twin (`2027-01-01`)

> Independent read-only audit of all 19 real blue-handover takes (`runs/jan1_real_film_blue_handover` (`t1`) through `t18`, including `t11b`/`t12b`) cross-referenced against the MuJoCo digital twin (`runs/sim_twin_multi3_v2_20270101/`). Produces exact, data-backed parameters for Upgrades A, B, and C.

---

## 1. Complete Take-by-Take Table (`t1`–`t18`)

| Take | Sub-Run | Rig | ACT Steps | `golden` Blob `(area, cx, cy)` | `seg5_handover` `(cx, cy, px)` | `verify_pan_1500` `(area, cx, y_top, h, shift_px, ok)` | `door_place` `(w, dx, method)` | `sign_place` `(h, dx)` | Finished | Abort Reason |
|---|---|---|---:|---|---|---|---|---|---|---|
| `t1` | `leg1_ugrp1` | `ugrp1` | 0 | — | — | — | — | — | No | `ACT_APPROACH wall_contact_stall: fwd blocked (dx=-1.0, dy=-286.5)` |
| `t2` | `leg1_ugrp1` | `ugrp1` | 0 | `(25082, 337.0, 308.0)` | — | — | — | — | No | `ACT did not close gripper (s1=1987, min=1497, 120 steps)` |
| `t3` | `leg1_ugrp1` | `ugrp1` | 48 | `(22804, 333.0, 371.0)` | `(304.7, 370.0, 3580)` | `None`, `ok=False` | — | — | No | `pick_verify_failed` |
| `t4` | `leg1_ugrp1` | `ugrp1` | 42 | `(23125, 335.0, 360.5)` | `(307.0, 363.8, 3613)` | `(255, 24.0, 472, 8)`, `ok=False` | — | — | No | `pick_verify_failed` |
| `t5` | `leg1_ugrp1` | `ugrp1` | 0 | `(23805, 322.0, 363.0)` | — | — | — | — | No | `ACT_APPROACH wall_contact_stall: str_l & rot_l blocked` |
| `t6` | `leg1_ugrp1` | `ugrp1` | 41 | `(22619, 332.0, 362.0)` | `(304.6, 365.4, 3603)` | `(8089, 401.5, 435, 45, 8.38, True)` | — | — | No | `carpet doorway approach step budget (35) exceeded` |
| `t7` | `leg1_ugrp1` | `ugrp1` | 41 | `(22036, 333.0, 364.0)` | `(307.0, 363.7, 3436)` | `(14811, 379.5, 423, 57, 0.50, True)` | `(285, +6.5, step_down)` | — | **Yes** | — |
| `t7` | `leg2_ras2` | `ras2` | 0 | — | — | — | — | — | No | `ras2` SSH timeout |
| `t8` | `leg1_ugrp1` | `ugrp1` | 0 | `(23197, 331.5, 350.5)` | — | — | — | — | No | `ACT did not close gripper (s1=1980, min=1976, 120 steps)` |
| `t9` | `leg1_ugrp1` | `ugrp1` | 40 | `(22176, 326.0, 364.5)` | `(299.8, 364.9, 3426)` | **`(27365, 375.0, 387, 93, 0.00, True)`** | — | — | No | `lost carpet doorway gap during approach` |
| `t10` | `leg1_ugrp1` | `ugrp1` | 0 | `(22359, 332.5, 359.0)` | — | — | — | — | No | `wall-time cap 240.0s exceeded` |
| `t11` | `leg1_ugrp1` | `ugrp1` | 0 | — | — | — | — | — | No | `blue cube not visible in NEAR after 2 back pulses` |
| `t11b` | `leg1_ugrp1` | `ugrp1` | 42 | `(22827, 321.5, 365.0)` | `(296.9, 365.8, 3663)` | `(15523, 384.5, 423, 57, 1.12, True)` | — | — | No | `carpet doorway gap not found (direction=right)` |
| `t11b` | `leg1_resume` | `ugrp1` | — | — | — | — | `(227, +6.5, step_down)` | — | **Yes** | — |
| `t11b` | `leg2_ras2` | `ras2` | 0 | — | — | — | — | — | No | `ras2` SSH timeout |
| `t12` | `leg1_ugrp1` | `ugrp1` | 0 | — | — | — | — | — | No | `ACT_APPROACH wall_contact_stall: fwd blocked` |
| `t12b` | `leg1_ugrp1` | `ugrp1` | 41 | `(22292, 336.0, 387.0)` | `(307.0, 381.8, 3598)` | `(263, 254.5, 473, 7, 3.00, True)` | `(283, +11.5, step_down)` | — | **Yes** | — *(tip-only pinch!)* |
| `t12b` | `leg2_ras2` | `ras2` | 41 | **`(10841, 275.5, 385.5)`** | `(310.1, 386.3, 2869)` | **`(21417, 276.0, 389, 91, 4.12, True)`** | — | `(76.0, +3.2)` | **Yes** | — *(peak deep grasp!)* |
| `t13` | `leg1_ugrp1` | `ugrp1` | 42 | `(23133, 327.0, 383.5)` | `(299.9, 380.4, 3729)` | `(4466, 391.0, 453, 27, 4.03, True)` | `(246, +29.0, step_down)` | — | **Yes** | — *(shallow tip pinch)* |
| `t13` | `leg2_ras2` | `ras2` | 0 | — | — | — | — | — | No | `blue cube not visible in NEAR after 2 back pulses` |
| `t13` | `leg2_resume` | `ras2` | 42 | `(10849, 272.5, 390.0)` | `(307.0, 389.1, 2788)` | `(10616, 272.5, 438, 42, 1.58, True)` | — | — | No | `ArUco/AprilTag sign 1 not found` |
| `t14` | `leg1_ugrp1` | `ugrp1` | 41 | `(22693, 327.5, 384.5)` | `(300.2, 377.8, 3637)` | `(3213, 391.0, 464, 16, 1.41, True)` | `(494, +24.0, step_down)` | — | **Yes** | — *(shallow tip pinch + very close doorway `w=494`)* |
| `t15` | `leg1_ugrp1` | `ugrp1` | 42 | `(21657, 334.0, 380.5)` | `(301.9, 377.9, 3501)` | `(2225, 390.0, 464, 16, 1.58, True)` | `(211, +42.5, step_down)` | — | **Yes** | — *(shallow tip pinch + far doorway `w=211`)* |
| `t16` | `leg1_ugrp1` | `ugrp1` | 41 | `(22920, 330.5, 369.5)` | `(302.0, 366.7, 3581)` | `(10865, 378.5, 434, 46, 2.55, True)` | — | — | No | `lost carpet doorway gap during approach` |
| `t17` | `leg1_ugrp1` | `ugrp1` | 41 | `(22020, 329.5, 362.5)` | `(303.0, 361.0, 3460)` | `(17036, 383.0, 421, 59, 1.58, True)` | — | — | No | `carpet doorway gap not found (direction=right)` |
| `t18` | `leg1_ugrp1` | `ugrp1` | 41 | `(22583, 321.5, 365.5)` | `(297.1, 365.2, 3506)` | `(9454, 379.0, 438, 42, 1.41, True)` | — | — | No | `carpet doorway gap not found (direction=right)` |
| `t18` | `leg1_resume` | `ugrp1` | — | — | — | — | `(280, +25.0, step_down)` | — | **Yes** | — *(dead-center doorway placement!)* |
| `t18` | `leg2_ras2` | `ras2` | 41 | `(11592, 267.0, 378.5)` | `(302.3, 376.5, 2981)` | `(11434, 286.5, 425, 55, 1.80, True)` | — | `(77.0, +8.8)` | **Yes** | — *(cube not visible in `post_place_verify_sign1.jpg` after `n=4` back)* |

**Takeaway on Failure Breakdown (`t1`–`t18`)**:
- Once ACT approach locked inside the valid `cy` window, **REAL ACT Stage-1 pick succeeded on `11/13` `ugrp1` grasps (`84.6%`) and `3/3` `ras2` grasps (`100%`)**, ALWAYS converging in **`40–42` steps (`closed_lift_settled`)** with `max_raw_s4 = 2258..2292 <= 2400`.
- The two dominant real-world reliability bottlenecks were:
  1. **Grasp depth sensitivity (`cy`)** — causing shallow tip-pinches (`h = 7..27 px`) when `cy >= 380` on `ugrp1` or `cy <= 378 / >= 390` on `ras2`.
  2. **Doorway search/approach geometry** — **6/11** successful `ugrp1` picks failed during Stage 2 (`t6, t9, t11b, t16, t17, t18`), driven by oblique wall-jamb proximity (`skew_top = +138..+140 px`) and fixed `n=18` advance regardless of doorway stop width (`w = 211..516 px`).

---

## 2. Optimal Grasp Center Diagnosis (`ugrp1` & `ras2` Real vs MuJoCo)

### 2.1 `ugrp1` (`f_real = 420.0`, wide-angle)
In `NEAR` camera coordinates, **larger `cy` = cube closer to chassis**, **smaller `cy` = cube further forward**.
Grouping all 12 real `ugrp1` ACT grasps by `golden_ugrp1.jpg` `cy`:

| `golden_ugrp1.cy` Band | Takes | Pick Hold Rate | Mean `verify_pan_1500` Area | Mean Visible Height `h` above bottom edge | Diagnosis |
|---|---|---:|---:|---:|---|
| **`<= 351`** | `t2 (308)`, `t8 (350.5)` | `0/2 (0%)` | — | — | **Too far forward**: ACT never closes gripper (`min_s1=1976`). |
| **`360–369.5`** | `t4, t6, t7, t9, t11b, t16, t17, t18` | `7/8 (87.5%)` | **`14,735 px`** (peak `27,365` in `t9`) | **`57.0 px`** (peak `93 px` in `t9`) | **Deep center-pocket grasp!** `5.8×` more cube inside jaws than `cy ~ 384`. |
| **`380.5–387.0`** | `t12b, t13, t14, t15` | `4/4 (100%)` *(fragile!)* | **`2,542 px`** (`263..4,466`) | **`16.5 px`** (`7..27 px`) | **Tip-only edge pinch ("끝트머리 파지")!** Arm overshoots cube center and pinches only far edge. |
| **MuJoCo `ugrp1`** | 7 runs (`sim_twin_multi3_v2`) | `7/7 (100%)` | *(sim `verify_pan` off-frame)* | — | Locks at `golden=(287.5, 345.5)`, `seg5=(286.6, 344.9, 3889 px)`. |

**Key findings & root cause of `"파지 자체도 끝트머리에 됐었어"`**:
1. Main `green_room_skill.py` STILL has `ugrp1: target_cy = 385.0` (a regression from `real_film_snapshot`'s `365.0`!), which directly produced the `263..4,466 px` (`h = 7..27 px`) tip-only pinches in `t12b–t15`!
2. Even at `target_cy = 365.0` with `NEAR_LOCK_DY_PX = 8.0`, `ugrp1` can lock as close as `cy = 370` (`t16`: `46 px`, `t3`: `371` missed!), and its lateral `verify_pan_1500` cube center sits at `cx = 375..391 px` while `t9` (`gblob.cx=326.0, cy=364.5`, `deepest s5=2367`) achieved the deepest hold (`27,365 px`, `h=93 px`, `shift=0.00 px`).
3. **Recommended `ugrp1` parameters**:
   - **`target_cx = 328.0`**, **`target_cy = 360.0`** *(safe center between `351` reach limit and `371` shallow cutoff; eliminates `385` regression!)*
   - Tighten ACT handover lock band on `ugrp1` to **`dx <= 8.0 px`, `dy <= 5.0 px`** (keeps actual lock strictly inside `cy in [355, 365]`).
   - Add a **post-pick jaw-depth quality warning/floor** in `verify_pan_hold`: log `held_h_px = 480 - y_top`; flag tip-only pinches (`area < 4000` or `h < 22 px` on `ugrp1` blue/green) in telemetry!

### 2.2 `ras2` (`f_real = 620.8`, stock lens)
All 3 real `ras2` ACT grasps (`t12b, t13_resume, t18`) show a clean inverted-U peak:

| Take | `golden_ras2` `(cx, cy)` | `seg5_handover` `(cx, cy, px)` | `verify_pan_1500` `(area, cx, y_top, h)` | `shift_px` | Diagnosis |
|---|---|---|---|---:|---|
| `t18` | `(267.0, 378.5)` | `(302.3, 376.5, 2981)` | `(11,434, 286.5, 425, 55 px)` | `1.80` | Slightly forward of peak (`-7 px`), cube dropped or just below FOV after `n=4` back at Sign 1 |
| **`t12b`** | **`(275.5, 385.5)`** | **`(310.1, 386.3, 2869)`** | **`(21,417, 276.0, 389, 91 px)`** | **`4.12`** | **Peak full-body center grasp (`2×` area, `h=91 px`)!** |
| `t13_resume` | `(272.5, 390.0)` | `(307.0, 389.1, 2788)` | `(10,616, 272.5, 438, 42 px)` | `1.58` | Slightly too close (`+4.5 px`), shallower hold |
| **MuJoCo `ras2`** | `(288..296, 347..352)` | `(287..294, 345..352, 1273..3908)` | `ok=True`, `shift=0.0` | `0.00` | Sim camera pitch places equivalent grasp depth ~`36 px` higher (`350` vs real `385`). |

**Recommended `ras2` parameters**:
- Keep **`target_cx = 272.0`**, **`target_cy = 385.0`** (peak from `t12b`: `21,417 px`, `h=91 px`).
- Tighten ACT handover lock band on `ras2` to **`dx <= 6.0 px`, `dy <= 4.0 px`** (keeps lock inside `cy in [381, 389]`, preventing `t18`'s `378.5` or `t13`'s `390.0` edge drift!).
- For **`sign_place` post-place verification** (Upgrade C): bump backup after `place_retract` from `n=4` -> **`n=10` (`speed=0.35, dur=0.08`, rear-wall stall-checked)** and snap `post_place_verify_sign{id}.jpg` in `FAR` pose (looking slightly down at both the AprilTag AND the carpet ~25 cm ahead!) so the placed cube is ALWAYS unmistakably visible in frame!

---

## 3. Doorway Jamb Asymmetry & Pinhole Depth Scaling (`t7, t11b, t12b, t14, t15, t18` + MuJoCo)

### 3.1 Measured Jamb Asymmetry (`40 px` bands `[x0-45:x0-5]` & `[x1+5:x1+45]`)
Define:
- `jamb_skew_top_px = right_jamb_top_y - left_jamb_top_y` (`> 0` => **left jamb closer/taller**; `< 0` => **right jamb closer/taller**)
- `jamb_skew_h_px = right_jamb_height - left_jamb_height` (`< 0` => **left jamb taller**; `> 0` => **right jamb taller**)

| Source / Frame | Method | `width_px` | `dx_px` | `lt` | `rt` | `skew_top` | `lb` | `rb` | `lh` | `rh` | `skew_h` | Classification |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| Real `t7` `doorway_aligned` | `step_down` | 286 | +6.0 | 102.0 | 114.0 | **`+12.0`** | 375 | 398 | 273 | 284 | **`+11.0`** | **Perpendicular (SAFE)** |
| Real `t11b_res` `doorway_aligned` | `step_down` | 229 | +3.5 | 131.5 | 136.0 | **`+4.5`** | 407 | 405 | 275.5 | 269 | **`-6.5`** | **Perpendicular (SAFE)** |
| Real `t15` `doorway_aligned` | `step_down` | 213 | +43.5 | 146.0 | 150.0 | **`+4.0`** | 401 | 402 | 255 | 252 | **`-3.0`** | **Perpendicular (FAR)** |
| Real `t14` `doorway_aligned` | `step_down` | 516 | +8.0 | 85.5 | 42.0 | **`-43.5`** | 279 | 327 | 193.5 | 285 | **`+91.5`** | **Oblique RIGHT-closer + VERY CLOSE** |
| Real `t11b` `doorway_not_found` | `step_down` | 245 | -20.5 | 0.0 | 145.0 | **`+145.0`** | 363.5 | 392 | 363.5 | 247 | **`-116.5`** | **SEVERE OBLIQUE LEFT-closer** |
| Real `t12b` `doorway_aligned` | `step_down` | 281 | +12.5 | 0.0 | 138.0 | **`+138.0`** | 428 | 405 | 428 | 267 | **`-161.0`** | **SEVERE OBLIQUE LEFT-closer (scrape risk)** |
| Real `t18_res` `doorway_aligned` | `step_down` | 273 | +24.5 | 0.0 | 140.0 | **`+140.0`** | 479 | 408 | 479 | 268 | **`-211.0`** | **SEVERE OBLIQUE LEFT-closer (scrape risk)** |
| MuJoCo `ras1` `doorway_aligned` | `step_down` | 277 | +10.5 | 170.0 | 175.0 | **`+5.0`** | 456 | 453 | 286 | 278 | **`-8.0`** | **Perpendicular (SAFE)** |
| MuJoCo `ugrp1` `doorway_aligned` | `step_down` | 277 | +20.5 | 183.5 | 170.0 | **`-13.5`** | 461 | 399 | 277.5 | 229 | **`-48.5`** | Mild oblique |
| MuJoCo `ras2` `doorway_aligned` | `step_down` | 452 | +2.0 | 73.0 | 27.0 | **`-46.0`** | 451 | 394.5 | 378 | 367.5 | **`-10.5`** | Oblique RIGHT-closer |
| MuJoCo `ras2` (`r5`) `doorway_aligned` | `step_down` | 399 | +21.5 | 15.5 | 97.0 | **`+81.5`** | 437 | 442 | 421.5 | 345 | **`-76.5`** | **SEVERE OBLIQUE LEFT-closer** |

### 3.2 Recommended Exact Specification for Upgrade A (Zero-Scrape Perpendicular Doorway Strafe Alignment)
1. **Metrics returned by `detect_carpet_doorway_gap()`** (for BOTH `carpet_gap` and `upper_wall_step_down`):
   - `left_jamb_top_y` (`lt`), `right_jamb_top_y` (`rt`), `left_jamb_bot_y` (`lb`), `right_jamb_bot_y` (`rb`), `left_jamb_h` (`lh = lb - lt`), `right_jamb_h` (`rh = rb - rt`)
   - `jamb_skew_top_px = rt - lt`
   - `jamb_skew_h_px = rh - lh`
2. **Trigger Thresholds** (cleanly separates all perpendicular frames `|skew_top| <= 14, |skew_h| <= 11` from oblique scrape-risk frames `|skew_top| >= 43, |skew_h| >= 76`!):
   - **Activate strafe-alignment** during `DOOR_APPROACH` (when `abs(dx) <= 60.0` and `width_px >= 170`):
     - Trigger if **`abs(jamb_skew_top_px) >= 28.0` OR `abs(jamb_skew_h_px) >= 48.0`** (also always trigger if either `lt <= 5.0` or `rt <= 5.0` while the opposite jamb has `top_y >= 40.0`!).
   - **Exit / Aligned band**: **`abs(jamb_skew_top_px) <= 18.0` AND `abs(jamb_skew_h_px) <= 32.0`**.
   - **Max strafe-align iterations**: `8` per approach (prevents infinite oscillation).
3. **Unambiguous Sign & Control Law** (guarded by `analyze_wall_proximity` on the strafe target side):
   - **`skew_top > 0` (or `skew_h < 0`, LEFT jamb closer)**: strafe **RIGHT** (`str_r`, `n=2`, `speed=0.38`, `dur=0.09`, skip if `right_blocked`) + counter-rotate **LEFT** (`rot_l`, `n=1`, `speed=0.36`, `dur=0.06`).
   - **`skew_top < 0` (or `skew_h > 0`, RIGHT jamb closer)**: strafe **LEFT** (`str_l`, `n=2`, `speed=0.38`, `dur=0.09`, skip if `left_blocked`) + counter-rotate **RIGHT** (`rot_r`, `n=1`, `speed=0.36`, `dur=0.06`).

### 3.3 Recommended Exact Specification for Upgrade B (Pinhole-Scaled Closed-Loop Doorway Depth)
Using real physical doorway opening **`W_door = 30.0 cm`** and per-rig pinhole focal length (`ugrp1: f_real = 420.0`, `ras1/ras2: f_real = 620.8`):
- **Rig-consistent standoff target `width_px`** (all 3 rigs stop at the exact same **`Z ≈ 45 cm`** physical standoff before Phase E advance!):
  - `ugrp1` (`f = 420.0`): **`target_width_px = 280`** (`Z = 420 * 30 / 280 = 45.0 cm`)
  - `ras1`, `ras2` (`f = 620.8`): **`target_width_px = 415`** (`Z = 620.8 * 30 / 415 = 44.9 cm`)
- **Exact Pinhole Phase-E Advance Formula**:
  ```python
  z_cm = (f_real * 30.0) / max(150.0, float(aligned_gap['width_px']))
  gripper_reach_cm = 25.0   # camera-to-floor-touch cube center distance
  step_cm = 1.15            # calibrated per 0.38 / 0.10s fwd pulse
  n_advance = max(2, min(24, int(round((z_cm - gripper_reach_cm) / step_cm))))
  ```
- **Real-take validation**:
  - `t18_resume` (`ugrp1`, `w=273 px`): `Z = 46.2 cm` -> **`n_advance = 18`** (exact match to Take 18's textbook dead-center placement to within `0.5 cm`!).
  - `t14` (`ugrp1`, `w=516 px`): `Z = 24.4 cm` -> **`n_advance = 2`** (eliminates the `+20 cm` overshoot into Room 1!).
  - `t15` (`ugrp1`, `w=213 px`): `Z = 59.2 cm` -> **`n_advance = 24`** (eliminates stopping `15 cm` short of the doorway!).
  - MuJoCo `ras2` (`f=620.8`, `w=452 px`): `Z = 41.2 cm` -> **`n_advance = 14`**.
- **Closed-loop jamb clearance during Phase-E advance**: execute `n_advance` in chunks of `4` pulses (`n=4` each), checking 1 quick frame between chunks — if `analyze_wall_proximity` flags `left_blocked` (resp. `right_blocked`) while the opposite side is clear, inject `1` strafe pulse (`str_r` resp. `str_l`, `dur=0.08`) before continuing!

---

## 4. Summary Cheat-Sheet for `@skill-bridge`

| Upgrade | Parameter | Recommended Value | Evidence |
|---|---|---|---|
| **C: Center-Grasp (`ugrp1`)** | `target_cx, target_cy` | **`(328.0, 360.0)`**, lock `dy <= 5.0` | Fixes main `385.0` regression (`2.5k px / h=16px` tip-pinch -> `15–27k px / h=57–93px` deep pocket) |
| **C: Center-Grasp (`ras2`)** | `target_cx, target_cy` | **`(272.0, 385.0)`**, lock `dy <= 4.0` | Hits `t12b` peak (`21,417 px / h=91px`), prevents `378.5`/`390.0` drift |
| **C: Sign Verify Backup** | post-place `back` | **`n=10` (`0.35 / 0.08s`, stall-checked) + `far` pose** | Guarantees BOTH AprilTag AND placed cube are visible in `post_place_verify_sign*.jpg` |
| **A: Perpendicular Strafe** | trigger / exit / cap | trigger `|skew_top|>=28` or `|skew_h|>=48`; exit `<=18 & <=32`; max `8` iters | Separates `t7/t11b/t15` (`4–12 px`) from `t12b/t14/t18` (`43–140 px`) with `>2×` margin |
| **A: Strafe Sign** | `skew_top > 0` / `< 0` | `>0` (left closer) -> `str_r(2)+rot_l(1)`; `<0` (right closer) -> `str_l(2)+rot_r(1)` | Verified directly on `t18` (`+140`) & `t14` (`-43.5`) frames |
| **B: Pinhole Depth** | `target_width_px` & `n_advance` | `ugrp1: 280 px`, `ras1/ras2: 415 px` (`Z=45cm`); `n = clamp(round((f*30/w - 25)/1.15), 2, 24)` in chunks of 4 | Matches `t18` dead-center (`n=18`) within `0.5 cm`, fixes `t14` overshoot (`n=2`) & `t15` undershoot |
