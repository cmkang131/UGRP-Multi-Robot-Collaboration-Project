import hashlib
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest


MODULE = Path(__file__).resolve().parents[1] / 'scripts/ras2_solo/source/front_axle_fit.py'
spec = importlib.util.spec_from_file_location('solo_front_axle_fit', MODULE)
front_axle = importlib.util.module_from_spec(spec)
spec.loader.exec_module(front_axle)

POSE = {'3': 740, '4': 2320, '5': 1320, '6': 1500}
DETECTOR = '0' * 64


def capture(folder, host, distance):
    folder.mkdir()
    frames = []
    for index, left in enumerate((0, 3, -3)):
        jpeg = folder / f'target-{index}.jpg'
        content = f'hash fixture {host} {distance} {left}'.encode()
        jpeg.write_bytes(content)
        frames.append({
            'jpeg': jpeg.name,
            'sha256': hashlib.sha256(content).hexdigest(),
            'selected': {'cx': 320 - 10 * left, 'cy': 600 - 10 * distance},
            'measured_xy_cm': [distance, left],
            'whole_candidates': 1,
        })
    report = folder / 'result.json'
    report.write_text(json.dumps({
        'status': 'capture_complete', 'mode': 'labels', 'measured_origin': front_axle.ORIGIN,
        'host': host, 'hardware': {'host': f'{host}.local', 'camera_only': True, 'pose': POSE},
        'motion_commands_sent': 0, 'detector_sha256': DETECTOR, 'frames': frames,
    }), encoding='utf-8')
    return report


class FrontAxleProfileTest(unittest.TestCase):
    def test_profile_is_bound_to_host_detector_and_pose(self):
        for host in front_axle.ROBOTS:
            with self.subTest(host=host), TemporaryDirectory() as folder:
                paths = [capture(Path(folder) / str(distance), host, distance) for distance in (30, 40)]
                profile = front_axle.fit(paths)
                encoded = json.dumps(profile)
                self.assertEqual(profile['host'], host)
                self.assertEqual(profile['input_kind'], front_axle.PIXEL)
                self.assertLess(profile['held_out_placement_error_cm']['max'], 1e-9)
                ready = front_axle.load_profile(encoded, host, POSE, None, DETECTOR)
                (x, y), in_bounds = front_axle.corrected_xy([310, 250], ready)
                self.assertAlmostEqual(x, 35.)
                self.assertAlmostEqual(y, 1.)
                self.assertTrue(in_bounds)
                self.assertFalse(front_axle.corrected_xy([310, 100], ready)[1])

                wrong_host = next(candidate for candidate in front_axle.ROBOTS if candidate != host)
                with self.assertRaisesRegex(ValueError, 'does not match'):
                    front_axle.load_profile(encoded, wrong_host, POSE, None, DETECTOR)
                with self.assertRaisesRegex(ValueError, 'does not match'):
                    front_axle.load_profile(encoded, host, dict(POSE, **{'3': 741}), None, DETECTOR)
                with self.assertRaisesRegex(ValueError, 'does not match'):
                    front_axle.load_profile(encoded, host, POSE, None, '1' * 64)

    def test_cannot_mix_captures_from_separate_robots(self):
        with TemporaryDirectory() as folder:
            capture_root = Path(folder)
            paths = [capture(capture_root / 'first', 'ras1', 30), capture(capture_root / 'second', 'ras2', 40)]
            with self.assertRaisesRegex(ValueError, 'same robot'):
                front_axle.fit(paths)


if __name__ == '__main__':
    unittest.main()
