param(
    [string]$User = '',
    [string]$RobotAddress = '',
    [ValidateSet('ras1', 'ras2', 'ugrp1')][string]$RobotName = 'ras2',
    [ValidateSet('red', 'cyan')][string]$Target = 'red',
    [switch]$Execute,
    [switch]$Calibrate,
    [switch]$WheelOnly,
    [switch]$CameraValidate,
    [switch]$CameraLocate,
    [switch]$CameraLabels,
    [switch]$Pick,
    [switch]$AutoPick,
    [switch]$Pr733Pick,
    [switch]$Pr733Survey,
    [switch]$PowerCheck,
    [switch]$PickPreview,
    [switch]$MeasureWheels,
    [string]$CameraFit = '',
    [string]$FrontAxleFit = '',
    [string]$WheelEvidence = '',
    [double]$WheelbaseCm = 0,
    [ValidateRange(15,50)][int]$CameraForwardCm = 20,
    [ValidateRange(1,5)][int]$Repeats = 3,
    [ValidateSet('cube', 'published-rectangle')][string]$ObjectShape = 'cube',
    [ValidateRange(1,600)][int]$Seconds = 240
)

$ErrorActionPreference = 'Stop'
if (@($Execute, $Calibrate, $WheelOnly, $CameraValidate, $CameraLocate, $CameraLabels, $Pick, $PickPreview, $AutoPick, $Pr733Pick, $Pr733Survey, $PowerCheck).Where({ $_.IsPresent }).Count -gt 1) {
    throw 'Choose one execution mode.'
}
if (($AutoPick -or $Pr733Pick) -and ($MeasureWheels -or $WheelEvidence)) {
    throw 'This mode measures wheel directions with the onboard camera.'
}
$pr733Mode = $Pr733Pick -or $Pr733Survey
$publishedUgrp1 = $pr733Mode -and $RobotName -eq 'ugrp1' -and -not $FrontAxleFit -and -not $CameraFit
$Pick = $Pick -or $AutoPick
$cameraMode = $CameraValidate -or $CameraLocate -or $CameraLabels
$pickMode = $Pick -or $PickPreview -or $pr733Mode
if ($FrontAxleFit -and -not ($CameraValidate -or $CameraLocate -or $pickMode)) {
    throw 'FrontAxleFit requires a camera measurement or calibrated pick mode'
}
if ($CameraLabels -and $CameraFit) {
    throw 'CameraLabels collects pixels and does not use CameraFit'
}
if ($MeasureWheels -and (-not $Pick -or $WheelEvidence)) {
    throw 'MeasureWheels requires Pick and creates a new wheel report.'
}
if ($pickMode -and ($Target -ne 'red' -or $ObjectShape -ne 'cube' -or (-not $publishedUgrp1 -and $WheelbaseCm -le 0))) {
    throw 'Calibrated pick or survey needs the red cube and -WheelbaseCm measured between the front and rear axes'
}
if (-not $RobotAddress) {
    $RobotAddress = if ($RobotName -eq 'ras2') { '192.168.137.11' } else { "$RobotName.local" }
}
$project = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$priorAssetRoot = $env:UGRP_SOLO_ROOT

function Get-LatestWheelResultPath([string]$Directory) {
    if (-not (Test-Path -LiteralPath $Directory)) { return }
    Get-ChildItem -LiteralPath $Directory -Directory |
        Sort-Object Name -Descending |
        ForEach-Object { Join-Path $_.FullName 'result.json' } |
        Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } |
        Select-Object -First 1
}

try {
    $env:UGRP_SOLO_ROOT = Join-Path $project 'outputs\ras2-solo-pipeline'
    $actPython = Join-Path $project 'outputs\solo-act-release-20261112\windows-act-venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $actPython)) {
        throw "Existing ACT Python environment missing: $actPython"
    }
    $wheelRoot = Join-Path $env:UGRP_SOLO_ROOT "wheel-calibrations\$RobotName"
    if ($Pick -and -not ($MeasureWheels -or $AutoPick)) {
        if ([string]::IsNullOrWhiteSpace($WheelEvidence)) {
            $resultFile = Get-LatestWheelResultPath $wheelRoot
            if ($resultFile) {
                $wheelReport = Get-Content -LiteralPath $resultFile -Raw | ConvertFrom-Json
                if ($wheelReport.status -eq 'measurements_recorded' -and $wheelReport.host -eq $RobotName) {
                    $WheelEvidence = $resultFile
                }
            }
        }
        if ([string]::IsNullOrWhiteSpace($WheelEvidence)) {
            throw "No completed wheel measurements for $RobotName. Add -MeasureWheels to measure and pick in one command."
        }
        $WheelEvidence = (Resolve-Path -LiteralPath $WheelEvidence).Path
    }
    if (-not $User) { $User = Read-Host "$RobotName SSH username" }
    if ($User -notmatch '^[A-Za-z_][A-Za-z0-9_-]*$') { throw 'Invalid SSH username' }
    if ($RobotAddress -notmatch '^[A-Za-z0-9.-]+$') { throw 'Invalid robot address' }
    if (($cameraMode -and -not $CameraLabels) -or ($pickMode -and -not $publishedUgrp1)) {
        $profileRoot = Join-Path $env:UGRP_SOLO_ROOT "calibrations\$RobotName"
        if (($CameraLocate -or $pickMode) -and -not $FrontAxleFit) {
            $FrontAxleFit = Join-Path $profileRoot 'front-axle-fit.json'
            if ($RobotName -eq 'ras1' -and -not (Test-Path -LiteralPath $FrontAxleFit)) {
                $FrontAxleFit = Join-Path $profileRoot 'front-axle-fit-20261204.json'
            }
        }
        $pixelProfile = $false
        if ($FrontAxleFit) {
            if (-not (Test-Path -LiteralPath $FrontAxleFit -PathType Leaf)) {
                throw "Missing profile for ${RobotName}: $FrontAxleFit. Collect CameraLabels and run front_axle_fit.py first."
            }
            $FrontAxleFit = (Resolve-Path -LiteralPath $FrontAxleFit).Path
            $frontProfile = Get-Content -LiteralPath $FrontAxleFit -Raw | ConvertFrom-Json
            if ($frontProfile.host -ne $RobotName) { throw 'Front-axle profile belongs to a different robot' }
            $pixelProfile = $frontProfile.input_kind -eq 'image_centroid_px'
        }
        if (-not $CameraFit -and -not $pixelProfile) {
            $CameraFit = Join-Path $profileRoot 'camera-fit.json'
            if ($RobotName -eq 'ras1' -and -not (Test-Path -LiteralPath $CameraFit)) {
                $CameraFit = Join-Path $profileRoot '20261204-160615\camera-fit.json'
            }
        }
        if ($CameraFit) { $CameraFit = (Resolve-Path -LiteralPath $CameraFit).Path }
    }

    if (-not $PowerCheck) {
        & $actPython (Join-Path $PSScriptRoot 'source\prepare.py')
        if ($LASTEXITCODE -ne 0) { throw 'Published Solo assets did not verify' }
        if ($pr733Mode) {
            $preparePr733 = Join-Path $PSScriptRoot 'source\prepare_pr733.py'
            if ($publishedUgrp1) {
                & $actPython $preparePr733 '--ugrp1-profile'
            } else {
                & $actPython $preparePr733
            }
            if ($LASTEXITCODE -ne 0) { throw 'PR #733 source did not verify' }
        }
        & $actPython -m pip check
        if ($LASTEXITCODE -ne 0) { throw 'ACT dependency check failed' }
    }

    $credential = Read-Host "$RobotName SSH password" -AsSecureString
    $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($credential)
    $helper = Join-Path ([IO.Path]::GetTempPath()) ('ras2-askpass-' + [Guid]::NewGuid().ToString('N') + '.cmd')
    $savedEnvironment = @{}
    $names = @('UGRP_SOLO_SSH_PASSWORD', 'SSH_ASKPASS', 'SSH_ASKPASS_REQUIRE', 'DISPLAY')
    foreach ($name in $names) {
        $savedEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
    }
    try {
        $env:UGRP_SOLO_SSH_PASSWORD = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
        [IO.File]::WriteAllText($helper, "@echo off`r`necho(%UGRP_SOLO_SSH_PASSWORD%`r`n", [Text.Encoding]::ASCII)
        $env:SSH_ASKPASS = $helper
        $env:SSH_ASKPASS_REQUIRE = 'force'
        $env:DISPLAY = 'ras2-solo'
        if ($MeasureWheels) {
            $oldReport = Get-LatestWheelResultPath $wheelRoot
            Write-Host 'MEASURE WHEELS: clear the floor. Each PULSE moves the base once so you can measure it.'
            & $actPython (Join-Path $PSScriptRoot 'source\wheel_probe.py') --host $RobotAddress --user $User --expected-host $RobotName --repeats $Repeats
            if ($LASTEXITCODE -ne 0) { throw 'Wheel measurement interrupted or failed.' }
            $WheelEvidence = Get-LatestWheelResultPath $wheelRoot
            if (-not $WheelEvidence -or $WheelEvidence -eq $oldReport) {
                throw 'Wheel measurement did not create a new result.'
            }
            if ((Get-Content -LiteralPath $WheelEvidence -Raw | ConvertFrom-Json).status -ne 'measurements_recorded') {
                throw 'Wheel measurement ended without measured pulses.'
            }
            [void](Read-Host 'Place the cube in the calibrated area from the new robot position, step back, and press Enter to start pick')
        }
        $entryFile = if ($WheelOnly) { 'source\wheel_probe.py' }
                     elseif ($cameraMode) { 'source\camera_validate.py' }
                     elseif ($Calibrate) { 'source\calibrate.py' }
                     elseif ($pr733Mode) { 'source\pr733_pick.py' }
                     else { 'source\run.py' }
        $arguments = @((Join-Path $PSScriptRoot $entryFile), '--host', $RobotAddress,
                       '--user', $User, '--expected-host', $RobotName)
        if ($PowerCheck) {
            Write-Host "BATTERY CHECK: reading $RobotName battery voltage with the robot stationary."
            $arguments += '--power-check'
        } elseif ($WheelOnly) {
            Write-Host 'WHEEL ONLY: each PULSE sends one 0.10 s base movement; mark and measure after each trial.'
            $arguments += @('--repeats', $Repeats)
        } elseif ($pickMode) {
            $arguments += @('--seconds', $Seconds)
            if (-not $publishedUgrp1) {
                $arguments += @('--front-axle-fit', $FrontAxleFit,
                                '--wheelbase-cm', $WheelbaseCm.ToString([Globalization.CultureInfo]::InvariantCulture))
                if ($CameraFit) { $arguments += @('--camera-fit', $CameraFit) }
            }
            if ($Pr733Survey) {
                Write-Host "PR #733 SURVEY: $RobotName will scan for the red cube with the wheels stationary."
                $arguments += '--survey-only'
            } elseif ($Pr733Pick) {
                Write-Host "PR #733 PICK: $RobotName will move its wheels and arm to find, approach and grasp the red cube."
            } elseif ($Pick) {
                Write-Host "PICK: $RobotName will scan, approach, align and run ACT if its preflight checks pass."
                $arguments += '--pick'
                if ($AutoPick) {
                    $arguments += '--auto-drive'
                } else {
                    $arguments += @('--wheel-evidence', $WheelEvidence)
                }
            } else {
                Write-Host 'PICK PREVIEW: read-only camera check at the fixed forward posture.'
                $arguments += '--pick-preview'
            }
        } elseif ($cameraMode) {
            $arguments += @('--repeats', $Repeats, '--seconds', $Seconds)
            if ($CameraFit) { $arguments += @('--fit', $CameraFit) }
            if ($CameraLocate) {
                Write-Host 'CAMERA LOCATE: keep the base and arm fixed. Only one red cube should be visible.'
                $arguments += '--locate'
            } else {
                Write-Host 'CAMERA CHECK: keep the base and arm fixed. Place the cube only when prompted.'
                $arguments += @('--forward-cm', $CameraForwardCm)
                if ($CameraLabels) { $arguments += '--labels' }
            }
            if ($FrontAxleFit) { $arguments += @('--front-axle-fit', $FrontAxleFit) }
        } else {
            $arguments += @('--target', $Target, '--seconds', $Seconds)
            if ($Calibrate) {
                Write-Host 'CALIBRATE: supervised arm poses, followed by three requested wheel test pulses.'
                Write-Host 'Use a clear floor. Follow the placement/measurement prompts; no ACT grasp is run.'
            } else {
                $arguments += @('--object-shape', $ObjectShape, '--cube-edge-mm', '30')
                if ($Execute) {
                    Write-Host "EXECUTE: $RobotName will move its wheels, arm, gripper and camera."
                    Write-Host 'Experimental profile: published SIM camera geometry; nonzero wheel floor 35.'
                    $arguments += '--execute'
                } else {
                    Write-Host 'CHECK: verify the model, Pi board, camera and live-image inference.'
                }
            }
        }
        & $actPython @arguments
        if ($PowerCheck) { exit $LASTEXITCODE }
        if ($LASTEXITCODE -ne 0) { throw 'Solo run failed. Check the printed log directory.' }
    } finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
        foreach ($name in $names) {
            [Environment]::SetEnvironmentVariable($name, $savedEnvironment[$name], 'Process')
        }
        Remove-Item -LiteralPath $helper -ErrorAction SilentlyContinue
    }
} finally {
    $env:UGRP_SOLO_ROOT = $priorAssetRoot
}
