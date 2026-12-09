"""Run the branch's camera-based door navigation on an unloaded RAS2."""

import argparse
from collections import Counter
import json
import math
from pathlib import Path
import sys
import time


PROFILE = Path("configs/real_robot/ras2_pick_20261205.json")

# MasterPi drawing dimensions and a buffer for projection and unmeasured protrusions.
BASE_HALF_LENGTH_M = .185 / 2
BASE_HALF_WIDTH_M = .162 / 2
FOOTPRINT_MARGIN_M = .035
MIN_OPENING_M = .25
FORWARD_LOOK_M = .085
MAX_UNOBSERVED_TRAVEL_M = .80
SEARCH_SETTLE_TICKS = 4
SEARCH_CONFIRM_TICKS = 8


def make_places(projection):
    import cv2
    import numpy as np
    from harness.place_memory_v1 import (
        MIN_GAP_PX, PILLAR_RUN_PX, RANGE_BIAS_K, _undistort, door_candidates_near, true_range,
    )

    class Ras2Vision:
        def __init__(self):
            self._frame = self._wall_frame = None
            self._mask_frame = self._mask = None
            self._valid_pixels = _undistort(np.full((480, 640), 255, dtype=np.uint8), projection) == 255
            self._inverse_intrinsics = np.linalg.inv(projection.K)

        def wall_frame(self, jpeg):
            if jpeg is not self._frame:
                image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
                if image is None or image.shape != (480, 640, 3):
                    raise ValueError("Expected a 640x480 RAS2 camera frame")
                hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
                hue, sat, value = (hsv[:, :, channel] for channel in range(3))
                # The two jambs in run 190106 measured H=88..97, with some
                # earlier wall frames nearer H=71. Map that colour range to
                # the original detector's dark green and keep its width gate.
                wall = (hue >= 55) & (hue <= 105) & (sat > 110)
                hue[wall] = 65
                value[wall] = np.minimum(value[wall], 110)
                ok, encoded = cv2.imencode(".jpg", cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR),
                                           [cv2.IMWRITE_JPEG_QUALITY, 98])
                if not ok:
                    raise RuntimeError("Could not encode calibrated wall colours")
                self._frame, self._wall_frame = jpeg, encoded.tobytes()
            return self._wall_frame

        def camera_position(self, posture):
            origin, _ = projection.camera_extrinsics(posture)
            return origin[:2]

        def _wall_mask(self, jpeg):
            frame = self.wall_frame(jpeg)
            if frame is not self._mask_frame:
                bgr = cv2.imdecode(np.frombuffer(frame, np.uint8), cv2.IMREAD_COLOR)
                rectified = _undistort(bgr, projection)
                hue, saturation, value = cv2.cvtColor(rectified, cv2.COLOR_BGR2HSV).transpose(2, 0, 1)
                wall = (hue >= 55) & (hue <= 85) & (saturation > 110) & (value < 140)
                present = wall.sum(axis=0) >= PILLAR_RUN_PX
                visible = rectified.max(axis=(0, 2)) > 12
                self._mask_frame, self._mask = frame, (frame, wall, present, visible)
            return self._mask

        def local_walls(self, jpeg, posture):
            """Sample the green wall at floor level, including near the lens."""
            _, wall, _, visible = self._wall_mask(jpeg)
            cols = np.arange(0, wall.shape[1], 6)
            base = wall.shape[0] - 1 - np.argmax(wall[::-1, cols], axis=0)
            origin, axes = projection.camera_extrinsics(posture)
            rays = np.column_stack([cols, base, np.ones(len(cols))]) @ self._inverse_intrinsics.T @ axes
            supported = (wall[:, cols].sum(0) >= 8) & visible[cols] & (rays[:, 2] < -1e-6)
            cols, rays = cols[supported], rays[supported]
            feet = true_range(origin[:2] - origin[2] * rays[:, :2] / rays[:, 2, None], origin)
            # Keep points supported by a nearby column. The sample spacing
            # must never bridge the gap between two panels.
            adjacent = (np.diff(cols) <= 12) & (np.linalg.norm(np.diff(feet, axis=0), axis=1) <= .12)
            connected = np.zeros(len(feet), dtype=bool)
            connected[:-1] |= adjacent
            connected[1:] |= adjacent
            return feet[connected & (np.linalg.norm(feet, axis=1) <= 1.5)]

        def _jamb_image_points(self, posture, jambs):
            origin, axes = projection.camera_extrinsics(posture)
            delta = jambs - origin[:2]
            rays = np.column_stack([
                delta * (1 + RANGE_BIAS_K * np.linalg.norm(delta, axis=1, keepdims=True)),
                np.full(2, -origin[2]),
            ]) @ axes.T @ projection.K.T
            in_front = rays[:, 2] > 0
            px = np.full((2, 2), -1, dtype=int)
            px[in_front] = np.rint(rays[in_front, :2] / rays[in_front, 2, None]).astype(int)
            return px

        def jambs_in_view(self, posture, jambs):
            width, height = self._valid_pixels.shape[::-1]
            return all(24 <= x < width - 24 and 15 <= y < height - 15
                       and self._valid_pixels[y, x] for x, y in self._jamb_image_points(posture, jambs))

        def visible_jambs(self, jpeg, posture, jambs):
            """Relocate a known jamb from its wall-to-gap depth edge if still visible."""
            _, wall, _, _ = self._wall_mask(jpeg)
            base = wall.shape[0] - 1 - np.argmax(wall[::-1], axis=0)
            base = np.where(wall.sum(0) >= 8, base, -1000)
            origin, axes = projection.camera_extrinsics(posture)
            for index, (x, y) in enumerate(self._jamb_image_points(posture, jambs)):
                if not (12 <= x < wall.shape[1] - 12 and 0 <= y < wall.shape[0]):
                    continue
                cols = np.arange(max(12, x - 35), min(wall.shape[1] - 12, x + 36))
                toward_wall = -1 if index == 0 else 1
                in_gap = cols[:, None] - toward_wall * np.arange(1, 7)
                in_wall = cols[:, None] + toward_wall * np.arange(0, 5)
                near_wall = (np.abs(base[in_wall] - base[cols, None]) <= 25).sum(axis=1) >= 4
                farther_gap = (base[in_gap] < base[cols, None] - 14).sum(axis=1) >= 5
                supported = near_wall & farther_gap
                cols = cols[supported & (np.abs(base[cols] - y) <= 50)]
                rays = np.column_stack([cols, base[cols], np.ones(len(cols))]) @ self._inverse_intrinsics.T @ axes
                rays = rays[rays[:, 2] < -1e-6]
                feet = true_range(origin[:2] - origin[2] * rays[:, :2] / rays[:, 2, None], origin)
                if len(feet):
                    nearest = np.argmin(np.linalg.norm(feet - jambs[index], axis=1))
                    if np.linalg.norm(feet[nearest] - jambs[index]) <= .08:
                        yield index, feet[nearest]

        def opening(self, jpeg, posture):
            """See the opening before making a separate passability decision."""
            frame, wall, present, _ = self._wall_mask(jpeg)
            edges = np.flatnonzero(np.diff(np.r_[False, ~present, False]))
            origin, axes = projection.camera_extrinsics(posture)
            options = []

            def add(left, right, width, pixels):
                centre = (left + right) / 2
                tangent = (right - left) / np.linalg.norm(right - left)
                relative = centre - origin[:2]
                options.append({
                    "left": left.tolist(), "right": right.tolist(), "width_m": width,
                    "jamb_pixels": pixels.tolist(),
                    "image_span_px": float(pixels[1, 0] - pixels[0, 0]),
                    "camera_bearing": math.atan2(relative[1], relative[0]) - math.atan2(axes[2, 1], axes[2, 0]),
                    "camera_off_axis_m": float((origin[:2] - centre) @ tangent),
                    "camera_origin": origin[:2].tolist(),
                    "camera_yaw": math.atan2(axes[2, 1], axes[2, 0]),
                })

            for start, stop in edges.reshape(-1, 2):
                if start < 11 or stop > 629 or stop - start < MIN_GAP_PX:
                    continue
                cols = [start - 1, stop]
                if not present[start - 11:start].all() or not present[stop:stop + 11].all():
                    continue
                base = wall.shape[0] - 1 - np.argmax(wall[::-1, cols], axis=0)
                pixels = np.column_stack([cols, base])
                rays = (np.column_stack([pixels, [1, 1]]) @ self._inverse_intrinsics.T) @ axes
                if np.any(rays[:, 2] >= 0):
                    continue
                feet = origin[:2] - origin[2] * rays[:, :2] / rays[:, 2, None]
                width = float(np.linalg.norm(feet[0] - feet[1]))
                left, right = true_range(feet, origin)
                add(left, right, width, pixels)
            if not options:
                # A more distant wall can be visible through an opening. The
                # original range-based detector handles that backdrop.
                for candidate in door_candidates_near(frame, posture, projection):
                    left, right = np.asarray([candidate["left"], candidate["right"]])
                    delta = np.asarray([left, right]) - origin[:2]
                    # Undo true_range to recover the detector's rectified jamb pixels.
                    floor_rays = np.column_stack([
                        delta * (1 + RANGE_BIAS_K * np.linalg.norm(delta, axis=1, keepdims=True)),
                        [-origin[2], -origin[2]],
                    ])
                    image_rays = floor_rays @ axes.T @ projection.K.T
                    pixels = image_rays[:, :2] / image_rays[:, 2, None]
                    add(left, right, math.dist(left, right), pixels)
            return max(options, key=lambda view: view["image_span_px"], default=None)

    return Ras2Vision()


def make_nav(kit, places, goal):
    import numpy as np
    from scripts.run_grasp_act_student import CARRY_PULSE, CARRY_WHEELS

    class Ras2DoorNav:
        def __init__(self):
            self.places = places
            self.phase = "search"
            self.outcome = None
            self.frame_id = None
            self.last_frame_id = None
            self.steps = []
            self.clearance = {}
            self.frames = Counter()
            self.detections = Counter()
            self.position = np.zeros(2)
            self.yaw = 0.0
            self.travel_m = 0.0
            self.turn_pulses = 0
            self.ticks = 0
            self.candidate = None
            self.candidate_tick = None
            self.door = None
            self.initial_door = None
            self.normal = None
            self.last_door_travel_m = 0.0
            self.missing = 0
            self.wall_memory = {}
            self.previous_action = None
            self.camera_xy = None

        def _rotation(self, turn=0.0):
            angle = self.yaw + turn
            c, s = math.cos(angle), math.sin(angle)
            return np.array([[c, -s], [s, c]])

        def _log(self, decision, **facts):
            self.steps.append({"decision": decision, "tick": self.ticks, **facts})

        def _stop(self, outcome):
            self.outcome = outcome
            self._log("stop", outcome=outcome)
            return None

        def _command(self, action=None):
            self.previous_action = action
            if action is None:
                return (0., 0., 0., 0.), 0., 1.
            strength, seconds = CARRY_PULSE
            if action == "fwd":
                self.position += self._rotation()[:, 0] * kit.CARRY_UNIT[action]
                self.travel_m += kit.CARRY_UNIT[action]
            else:
                self.yaw += kit.CARRY_UNIT[action] * (1 if action == "left" else -1)
            return tuple(strength * wheel for wheel in CARRY_WHEELS[action]), seconds, 1.

        def _opening(self, jpeg, posture):
            opening = self.places.opening(jpeg, posture)
            if opening is None or not .18 <= opening["width_m"] <= .90:
                return None
            return self.position + np.asarray([opening["left"], opening["right"]]) @ self._rotation().T

        def _remember_walls(self, jpeg, posture):
            local = self.places.local_walls(jpeg, posture)
            points = self.position + local @ self._rotation().T
            for point in points:
                cell = tuple(np.rint(point / .025).astype(int))
                self.wall_memory[cell] = point, self.travel_m
            for cell, (_, seen_at) in list(self.wall_memory.items()):
                if self.travel_m - seen_at > MAX_UNOBSERVED_TRAVEL_M:
                    del self.wall_memory[cell]
            # Snapshots from before seeing a gap can have a projected wall
            # in it. Keep fresh observations even when they fall in that region.
            recent = [point for point, _ in self.wall_memory.values()]
            if self.door is not None:
                left, right = self.door
                tangent = (right - left) / np.linalg.norm(right - left)
                centre = (left + right) / 2
                half_width = np.linalg.norm(right - left) / 2
                recent = [p for p in recent if not (
                    abs((p - centre) @ self.normal) < .09
                    and abs((p - centre) @ tangent) < half_width - .035
                )]
                extension = np.arange(0, .26, .015)[:, None] * tangent
                recent.extend(left - extension)
                recent.extend(right + extension)
            return np.asarray(recent + list(points), dtype=float).reshape(-1, 2)

        def _clearance(self, walls, distance=0.0, turn=0.0, heading_offset=0.0):
            """Minimum clearance of the wheelbase and camera assembly over one motion."""
            if not len(walls):
                return math.inf, math.inf
            margin = FOOTPRINT_MARGIN_M
            base = np.array([BASE_HALF_LENGTH_M, BASE_HALF_WIDTH_M]) + margin
            # In the fixed camera pose the arm projects forward from the base.
            # Enclose it and the camera between the base and the camera mount.
            xmin = min(0., self.camera_xy[0]) - margin
            xmax = max(0., self.camera_xy[0]) + .025 + margin
            camera_center = np.array([(xmin + xmax) / 2, self.camera_xy[1] / 2])
            camera_size = np.array([(xmax - xmin) / 2, .055 + abs(self.camera_xy[1]) / 2 + margin])
            wheels_m = camera_m = math.inf
            for fraction in (0., .5, 1.):
                rotation = self._rotation(heading_offset + turn * fraction)
                centre = self.position + rotation[:, 0] * (distance * fraction)
                points = (walls - centre) @ rotation
                wheels_m = min(wheels_m, float(np.max(np.abs(points) - base, axis=1).min()))
                camera_m = min(camera_m, float(np.max(np.abs(points - camera_center) - camera_size, axis=1).min()))
            return wheels_m, camera_m

        def _search(self, observed, walls):
            if self.candidate is None and observed is not None:
                self.candidate = observed
                self.candidate_tick = self.ticks
                self._log("opening_candidate_brake", frame_id=self.frame_id, jambs=observed.tolist())
                return self._command()
            if self.candidate is not None:
                held_ticks = self.ticks - self.candidate_tick
                if held_ticks < SEARCH_SETTLE_TICKS:
                    return self._command()
                matches = observed is not None and np.max(np.linalg.norm(observed - self.candidate, axis=1)) <= .10
                if matches:
                    self.candidate = self.candidate_tick = None
                    self.door = self.initial_door = observed
                    tangent = (observed[1] - observed[0]) / np.linalg.norm(observed[1] - observed[0])
                    self.normal = np.array([-tangent[1], tangent[0]])
                    self.phase = "face_opening"
                    self._log("opening_confirmed", frame_id=self.frame_id, held_ticks=held_ticks,
                              search_turn_pulses=self.turn_pulses, jambs=observed.tolist())
                    return self._command()
                if held_ticks < SEARCH_CONFIRM_TICKS:
                    return self._command()
                self.candidate = self.candidate_tick = None
                self._log("opening_confirmation_timeout", held_ticks=held_ticks)
            if self.turn_pulses >= round(math.tau / kit.CARRY_UNIT["left"]):
                return self._stop("door_not_found")
            if min(self._clearance(walls, turn=kit.CARRY_UNIT["left"])) <= 0:
                return self._stop("search_turn_clearance_not_verified")
            self.turn_pulses += 1
            return self._command("left")

        def _track(self, jpeg, observed, posture):
            if observed is not None:
                agreement = np.max(np.linalg.norm(observed - self.door, axis=1))
                if agreement <= .11:
                    # Blend only observations of the locked opening. The most
                    # recent camera measurement still has most of the weight.
                    self.door = .75 * observed + .25 * self.door
                    tangent = (self.door[1] - self.door[0]) / np.linalg.norm(self.door[1] - self.door[0])
                    direction = np.array([-tangent[1], tangent[0]])
                    if direction @ self.normal > 0:
                        self.normal = direction
                    self.last_door_travel_m = self.travel_m
                    self.missing = 0
                    return True
            local = (self.door - self.position) @ self._rotation()
            edges = list(self.places.visible_jambs(jpeg, posture, local))
            if edges:
                shift = np.mean([foot - local[index] for index, foot in edges], axis=0)
                self.door = self.door + .5 * (shift @ self._rotation().T)
                self.last_door_travel_m = self.travel_m
                self.missing = 0
                return True
            if self.places.jambs_in_view(posture, local):
                self.missing += 1
                return False
            # Near the threshold the jambs leave the forward camera view.
            # Continue only over the bounded, previously observed corridor.
            self.missing = 0
            return self.travel_m - self.last_door_travel_m <= MAX_UNOBSERVED_TRAVEL_M

        def _navigate(self, walls):
            centre = self.door.mean(axis=0)
            width = float(np.linalg.norm(self.door[1] - self.door[0]))
            distance = float((centre - self.position) @ self.normal)
            lateral = float((centre - self.position) @ np.array([-self.normal[1], self.normal[0]]))
            if distance < -(BASE_HALF_LENGTH_M + FOOTPRINT_MARGIN_M + .025):
                return self._stop("pass_commands_completed")
            if goal != "door" and width < MIN_OPENING_M and distance <= .31:
                return self._stop("opening_width_outside_verified_range")
            if goal == "door" and self.phase != "face_opening" and distance <= .27:
                return self._stop("in_front_of_door")

            pulse = kit.CARRY_UNIT["left"]
            if self.phase == "face_opening":
                target = centre
            else:
                # Lead the robot toward the centreline before the opening,
                # then introduce an aim point on the far side of the jambs.
                ahead = .35 if distance > .35 else .24
                target = centre + self.normal * np.clip(ahead - distance, -.65, .22)
                if distance <= .24:
                    target = centre + self.normal * .25
            delta = target - self.position
            error = math.atan2(delta[1], delta[0]) - self.yaw
            error = math.atan2(math.sin(error), math.cos(error))
            # One pulse plus camera jitter can move an estimate across zero.
            # A full-pulse deadband prevents left/right oscillation while the
            # independent footprint check still controls every forward step.
            if self.phase == "face_opening" and abs(error) <= pulse:
                self._log("start_approach", distance_m=distance, lateral_m=lateral)
                self.phase = "approach"

            forward = self._clearance(walls, distance=FORWARD_LOOK_M)
            self.clearance = {"wheel_m": forward[0] if math.isfinite(forward[0]) else None,
                              "camera_m": forward[1] if math.isfinite(forward[1]) else None,
                              "door_distance_m": distance, "door_width_m": width}
            blocked = min(forward) <= 0
            goal_turn = "left" if error >= 0 else "right"
            if abs(error) <= pulse and not blocked:
                self.phase = "pass" if distance <= .24 else "approach"
                return self._command("fwd")
            if blocked and self.previous_action == "fwd":
                self.phase = "avoid"
                self._log("stop_before_wall", **self.clearance)
                return self._command()

            choices = []
            for action in ("left", "right"):
                turn = kit.CARRY_UNIT[action] * (1 if action == "left" else -1)
                sweep = min(self._clearance(walls, turn=turn))
                if sweep <= 0:
                    continue
                preview = min(self._clearance(walls, distance=FORWARD_LOOK_M, heading_offset=turn))
                if action == goal_turn and not blocked:
                    choices.append((preview, action))
                elif blocked and preview > min(forward) + .001:
                    choices.append((preview, action))

            if not choices:
                if self.phase != "face_opening" and not blocked and abs(error) < 2 * pulse:
                    return self._command("fwd")
                return self._stop("no_clear_recovery_turn")
            _, action = max(choices)
            if blocked:
                self.phase = "avoid"
                self._log("turn_to_avoid_wall", direction=action, **self.clearance)
            return self._command(action)

        def step(self, jpeg, posture):
            self.ticks += 1
            self.clearance = {}
            if self.frame_id is not None and self.frame_id == self.last_frame_id:
                return self._command()
            self.last_frame_id = self.frame_id
            if self.camera_xy is None:
                self.camera_xy = self.places.camera_position(posture)
            self.frames[self.phase] += 1
            observed = self._opening(jpeg, posture)
            if observed is not None:
                self.detections[self.phase] += 1
            if self.door is None:
                return self._search(observed, self._remember_walls(jpeg, posture))
            tracked = self._track(jpeg, observed, posture)
            walls = self._remember_walls(jpeg, posture)
            if not tracked:
                if self.missing in (1, 2):
                    return self._command()
                return self._stop("opening_track_lost")
            return self._navigate(walls)

        def record(self):
            return {
                "goal": goal, "phase": self.phase, "outcome": self.outcome, "steps": self.steps,
                "door_remembered": self.initial_door.tolist() if self.initial_door is not None else None,
                "door_last_seen": self.door.tolist() if self.door is not None else None,
                "search_turn_pulses": self.turn_pulses, "rows_issued": self.ticks,
                "last_observed_travel_m": self.last_door_travel_m,
                "pose_estimate": {"x": float(self.position[0]), "y": float(self.position[1]), "yaw": self.yaw},
            }

    return Ras2DoorNav()


def current_frame(io):
    packet = io.camera.newest()
    if io.camera.error or packet is None:
        raise RuntimeError(f"Camera unavailable: {io.camera.error or 'no JPEG'}")
    # The Pi streams at 10 Hz. Stop issuing pulses if five frame periods elapse.
    if time.monotonic() - packet[0]["t_arrival_laptop"] > 0.5:
        raise RuntimeError("Camera frame is stale")
    return io.frame()


def drive(io, nav, command, pwm, cap_s, out):
    from real_robot.skill_io import PERIOD_S

    posture = {int(key): value for key, value in pwm.items()}
    next_command = 0.0
    frames = out / "look-frames"
    frames.mkdir()
    with (out / "commands.jsonl").open("x", encoding="utf-8", buffering=1) as trace:
        last_phase = None
        while True:
            now = io.now()
            if now >= cap_s:
                return "cap_end"
            # Recheck the deadline after sleep. On Windows the existing RealIO
            # sleep can return early, and a new command replaces current pulses.
            while (remaining := next_command - time.monotonic()) > 0:
                time.sleep(remaining)
            jpeg = current_frame(io)
            nav.frame_id = getattr(io, "last_frame_id", None)
            pulse = nav.step(jpeg, posture)
            if pulse is None:
                return nav.outcome or "navigation_ended"
            wheels, seconds, _ = pulse
            row = command({
                "t": now, "wheels": list(wheels),
                "duration_s": [seconds if wheel else 0.0 for wheel in wheels],
                "pwm": pwm,
            })
            io.send(row)
            sent = io.ticks[-1]
            next_command = io.t_wall0 + sent["t_wall"] + PERIOD_S
            trace.write(json.dumps({"phase": nav.phase, "clearance": nav.clearance, "command": row, **sent}) + "\n")
            if nav.phase == "avoid" or nav.candidate is not None or io.tick % 5 == 0:
                (frames / f"{io.tick:05d}-{nav.phase}.jpg").write_bytes(jpeg)
            if nav.phase != last_phase:
                (out / f"{io.tick:05d}-{nav.phase}.jpg").write_bytes(jpeg)
                print(f"{now:6.1f}s  {nav.phase}", flush=True)
                last_phase = nav.phase


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="checkout of the Sim2Real branch")
    parser.add_argument("--host", default="ras2", help="RAS2 DNS name or IP address")
    parser.add_argument("--cmd-port", type=int, default=8765)
    parser.add_argument("--cam-port", type=int, default=8766)
    parser.add_argument("--calibration", type=Path, default=PROFILE)
    parser.add_argument("--cap-s", type=float, default=180.0, help="limit in 0.1 s control ticks, expressed in seconds")
    parser.add_argument("--out", type=Path, required=True, help="new directory for the run")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--observe-only", action="store_true", help="set the camera posture and detect from one JPEG")
    mode.add_argument("--stop-at-door", action="store_true", help="approach the opening and stop short of crossing")
    args = parser.parse_args()
    if not math.isfinite(args.cap_s) or args.cap_s <= 0:
        parser.error("--cap-s must be positive and finite")
    repo = args.repo.resolve()
    if not (repo / "real_robot" / "skill_io.py").is_file():
        parser.error("--repo must point to the sim2real-align-dr-20261208 checkout")
    sys.path.insert(0, str(repo))

    from harness.grasp_act_contract import command
    from harness.approach_survey_v1_parts import ground_projection as projection
    from harness.place_memory_v1 import door_candidates, door_candidates_near
    from real_robot.calibration import load
    from real_robot.sign_brain import SIM_HOLD_PWM, team_kit
    from real_robot.skill_io import RealIO

    calibration_path = (repo / args.calibration).resolve()
    calibration = load(calibration_path)
    if calibration.robot_id != "ras2" or not calibration.measured:
        parser.error("the calibration must be a measured RAS2 profile")
    kit, carry_pwm = team_kit()
    # The profile's vision offset is residual after the warp. RealIO here
    # passes the native JPEG, so use the full far-posture correction.
    pitch = calibration.vision.camera_pitch_offset_deg
    if calibration.camera.enabled:
        pitch += calibration.camera.pitch_offset_deg
    projection.set_camera_pitch_offset_deg(pitch)
    kit.CARRY_BOX_ROW = None  # Empty robot: the former box crop can hide a jamb's foot.
    pwm = carry_pwm(SIM_HOLD_PWM, 1.0)
    goal = "door" if args.stop_at_door else "through_door"
    places = make_places(projection)
    nav = make_nav(kit, places, goal)

    args.out.mkdir(parents=True, exist_ok=False)
    summary = {"host": args.host, "calibration": str(calibration_path), "camera_pwm": pwm, "raw_camera_pitch_deg": pitch,
               "observe_only": args.observe_only, "goal": goal, "cap_s": args.cap_s}
    io = None
    try:
        io = RealIO(args.host, cmd_port=args.cmd_port, cam_port=args.cam_port)
        io.start(pwm)
        jpeg = current_frame(io)
        (args.out / "initial.jpg").write_bytes(jpeg)
        if args.observe_only:
            posture = {int(key): value for key, value in pwm.items()}
            frame = places.wall_frame(jpeg)
            summary["far_candidates"] = door_candidates(frame, posture, projection, kit.CARRY_BOX_ROW)
            summary["near_candidates"] = door_candidates_near(frame, posture, projection, kit.CARRY_BOX_ROW)
            summary["visible_opening"] = places.opening(jpeg, posture)
            summary["outcome"] = "observed"
        else:
            summary["outcome"] = drive(io, nav, command, pwm, args.cap_s, args.out)
    except KeyboardInterrupt:
        summary["outcome"] = "interrupted"
    except Exception as exc:
        summary.update(outcome="error", error=f"{type(exc).__name__}: {exc}")
    finally:
        if io is not None:
            try:
                io.close()
            except Exception as exc:
                summary["stop_error"] = f"{type(exc).__name__}: {exc}"
        summary["nav"] = nav.record()
        summary["vision"] = {
            "frames_by_look": nav.frames,
            "door_candidates_by_look": nav.detections,
        }
        (args.out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    print(json.dumps({key: value for key, value in summary.items() if key != "nav"}, indent=2))
    return int("stop_error" in summary or summary["outcome"] not in {
        "observed", "in_front_of_door", "pass_commands_completed",
    })


if __name__ == "__main__":
    raise SystemExit(main())
