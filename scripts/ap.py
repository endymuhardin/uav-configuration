#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["pymavlink>=2.4.40", "pyserial>=3.5"]
# ///
"""ArduPilot (Copter/Plane) parameters over MAVLink: backup, compare, apply."""

import argparse
import struct
import sys
import time
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from pymavlink import mavutil
from serial.tools import list_ports

MAV = mavutil.mavlink
INT_TYPES = {
    MAV.MAV_PARAM_TYPE_UINT8, MAV.MAV_PARAM_TYPE_INT8,
    MAV.MAV_PARAM_TYPE_UINT16, MAV.MAV_PARAM_TYPE_INT16,
    MAV.MAV_PARAM_TYPE_UINT32, MAV.MAV_PARAM_TYPE_INT32,
}
VEHICLES = {
    MAV.MAV_TYPE_FIXED_WING: "ArduPlane",
    MAV.MAV_TYPE_QUADROTOR: "ArduCopter",
    MAV.MAV_TYPE_HEXAROTOR: "ArduCopter",
    MAV.MAV_TYPE_OCTOROTOR: "ArduCopter",
    MAV.MAV_TYPE_TRICOPTER: "ArduCopter",
    MAV.MAV_TYPE_HELICOPTER: "ArduCopter",
}


class ApError(Exception):
    pass


def f32(v: float) -> bytes:
    return struct.pack("<f", v)


def fmt(value: float, ptype: int) -> str:
    """Shortest decimal text that round-trips through float32, as Mission Planner writes it."""
    if ptype in INT_TYPES:
        return str(int(round(value)))
    for prec in range(1, 10):
        s = f"{value:.{prec}g}"
        if f32(float(s)) == f32(value):
            return format(Decimal(s), "f")
    raise ApError(f"cannot format value {value!r}")


def connect(args: argparse.Namespace):
    try:
        m = mavutil.mavlink_connection(args.port, baud=args.baud, source_system=255)
    except Exception as e:
        raise ApError(f"cannot open {args.port}: {e}") from e
    hb = m.wait_heartbeat(timeout=args.timeout)
    if hb is None:
        raise ApError(f"no MAVLink heartbeat on {args.port} within {args.timeout}s")
    if hb.autopilot != MAV.MAV_AUTOPILOT_ARDUPILOTMEGA:
        raise ApError(f"autopilot type {hb.autopilot} is not ArduPilot")
    if hb.type not in VEHICLES:
        raise ApError(f"unsupported vehicle MAV_TYPE {hb.type}")
    armed = bool(hb.base_mode & MAV.MAV_MODE_FLAG_SAFETY_ARMED)
    print(f"connected: {VEHICLES[hb.type]} sysid {m.target_system}, {'ARMED' if armed else 'disarmed'}")
    return m, armed


def fetch_all(m, timeout_s: float) -> dict[str, tuple[float, int]]:
    params: dict[int, tuple[str, float, int]] = {}
    count = None
    m.mav.param_request_list_send(m.target_system, m.target_component)
    last_rx = time.monotonic()
    retries = 0
    while count is None or len(params) < count:
        msg = m.recv_match(type="PARAM_VALUE", blocking=True, timeout=1)
        now = time.monotonic()
        if msg is not None:
            last_rx = now
            if msg.param_index == 65535:
                continue
            count = msg.param_count
            params[msg.param_index] = (msg.param_id, msg.param_value, msg.param_type)
            continue
        if now - last_rx < 2:
            continue
        if count is None:
            raise ApError("FC sent no PARAM_VALUE in reply to the parameter list request")
        missing = [i for i in range(count) if i not in params]
        if retries >= 5 or now - last_rx > timeout_s:
            raise ApError(f"{len(missing)} of {count} parameters never arrived")
        retries += 1
        for i in missing[:200]:
            m.mav.param_request_read_send(m.target_system, m.target_component, b"", i)
        last_rx = now
    return {name: (value, ptype) for name, value, ptype in params.values()}


def read_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for n, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.replace(",", " ").split()
        if len(parts) != 2:
            raise ApError(f"{path}:{n}: expected 'NAME,VALUE', got {raw!r}")
        name, value = parts
        try:
            float(value)
        except ValueError:
            raise ApError(f"{path}:{n}: {value!r} is not a number") from None
        if name in out:
            raise ApError(f"{path}:{n}: {name} listed twice")
        out[name] = value
    if not out:
        raise ApError(f"{path} contains no parameters")
    return out


def differences(wanted: dict[str, str], live: dict[str, tuple[float, int]]):
    """Yield (name, live_text, wanted_text, ptype) for every parameter that differs."""
    unknown = sorted(n for n in wanted if n not in live)
    if unknown:
        raise ApError(f"{len(unknown)} parameters in the file do not exist on the FC: {', '.join(unknown)}")
    for name in sorted(wanted):
        value, ptype = live[name]
        if f32(float(wanted[name])) != f32(value):
            yield name, fmt(value, ptype), wanted[name], ptype


def cmd_ports(args: argparse.Namespace) -> None:
    ports = list_ports.comports()
    if not ports:
        raise ApError("no serial ports found")
    for p in ports:
        vidpid = f"{p.vid:04x}:{p.pid:04x}" if p.vid is not None else "-"
        print(f"{p.device}\t{vidpid}\t{p.manufacturer or '-'}\t{p.product or '-'}")


def cmd_backup(args: argparse.Namespace) -> None:
    outdir = Path(args.out)
    if not outdir.is_dir():
        raise ApError(f"output directory does not exist: {outdir}")
    m, _ = connect(args)
    live = fetch_all(m, args.timeout)
    path = outdir / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}-{args.name}.param"
    if path.exists():
        raise ApError(f"refusing to overwrite {path}")
    path.write_text("".join(f"{n},{fmt(*live[n])}\n" for n in sorted(live)))
    print(f"wrote {path} ({len(live)} parameters)")


def cmd_compare(args: argparse.Namespace) -> None:
    wanted = read_file(Path(args.file))
    m, _ = connect(args)
    live = fetch_all(m, args.timeout)
    diffs = list(differences(wanted, live))
    for name, have, want, _ in diffs:
        print(f"{name}: FC {have} -> file {want}")
    print(f"{len(diffs)} of {len(wanted)} parameters differ")


def cmd_apply(args: argparse.Namespace) -> None:
    wanted = read_file(Path(args.file))
    m, armed = connect(args)
    if armed:
        raise ApError("vehicle is armed; refusing to write parameters")
    live = fetch_all(m, args.timeout)
    diffs = list(differences(wanted, live))
    if not diffs:
        print(f"all {len(wanted)} parameters already match")
        return
    for name, have, want, ptype in diffs:
        target = float(want)
        m.mav.param_set_send(m.target_system, m.target_component, name.encode("ascii"), target, ptype)
        deadline = time.monotonic() + args.timeout
        while True:
            msg = m.recv_match(type="PARAM_VALUE", blocking=True, timeout=1)
            if msg is not None and msg.param_id == name:
                break
            if time.monotonic() > deadline:
                raise ApError(f"{name}: no confirmation from FC within {args.timeout}s; stopped, later parameters not written")
        if f32(msg.param_value) != f32(target):
            raise ApError(f"{name}: FC kept {fmt(msg.param_value, ptype)} instead of {want}; stopped, later parameters not written")
        print(f"{name}: {have} -> {want}")
    print(f"{len(diffs)} parameters written; some take effect only after a reboot")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("ports", help="list serial ports").set_defaults(fn=cmd_ports)

    def with_link(name: str, help: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help)
        p.add_argument("--port", required=True, help="serial device or pymavlink string, e.g. /dev/cu.usbmodemXXXX, udpin:0.0.0.0:14550")
        p.add_argument("--baud", required=True, type=int, help="serial baud rate (ignored by USB, still required)")
        p.add_argument("--timeout", required=True, type=float, help="seconds to wait for the FC")
        return p

    p = with_link("backup", "save all parameters as <time>-<name>.param")
    p.add_argument("--out", required=True, help="existing directory to write into")
    p.add_argument("--name", required=True, help="craft name used in the file name, e.g. talon250g")
    p.set_defaults(fn=cmd_backup)

    p = with_link("compare", "show parameters in a file that differ from the FC")
    p.add_argument("--file", required=True)
    p.set_defaults(fn=cmd_compare)

    p = with_link("apply", "write the differing parameters from a file and verify each one")
    p.add_argument("--file", required=True)
    p.set_defaults(fn=cmd_apply)

    args = ap.parse_args()
    try:
        args.fn(args)
    except ApError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
