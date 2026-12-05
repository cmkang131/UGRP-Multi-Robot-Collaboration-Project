# ras2 pick runs, 2026-12-05 (no grasp succeeded)

All runs: ras2, red cube on the red parquet, ACT `solo-act-model-wide1-histmask-seg-step8000` with wheel snap 0.35,
calibration `configs/real_robot/ras2_pick_20261205.json` (as it was for each run; the committed file now holds the proposed
next values). No frame of a lifted cube exists. Nothing here shows that ACT can grasp on ras2.

| run | what happened | why |
| --- | --- | --- |
| pick-06 (try 1) | approach hunted 60 s (tilt 500/2500 <-> 670/2440 every 2-4 ticks, forward/back pulses), killed by hand | camera pitch offset depends on the arm posture; area distance depends on the posture |
| pick-07 | watchdog stopped the approach at 3.1 s (`approach_oscillation`, 5 tilt reversals), no ACT | blob-area distance read 0.27 m at the near tilt and 0.37 m at the far tilt for the same cube, so the tilt flipped from tick 2 |
| pick-08 | approach converged in 12.0 s without hunting (contact range 0.1828 m, cx 291.8, one commit event); ACT then strafed right on 10 ticks, the cube left the view, `act_drive_limit` stopped it at 13 drive ticks | see below |

## pick-08: what ACT did and why the robot lurched

Contact sheet (handover frame row 119, first ACT tick 137, 142, 148 with the cube gone) is not committed because this repo's sparse checkout excludes images; it is at `sim2real-work/runs/ras2-pick-08-sheet/sheet_pick08.jpg` on the Oracle host.
Cube column per ACT tick (`commands.jsonl` rows 137-148, blob detector on the saved frames): 292, 292, 285, 222, 203, 163,
111, 75, 36, 26, 19 px, i.e. about 40 px per tick (about 11 mm per tick at 0.28 mm/px). ACT's wheels were (+0.35, -0.35,
-0.35, +0.35) for 10 ticks, then (0.35, 0, 0, 0.35).

Strafe direction: the approach's `lat +1` (cube on the left, strafe left) is (-0.35, +0.35, +0.35, -0.35) in sim and on ras2
(cx rose 229 -> 279 over the lat pulses of pick-08, the robot moved left). ACT's pattern is the opposite one, strafe right,
so the sign convention is the same as sim. It is ACT that chose to strafe right with the cube centred.

Strafe gain (`strafe/`, servos still, cube lateral shift from the contact projection, 5 left/right pairs per length):
0.1 s commanded (Pi scale 0.7, 0.07 s on): 9.66 +- 0.35 mm left, 8.17 +- 0.22 mm right per pulse (sim 10.2 mm).
0.04 s: 2.19 +- 0.43 left, 1.54 +- 0.28 right (sim 4.1 mm). Train of 6 pulses of 0.042 s at 0.14 s: 1.8 mm (left) and
2.0 mm (right) per pulse (sim 4.3 mm). So the real strafe gain is about half of sim for ACT-sized pulses, not 2-3 times.

Why the cube still moved about 5 times faster than the bench: the Pi server logged `pulse_end late_s` of 0.025-0.09 s for
every ACT pulse of pick-08 (executed length 0.03 s planned, 0.055-0.12 s real) and about 0.001 s in the probes. Cause:
`Executor.apply` started the wheels, then wrote the servos one after another (about 30 ms per write; ACT changes 3-4
servos per tick), and the stop deadline was only serviced after that. Fix in this branch: wheel stops first, servos, wheel
starts last (`real_robot/executor.py`, test `test_servo_writes_never_delay_a_wheel_pulse_or_a_wheel_stop`). NOT deployed to the Pi
and not run on the robot. The approach pulses that coincided with a tilt step were stretched in the same way (p90 of
`late_s` in the pick-08 window: 58 ms), and the drive scale 0.77 was measured without servo moves.

## Handover distance vs ACT training start (offline, pick-08 frames)

Sim ACT start screen (real_robot/README.md, approach_core.py): cx 286.9, cy 327.1, A 21289.
pick-08 along the approach (contact range from the lowest pixel, table geometry): (contact m, cy, bbox w, A) =
(0.2064, 258, 117, 12290), (0.1948, 290, 118, 12643), (0.1825, 324, 122, 12099). cy rises 2.76 px per mm, so cy 327.1 is
reached at 0.1815 m: the position matches at the committed target 0.18 (arrival cy 323.5, cx 291.8).
A cannot be matched: the mask area is flat at 12-12.7k from 0.26 to 0.18 m (the washed-out top face is under the saturation
threshold) and lowering the threshold to 110 or less merges the cube with floor glare (A 13-21k with 250-300 px wide blobs
that are not the cube). The real silhouette is about 126-130 px square against about 146 px in sim, so at the same position the
real cube looks about 12-15 % smaller (the bottom edge measures 41-43 mm wide). Matching the size would need about 0.15 m,
where cy would be about 400 and the lowest pixel at the fisheye rim, so the contact range cannot be measured there.
Position and size cannot both match; whether ACT works with a smaller cube at the sim position is unknown.

## Strafe pulse_scale

Model from the data: dy = 0.168 m/s * (t_eff - 0.017 s). ACT pulses (0.042 s) match sim at scale 1.0, approach pulses
(0.1 s) at 0.78. Config proposes strafe 1.0 (Pi file not changed, not run).
