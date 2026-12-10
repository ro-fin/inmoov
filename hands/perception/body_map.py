"""Human body pose -> InMoov body joint targets (FULL_ROBOT_PLAN.md §6, step 4).

Input: MediaPipe PoseLandmarker *world* landmarks (metres, origin between the hips, x right,
y down, z away from the camera). Output: targets in each joint's registry unit (command degrees),
anchored at the joint's calibrated home:

    target = home + f * (end - home),   f = human angle / full human angle, clamped to [0, 1]
                                         (or [-1, 1] for two-way joints: rotate, lean, waist)

so a person standing relaxed (arms down, elbows straight, facing the camera) maps to the robot's
home pose whatever the servo direction or range, and the calibrated limits are never exceeded.
`end` is the range end the joint moves toward for that human motion; the left-arm directions come
from the tested profile (standalone_motion/left_arm_safety.json). The right arm and torso are not
calibrated yet, so their directions are defaults that the operator can flip (settings).
"""
import math

# MediaPipe Pose landmark indices (anatomical sides of the person the model sees).
L_SHOULDER, R_SHOULDER, L_ELBOW, R_ELBOW, L_WRIST, R_WRIST, L_HIP, R_HIP = 11, 12, 13, 14, 15, 16, 23, 24
MIN_VISIBILITY = 0.5

# joint id -> (human feature, full human angle in degrees, direction): direction +1 = toward the larger
# end of the joint's range, -1 = toward the smaller end. Two-way features use the sign of f as well.
JOINT_MAP = {
    'leftShoulder': ('shoulder_left', 150.0, -1),    # tested: raising forward lowers the command (152 -> 80)
    'leftOmoplate': ('omoplate_left', 90.0, -1),     # tested: lifting outward 149 -> 120
    'leftBicep': ('bicep_left', 140.0, -1),          # tested: lift 149 -> 68
    'leftRotate': ('rotate_left', 90.0, +1),         # tested: inward 135 -> 160, outward -> 95
    'rightShoulder': ('shoulder_right', 150.0, -1),
    'rightOmoplate': ('omoplate_right', 90.0, -1),
    'rightBicep': ('bicep_right', 140.0, -1),
    'rightRotate': ('rotate_right', 90.0, +1),
    'lean': ('lean', 25.0, +1),                      # topStom side lean, + = toward the robot's left
    'waist': ('waist', 45.0, +1),                    # midStom twist, + = toward the robot's left
}
TWO_WAY = {'rotate_left', 'rotate_right', 'lean', 'waist'}


def _v(p):
    return (p.x, p.y, p.z)


def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _add(a, b):
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _mul(a, k):
    return (a[0] * k, a[1] * k, a[2] * k)


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _norm(a):
    return math.sqrt(_dot(a, a))


def _unit(a):
    n = _norm(a)
    return (a[0] / n, a[1] / n, a[2] / n) if n > 1e-9 else None


def _reject(a, axis):
    """Component of a perpendicular to the unit vector axis."""
    return _sub(a, _mul(axis, _dot(a, axis)))


def _visible(lm, index, image=None):
    source = image if image is not None else lm
    return getattr(source[index], 'visibility', 1.0) >= MIN_VISIBILITY


def human_features(world, image=None, mirrored=True, swap=False):
    """Body angles in degrees for the person in view, by the PERSON's anatomical side.

    MediaPipe labels sides as seen in the frame; a mirrored frame shows the person's mirror twin, so
    its "left" landmarks are the person's right arm. `swap` flips that once more if needed.
    """
    flip = mirrored != swap
    idx = dict(shoulder={'right': L_SHOULDER, 'left': R_SHOULDER}, elbow={'right': L_ELBOW, 'left': R_ELBOW},
               wrist={'right': L_WRIST, 'left': R_WRIST}, hip={'right': L_HIP, 'left': R_HIP})
    if not flip:
        idx = {k: {'right': v['left'], 'left': v['right']} for k, v in idx.items()}
    p = {f'{part}_{side}': _v(world[i]) for part, sides in idx.items() for side, i in sides.items()}
    vis = {f'{part}_{side}': _visible(world, i, image) for part, sides in idx.items() for side, i in sides.items()}
    features = {}
    if not (vis['shoulder_left'] and vis['shoulder_right']):
        return features
    shoulder_mid = _mul(_add(p['shoulder_left'], p['shoulder_right']), 0.5)
    hips_seen = vis['hip_left'] and vis['hip_right']
    if hips_seen:
        hip_mid = _mul(_add(p['hip_left'], p['hip_right']), 0.5)
        up = _unit(_sub(shoulder_mid, hip_mid)) or (0.0, -1.0, 0.0)
    else:
        up = (0.0, -1.0, 0.0)                      # seated at a desk: assume an upright torso
    right = _unit(_reject(_sub(p['shoulder_right'], p['shoulder_left']), up))
    if right is None:
        return features
    forward = _unit(_cross(up, right)) or (0.0, 0.0, -1.0)
    if forward[2] > 0:                             # the person faces the camera: forward is toward -z
        forward = _mul(forward, -1)
    down = _mul(up, -1)

    for side, outward in (('right', right), ('left', _mul(right, -1))):
        if not vis[f'elbow_{side}']:
            continue
        upper = _unit(_sub(p[f'elbow_{side}'], p[f'shoulder_{side}']))
        if upper is None:
            continue
        out_c = max(-1.0, min(1.0, _dot(upper, outward)))
        abduction = math.degrees(math.asin(out_c))
        features[f'omoplate_{side}'] = max(0.0, abduction)
        if math.cos(math.radians(abduction)) > 0.3:  # flexion is undefined for an arm straight out sideways
            features[f'shoulder_{side}'] = max(0.0, math.degrees(math.atan2(_dot(upper, forward), _dot(upper, down))))
        if not vis[f'wrist_{side}']:
            continue
        fore = _unit(_sub(p[f'wrist_{side}'], p[f'elbow_{side}']))
        if fore is None:
            continue
        bend = math.degrees(math.acos(max(-1.0, min(1.0, _dot(upper, fore)))))
        features[f'bicep_{side}'] = bend
        if bend > 35:                              # rotation is only visible with a bent elbow
            ref = _unit(_reject(forward, upper))
            fore_p = _unit(_reject(fore, upper))
            if ref and fore_p:
                medial = _mul(outward, -1)
                sign = 1 if _dot(_cross(down, forward), medial) >= 0 else -1
                m = _mul(_cross(upper, ref), sign)
                features[f'rotate_{side}'] = math.degrees(math.atan2(_dot(fore_p, m), _dot(fore_p, ref)))

    left_dir = _mul(right, -1)
    vertical = (0.0, -1.0, 0.0)
    if hips_seen:
        # Side lean toward the person's own left: torso "up" tilting toward their left shoulder.
        lateral = _unit(_reject(left_dir, vertical)) or left_dir
        features['lean'] = math.degrees(math.atan2(_dot(up, lateral), _dot(up, vertical)))

        def yaw_left(a, b):                        # a = right-side point, b = left-side point
            d = _sub(a, b)
            return math.degrees(math.atan2(-d[2], abs(d[0]) + 1e-9))
        features['waist'] = yaw_left(p['shoulder_right'], p['shoulder_left']) - yaw_left(p['hip_right'], p['hip_left'])
    return features


def joint_targets(features, joints, overrides=None):
    """features -> {joint id: command degrees}. `joints` are registry entries (unit 'deg')."""
    overrides = overrides or {}
    targets = {}
    for j in joints:
        spec = JOINT_MAP.get(j['id'])
        if not spec or j.get('unit') != 'deg' or spec[0] not in features:
            continue
        feature, full, direction = spec
        # The saved mirrored right-arm profiles invert the tested left-arm
        # pulse direction. Without this, a right bicep at its minimum cannot lift.
        direction *= -1 if j.get('reversed', False) else 1
        direction *= -1 if overrides.get(j['id']) == 'reverse' else 1
        lo, hi = sorted(j['angleRange'])
        home = max(lo, min(hi, j['home']))
        f = features[feature] / full
        f = max(-1.0, min(1.0, f)) if feature in TWO_WAY else max(0.0, min(1.0, f))
        toward, away = (hi, lo) if direction > 0 else (lo, hi)
        end = toward if f >= 0 else away
        targets[j['id']] = round(home + abs(f) * (end - home), 2)
    return targets


def people_summary(world, image):
    """(count, nearest) for the behaviour engine; nearest = face centre in image coords + distance."""
    if image is None:
        return 0, None
    nose = image[0]
    width = abs(world[L_SHOULDER].x - world[R_SHOULDER].x) if world is not None else 0.0
    image_width = abs(image[L_SHOULDER].x - image[R_SHOULDER].x)
    # ~0.36 m shoulder width; a normalised image width of w at a ~60 degree lens is roughly 0.36 / (w * 1.15) m away.
    distance = 0.36 / max(image_width * 1.15, 1e-3) if image_width else None
    return 1, dict(x=round(nose.x, 3), y=round(nose.y, 3),
                   distance_m=None if distance is None else round(distance, 2), shoulder_m=round(width, 3))
