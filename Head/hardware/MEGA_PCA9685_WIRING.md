# Mega 2560 and head PCA9685 wiring

The same Mega USB connection serves body, fingers, and the head PCA9685. The former head Uno is removed. The PCA9685 is an I²C peripheral, not another USB controller.

| Mega 2560 | PCA9685 | Purpose |
|---|---|---|
| SDA / D20 | SDA | I²C data |
| SCL / D21 | SCL | I²C clock |
| 5V | VCC | PCA logic supply only |
| GND | GND | Common signal reference |

The PCA9685 address is `0x40`. Supply servo power separately to PCA `V+` through the fused emergency switch. Join the servo supply negative to PCA and Mega GND. Never connect servo supply positive to Mega 5V.

Mega D44 is **neck tilt** and D45 is **left wrist** under the current pin map. Neither is a head PCA output. The full direct pin list is in `../../mega_pinmap.json`.

The V3 Mega firmware preserves the previous Uno firmware's logical-to-PCA channel order: `0,1,2,3,4,5,6,7,8,9,12,13,10,11,14,15`. Pulse bounds and rests come from `HEAD_CALIBRATION_LOG.csv`. Only explicitly requested face channels receive PWM; all PCA channels are off at boot, on stop, and after the watchdog. The user reports 12 head outputs in use; the exact occupied subset has not been independently verified, so check each physical PCA signal lead against the existing head wiring before attaching servo power.

With USB and servo power off, verify all signal leads and the common ground. With USB only, `FACE_STATUS` should report `FACE_STATUS,1` when the PCA is detected. It currently reports `FACE_STATUS,0`, so check PCA VCC, GND, SDA, SCL and address. Do not test head motion until the PCA is detected and the physical channel mapping is confirmed.
