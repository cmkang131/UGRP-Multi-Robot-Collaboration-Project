[CmdletBinding()]
param(
    [ValidatePattern('^[a-zA-Z0-9][a-zA-Z0-9.-]*$')]
    [string]$RobotAddress = '192.168.137.11',
    [switch]$ObserveOnly,
    [switch]$StopAtDoor
)

$ErrorActionPreference = 'Stop'
if ($ObserveOnly -and $StopAtDoor) { throw 'Use only one of -ObserveOnly and -StopAtDoor.' }

$ugrp = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$python = Join-Path $ugrp '.venv-sim\Scripts\python.exe'
$repo = Join-Path $ugrp 'outputs\sim2real-align-dr-20261208'
$runner = Join-Path $PSScriptRoot 'ras2_through_door.py'
$out = Join-Path $ugrp "outputs\ras2-door-$(Get-Date -Format yyyyMMdd-HHmmss-fff)"
foreach ($file in $python, $runner, (Join-Path $repo 'real_robot\skill_io.py')) {
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { throw "Required file missing: $file" }
}

# Allocate a distinct port pair for this run. SSH rejects local bind conflicts.
$cmdPort = Get-Random -Minimum 20000 -Maximum 39000
$camPort = $cmdPort + 1
$ready = 'UGRP_RAS2_DOOR_READY'
$remote = @'
set -eu
cd "$HOME/ugrp-align-dr-20261208-v2" || {
    echo 'RAS2 runtime folder is missing. Install the runtime-v2 bundle first.' >&2
    exit 2
}
command_port=__CMD_PORT__
camera_port=__CAM_PORT__
profile=configs/real_robot/ras2_pick_20261205.json
test -f scripts/masterpi_robot_server.py && test -f "$profile" || {
    echo 'RAS2 runtime files are missing.' >&2
    exit 2
}
log=$(mktemp "$HOME/ras2-door-server.XXXXXX.jsonl")
camera_service=ugrp-camera.service
restore_camera=0
server_pid=
cleanup() {
    if [ -n "$server_pid" ]; then
        kill -TERM "$server_pid" 2>/dev/null || true
        wait "$server_pid" 2>/dev/null || true
    fi
    if [ "$restore_camera" = 1 ]; then
        systemctl --user start "$camera_service"
    fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

if systemctl --user is-active --quiet "$camera_service"; then
    restore_camera=1
    systemctl --user stop "$camera_service"
fi
if command -v fuser >/dev/null && fuser -s /dev/video0; then
    echo 'The camera is still in use.' >&2
    fuser -v /dev/video0 >&2 || true
    exit 3
fi

# Translate the cleanup TERM into the KeyboardInterrupt handled by the server.
python3 -u -c '
import runpy
import signal
import sys
import threading
from real_robot import camera

signal.signal(signal.SIGTERM, signal.default_int_handler)
sources, stream_threads = [], []
open_camera, serve_camera = camera.OpenCVSource, camera.serve

def track_source(*args, **kwargs):
    source = open_camera(*args, **kwargs)
    sources.append(source)
    return source

def track_stream(*args, **kwargs):
    stream_threads.append(threading.current_thread())
    serve_camera(*args, **kwargs)

camera.OpenCVSource = track_source
camera.serve = track_stream
try:
    runpy.run_path(sys.argv.pop(1), run_name="__main__")
finally:
    for thread in stream_threads:
        thread.join(timeout=2)
    for source in sources:
        source.close()
' \
    scripts/masterpi_robot_server.py --calibration "$profile" --board i2c --host 127.0.0.1 \
    --port "$command_port" --camera-port "$camera_port" --log "$log" &
server_pid=$!
for attempt in $(seq 1 100); do
    if grep -q '"event": "camera_start"' "$log"; then
        printf 'RAS2 server log: %s\n' "$log"
        printf '%s\n' 'UGRP_RAS2_DOOR_READY'
        result=0
        wait "$server_pid" || result=$?
        server_pid=
        exit "$result"
    fi
    if ! kill -0 "$server_pid" 2>/dev/null; then
        echo "RAS2 server exited before the camera was ready. Log: $log" >&2
        wait "$server_pid" || true
        server_pid=
        exit 3
    fi
    sleep 0.1
done
echo "RAS2 camera did not become ready. Log: $log" >&2
exit 3
'@
$remote = $remote.Replace('__CMD_PORT__', [string]$cmdPort).Replace('__CAM_PORT__', [string]$camPort).Replace("`r`n", "`n")
# Send a single printable SSH argument, independent of PowerShell 5.1 quoting.
$encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($remote))
$sshArgs = @(
    '-tt', '-o', 'ConnectTimeout=6', '-o', 'ConnectionAttempts=2',
    '-o', 'HostKeyAlias=ras2', '-o', 'ExitOnForwardFailure=yes',
    '-o', 'ServerAliveInterval=5', '-o', 'ServerAliveCountMax=2',
    '-L', "127.0.0.1:${cmdPort}:127.0.0.1:$cmdPort", '-L', "127.0.0.1:${camPort}:127.0.0.1:$camPort",
    "ras2@$RobotAddress", "printf %s $encoded | base64 -d | sh"
)
$runArgs = @($runner, '--repo', $repo, '--host', '127.0.0.1', '--cmd-port', $cmdPort, '--cam-port', $camPort, '--out', $out)
if ($ObserveOnly) { $runArgs += '--observe-only' }
if ($StopAtDoor) { $runArgs += '--stop-at-door' }

function Stop-OwnedServer {
    $client = [Net.Sockets.TcpClient]::new()
    try {
        $client.Connect('127.0.0.1', $cmdPort)
        $stream = $client.GetStream()
        $stream.ReadTimeout = 3000
        $stream.WriteTimeout = 3000
        $request = [Text.Encoding]::ASCII.GetBytes('{"shutdown":true}' + "`n")
        $stream.Write($request, 0, $request.Length)
        $reader = [IO.StreamReader]::new($stream)
        $reply = $reader.ReadLine() | ConvertFrom-Json
        if ($reply.status -ne 'shutdown') { throw 'RAS2 server did not acknowledge shutdown.' }
    } finally {
        $client.Dispose()
    }
}

Write-Host "Connecting to ras2@$RobotAddress. Enter the SSH password if prompted."
$runStarted = $false
$runExitCode = 1
$shutdownError = $null
& ssh.exe @sshArgs | ForEach-Object {
    if (-not $runStarted -and $_.Trim() -eq $ready) {
        $runStarted = $true
        Write-Host "Camera ready. Output: $out"
        try {
            & $python @runArgs | Out-Host
            $runExitCode = $LASTEXITCODE
        } finally {
            try { Stop-OwnedServer } catch {
                $shutdownError = $_.Exception.Message
                Write-Warning "$shutdownError Press Ctrl+C to close this SSH session."
            }
        }
    } else {
        Write-Host $_
    }
}
$sshExitCode = $LASTEXITCODE
if (-not $runStarted) {
    Write-Host "RAS2 camera did not start (SSH exit $sshExitCode). No drive command was sent." -ForegroundColor Yellow
    exit 1
}
if ($shutdownError -or $sshExitCode -ne 0 -or $runExitCode -ne 0) {
    Write-Host "Door test ended early. Results: $out" -ForegroundColor Yellow
    exit 1
}
