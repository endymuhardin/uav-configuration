#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["pymavlink>=2.4.40", "pyserial>=3.5"]
# ///
"""ArduPilot (Copter/Plane) parameters over MAVLink: backup, compare, apply."""

import argparse
import os
import struct
import sys
import time
from datetime import datetime
from decimal import Decimal
from pathlib import Path

# MAVLink 2 with the ArduPilot dialect (ESC_TELEMETRY_* is not in the MAVLink 1 set); read at import time
os.environ["MAVLINK20"] = "1"
os.environ["MAVLINK_DIALECT"] = "ardupilotmega"

from pymavlink import mavutil  # noqa: E402
from serial.tools import list_ports  # noqa: E402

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


FW_TYPES = {
    MAV.FIRMWARE_VERSION_TYPE_DEV: "dev",
    MAV.FIRMWARE_VERSION_TYPE_ALPHA: "alpha",
    MAV.FIRMWARE_VERSION_TYPE_BETA: "beta",
    MAV.FIRMWARE_VERSION_TYPE_RC: "rc",
    MAV.FIRMWARE_VERSION_TYPE_OFFICIAL: "official",
}


def cmd_info(args: argparse.Namespace) -> None:
    m, _ = connect(args)
    m.mav.command_long_send(
        m.target_system, m.target_component, MAV.MAV_CMD_REQUEST_MESSAGE, 0,
        MAV.MAVLINK_MSG_ID_AUTOPILOT_VERSION, 0, 0, 0, 0, 0, 0,
    )
    deadline = time.monotonic() + args.timeout
    version = None
    texts: list[str] = []
    while time.monotonic() < deadline:
        msg = m.recv_match(type=["AUTOPILOT_VERSION", "STATUSTEXT"], blocking=True, timeout=1)
        if msg is None:
            continue
        if msg.get_type() == "STATUSTEXT":
            if msg.text not in texts:
                texts.append(msg.text)
        else:
            version = msg
    if version is None:
        raise ApError(f"FC sent no AUTOPILOT_VERSION within {args.timeout}s")
    sw = version.flight_sw_version
    fw_type = sw & 0xFF
    if fw_type not in FW_TYPES:
        raise ApError(f"unknown firmware version type {fw_type}")
    print(f"firmware: {sw >> 24 & 0xFF}.{sw >> 16 & 0xFF}.{sw >> 8 & 0xFF} {FW_TYPES[fw_type]}")
    print(f"firmware git hash: {bytes(version.flight_custom_version).rstrip(bytes(1)).decode('ascii')}")
    print(f"os git hash: {bytes(version.os_custom_version).rstrip(bytes(1)).decode('ascii')}")
    print(f"APJ board id: {version.board_version >> 16}")
    print(f"usb vid:pid: {version.vendor_id:04x}:{version.product_id:04x}")
    print(f"capabilities: 0x{version.capabilities:x}")
    print(f"status texts seen in {args.timeout}s ({len(texts)}):")
    for t in texts:
        print(f"  {t}")


STATUS_MSGS = ["HEARTBEAT", "RC_CHANNELS", "SYS_STATUS", "GPS_RAW_INT", "ESC_TELEMETRY_1_TO_4", "VFR_HUD"]
SENSOR_BITS = {
    name[len("MAV_SYS_STATUS_"):]: value
    for name, value in vars(MAV).items()
    if name.startswith("MAV_SYS_STATUS_") and isinstance(value, int)
}


def cmd_status(args: argparse.Namespace) -> None:
    """Read-only: ask for a few messages at 2 Hz (not stored on the FC) and print the last of each."""
    m, _ = connect(args)
    for name in STATUS_MSGS[1:]:
        m.mav.command_long_send(
            m.target_system, m.target_component, MAV.MAV_CMD_SET_MESSAGE_INTERVAL, 0,
            getattr(MAV, f"MAVLINK_MSG_ID_{name}"), 500000, 0, 0, 0, 0, 0,
        )
    last: dict[str, object] = {}
    texts: list[str] = []
    deadline = time.monotonic() + args.seconds
    while time.monotonic() < deadline:
        msg = m.recv_match(type=STATUS_MSGS + ["STATUSTEXT"], blocking=True, timeout=1)
        if msg is None:
            continue
        if msg.get_type() == "STATUSTEXT":
            if msg.text not in texts:
                texts.append(msg.text)
        elif msg.get_srcSystem() == m.target_system and msg.get_srcComponent() == MAV.MAV_COMP_ID_AUTOPILOT1:
            last[msg.get_type()] = msg
    missing = [n for n in STATUS_MSGS if n not in last]
    hb = last.get("HEARTBEAT")
    if hb is not None:
        armed = bool(hb.base_mode & MAV.MAV_MODE_FLAG_SAFETY_ARMED)
        print(f"mode: {mavutil.mode_string_v10(hb)}, {'ARMED' if armed else 'disarmed'}")
    rc = last.get("RC_CHANNELS")
    if rc is not None:
        chans = " ".join(f"{i}:{getattr(rc, f'chan{i}_raw')}" for i in range(1, 9))
        print(f"rc: count {rc.chancount}, rssi {rc.rssi}, {chans}")
    st = last.get("SYS_STATUS")
    if st is not None:
        print(f"battery: {st.voltage_battery / 1000:.2f} V, {st.current_battery / 100:.2f} A, remaining {st.battery_remaining} %")
        bad = sorted(
            n for n, bit in SENSOR_BITS.items()
            if st.onboard_control_sensors_enabled & bit and not st.onboard_control_sensors_health & bit
        )
        print(f"sensors enabled but unhealthy: {', '.join(bad) if bad else 'none'}")
    gps = last.get("GPS_RAW_INT")
    if gps is not None:
        print(f"gps: fix_type {gps.fix_type}, sats {gps.satellites_visible}, hdop {gps.eph / 100:.2f}")
    hud = last.get("VFR_HUD")
    if hud is not None:
        print(f"heading: {hud.heading} deg, throttle {hud.throttle} %")
    esc = last.get("ESC_TELEMETRY_1_TO_4")
    if esc is not None:
        print(f"esc rpm: {list(esc.rpm)}, voltage (cV): {list(esc.voltage)}, temperature: {list(esc.temperature)}")
    print(f"status texts ({len(texts)}):")
    for t in texts:
        print(f"  {t}")
    if missing:
        print(f"not received in {args.seconds}s: {', '.join(missing)}")


def cmd_reboot(args: argparse.Namespace) -> None:
    m, armed = connect(args)
    if armed:
        raise ApError("vehicle is armed; refusing to reboot")
    m.mav.command_long_send(
        m.target_system, m.target_component, MAV.MAV_CMD_PREFLIGHT_REBOOT_SHUTDOWN, 0,
        1, 0, 0, 0, 0, 0, 0,
    )
    deadline = time.monotonic() + args.timeout
    while True:
        msg = m.recv_match(type="COMMAND_ACK", blocking=True, timeout=1)
        if msg is not None and msg.command == MAV.MAV_CMD_PREFLIGHT_REBOOT_SHUTDOWN:
            break
        if time.monotonic() > deadline:
            raise ApError(f"no COMMAND_ACK for the reboot within {args.timeout}s")
    if msg.result != MAV.MAV_RESULT_ACCEPTED:
        raise ApError(f"FC refused the reboot, MAV_RESULT {msg.result}")
    print("reboot accepted")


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

    with_link("info", "firmware version, board id and status texts (read-only)").set_defaults(fn=cmd_info)

    p = with_link("status", "mode, RC input, battery, sensor health, GPS, ESC RPM, status texts (read-only)")
    p.add_argument("--seconds", required=True, type=float, help="how long to listen")
    p.set_defaults(fn=cmd_status)

    with_link("reboot", "reboot the FC (refused when armed)").set_defaults(fn=cmd_reboot)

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
