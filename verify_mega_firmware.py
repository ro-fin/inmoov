"""Verify Mega identity and rejection paths with all outputs off.

No valid movement command is sent. The full check requires the hardened build;
keep external servo power off while the USB port is opened/reset.
"""
import argparse
import json
from pathlib import Path
import time

import serial
from serial_protocol import frame, parse_frame

IDENTITY = 'PONG,ROBOATTIS,MEGA2560,ALL,24,115200,D22-D45,V4'


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', required=True)
    parser.add_argument('--identity-only', action='store_true')
    parser.add_argument('--report', default='C:/tmp/inmoov-mega-v4-hardened-verification.json')
    args = parser.parse_args()
    results = []
    sequence = 0
    with serial.Serial(args.port, 115200, timeout=0.04, write_timeout=1) as device:
        device.dtr = device.rts = True
        time.sleep(3)
        device.reset_input_buffer()

        def exchange(payload, expected=None, framed=False, same_sequence=None):
            nonlocal sequence
            if framed:
                sequence = sequence + 1 if same_sequence is None else same_sequence
                wire = frame(sequence, payload)
            else:
                wire = payload
            device.write((wire+'\n').encode('ascii'))
            device.flush()
            deadline = time.monotonic()+2
            while time.monotonic() < deadline:
                raw = device.readline().decode('ascii','replace').strip()
                if not raw:
                    continue
                if framed:
                    decoded = parse_frame(raw)
                    if decoded is None or decoded[0] != sequence:
                        continue
                    raw = decoded[1]
                if expected is not None and raw != expected:
                    raise AssertionError(f'{payload}: expected {expected!r}, received {raw!r}')
                results.append(dict(request=payload, response=raw))
                return raw
            raise TimeoutError(f'No response to {payload}')

        def all_released(profiles=None):
            values = exchange('SAFETY').split(',')
            assert len(values) == 7 and values[0] == 'SAFETY', values
            body, hands, face, configured, reset, watchdog = map(int, values[1:])
            assert (body,hands,face) == (0,0,0), values
            assert watchdog & 8, 'Hardware watchdog is disabled'
            if profiles is not None:
                assert configured == profiles, values

        try:
            exchange('ALL_OFF', 'ALL_OFF')
            exchange('PING', IDENTITY)
            version = exchange('VERSION')
            if args.identity_only:
                print(json.dumps(dict(port=args.port, identity=IDENTITY, version=version)))
                return
            assert version.endswith(',HARDENED_20261119'), version
            all_released(0)
            exchange('SET,2,1600','ERR,FRAME_REQUIRED')
            exchange('PROFILE_BODY,2,1389,1604,1600','ERR,FRAME_REQUIRED')
            exchange('HEARTBEAT','ERR,FRAME_REQUIRED')
            exchange('PROFILE_BODY,,2,1389,1604,1600','ERR,EMPTY_FIELD',True)
            exchange('PROFILE_BODY,2,1389,1604,1600,','ERR,EMPTY_FIELD',True)
            exchange('PROFILE_BODY,2,1389,1604,1700','ERR,PROFILE_VALUES',True)
            exchange('SET,2,1600','ERR,BODY_PROFILE',True)
            all_released(0)

            valid = frame(100,'PROFILE_BODY,2,1389,1604,1600')
            corrupt = valid[:-1] + ('0' if valid[-1] != '0' else '1')
            device.write((corrupt+'\n').encode('ascii'))
            time.sleep(0.1)
            assert not device.read_all(), 'Corrupt CRC received a response'
            all_released(0)

            device.write(b'@999,PROFILE_BODY,2')
            time.sleep(0.3)
            exchange('SAFETY', framed=True)  # A fresh @ frame resynchronizes the expired fragment.
            all_released(0)

            exchange('PROFILE_BODY,2,1389,1604,1600','PROFILE_OK,BODY,2',True)
            exchange('PROFILE_HAND,0,0,60,0','PROFILE_OK,HAND,0',True)
            exchange('PROFILE_FACE,11,1300,1700,1300','PROFILE_OK,FACE,11',True)
            all_released(3)
            exchange('SET,2,1500','ERR,HOME_REQUIRED',True)
            exchange('SET,2,1388','ERR,BODY_PROFILE',True)
            exchange('HAND_SET,0,61','ERR,HAND_VALUES',True)
            all_released(3)

            exchange('HAND_OFF,0','HAND_OFF,0',True)
            last = sequence
            exchange('HAND_OFF,0','HAND_OFF,0',True,last)
            exchange('HAND_OFF,1','ERR,SEQUENCE_REUSE',True,last)
            exchange('HAND_OFF,0','ERR,STALE_SEQUENCE',True,last-1)
            sequence = last
            exchange('FACE_OFF,11','FACE_OFF,11',True)
            last = sequence
            exchange('FACE_OFF,12','ERR,SEQUENCE_REUSE',True,last)
            all_released(3)

            time.sleep(2.2)
            all_released(0)  # Loss of heartbeat requires profiles to be synchronized again.
            exchange('PING',IDENTITY)
            exchange('ALL_OFF','ALL_OFF')
            all_released(0)
            report = dict(port=args.port, identity=IDENTITY, version=version,
                          checks=len(results), outputs='all off', results=results)
            Path(args.report).write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
            print(json.dumps({k:v for k,v in report.items() if k != 'results'}))
        finally:
            device.write(b'ALL_OFF\n')
            device.flush()


if __name__ == '__main__':
    main()
