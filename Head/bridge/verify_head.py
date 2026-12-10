"""Read-only check of the face Uno: banner + EEPROM CH0-7 vs HEAD_CALIBRATION_LOG.csv.

    python verify_head.py --port COM9

Opens the port (the Uno resets; outputs are OFF at boot), prints the banner,
sends ONLY ``ALL`` (EEPROM table query) and ``0`` (all outputs off), compares
CH0-7 with the CSV and exits. It never sends a movement command.
Exit code: 0 match, 1 mismatch / incomplete table, 2 cannot open / I2C fault.
Close the agent, browser pages and Serial Monitor first (one owner per port).
"""
import argparse
import sys
import time

from head_agent import DEFAULT_CSV, compare_eeprom, load_calibration, parse_all_row


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", required=True, help="serial port, e.g. COM9")
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--csv", default=str(DEFAULT_CSV))
    parser.add_argument("--banner-timeout", type=float, default=4.0)
    args = parser.parse_args(argv)

    import serial   # pyserial
    calibration = load_calibration(args.csv, trust_all_channels=True)
    try:
        ser = serial.Serial(args.port, args.baud, timeout=0.2, write_timeout=1)
    except Exception as exc:
        print(f"cannot open {args.port}: {exc}")
        return 2
    try:
        print(f"opened {args.port}; waiting for banner (the Uno resets on open)...")
        banner, deadline = [], time.monotonic() + args.banner_timeout
        while time.monotonic() < deadline:
            line = ser.readline().decode("utf-8", "replace").strip()
            if line:
                banner.append(line)
                print("  <", line)
                if line.startswith("READY") or "I2C FAULT" in line:
                    break
        if not banner:
            print("  (no banner - board may not have reset; continuing with ALL)")
        if any("I2C FAULT" in line for line in banner):
            print("I2C FAULT reported: cut servo power and check SDA/SCL/VCC/GND.")
            ser.write(b"0\n")
            return 2
        ser.write(b"ALL\n")
        print("  > ALL")
        rows, deadline = {}, time.monotonic() + 2.0
        while time.monotonic() < deadline and len(rows) < 8:
            line = ser.readline().decode("utf-8", "replace").strip()
            if not line:
                continue
            row = parse_all_row(line)
            if row:
                rows[row["channel"]] = row
            print("  <", line)
        ser.write(b"0\n")
        print("  > 0   (outputs off)")
        time.sleep(0.2)
    finally:
        ser.close()

    print("\nCH   CSV A,rest,B          EEPROM A,rest,B")
    for ch in range(8):
        c = calibration[ch]
        r = rows.get(ch)
        eeprom = f"{r['endpointA']},{r['rest']},{r['endpointB']}" if r else "(missing)"
        flag = "" if r and (r["endpointA"], r["rest"], r["endpointB"]) == (c.a, c.rest, c.b) else "   <-- MISMATCH"
        csv_text = f"{c.a},{c.rest},{c.b}"
        print(f"{ch:<4} {csv_text:<21} {eeprom}{flag}")
    problems = compare_eeprom(calibration, rows)
    if problems:
        print("\nMISMATCH - the head agent will refuse to move:")
        for problem in problems:
            print("  ", problem)
        return 1
    print("\nOK - EEPROM CH0-7 match HEAD_CALIBRATION_LOG.csv. No servo was moved.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
