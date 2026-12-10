"""InMoov arm command scales mapped through each measured servo home.

Reference: MyRobotLab InMoov2ArmConfig, linked from inmoov.fr's setup guide.
Commands are coordinates, not measured physical joint angles. Pulse bounds
and home always come from the user's saved calibration.
"""

REFERENCE = 'https://raw.githubusercontent.com/MyRobotLab/myrobotlab/develop/src/main/java/org/myrobotlab/service/config/InMoov2ArmConfig.java'
# Protocol order: omoplate, rotate, shoulder, bicep.
SCALES = ((10, 10, 80), (40, 90, 180), (0, 30, 180), (0, 0, 90))
LEFT_DIRECTION = (-1, 1, -1, -1)


def control_profile(profile):
    pin = profile['pin']
    if pin not in range(2, 10):
        return None
    slot = (pin - 2) % 4
    lo, home, hi = SCALES[slot]
    direction = LEFT_DIRECTION[slot] * (-1 if profile.get('reversed', False) else 1)
    return dict(min=lo, home=home, max=hi, direction=direction,
                minUs=profile['minUs'], homeUs=profile['restUs'], maxUs=profile['maxUs'])
