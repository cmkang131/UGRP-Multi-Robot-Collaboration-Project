"""Fit a candidate camera mount transform from marked Solo calibration JPEGs."""

import argparse
import hashlib
import inspect
import json
from pathlib import Path
import sys

import cv2
import numpy as np


def labeled_samples(document):
    samples = [s for s in document['samples'] if s['known_cube_center_xy_m'] is not None]
    paths = [s['path'] for s in samples]
    if len(set(paths)) != len(paths) or any(Path(p).name != p for p in paths):
        raise ValueError('Expected unique JPEG filenames relative to samples.json')
    return samples


def verify_image(folder, sample):
    name = sample['path']
    data = (folder / name).read_bytes()
    if hashlib.sha256(data).hexdigest() != sample['sha256']:
        raise ValueError(f'JPEG checksum mismatch: {name}')
    image = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None or image.shape[:2] != (480, 640):
        raise ValueError(f'Expected a 640x480 JPEG: {name}')


def fit_mount(local, normalized):
    if len(local) < 6 or np.linalg.matrix_rank(local - local.mean(axis=0)) < 3:
        raise ValueError('Need at least six spatially distributed marks in each fit')
    camera = np.eye(3)
    image_points = normalized[:, None, :]
    found, rotation, translation = cv2.solvePnP(
        local, image_points, camera, None, flags=cv2.SOLVEPNP_SQPNP)
    if not found:
        raise ValueError('Camera transform could not be fitted')
    rotation, translation = cv2.solvePnPRefineLM(
        local, image_points, camera, None, rotation, translation)
    matrix = cv2.Rodrigues(rotation)[0]
    offset = translation.ravel()
    if not np.isfinite(matrix).all() or not np.isfinite(offset).all():
        raise ValueError('Camera transform must be finite')
    if np.any((local @ matrix.T + offset)[:, 2] <= 0):
        raise ValueError('Fitted points must be in front of the camera')
    return matrix, offset


def intersect_plane(origins, axes, normalized, height, rotation, translation):
    corrected_origins = origins - axes.transpose(0, 2, 1) @ (rotation.T @ translation)
    camera_rays = np.column_stack((normalized, np.ones(len(normalized)))) @ rotation
    world_rays = (camera_rays[:, None, :] @ axes).squeeze(axis=1)
    if np.any(world_rays[:, 2] >= -1e-6) or np.any(corrected_origins[:, 2] <= height):
        raise ValueError('Camera rays must intersect the cube top in front of the lens')
    distances = (height - corrected_origins[:, 2]) / world_rays[:, 2]
    return (corrected_origins + distances[:, None] * world_rays)[:, :2]


def fit_report(folder, samples, marks, height, geometry):
    if set(marks) != {s['path'] for s in samples}:
        raise ValueError('Mark every labeled JPEG with a pixel pair or null for an excluded frame')
    names, pixels, points, origins, axes = [], [], [], [], []
    for sample in samples:
        verify_image(folder, sample)
        name = sample['path']
        mark = marks[name]
        if mark is None:
            continue
        uv = np.asarray(mark, dtype=float)
        xy = np.asarray(sample['known_cube_center_xy_m'], dtype=float)
        if uv.shape != (2,) or not np.all((uv >= [0, 0]) & (uv <= [639, 479])):
            raise ValueError(f'Invalid marked pixel: {name}')
        if xy.shape != (2,) or not np.isfinite(xy).all():
            raise ValueError(f'Invalid measured cube position: {name}')
        origin, basis = geometry.camera_extrinsics({int(k): v for k, v in sample['commanded_pose'].items()})
        names.append(name)
        pixels.append(uv)
        points.append([*xy, height])
        origins.append(origin)
        axes.append(basis)

    xyz = np.asarray(points).reshape(-1, 3)
    origins, axes = map(np.asarray, (origins, axes))
    placements = np.unique(xyz, axis=0)
    if len(placements) < 4:
        raise ValueError('Need visible marks from at least four measured placements')
    uv = np.asarray(pixels)[:, None, :]
    normalized = cv2.fisheye.undistortPoints(uv, geometry.K, geometry.D)
    roundtrip = cv2.fisheye.distortPoints(normalized, geometry.K, geometry.D)
    if not np.allclose(roundtrip, uv, rtol=0, atol=1e-5):
        raise ValueError('Marked pixels are outside the invertible fisheye model')
    normalized = normalized.reshape(-1, 2)
    local = (axes @ (xyz - origins)[:, :, None]).squeeze(axis=2)
    rotation, translation = fit_mount(local, normalized)
    baseline = intersect_plane(origins, axes, normalized, height, np.eye(3), np.zeros(3))
    held_out = np.empty_like(baseline)
    for placement in placements:
        test = (xyz == placement).all(axis=1)
        fold = fit_mount(local[~test], normalized[~test])
        held_out[test] = intersect_plane(origins[test], axes[test], normalized[test], height, *fold)

    baseline_cm = 100 * np.linalg.norm(baseline - xyz[:, :2], axis=1)
    held_out_cm = 100 * np.linalg.norm(held_out - xyz[:, :2], axis=1)
    return {
        'status': 'candidate_fitted_offline',
        'calibration_applied': False,
        'target_top_height_m': height,
        'marked_frames': len(names),
        'excluded_frames': [name for name, mark in marks.items() if mark is None],
        'marked_placements': len(placements),
        'transform_convention': 'corrected_camera_point = rotation @ nominal_camera_point + translation_m',
        'rotation': rotation.tolist(),
        'translation_m': translation.tolist(),
        'reference_error_cm': {'median': float(np.median(baseline_cm)), 'max': float(baseline_cm.max())},
        'held_out_placement_error_cm': {'median': float(np.median(held_out_cm)), 'max': float(held_out_cm.max())},
        'frames': [{
            'path': name, 'marked_top_pixel': uv[index, 0].tolist(),
            'known_center_xy_m': xyz[index, :2].tolist(),
            'reference_xy_m': baseline[index].tolist(), 'held_out_xy_m': held_out[index].tolist(),
            'reference_error_cm': float(baseline_cm[index]), 'held_out_error_cm': float(held_out_cm[index]),
        } for index, name in enumerate(names)],
    }


def write_new(path, data):
    with path.open('x', encoding='utf-8') as output:
        json.dump(data, output, indent=2, allow_nan=False)
        output.write('\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--samples', type=Path, required=True)
    parser.add_argument('--marks', type=Path, required=True, help='JPEG names mapped to top-center pixels or null')
    parser.add_argument('--runtime', type=Path, required=True, help='Published runtime/solo_pipeline folder')
    parser.add_argument('--output', type=Path, required=True, help='New candidate JSON file')
    args = parser.parse_args()
    raw = args.samples.read_bytes()
    document = json.loads(raw)
    if document.get('status') != 'raw_calibration_evidence_recorded':
        raise ValueError('Expected a completed calibration capture')
    samples = labeled_samples(document)
    if args.output.exists():
        parser.error(f'Output already exists: {args.output}')
    height = float(document['target_edge_m'])
    if document.get('target_shape') != 'cube' or not np.isfinite(height) or height <= 0:
        raise ValueError('Expected a cube with a positive edge length')
    sys.path.insert(0, str(args.runtime.resolve()))
    from harness.approach_survey_v1_parts import ground_projection

    marks = args.marks.read_bytes()
    report = fit_report(args.samples.parent, samples, json.loads(marks), height, ground_projection)
    report.update(
        host=document['expected_host'],
        samples_sha256=hashlib.sha256(raw).hexdigest(),
        marks_sha256=hashlib.sha256(marks).hexdigest(),
        reference_geometry_sha256=hashlib.sha256(Path(inspect.getfile(ground_projection)).read_bytes()).hexdigest(),
    )
    write_new(args.output, report)
    print(f"{report['host']}: {report['marked_frames']}/{len(samples)} marked frames")
    for field in ('reference_error_cm', 'held_out_placement_error_cm'):
        print(f"{field}: median={report[field]['median']:.2f} cm, max={report[field]['max']:.2f} cm")
    print(f'Offline candidate saved: {args.output}')


if __name__ == '__main__':
    main()
