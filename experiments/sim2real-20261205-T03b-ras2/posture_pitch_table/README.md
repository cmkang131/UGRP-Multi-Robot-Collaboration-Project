# ras2 posture dependent camera pitch table (2026-12-05)

Why: pick try 1 on ras2 hunted for 60 s because the camera pitch offset is not one number. The arm moves the camera, so
the offset that makes the floor-contact distance right is about 14 deg at the far posture and about 5-6 deg at the near
one (total, raw frame, stock K). One scalar made the near and mid postures disagree by 5-9 cm for the same cube.

Data: a static cube seen from 9 arm postures along the approach tilt schedule at 10 cube distances.
`measure_far_to_near_back_steps.json` (cube 0.22-0.47 m, from the far posture's tape-checked ground projection and the
measured 10.84 mm/pulse backward drive) and `measure_near_forward_steps.json` (cube 0.19-0.25 m, forward drive record,
10.65 mm/pulse). Scripts: `table_cal2.py`, `table_cal3.py`; check: `table_eval.py`.

Table (total offset, deg; `camera_pitch_table` holds total minus the 6.0 deg warp pitch):
740/2320 14.0, 760/2360 11.4, 780/2380 11.0, 740/2380 10.4, 700/2440 9.7, 640/2440 9.0, 556/2476 5.5, 500/2500 5.8.

Limits: absolute distance truth is odometry (drive record) anchored on the far posture, good to about 1-1.5 cm; pixel
quantisation alone is 0.5-1 cm per row beyond 0.35 m. Between 0.19 and 0.27 m the postures agree within 1.3 cm
(0.3-1.3 cm), beyond that the spread is 1.3-1.4 cm. See `table_eval.txt`.

`replay_ras2_pick_06.json`: open-loop replay of the hunting run through the new logic (not a closed-loop proof).

Note: the 0.369 m row of table_eval.txt has one spurious d020 reading (-19.6 cm): at that distance the cube is outside the d020 view and the detector returned another blob; it is not a cube measurement.
