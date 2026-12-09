"""Run the branch's camera-based door navigation on an unloaded RAS2."""

import argparse
from collections import Counter
import json
import math
from pathlib import Path
from statistics import median
import sys
import time


PROFILE = Path("configs/real_robot/ras2_pick_20261205.json")


def make_places(projection):
    import cv2
    import numpy as np
    from harness.place_memory_v1 import (
        MIN_GAP_PX, PILLAR_RUN_PX, RANGE_BIAS_K, PlaceMemory, _undistort, door_candidates_near, true_range,
    )

    class Ras2PlaceMemory(PlaceMemory):
        def __init__(self):
            super().__init__(projection)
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

        def observe(self, jpeg, *args, **kwargs):
            return super().observe(self.wall_frame(jpeg), *args, **kwargs)

        def open_distance(self, jpeg, *args, **kwargs):
            return super().open_distance(self.wall_frame(jpeg), *args, **kwargs)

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

        def clipped_opening(self, jpeg):
            """A one-sided sighting can guide rotation, never translation."""
            _, _, present, visible = self._wall_mask(jpeg)
            view = np.flatnonzero(visible)
            walls = np.flatnonzero(present & visible)
            if not len(walls):
                return None
            first, last = int(walls[0]), int(walls[-1])
            if last - first < 10:
                return None
            left, right = first - view[0], view[-1] - last
            if left >= MIN_GAP_PX and right < 11 and present[first:first + 11].all():
                return "left"
            if right >= MIN_GAP_PX and left < 11 and present[last - 10:last + 1].all():
                return "right"
            return None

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

        def visible_opening_area(self, jpeg, posture, opening):
            """Count rectified pixels inside the aperture between the two panel edges."""
            _, wall, _, _ = self._wall_mask(jpeg)
            height, width = wall.shape
            _, axes = projection.camera_extrinsics(posture)
            vertical = projection.K @ axes[:, 2]
            rows = np.arange(height)
            upper, lower = [], []
            for (x, y), side in zip(opening["jamb_pixels"], (-1, 1)):
                foot = round(y)
                if not (0 <= foot < height and 4 <= round(x) < width - 4):
                    return 0
                if not self._valid_pixels[foot, round(x)]:
                    return 0

                # A vertical edge may lean in the image when the camera is pitched.
                line = np.cross([x, y, 1.0], vertical)
                if abs(line[0]) < 1e-6:
                    return 0
                edge = -(line[1] * rows + line[2]) / line[0]
                # Probe just inside each panel so a wall behind the slit does
                # not set the top of the opening.
                sample = np.rint(edge[:foot + 1, None]).astype(int) + side * np.arange(2, 7)
                valid = (sample >= 0) & (sample < width)
                green = (valid & wall[rows[:foot + 1, None], sample.clip(0, width - 1)]).sum(axis=1) >= 3
                supported = np.flatnonzero(np.convolve(green, np.ones(5, dtype=int), mode="valid") == 5)
                if not len(supported) or foot < 5:
                    return 0
                top = supported[0]
                upper.append([edge[top], top])
                lower.append([x, y])

            # The far room may be green too. All camera pixels in the
            # projected aperture count, including the background seen through it.
            polygon = np.rint([upper[0], upper[1], lower[1], lower[0]]).astype(np.int32)
            aperture = np.zeros(wall.shape, dtype=np.uint8)
            cv2.fillConvexPoly(aperture, polygon, 1)
            return int(np.count_nonzero(aperture & self._valid_pixels))

    return Ras2PlaceMemory()


def make_nav(kit, places, goal):
    from harness.carry_nav_v1 import (
        CORRIDOR_CLEAR_M, DOOR_AGREE_M, SEARCH_STEPS, STANDOFFS_M, STOP_CLEAR_M, CarryNav,
    )
    from harness.place_memory_v1 import NEAR_WIDTH_M
    from scripts.run_grasp_act_student import CARRY_PASS_CROSS_M, CARRY_PASS_STANDOFF_M

    class Ras2DoorNav(CarryNav):
        def __init__(self):
            super().__init__(kit, places, {"x": 0.0, "y": 0.0, "yaw": 0.0}, [], "through_door")
            self.scan_views = {}
            self.clipped_views = {}
            self.area_views = []
            self.face_tries = self.centre_tries = self.normal_tries = 0
            self.frame_id = None
            self.last_face_angle = None

        def _search(self):
            self.searches += 1
            self.phase = "search"
            self.open.clear()
            self.scan_views.clear()
            self.clipped_views.clear()
            count = SEARCH_STEPS * 2
            # Twice as many camera stops with the same nominal sweep angle.
            # Sweeps rotate on the spot, including when no door is visible.
            name = f"search_{self.searches}"
            self._extend("arm:far," + ",".join(["left:15,pause:0.8"] * count),
                         looks=[(i, name, False) for i in range(count)])

        def _turn_and_look(self, spec, phase="face_opening"):
            pause = self.kit.CARRY_LOOK_S
            self.phase = phase
            self._extend(f"{spec},pause:{pause}", looks=[(-1, phase, True)])

        @staticmethod
        def _turn(angle):
            return f"{'left' if angle >= 0 else 'right'}:{abs(angle):.2f}"

        def step(self, jpeg, posture):
            self._image, self._posture = jpeg, posture
            pulse = super().step(jpeg, posture)
            if pulse is not None and self.phase == "search":
                look = next((look for look in self.looks
                             if look["rows"][0] <= self.i - 1 < look["rows"][1]), None)
                if look is not None:
                    opening = self.places.opening(jpeg, posture)
                    frame = self.frame_id if self.frame_id is not None else self.i
                    if opening is not None:
                        seen = self.scan_views.setdefault(look["rows"][0], {})
                        if frame not in seen:
                            seen[frame] = {**opening, "visible_area_px2":
                                           self.places.visible_opening_area(jpeg, posture, opening)}
                    else:
                        clipped = self.places.clipped_opening(jpeg)
                        if clipped is not None:
                            self.clipped_views.setdefault(look["rows"][0], {})[frame] = clipped
            return pulse

        def _door_at(self, opening):
            pose = self.pose
            c, s = math.cos(pose["yaw"]), math.sin(pose["yaw"])
            points = [[pose["x"] + c*x - s*y, pose["y"] + s*x + c*y]
                      for x, y in (opening["left"], opening["right"])]
            left, right = points
            return {"kind": "door", "x": (left[0] + right[0])/2, "y": (left[1] + right[1])/2,
                    "left": left, "right": right, "width_m": math.dist(left, right), "observations": 1}

        def _next(self):
            if self.phase == "search":
                return self._face_remembered_opening()

            if self.phase == "face_opening":
                opening = self.places.opening(self._image, self._posture)
                if opening is None:
                    corrections = ("left:15", "right:30")
                    if self.face_tries >= len(corrections):
                        return self._stop("remembered_opening_not_reacquired")
                    spec = corrections[self.face_tries]
                else:
                    angle = opening["camera_bearing"]
                    pulse = self.kit.CARRY_UNIT["left"]
                    # Aim to the nearest turn pulse. If a correction already
                    # bracketed the centre, avoid oscillating across it.
                    bracketed = (self.last_face_angle is not None and angle * self.last_face_angle < 0
                                 and abs(angle) <= pulse)
                    if abs(angle) <= pulse / 2 or bracketed:
                        self.door = self.door_remembered = self._door_at(opening)
                        self.steps.append({"decision": "opening_reacquired", "width_m": opening["width_m"],
                                           "centre_xy_m": [self.door["x"], self.door["y"]],
                                           "camera_bearing_deg": math.degrees(angle)})
                        return self._move_to_centre(opening)
                    if self.face_tries >= self.kit.CARRY_PASS_TRIES:
                        return self._stop("opening_could_not_be_centered")
                    self.last_face_angle = angle
                    spec = self._turn(math.degrees(angle))
                self.face_tries += 1
                return self._turn_and_look(spec)

            if self.phase == "opening_area_scan":
                return self._measure_area_view()

            if self.phase in ("centre_opening", "align_normal", "opening_area_final", "pass_wait"):
                opening = self.places.opening(self._image, self._posture)
                if opening is None:
                    return self._stop("opening_not_confirmed_after_movement")
                door = self._door_at(opening)
                if math.hypot(door["x"] - self.door["x"], door["y"] - self.door["y"]) > DOOR_AGREE_M:
                    return self._stop("remembered_opening_position_changed")
                self.door = door
                if self.phase == "centre_opening":
                    return self._move_to_centre(opening)
                if self.phase in ("opening_area_final", "pass_wait"):
                    return self._cross_from_area_view(opening)
                return self._align_normal(opening)

            return super()._next()

        def _face_remembered_opening(self):
            def remaining_turns(tick):
                return sum(1 if w[0] < 0 < w[1] else -1 if w[1] < 0 < w[0] else 0
                           for w, _ in self.rows[tick:self.i])

            stable = {tick: list(views.values()) for tick, views in self.scan_views.items() if len(views) >= 2}
            steps = {"decision": "return_to_opening"}
            if stable:
                tick, views = max(stable.items(), key=lambda item: (
                    median(view["visible_area_px2"] for view in item[1]),
                    -median(abs(view["camera_bearing"]) for view in item[1]),
                ))
                sample = views[-1]
                turns = remaining_turns(tick)
                steps.update(look_row=tick, width_m=sample["width_m"], jambs_in_body=[sample["left"], sample["right"]],
                             visible_area_px2=median(view["visible_area_px2"] for view in views))
            else:
                # While turning left, an opening cropped on the left in one
                # view and cropped on the right in the next lies between them.
                stops = [look["rows"][0] for look in self.looks if look["phase"] == f"search_{self.searches}"]
                pair = next(((a, b) for a, b in zip(stops, stops[1:])
                             if list(self.clipped_views.get(a, {}).values()).count("left") >= 2
                             and list(self.clipped_views.get(b, {}).values()).count("right") >= 2), None)
                if pair is None:
                    return self._stop("door_not_seen_during_scan")
                turns = round(sum(remaining_turns(tick) for tick in pair) / 2)
                steps.update(clipped_look_rows=pair)
            # Return the shorter way around after the sweep and use a new frame
            # to correct for the difference between nominal and physical yaw.
            revolution = round(math.tau / self.kit.CARRY_UNIT["left"])
            turns = (turns + revolution // 2) % revolution - revolution // 2
            self.last_face_angle = None
            self.face_tries = 0
            self.steps.append(dict(steps, turn_pulses_to_undo=turns))
            return self._turn_and_look(f"{'right' if turns >= 0 else 'left'}:{abs(turns)}p")

        def _centre_tolerance(self):
            # Lateral error made by one half of the smallest turn at standoff.
            return CARRY_PASS_STANDOFF_M * math.sin(self.kit.CARRY_UNIT["left"] / 2)

        def _move_to_centre(self, opening):
            _, _, facts = self.kit.carry_door_step(self.door, self.pose)
            centre_error = abs(opening["camera_off_axis_m"])
            tolerance = self._centre_tolerance()
            self.steps.append({"decision": "check_centreline", "camera_off_axis_m": centre_error,
                               "tolerance_m": tolerance, "in_front_m": facts["in_front_m"]})
            if abs(facts["in_front_m"]) < STOP_CLEAR_M:
                return self._stop("too_close_for_centre_movement")
            if (centre_error <= tolerance
                    and facts["in_front_m"] <= CARRY_PASS_STANDOFF_M + self.kit.CARRY_UNIT["fwd"]):
                angle = facts["turn_to_face_deg"] - math.degrees(opening["camera_yaw"])
                return self._turn_and_look(self._turn(angle), phase="align_normal")
            if self.centre_tries >= self.kit.CARRY_PASS_TRIES:
                return self._stop("opening_could_not_be_centered")
            self.centre_tries += 1

            nx, ny, obstacles = self._door_side()
            tx, ty = -ny, nx
            yaw = self.pose["yaw"] + math.radians(facts["turn_to_face_deg"]) - opening["camera_yaw"]
            cam_x, cam_y = opening["camera_origin"]
            cos_yaw, sin_yaw = math.cos(yaw), math.sin(yaw)
            offset_x = cos_yaw * cam_x - sin_yaw * cam_y
            offset_y = sin_yaw * cam_x + cos_yaw * cam_y
            camera_t = tx * offset_x + ty * offset_y
            preferred = min(CARRY_PASS_STANDOFF_M, facts["in_front_m"])
            tried = []
            self.phase = "centre_opening"
            for distance in [preferred] + sorted({d for d, _ in STANDOFFS_M} - {preferred},
                                                  key=lambda d: abs(d - preferred)):
                target = [self.door["x"] + nx * distance - tx * camera_t,
                          self.door["y"] + ny * distance - ty * camera_t]
                clearance = self.kit.carry_point_clearance(target, obstacles)
                if clearance >= STOP_CLEAR_M and self._go(
                    target, obstacles, "move_camera_to_centreline", "centre_opening",
                    {"standoff_m": distance, "clearance_m": clearance},
                ):
                    return
                tried.append({"standoff_m": distance, "clearance_m": clearance})
            self.steps.append({"decision": "centreline_targets_rejected", "targets": tried})
            return self._stop("no_clear_route_to_centreline")

        def _align_normal(self, opening):
            _, _, facts = self.kit.carry_door_step(self.door, self.pose)
            error = facts["turn_to_face_deg"] - math.degrees(opening["camera_yaw"])
            resolution = math.degrees(self.kit.CARRY_UNIT["left"])
            if abs(opening["camera_off_axis_m"]) > self._centre_tolerance():
                return self._move_to_centre(opening)
            aligned = abs(error) <= resolution and abs(facts["turn_to_face_deg"]) <= resolution
            self.steps.append({"decision": "check_opening_normal", "aligned": aligned,
                               "camera_normal_error_deg": error, **facts})
            if not aligned:
                if self.normal_tries >= self.kit.CARRY_PASS_TRIES:
                    return self._stop("opening_normal_not_aligned")
                self.normal_tries += 1
                return self._turn_and_look(self._turn(error), phase="align_normal")
            self.area_views.clear()
            return self._measure_area_view()

        def _area_view(self, opening, door):
            kind, _, facts = self.kit.carry_door_step(door, self.pose)
            pulse = self.kit.CARRY_UNIT["left"]
            axis_error = abs(opening["camera_off_axis_m"])
            heading = facts["turn_to_face_deg"]
            normal_error = heading - math.degrees(opening["camera_yaw"])
            margin = min(CARRY_PASS_CROSS_M, door["width_m"] / 2 - CORRIDOR_CLEAR_M)
            crossing_clear = kind == "pass" and max(axis_error, abs(facts["straight_crossing_offset_m"])) <= margin
            width_ok = NEAR_WIDTH_M[0] <= opening["width_m"] <= NEAR_WIDTH_M[1]
            area = self.places.visible_opening_area(self._image, self._posture, opening)
            centred = (axis_error <= self._centre_tolerance() and abs(opening["camera_bearing"]) <= pulse
                       and facts["in_front_m"] >= STOP_CLEAR_M)
            aligned = max(abs(heading), abs(normal_error)) <= math.degrees(pulse)
            eligible = area > 0 and centred and aligned and (goal == "door" or not width_ok or crossing_clear)
            return {
                **facts, "visible_area_px2": area, "camera_off_axis_m": axis_error,
                "camera_normal_error_deg": normal_error, "margin_m": margin, "width_ok": width_ok,
                "crossing_clear": crossing_clear, "eligible": eligible,
            }

        def _measure_area_view(self):
            # Compare at one chassis position so moving closer cannot inflate the score.
            offsets = (0, 1, -1)
            offset = offsets[len(self.area_views)]
            view = {"offset_pulses": offset, "eligible": False, "visible_area_px2": 0}
            opening = self.places.opening(self._image, self._posture)
            if opening is not None:
                door = self._door_at(opening)
                if math.hypot(door["x"] - self.door["x"], door["y"] - self.door["y"]) <= DOOR_AGREE_M:
                    view.update(self._area_view(opening, door))
            self.area_views.append(view)
            self.steps.append({"decision": "measure_opening_area", **view})
            if len(self.area_views) < len(offsets):
                turn = "left:1p" if offset == 0 else "right:2p"
                return self._turn_and_look(turn, phase="opening_area_scan")

            eligible = [view for view in self.area_views if view["eligible"]]
            if goal != "door" and any(view["width_ok"] for view in eligible):
                eligible = [view for view in eligible if view["width_ok"]]
            if not eligible:
                return self._stop("opening_area_alignment_not_confirmed")
            best = max(eligible, key=lambda view: (view["visible_area_px2"], -abs(view["camera_normal_error_deg"])))
            self.steps.append({"decision": "select_largest_opening_view", **best})
            return self._turn_and_look(f"left:{best['offset_pulses'] - offset}p", phase="opening_area_final")

        def _cross_from_area_view(self, opening):
            facts = self._area_view(opening, self.door)
            self.steps.append({"decision": "confirm_largest_opening_view", **facts})
            if not facts["eligible"]:
                return self._stop("opening_area_alignment_not_confirmed")
            if goal == "door":
                return self._stop("in_front_of_door")
            if not facts["width_ok"]:
                return self._stop("opening_width_outside_verified_range")

            _, _, obstacles = self._door_side()
            waypoints, clear = self.kit.carry_route(
                [self.pose["x"], self.pose["y"]], [self.door["x"], self.door["y"]],
                obstacles, clearance=CORRIDOR_CLEAR_M,
            )
            if not clear or waypoints:
                return self._stop("straight_crossing_obstructed")
            return super()._pass(facts["straight_distance_m"])

        def _extend(self, spec, looks=()):
            # A missed green wall can score as 4 m of open floor. Without a
            # detected door, end the test instead of driving toward that score.
            if self.phase == "search_move":
                return self._stop("door_not_found_search_move_blocked")
            return super()._extend(spec, looks)

        def record(self):
            return {**super().record(), "goal": goal}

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
            # Finish once the crossing pulses and their pauses have run. The
            # original carry would now turn around to look for a delivery zone.
            if nav.phase == "pass" and nav.i == len(nav.rows):
                return "pass_commands_completed"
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
            look = next((look["phase"] for look in nav.looks
                         if look["rows"][0] <= nav.i - 1 < look["rows"][1]), None)
            row = command({
                "t": now, "wheels": list(wheels),
                "duration_s": [seconds if wheel else 0.0 for wheel in wheels],
                "pwm": pwm,
            })
            io.send(row)
            sent = io.ticks[-1]
            next_command = io.t_wall0 + sent["t_wall"] + PERIOD_S
            trace.write(json.dumps({"phase": nav.phase, "look": look, "command": row, **sent}) + "\n")
            if look is not None:
                (frames / f"{io.tick:05d}-{look}.jpg").write_bytes(jpeg)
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
    mode.add_argument("--stop-at-door", action="store_true", help="use CarryNav's door goal and stop before crossing")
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
            "frames_by_look": nav.places.frames,
            "door_candidates_by_look": dict(Counter(o["phase"] for o in nav.places.observations)),
        }
        (args.out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    print(json.dumps({key: value for key, value in summary.items() if key != "nav"}, indent=2))
    return int("stop_error" in summary or summary["outcome"] not in {
        "observed", "in_front_of_door", "pass_commands_completed",
    })


if __name__ == "__main__":
    raise SystemExit(main())
