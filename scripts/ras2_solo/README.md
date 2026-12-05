# Experimental physical Solo adapter

Target: ras2 at 192.168.137.11; red 30 mm cube. The published Solo release supplies
survey, approach, alignment and the seg5 ACT step4000 grasp model. Inference runs
on the Windows laptop; the owned Pi process supplies images and drives hardware.

Camera input uses the existing local snapshot server when available. When that
server cannot be reached, the owned Pi session opens `/dev/video0` with OpenCV
V4L2 at 640x480 and releases it when the session ends. It starts no standalone
camera service and does not terminate another camera owner. Pi python3 needs
OpenCV for this fallback. The result records which camera source was used.

Current status: the camera-history crash is fixed. The latest recorded ras2 trial
failed alignment with `quality_exhausted` and never reached ACT. There is no
verified physical pick success. Camera geometry and pulse travel still need real
measurements. The cube adapter removes the training rectangle's unnecessary
wide-face orbit only after the original visual quality, yaw, bearing and range
conditions pass. It does not relax those conditions or force ACT handover.

From the project root, first check without movement:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\outputs\ras2-solo-pipeline\run_ras2_solo.ps1 -RobotAddress 192.168.137.11 -RobotName ras2 -Target red
```

Collect labelled measurements next, with the robot on a clear, level floor:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\outputs\ras2-solo-pipeline\run_ras2_solo.ps1 -RobotAddress 192.168.137.11 -RobotName ras2 -Target red -Calibrate -Seconds 600
```

The SSH account is prompted; hostname and login account need not match.
The calibration moves the arm through the published postures. Mark the base
origin halfway between the front and rear wheel axles, midway across the robot.
Place the cube center at five locations, measured from that origin:

| Step | Forward (cm) | Left (cm) |
|---|---:|---:|
| 1 | 20 | 0 |
| 2 | 30 | 0 |
| 3 | 45 | 0 |
| 4 | 30 | 10 |
| 5 | 30 | -10 |

At each prompt, remove hands and press Enter. Keep the base still for all camera
captures. Remove other red objects. Afterwards, each optional drive measurement
requires typing PULSE: it sends one 0.10 s pulse at speed 35. Mark the initial
base position and heading; measure forward/left displacement (cm) and rotation
(degrees, counterclockwise positive). Enter `x_cm,y_cm,yaw_degrees`, or `skip`.
Keep the floor clear; Ctrl+C closes the owned hardware session.

Data is saved under `calibrations/<hostname>/<timestamp>/samples.json` with JPEGs.
This is **raw calibration evidence**, not an automatically fitted or applied
camera/drive profile. Skipped or incomplete measurements remain explicit. The
ordinary `-Execute` path still uses uncalibrated simulation geometry; collecting
data does not make it calibrated. Fitting and physical validation remain pending.

Offline checks: `source/verify_live_history.py`, `source/cube_alignment.py` and
`source/verify_calibration.py`. These use saved frames and fake transports and
send no physical hardware commands.

## Fixed-camera red cube location

The same read-only workflow supports `ras1`, `ras2` and `ugrp1`. Use the
midpoint of the two front wheel hubs as the origin, with +x forward and +y
left. All measurements are in centimeters and refer to the center of the
30 mm red cube. Keep the robot and camera arm fixed throughout collection
and measurement. The recorded pose must contain commanded PWM for joints
3, 4, 5 and 6. Verify in the saved JPEGs that the whole cube is visible.

From the Windows project root, with the Solo assets and Python environment
already prepared, collect two labelled runs per robot:

```powershell
$robot = 'ras2' # ras1, ras2 or ugrp1
$launcher = '.\scripts\ras2_solo\run_ras2_solo.ps1'
powershell.exe -NoProfile -File $launcher -RobotName $robot -CameraLabels -CameraForwardCm 30 -Repeats 3 -Seconds 600
powershell.exe -NoProfile -File $launcher -RobotName $robot -CameraLabels -CameraForwardCm 40 -Repeats 3 -Seconds 600
```

Pass `-RobotAddress` when the default address differs from the actual one.
Each run prompts for an empty scene, then the named forward distance
at y = 0, +3 and -3 cm. If needed, choose two visible forward distances with
`-CameraForwardCm`. Keep other red objects out of view.

Set the two paths to the `result.json` files printed by the labelled runs.
Fit and save one profile per robot:

```powershell
$python = '.\outputs\solo-act-release-20261112\windows-act-venv\Scripts\python.exe'
$calibrations = ".\outputs\ras2-solo-pipeline\calibrations\$robot"
$run30 = 'C:\path\to\30cm\result.json'
$run40 = 'C:\path\to\40cm\result.json'
New-Item -ItemType Directory -Force -Path $calibrations | Out-Null
$fit = Join-Path $calibrations 'front-axle-fit.json'
& $python -B .\scripts\ras2_solo\source\front_axle_fit.py --labels-origin front_axle_midpoint --runs $run30 $run40 --output $fit
```

Validate with a fresh intermediate distance using the same fixed camera
pose. Place the cube at the prompted measured positions:

```powershell
powershell.exe -NoProfile -File $launcher -RobotName $robot -CameraValidate -FrontAxleFit $fit -CameraForwardCm 35 -Repeats 3 -Seconds 600
```

To measure an unknown position, place one visible red cube in the calibrated
area and press Enter at the prompt. The console prints the median XY of
three photos and writes a `result.json` with the source JPEGs:

```powershell
powershell.exe -NoProfile -File $launcher -RobotName $robot -CameraLocate -Repeats 3 -Seconds 120
```

The locator checks the robot hostname, commanded camera pose, estimator
version and calibrated range. Profiles and images are local experiment
inputs. The fixed-pose estimate is experimental and has to be compared
with a ruler using new placements on each robot before being used for
motion. The live ACT executor does not take this estimate as input.
Existing camera-geometry-based profiles continue to work with their
matching `-CameraFit` and `-FrontAxleFit`.
