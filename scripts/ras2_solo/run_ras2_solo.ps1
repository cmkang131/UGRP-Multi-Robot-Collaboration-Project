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
    [string]$CameraFit = '',
    [string]$FrontAxleFit = '',
    [ValidateRange(15,50)][int]$CameraForwardCm = 20,
    [ValidateRange(1,5)][int]$Repeats = 3,
    [ValidateSet('cube', 'published-rectangle')][string]$ObjectShape = 'cube',
    [ValidateRange(1,600)][int]$Seconds = 240
)

$ErrorActionPreference = 'Stop'
if (@($Execute, $Calibrate, $WheelOnly, $CameraValidate, $CameraLocate, $CameraLabels).Where({ $_.IsPresent }).Count -gt 1) {
    throw 'Choose only one of Execute, Calibrate, WheelOnly, CameraValidate, CameraLocate and CameraLabels'
}
$cameraMode = $CameraValidate -or $CameraLocate -or $CameraLabels
if ($FrontAxleFit -and -not ($CameraValidate -or $CameraLocate)) {
    throw 'FrontAxleFit requires CameraValidate or CameraLocate'
}
if ($CameraLabels -and $CameraFit) {
    throw 'CameraLabels collects pixels and does not use CameraFit'
}
if (-not $RobotAddress) {
    $RobotAddress = if ($RobotName -eq 'ras2') { '192.168.137.11' } else { "$RobotName.local" }
}
$project = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$priorAssetRoot = $env:UGRP_SOLO_ROOT
try {
    $env:UGRP_SOLO_ROOT = Join-Path $project 'outputs\ras2-solo-pipeline'
    $actPython = Join-Path $project 'outputs\solo-act-release-20261112\windows-act-venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $actPython)) {
        throw "Existing ACT Python environment missing: $actPython"
    }
    if (-not $User) { $User = Read-Host "$RobotName SSH username" }
    if ($User -notmatch '^[A-Za-z_][A-Za-z0-9_-]*$') { throw 'Invalid SSH username' }
    if ($RobotAddress -notmatch '^[A-Za-z0-9.-]+$') { throw 'Invalid robot address' }
    if ($cameraMode -and -not $CameraLabels) {
        $profileRoot = Join-Path $env:UGRP_SOLO_ROOT "calibrations\$RobotName"
        if ($CameraLocate -and -not $FrontAxleFit) {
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

    & $actPython (Join-Path $PSScriptRoot 'source\prepare.py')
    if ($LASTEXITCODE -ne 0) { throw 'Published Solo assets did not verify' }
    & $actPython -m pip check
    if ($LASTEXITCODE -ne 0) { throw 'ACT dependency check failed' }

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
        $entryFile = if ($WheelOnly) { 'source\wheel_probe.py' }
                     elseif ($cameraMode) { 'source\camera_validate.py' }
                     elseif ($Calibrate) { 'source\calibrate.py' }
                     else { 'source\run.py' }
        $arguments = @((Join-Path $PSScriptRoot $entryFile), '--host', $RobotAddress,
                       '--user', $User, '--expected-host', $RobotName)
        if ($WheelOnly) {
            Write-Host 'WHEEL ONLY: each PULSE sends one 0.10 s base movement; mark and measure after each trial.'
            $arguments += @('--repeats', $Repeats)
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
