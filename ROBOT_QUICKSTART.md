# RoboAttis InMoov quick start

One ATmega 2560 controls the body and both hands through a single USB connection. The
head PCA9685 shares the Mega's I²C bus on SDA 20 / SCL 21. The head laptop, if used,
provides voice only; it is not a second servo controller. Physical pins and calibration
sources are listed in `MEGA_2560_CONNECTION.md`.

## Before moving the robot

1. With external servo power **off**, upload `mega_all_controller/mega_all_controller.ino`
   to the Mega. Studio requires V4; the last verified upload was V3.
2. Start Studio with `LAUNCH_ROBOT.bat`, choose the Mega USB port, and connect. Wait for
   its 40 saved profiles to synchronize. The controller leaves outputs off at boot.
3. Check the PCA9685 status. Face outputs remain disabled if the PCA is not detected.
4. Switch on external servo power with the physical kill switch in reach. Support the
   arms for each first movement.

## Calibration and gestures

- In Calibration, choose one output or click its part on the digital twin. Enable it
  at its saved home, drag within the saved limits, release it, and save narrower limits.
  Hand and face channels require V4; a head channel also needs its signal lead confirmed.
- The slider shows a commanded target. Servo position is not measured by an encoder.
- Library motions return their used joints to saved home before another motion starts.
  Studio waits for the Mega's hand and face ramps to finish. STOP releases servo holding
  force immediately; it does not drive the robot home.

The camera and optional voice agent can be started from Studio's Robot and Thing tabs.
Face movement requires the Mega PCA connection; speech requires the head voice agent.
