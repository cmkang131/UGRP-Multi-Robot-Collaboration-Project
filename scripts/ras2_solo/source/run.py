"""Connect the published Solo pipeline to one Raspberry Pi over owned SSH children."""
import argparse
import base64
from collections import deque
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tarfile
import threading
import time

MIN_OPERATING_BATTERY_MV = 7000  # Hiwonder MasterPi charging threshold.

ROOT = Path(os.environ.get('UGRP_SOLO_ROOT', Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(ROOT / 'runtime' / 'solo_pipeline'))
from harness import grasp_act_contract as contract
from harness.approach_survey_v1 import FAR_POSTURE, SurveyApproach
from harness.grasp_act_policy import GraspActor
from harness.grasp_act_rollout import GraspTransitionRule, OwnHistory as PublishedOwnHistory


class OwnHistory(PublishedOwnHistory):
    """Bound real-time frame ages without changing the published input contract.

    The fixed-tick SIM buffer retains one predecessor of its memory cutoff.
    With real camera/SSH jitter that predecessor can exceed MEMORY_S + .15.
    Drop expired frames before the published time-only sampler runs. During a
    gap, its existing early-history padding uses the earliest remaining frame.
    All references keep their original receive timestamps and JPEG hashes.
    """
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.dropped_expired_frames = 0
        self.last_audit = None

    def observe(self, now, jpeg, **instruction):
        now = contract.finite(now)
        if self.frames and now < self.frames[-1][0]['t']:
            raise ValueError('Live camera clock reversed')
        if self.issued[-1]['t'] > now:
            raise ValueError('Live camera timestamp precedes the last issued command')
        dropped = 0
        while self.frames and now - self.frames[0][0]['t'] > contract.MEMORY_S + .15:
            self.frames.popleft()
            dropped += 1
        self.dropped_expired_frames += dropped
        result = super().observe(now, jpeg, **instruction)
        refs = result[0]['rgb']
        self.last_audit = {'expired_frames_dropped': dropped,
                           'expired_frames_dropped_total': self.dropped_expired_frames,
                           'selected_image_ages_s': [now-r['t'] for r in refs],
                           'timestamp_source': 'Pi snapshot receive monotonic time; not exposure time'}
        return result


def board_command(value, minimum):
    """Explicit experimental speed projection and inverse SIM-to-board permutation."""
    value = contract.command(value)
    wheels = [0. if not w else (1 if w > 0 else -1) * max(minimum, round(100 * abs(w))) / 100
              for w in value['wheels']]
    indices, signs = (1, 3, 0, 2), (-1, 1, 1, -1)
    return {'op': 'command', 'motors': [round(sign * wheels[i] * 100) for i, sign in zip(indices, signs)],
            'duration_s': [value['duration_s'][i] for i in indices], 'pwm': value['pwm']}, wheels


class HardwareProbeError(RuntimeError):
    pass


class SshStartupError(RuntimeError):
    pass


class SshBridgeClosedError(RuntimeError):
    pass


class Link:
    def __init__(self, host, user, output, execute, seconds, expected_host='ras2', *, camera_only=False):
        if expected_host not in ('ras1', 'ras2', 'ugrp1'):
            raise ValueError('Unsupported expected robot hostname')
        if execute and camera_only:
            raise ValueError('Camera-only sessions cannot execute motion')
        self.process = None
        self.bridge_closed = False
        ssh_log = output / 'ssh-stderr.log'
        self.stderr = ssh_log.open('w', encoding='utf-8')
        self.ssh = ['ssh', '-T', '-o', 'ConnectTimeout=8', '-o', 'StrictHostKeyChecking=accept-new',
                    '-o', 'NumberOfPasswordPrompts=1', '-o', 'ServerAliveInterval=2',
                    '-o', 'ServerAliveCountMax=2', f'{user}@{host}']
        package = io.BytesIO()
        control_archive = ROOT.parent / 'ugrp-masterpi-179dd3a20fb8.tar.gz'
        if hashlib.sha256(control_archive.read_bytes()).hexdigest() != '996904acbb137bf3d7e48d5a5723517cb163da0602145c2b2da1cfefad978a4f':
            raise ValueError('Existing hardware driver archive checksum mismatch')
        with tarfile.open(control_archive) as archived:
            driver = archived.extractfile('masterpi_control.py').read()
        files = {'masterpi_control.py': driver,
                 'pi_bridge.py': Path(__file__).with_name('pi_bridge.py').read_bytes(),
                 'camera_source.py': Path(__file__).with_name('camera_source.py').read_bytes()}
        signature = hashlib.sha256(b''.join(files.values())).hexdigest()
        with tarfile.open(fileobj=package, mode='w:gz') as bundle:
            manifest = ''.join(f'{hashlib.sha256(data).hexdigest()}  {name}\n' for name, data in files.items())
            for name, data in {**files, 'SHA256SUMS': manifest.encode()}.items():
                entry = tarfile.TarInfo(name)
                entry.size = len(data)
                bundle.addfile(entry, io.BytesIO(data))
        remote = f'"$HOME/MasterPi/tools/ras2-solo-{signature[:16]}"'
        upload = f'mkdir -p {remote} && tar -xzf - -C {remote} && cd {remote} && sha256sum --strict --quiet -c SHA256SUMS'
        try:
            subprocess.run([*self.ssh, upload], input=package.getvalue(), stdout=subprocess.PIPE,
                           stderr=self.stderr, timeout=30, check=True)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
            self.stderr.close()
            detail = ssh_log.read_text(encoding='utf-8', errors='replace').strip()
            if not detail:
                if isinstance(error, subprocess.TimeoutExpired):
                    detail = f'Robot upload exceeded {error.timeout:g} seconds.'
                else:
                    detail = f'SSH exited with code {error.returncode}.'
            raise SshStartupError(detail) from error
        except BaseException:
            self.stderr.close()
            raise
        command = f'cd {remote} && exec python3 -u pi_bridge.py --control masterpi_control.py --seconds {seconds + 30} --expected-host {expected_host}'
        if execute:
            command += ' --execute'
        elif camera_only:
            command += ' --camera-only'
        self.process = subprocess.Popen([*self.ssh, command], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=self.stderr, text=True, encoding='utf-8', bufsize=1)
        self.responses = queue.Queue()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        try:
            self.ready = self.receive(10.)
            if self.ready.get('ready') is not True:
                raise RuntimeError('Pi bridge did not become ready')
        except BaseException:
            self.close()
            raise

    def _read(self):
        for line in self.process.stdout:
            self.responses.put(line)
        self.responses.put(None)

    def receive(self, timeout=5.):
        try:
            line = self.responses.get(timeout=timeout)
        except queue.Empty as error:
            raise TimeoutError('Pi response timed out; see ssh-stderr.log') from error
        if line is None:
            self.bridge_closed = True
            detail = Path(self.stderr.name).read_text(encoding='utf-8', errors='replace').strip()
            raise SshBridgeClosedError(detail or 'SSH bridge closed; see ssh-stderr.log')
        result = json.loads(line)
        if 'error' in result:
            if result.get('stage') == 'hardware_probe':
                raise HardwareProbeError(result['error'])
            raise RuntimeError(result['error'])
        return result

    def request(self, payload):
        self.process.stdin.write(json.dumps(payload, allow_nan=False) + '\n')
        self.process.stdin.flush()
        return self.receive()

    def close(self):
        try:
            if self.process is None:
                return
            try:
                if not self.bridge_closed and self.process.poll() is None:
                    self.request({'op': 'stop'})
            except (Exception, KeyboardInterrupt):
                pass
            finally:
                try:
                    self.process.stdin.close()
                except OSError as error:
                    # Windows can report EINVAL when closing the dead child's input pipe.
                    if error.errno not in (errno.EINVAL, errno.EPIPE):
                        raise
                finally:
                    try:
                        self.process.wait(timeout=10.)
                    except subprocess.TimeoutExpired:
                        self.process.terminate()
                        try:
                            self.process.wait(timeout=3.)
                        except subprocess.TimeoutExpired:
                            self.process.kill()
                            self.process.wait()
                    self.reader.join(timeout=1.)
        finally:
            self.stderr.close()


def select_target(entries, target):
    choices = [i for i, entry in enumerate(entries) if entry['kind'] == target]
    return min(choices, key=lambda i: entries[i]['distance_m']) if choices else -1


def check_power(args):
    output = ROOT / 'runs' / f"power-{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 1_000_000_000:09d}"
    output.mkdir(parents=True)
    report = {'mode': 'power_check', 'expected_host': args.expected_host, 'motion_commands_sent': 0}
    try:
        link = Link(args.host, args.user, output, False, 10, args.expected_host)
        try:
            report['hardware'] = link.ready
            voltages = link.ready['probe']['voltage_samples_mv']
            low = min(voltages) < MIN_OPERATING_BATTERY_MV
            report['status'] = 'charge_recommended' if low else 'battery_read_ok'
            label = 'BATTERY LOW' if low else 'BATTERY READ OK'
            print(f'{label}: {voltages[0]} mV, {voltages[1]} mV', flush=True)
            return 2 if low else 0
        finally:
            link.close()
    except (HardwareProbeError, SshStartupError, SshBridgeClosedError, TimeoutError,
            subprocess.SubprocessError, OSError) as error:
        report.update(status='battery_check_failed', error=str(error))
        print(f'BATTERY CHECK FAILED: {error}', file=sys.stderr, flush=True)
        return 2
    finally:
        (output / 'result.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
        print(f'Log directory: {output}', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='192.168.137.11')
    parser.add_argument('--user', required=True)
    parser.add_argument('--expected-host', choices=('ras1', 'ras2', 'ugrp1'), default='ras2')
    parser.add_argument('--target', choices=('red', 'cyan'), default='red')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--execute', action='store_true')
    mode.add_argument('--pick', action='store_true', help='Execute the calibrated red-cube pick')
    mode.add_argument('--pick-preview', action='store_true', help='Check the calibrated pick target without motion')
    mode.add_argument('--power-check', action='store_true', help='Read the board voltage without moving the robot')
    parser.add_argument('--auto-drive', action='store_true', help='Identify drive directions using the onboard camera')
    parser.add_argument('--front-axle-fit', type=Path)
    parser.add_argument('--camera-fit', type=Path)
    parser.add_argument('--wheel-evidence', type=Path)
    parser.add_argument('--wheelbase-cm', type=float)
    parser.add_argument('--seconds', type=float, default=240.)
    parser.add_argument('--wheel-floor', type=int, choices=(35,), default=35)
    parser.add_argument('--object-shape', choices=('cube', 'published-rectangle'), default='cube')
    parser.add_argument('--cube-edge-mm', type=float, choices=(30.,), default=30.)
    args = parser.parse_args()
    import re
    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]*', args.user):
        parser.error('Invalid SSH user')
    if not 1 <= args.seconds <= 600:
        parser.error('seconds must be between 1 and 600')
    pick_mode = args.pick or args.pick_preview
    execute = args.execute or args.pick
    if pick_mode and (args.target != 'red' or args.object_shape != 'cube'):
        parser.error('Calibrated pick requires the red cube')
    if pick_mode and (args.front_axle_fit is None or args.wheelbase_cm is None
                      or not 0 < args.wheelbase_cm < float('inf')):
        parser.error('Calibrated pick requires --front-axle-fit and measured --wheelbase-cm')
    if args.auto_drive and (not args.pick or args.wheel_evidence is not None):
        parser.error('--auto-drive requires --pick and measures its own wheel directions')
    if args.pick and not args.auto_drive and args.wheel_evidence is None:
        parser.error('Calibrated pick requires --wheel-evidence or --auto-drive')
    if args.power_check:
        return check_power(args)
    output = ROOT / 'runs' / time.strftime('%Y%m%d-%H%M%S')
    output.mkdir(parents=True, exist_ok=False)
    run_mode = 'pick-preview' if args.pick_preview else 'pick' if args.pick else 'execute' if execute else 'check'
    report = {'mode': run_mode, 'target': args.target,
              'expected_host': args.expected_host, 'address': args.host,
              'object_shape': args.object_shape, 'cube_edge_mm': args.cube_edge_mm,
              'model': 'solo-act-model-gseg-step4000', 'image_frontend': 'seg5_v1',
              'camera_geometry': f'published SIM reference; {args.expected_host} calibration pending',
              'wheel_projection': 'experimental nonzero floor 35, original pulse widths, inverse motor permutation',
              'timing': '10 Hz target; motors expire locally; inference pauses logged, no time compression',
              'physical_grasp_success': None, 'status': 'starting'}
    link, approach, history = None, None, None
    stage = 'starting'
    issued_count = 0
    drive_route = None
    began = time.monotonic()
    try:
        if pick_mode:
            from physical_pick import PickApproach, PickCamera, SEED_FRAMES, wheel_motion
            camera = PickCamera(args.expected_host, args.front_axle_fit, args.camera_fit, args.wheelbase_cm)
            report.update(camera_geometry='front-axle entry at fixed forward posture; published near alignment',
                          front_axle_profile_sha256=camera.sha256, wheelbase_cm=args.wheelbase_cm)
            if args.pick:
                if not args.auto_drive:
                    motion, wheel_hash = wheel_motion(args.wheel_evidence, args.expected_host, board_command)
                    report.update(wheel_evidence_sha256=wheel_hash, measured_pulse_motion=motion)
            else:
                link = Link(args.host, args.user, output, False, args.seconds, args.expected_host, camera_only=True)
                report['hardware'] = link.ready
                if link.ready.get('camera_only') is not True or link.ready.get('execute') is not False:
                    raise RuntimeError('Pi did not confirm camera-only mode')
                camera.check_pose(link.ready['pose'])
                stage = 'locate'
                bounds = camera.calibration[1].tolist()
                print(f'Calibrated limits (front axle): x={bounds[0][0]:g} to {bounds[1][0]:g} cm, '
                      f'y={bounds[0][1]:g} to {bounds[1][1]:g} cm.', flush=True)
                input('Place the red cube inside those limits, step back, then press Enter: ')
                samples = []
                report['target_frames'] = []
                for index in range(SEED_FRAMES):
                    frame = link.request({'op': 'observe'})
                    jpeg = base64.b64decode(frame['jpeg'], validate=True)
                    name = f'target-{index + 1:02d}.jpg'
                    (output / name).write_bytes(jpeg)
                    result = camera.inspect_target(jpeg)
                    report['target_frames'].append({'jpeg': name, **result})
                    xy = result['front_axle_xy_cm']
                    coords = f' x={xy[0]:.2f} cm, y={xy[1]:+.2f} cm' if xy is not None else ''
                    print(f"{name}: {result['status']}.{coords}", flush=True)
                    samples.append(xy if result['status'] == 'in_range' else None)
                    if index + 1 < SEED_FRAMES:
                        time.sleep(.25)
                seed = camera.seed(samples)
                report['calibrated_target'] = seed
                if seed is None:
                    report.update(status='pick_target_rejected', calibration_bounds_cm=bounds)
                    print('Pick preview rejected. See the reason for each captured frame above.', flush=True)
                    return
                print(f"Target at front-axle XY (cm): {seed['front_axle_xy_cm']}", flush=True)
                report.update(status='pick_target_confirmed', motion_commands_sent=0)
                return
        import torch
        torch.set_num_threads(4)
        print('Loading published seg5_v1 step4000 ACT model...', flush=True)
        actor = GraspActor.load(ROOT / 'runtime/actor', device='cpu')
        if actor.image_frontend != 'seg5_v1':
            raise ValueError('Wrong actor preprocessing')
        link = Link(args.host, args.user, output, execute, args.seconds, args.expected_host)
        report['hardware'] = link.ready
        if args.pick:
            camera.check_pose(link.ready['pose'])
        if args.auto_drive:
            from visual_drive import reroute, verify_drive
            stage = 'visual drive check'
            print('STAGE visual drive check: six short pulses; wheels stop between images.', flush=True)
            drive_route, motion = verify_drive(link, camera, board_command, output, report)
            report.update(visual_drive_route=drive_route, measured_pulse_motion=motion)
            print('Visual drive check passed. Starting search.', flush=True)
        frame = link.request({'op': 'observe'})
        report['camera_source'] = frame.get('source', 'unspecified')
        jpeg = base64.b64decode(frame['jpeg'], validate=True)
        from harness.grasp_act_data import image_array
        image_array(jpeg)  # enforce the trained 640x480 camera input
        (output / 'first-frame.jpg').write_bytes(jpeg)
        report['hardware'] = link.ready
        print(f"{link.ready['host']} connected, camera 640x480, battery {link.ready['probe'].get('battery_mv')} mV", flush=True)
        print(f"Camera source: {report['camera_source']}", flush=True)
        initial = {'t': frame['t'], 'wheels': [0.] * 4, 'duration_s': [0.] * 4,
                   'pwm': {str(k): v for k, v in FAR_POSTURE.items()}}
        if not execute:
            history = OwnHistory('r1', f'{args.expected_host}-check', initial)
            obs, pixels, _ = history.observe(frame['t'], jpeg, skill='grasp', object_kind=args.target, role='west')
            started = time.monotonic()
            chunk = actor.predict(obs, pixels)
            report.update(status='check_passed', inference_s=time.monotonic()-started,
                          chunk_shape=[len(chunk), len(chunk[0])], motion_commands_sent=0,
                          history='check-only stationary initialization; published FAR_POSTURE, not measured joints')
            print('CHECK PASSED: model, camera, board. Hardware motion commands sent: 0', flush=True)
            return
        hardware, _ = board_command(initial, args.wheel_floor)
        accepted = link.request(hardware)
        initial['t'] = accepted['accepted_at']
        history = OwnHistory('r1', f'{args.expected_host}-live', initial)
        if args.pick:
            approach = PickApproach(contract, camera, motion)
        else:
            approach = SurveyApproach(contract, lambda entries: select_target(entries, args.target))
        if args.object_shape == 'cube':
            from cube_alignment import configure_cube
            configure_cube(approach)
        rule = GraspTransitionRule()
        pending = deque()
        phase = None
        (output / 'rgb/r1').mkdir(parents=True)
        run_start = time.monotonic()
        last_capture_time = None
        with (output / 'events.jsonl').open('w', encoding='utf-8') as events:
            while time.monotonic() - run_start < args.seconds:
                tick_start = time.monotonic()
                frame = link.request({'op': 'observe'})
                now = frame['t']
                jpeg = base64.b64decode(frame['jpeg'], validate=True)
                # Preserve even a frame which later fails observation validation.
                relative = f'rgb/r1/{history.index:06d}.jpg'
                (output / relative).write_bytes(jpeg)
                report['last_capture'] = {'t': now, 'path': relative,
                                          'previous_gap_s': None if last_capture_time is None else now-last_capture_time,
                                          'sha256': hashlib.sha256(jpeg).hexdigest()}
                last_capture_time = now
                obs, pixels, relative = history.observe(now, jpeg, skill='grasp', object_kind=args.target, role='west')
                inference_s = 0.
                if not approach.arrived:
                    stage = approach.stage
                    requested = approach.step(jpeg, now)
                    if args.pick and stage == 'restore' and approach.seed is not None:
                        print(f"Selected red cube: front-axle XY (cm) {approach.seed['front_axle_xy_cm']}", flush=True)
                    if approach.arrived:
                        record = approach.record()
                        (output / 'approach.json').write_text(json.dumps(record, indent=2), encoding='utf-8')
                        if not (approach.align_reason or '').startswith('aligned_'):
                            raise RuntimeError(f'Approach/alignment failed: {approach.reason}, {approach.align_reason}')
                        clock = contract.IssuedClock()
                        clock.skill = ('grasp', args.target, 'west', 'none')
                        clock.started = now + contract.PERIOD_S - approach.approach_seconds()
                        history.clock = clock
                else:
                    stage = 'ACT grasp'
                    if not pending:
                        # Wheel pulse deadlines continue running on the Pi during inference.
                        started = time.monotonic()
                        chunk = actor.predict(obs, pixels)
                        inference_s = time.monotonic() - started
                        if inference_s > 1.5:
                            raise TimeoutError('Inference exceeded 1.5s; Pi heartbeat deadline is 2.5s')
                        pending.extend(contract.decode_action(row) for row in chunk)
                    action = pending.popleft()
                    requested = {'t': now, **{key: action[key] for key in ('wheels', 'duration_s', 'pwm')}}
                if stage != phase:
                    print(f'STAGE {stage}', flush=True)
                    phase = stage
                hardware, applied_wheels = board_command(requested, args.wheel_floor)
                if drive_route is not None:
                    hardware = reroute(hardware, drive_route)
                accepted = link.request(hardware)
                issued_count += 1
                issued = dict(requested, t=accepted['accepted_at'], wheels=applied_wheels,
                              pwm={key: accepted['pwm'][key] for key in requested['pwm']})
                history.issue(issued)
                events.write(json.dumps({'stage': stage, 'observation': obs, 'requested': requested,
                                         'issued': issued, 'board': hardware, 'inference_s': inference_s,
                                         'history_audit': history.last_audit,
                                         'capture_gap_s': report['last_capture']['previous_gap_s'],
                                         'approach_trace': approach.trace[-1] if stage == 'approach' and approach.trace else None}) + '\n')
                events.flush()
                if stage == 'ACT grasp' and rule.observe(issued['t'], issued):
                    report.update(status='grasp_command_sequence_complete',
                                  note='Own-command rule fired; physical lift requires observation')
                    if args.pick:
                        (output / 'lift-review.jpg').write_bytes(jpeg)
                        report['lift_review_image'] = 'lift-review.jpg'
                    print('GRASP COMMAND SEQUENCE COMPLETE. Verify the actual object lift.', flush=True)
                    break
                time.sleep(max(0., contract.PERIOD_S - (time.monotonic() - tick_start)))
            else:
                raise TimeoutError('Trial time budget reached')
    except BaseException as error:
        report.update(status='interrupted' if isinstance(error, KeyboardInterrupt) else 'failed', error=str(error))
        raise
    finally:
        try:
            if link:
                link.close()
        finally:
            report.update(wall_s=time.monotonic() - began, last_stage=stage,
                          loop_commands_acknowledged=issued_count)
            if pick_mode and not execute:
                report['motion_commands_sent'] = 0
            if history is not None:
                report['history_audit'] = history.last_audit
            if approach is not None:
                (output / 'approach.json').write_text(json.dumps(approach.record(), indent=2), encoding='utf-8')
                (output / 'approach-trace.json').write_text(json.dumps(approach.trace, indent=2), encoding='utf-8')
                (output / 'alignment-trace.json').write_text(json.dumps(approach.alignment_trace(), indent=2), encoding='utf-8')
            (output / 'result.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
            print(f'Log directory: {output}', flush=True)


if __name__ == '__main__':
    raise SystemExit(main())
