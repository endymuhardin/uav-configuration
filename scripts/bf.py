#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyserial>=3.5"]
# ///
"""Betaflight CLI over USB serial: backup, run commands, apply command files."""

import argparse
import re
import sys
import time
from datetime import datetime
from pathlib import Path

import serial
from serial.tools import list_ports

# USB VCP ignores the baud rate; pyserial still requires a value.
VCP_BAUD = 115200
PROMPT = b"\r\n# "
QUIET_S = 0.3
ERROR_MARK = "###ERROR"
# Commands that end the CLI session by rebooting the FC; no prompt follows.
REBOOTING = {"save", "exit", "bl", "msc", "defaults"}


class BfError(Exception):
    pass


class BfCli:
    def __init__(self, port: str, timeout_s: float):
        self.timeout_s = timeout_s
        try:
            self.ser = serial.Serial(port, VCP_BAUD, timeout=0.05, write_timeout=2)
        except serial.SerialException as e:
            raise BfError(f"cannot open {port}: {e}") from e
        self.ser.reset_input_buffer()
        self.ser.write(b"#\r\n")
        banner = self._read_until_prompt("entering CLI")
        if "CLI" not in banner:
            raise BfError(f"{port} did not answer with a Betaflight CLI banner, got: {banner!r}")

    def _read_until_prompt(self, what: str) -> str:
        buf = bytearray()
        deadline = time.monotonic() + self.timeout_s
        last_rx = time.monotonic()
        while True:
            chunk = self.ser.read(4096)
            now = time.monotonic()
            if chunk:
                buf += chunk
                last_rx = now
                deadline = now + self.timeout_s
            elif buf.endswith(PROMPT) and now - last_rx >= QUIET_S:
                return buf[: -len(PROMPT)].decode("utf-8", errors="strict").replace("\r\n", "\n")
            elif now > deadline:
                raise BfError(f"timeout after {self.timeout_s}s waiting for prompt ({what}); received {len(buf)} bytes")

    def run(self, command: str) -> str:
        """Send one command, return its output without the echoed command line."""
        self.ser.write(command.encode("ascii") + b"\n")
        out = self._read_until_prompt(command)
        echo, sep, rest = out.partition("\n")
        if echo.strip() != command.strip():
            raise BfError(f"echo mismatch for {command!r}: got {echo!r}")
        return rest

    def send_rebooting(self, command: str) -> None:
        """Send a command after which the FC reboots and the port disappears."""
        try:
            self.ser.write(command.encode("ascii") + b"\n")
            self.ser.flush()
            time.sleep(0.5)
            self.ser.close()
        except (serial.SerialException, OSError):
            # The port vanishing mid-write is the expected result of the reboot.
            pass


def cmd_ports(args: argparse.Namespace) -> None:
    ports = list_ports.comports()
    if not ports:
        raise BfError("no serial ports found")
    for p in ports:
        vidpid = f"{p.vid:04x}:{p.pid:04x}" if p.vid is not None else "-"
        print(f"{p.device}\t{vidpid}\t{p.manufacturer or '-'}\t{p.product or '-'}")


def cmd_run(args: argparse.Namespace) -> None:
    for c in args.command:
        if c.split()[0] in REBOOTING:
            raise BfError(f"{c!r} reboots the FC; 'run' is read-only, use 'apply' or 'reboot'")
    cli = BfCli(args.port, args.timeout)
    try:
        for c in args.command:
            print(f"# {c}")
            print(cli.run(c))
    finally:
        cli.send_rebooting("exit")


def _require(pattern: str, text: str, what: str) -> str:
    m = re.search(pattern, text, re.MULTILINE)
    if not m:
        raise BfError(f"cannot find {what} in 'diff all' output")
    return m.group(1).strip()


def cmd_backup(args: argparse.Namespace) -> None:
    outdir = Path(args.out)
    if not outdir.is_dir():
        raise BfError(f"output directory does not exist: {outdir}")
    cli = BfCli(args.port, args.timeout)
    try:
        diff = cli.run("diff all")
        dump = cli.run("dump all")
    finally:
        cli.send_rebooting("exit")
    for name, text in (("diff all", diff), ("dump all", dump)):
        if ERROR_MARK in text:
            raise BfError(f"FC reported an error in '{name}'")
    board = _require(r"^board_name (\S+)", diff, "board_name")
    craft = _require(r"^# name: (.+)$", diff, "craft name ('# name:' line)")
    version = _require(r"^# (Betaflight / .+)$", diff, "firmware version line")
    craft_id = re.sub(r"[^A-Za-z0-9]+", "", craft).upper()
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    for kind, command, text in (("diff", "diff all", diff), ("dump", "dump all", dump)):
        path = outdir / f"BTFL_cli_{craft_id}_{stamp}_{board}-{kind}.txt"
        if path.exists():
            raise BfError(f"refusing to overwrite {path}")
        path.write_text(f"{command}\n{text}\n")
        print(f"wrote {path} ({len(text.splitlines())} lines)")
    print(version)


def cmd_apply(args: argparse.Namespace) -> None:
    path = Path(args.file)
    lines = []
    file_has_save = False
    for n, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        word = line.split()[0]
        if word == "save":
            file_has_save = True
            continue
        if word in ("diff", "dump"):
            # Echoed header line of a backup file, not a setting.
            continue
        if word in REBOOTING and line != "defaults nosave":
            raise BfError(f"{path}:{n}: {line!r} reboots the FC and cannot be part of an apply file")
        lines.append((n, line))
    if not lines:
        raise BfError(f"{path} contains no commands")
    if file_has_save and not args.save:
        raise BfError(f"{path} contains 'save' but --discard was given; pick one")

    cli = BfCli(args.port, args.timeout)
    failed = []
    try:
        for n, line in lines:
            out = cli.run(line)
            if ERROR_MARK in out or "Invalid" in out or "Unknown command" in out:
                failed.append((n, line, out.strip()))
                print(f"FAIL {path.name}:{n}: {line}\n     {out.strip()}")
            else:
                print(f"ok   {line}")
    except BaseException:
        cli.send_rebooting("exit")
        raise
    if failed:
        cli.send_rebooting("exit")
        raise BfError(f"{len(failed)} of {len(lines)} commands failed; nothing saved, FC rebooted without saving")
    if args.save:
        cli.send_rebooting("save")
        print(f"{len(lines)} commands applied and saved; FC is rebooting")
    else:
        cli.send_rebooting("exit")
        print(f"{len(lines)} commands accepted; discarded, FC is rebooting without saving")


MSP_OSD_CHAR_WRITE = 87
FONT_CHARS = 256
FONT_CHAR_LINES = 64   # lines per character in a .mcm file
FONT_CHAR_BYTES = 54   # bytes the MAX7456 stores per character


def read_mcm(path: Path) -> list[bytes]:
    lines = path.read_text().split()
    if not lines or lines[0] != "MAX7456":
        raise BfError(f"{path}: not a MAX7456 .mcm font file")
    body = lines[1:]
    if len(body) != FONT_CHARS * FONT_CHAR_LINES:
        raise BfError(f"{path}: expected {FONT_CHARS * FONT_CHAR_LINES} data lines, found {len(body)}")
    chars = []
    for c in range(FONT_CHARS):
        rows = body[c * FONT_CHAR_LINES: c * FONT_CHAR_LINES + FONT_CHAR_BYTES]
        for r in rows:
            if len(r) != 8 or set(r) - {"0", "1"}:
                raise BfError(f"{path}: character {c}: bad line {r!r}")
        chars.append(bytes(int(r, 2) for r in rows))
    return chars


def msp_request(ser: serial.Serial, command: int, payload: bytes, timeout_s: float) -> bytes:
    """MSP v1 request/response. Raises on error reply, bad checksum or timeout."""
    body = bytes([len(payload), command]) + payload
    crc = 0
    for b in body:
        crc ^= b
    ser.reset_input_buffer()
    ser.write(b"$M<" + body + bytes([crc]))
    buf = bytearray()
    deadline = time.monotonic() + timeout_s
    while True:
        buf += ser.read(64)
        start = buf.find(b"$M")
        if start >= 0 and len(buf) >= start + 5:
            size = buf[start + 3]
            if len(buf) >= start + 6 + size:
                frame = buf[start:start + 6 + size]
                crc = 0
                for b in frame[3:-1]:
                    crc ^= b
                if crc != frame[-1]:
                    raise BfError(f"MSP {command}: checksum mismatch in reply")
                if frame[2:3] == b"!":
                    raise BfError(f"MSP {command}: FC answered with an error")
                if frame[2:3] != b">" or frame[4] != command:
                    raise BfError(f"MSP {command}: unexpected reply {bytes(frame)!r}")
                return bytes(frame[5:-1])
        if time.monotonic() > deadline:
            raise BfError(f"MSP {command}: no reply within {timeout_s}s")


def cmd_font(args: argparse.Namespace) -> None:
    chars = read_mcm(Path(args.file))
    try:
        ser = serial.Serial(args.port, VCP_BAUD, timeout=0.05, write_timeout=2)
    except serial.SerialException as e:
        raise BfError(f"cannot open {args.port}: {e}") from e
    for addr, data in enumerate(chars):
        msp_request(ser, MSP_OSD_CHAR_WRITE, bytes([addr]) + data, args.timeout)
        if addr % 32 == 31:
            print(f"  {addr + 1}/{FONT_CHARS} characters written")
    ser.close()
    print(f"font {args.file} written to the OSD chip; power-cycle or reboot the FC to redraw")


def cmd_reboot(args: argparse.Namespace) -> None:
    cli = BfCli(args.port, args.timeout)
    cli.send_rebooting({"fc": "exit", "bootloader": "bl", "msc": "msc"}[args.target])
    print(f"sent reboot to {args.target}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("ports", help="list serial ports").set_defaults(fn=cmd_ports)

    def with_port(name: str, help: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help)
        p.add_argument("--port", required=True, help="serial device, e.g. /dev/cu.usbmodemXXXX")
        p.add_argument("--timeout", required=True, type=float, help="seconds of silence before giving up")
        return p

    p = with_port("run", "run read-only CLI commands and print the output")
    p.add_argument("command", nargs="+", help="CLI command, quote each one")
    p.set_defaults(fn=cmd_run)

    p = with_port("backup", "save 'diff all' and 'dump all' as BTFL_cli_<CRAFT>_<time>_<BOARD>-{diff,dump}.txt")
    p.add_argument("--out", required=True, help="existing directory to write into")
    p.set_defaults(fn=cmd_backup)

    p = with_port("apply", "send a file of CLI commands; any error aborts without saving")
    p.add_argument("--file", required=True)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--save", action="store_true", help="save and reboot when every command succeeded")
    g.add_argument("--discard", action="store_true", help="syntax check only: reboot without saving")
    p.set_defaults(fn=cmd_apply)

    p = with_port("font", "upload a .mcm font to the analog OSD chip (MAX7456)")
    p.add_argument("--file", required=True, help=".mcm font file, e.g. betaflight/osd-fonts/default.mcm")
    p.set_defaults(fn=cmd_font)

    p = with_port("reboot", "reboot the FC")
    p.add_argument("--target", required=True, choices=["fc", "bootloader", "msc"],
                   help="fc: normal reboot, bootloader: DFU mode, msc: USB mass storage")
    p.set_defaults(fn=cmd_reboot)

    args = ap.parse_args()
    try:
        args.fn(args)
    except BfError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
