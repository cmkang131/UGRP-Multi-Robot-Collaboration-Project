# Experimental physical Solo adapter

## ugrp1 standalone pickup

Run this from the Windows repository root with the existing ACT Python
environment in `outputs/solo-act-release-20261112/windows-act-venv`, the
published Solo code and step4000 model archives in
`outputs/ras2-solo-pipeline`, and the MasterPi driver archive
`outputs/ugrp-masterpi-179dd3a20fb8.tar.gz`. The launcher verifies the pinned
controller sources and prompts for the robot SSH password.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\ras2_solo\run_ras2_solo.ps1 -User ugrp1 -RobotName ugrp1 -RobotAddress 192.168.137.218 -Pr733Pick -Seconds 240
```

Use the robot's current IP address. The measured ugrp1 profile supplies the
camera and drive calibration. The survey ends once three frames at one
camera pose confirm the red cube. Approach filters transient small
corrections. ACT ends at the raised grasp pose.

The launcher reports `BATTERY LOW` and stops before motion if either of
ugrp1's two startup readings is below 7000 mV. A disconnected SSH bridge
reports the SSH error and records it with the run. These paths and the three
pickup changes were verified offline. The revised code still needs a live
pickup trial.

## ras2 adapter and calibration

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
motion. Calibrated pick uses this estimate to initialize approach. The ACT
policy still uses its published RGB and issued-command inputs.
Existing camera-geometry-based profiles continue to work with their
matching `-CameraFit` and `-FrontAxleFit`.

## Physical Solo pick

`-AutoPick` runs the physical pick without manual wheel measurements.
Put the robot on a clear, level floor with visible texture, and set one
red cube near the center of the calibrated region. The arm must be at the
calibrated forward posture. Use the actual wheelbase:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\ras2_solo\run_ras2_solo.ps1 -RobotName ras1 -AutoPick -WheelbaseCm 11.6 -Seconds 240
```

AutoPick checks that the cube is visible, then compares floor features
before and after three pairs of opposite 0.10 s wheel pulses. If the
measured motions give a consistent one-to-one motor channel mapping, the
runner uses it for approach, alignment and ACT. An ambiguous reading,
missing target, or failed alignment ends the run. The result JSON includes
the observed displacements and motor routing. Archived images and mocked
transport were used to test this path; physical grasp still needs a live
trial.

`-PickPreview` checks the fixed-pose calibrated red cube location without
opening an actuator session. `-Pick` runs the published stationary camera
survey, seeds approach using three valid red-cube frames after the camera
returns to the fixed forward posture, and runs the published approach and
face alignment. The camera profile must match PWM for joints 3, 4, 5 and
6 at that posture. The measured wheelbase (front-to-rear axle distance)
converts front-axle x into the chassis-center frame used by the approach.

From the Windows project root:

```powershell
$launcher = '.\scripts\ras2_solo\run_ras2_solo.ps1'
$robot = 'ras1'
$wheelbase = [double](Read-Host 'Measured front-to-rear axle distance (cm)')

powershell.exe -NoProfile -ExecutionPolicy Bypass -File $launcher -RobotName $robot -PickPreview -WheelbaseCm $wheelbase -Seconds 120
```

The preview waits for Enter and records the reason and any available XY for
each photo. For live motion, collect `-WheelOnly` measurements on the same
surface and confirm forward, left strafe and counterclockwise turn each
move in the commanded direction. `-Pick` uses the latest wheel report, which
must be completed. `-WheelEvidence` overrides the report path. Each direction
needs at least two verified 0.10 s measurements for the configured motor
mapping. The approach odometry uses these measured displacements and yaw
increments, scaled at other pulse lengths. Near-range visual alignment
retains the published SIM geometry and alignment criteria.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File $launcher -RobotName $robot -Pick -WheelbaseCm $wheelbase -Seconds 240
```

Add `-MeasureWheels` to that command to collect new wheel measurements
interactively and continue with the new result. After measuring, place the
cube relative to the robot's new location at the prompt. Wrong measured
directions still stop the run before autonomous motion.

Use a clear floor. The ACT grasp/lift only starts after the alignment
controller reports success. The bridge bounds wheel pulses and the session
stops on failure or interruption. The run writes `approach.json`,
`alignment-trace.json`, `events.jsonl` and `result.json`. When the ACT
command sequence completes, review `lift-review.jpg` and the physical cube
to confirm it lifted. This completion status represents issued commands.
# PR #733 실물 Solo 집기

`-Pr733Pick`은 PR #733의 카메라 스캔, 접근, 정렬과 ACT 집기·들기를 기존 SSH 실행기에 연결한다. GitHub의 고정 커밋에서 해당 소스를 가져와 해시를 확인한다. 정면 세 프레임이 유효하면 로봇별 앞차축 보정값을 초기 좌표로 사용한다. 정면에서 좌표를 얻지 못했을 때는 스캔에서 반복 관측된 빨간 블록 후보가 하나일 때만 접근을 시작한다.

기존 Windows ACT 환경과 해당 로봇의 카메라 보정 파일이 필요하다. 평평한 바닥의 빈 공간에 로봇과 빨간 3 cm 큐브 하나를 놓고 실행한다. 아래는 앞뒤 차축 간격이 11.6 cm인 ras1의 예다.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\outputs\ras2-solo-pipeline\run_ras2_solo.ps1 -User ras1 -RobotName ras1 -RobotAddress ras1.local -Pr733Pick -WheelbaseCm 11.6 -Seconds 240
```

Pi는 정상 범위의 전압을 연속 두 번 읽으면 명령을 받기 시작한다. 먼저 제자리에서 빨간 블록을 찾고, 목표가 확인되면 가까운 바닥의 특징점을 추적해 바퀴 방향을 확인한다. 첫 측정에서 방향을 확정하지 못하면 각 방향을 0.10초 펄스 두 번으로 한 차례 다시 측정한다. 바닥 무늬가 흐리면 무광 테이프 조각을 바닥에 단단히 붙여 추적할 점을 만든다. 바퀴 검사 후 목표를 새로 찾고 그 위치를 사용해 접근·정렬을 실행한다. `result.json`에는 첫 탐색과 바퀴 측정값, 목표 좌표의 출처와 정렬·ACT 종료 이유가 기록된다. `events.jsonl`에는 실행 명령이 기록된다. `lift-review.jpg`로 실제 들기를 확인한다.

`act-wide-retrain-20261205` 릴리스는 시뮬레이션에서 손 위치 정렬과 바퀴 출력의 문제를 보고한다. 이 실행기는 코드 기반 접근·정렬 뒤에 기존 step4000 ACT를 호출한다. step8000 체크포인트의 실물 사용 여부는 해당 릴리스의 검증 범위를 따른다.

`-Pr733Survey`는 바퀴를 정지한 상태에서 같은 카메라 탐색과 빨간 블록 선택까지 실행한다. `RED BLOCK FOUND`와 `result.json`에서 탐색 결과를 확인한다. `survey-forward.jpg`에는 마지막 정면 영상이 저장된다.

`ugrp1`은 별도 앞차축 보정 파일을 지정하지 않으면 PR #733의 검증된 파일 해시와 실측 프로필을 사용한다. 카메라 워프, 색상 임계값, 모터 번호와 부호, 펄스 길이 보정이 해당 프로필에서 설정된다. 이 경우 `-WheelbaseCm` 없이 `-Pr733Pick`을 실행하며, 제자리 스캔에서 빨간 블록을 선택한 다음 접근한다.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\outputs\ras2-solo-pipeline\run_ras2_solo.ps1 -User ras1 -RobotName ras1 -RobotAddress ras1.local -Pr733Survey -WheelbaseCm 11.6 -Seconds 90
```
