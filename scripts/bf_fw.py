#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Betaflight firmware: request a cloud build, download the hex, flash it over DFU (needs dfu-util)."""

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

API = "https://build.betaflight.com/api"
DFU_ID = "0483:df11"  # STM32 ROM bootloader
CLIENT = {"version": "cli"}


class FwError(Exception):
    pass


def http(method: str, path: str, body: dict | None = None) -> bytes:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"{API}{path}", data=data, method=method,
                                 headers={"Content-Type": "application/json", "Accept": "*/*",
                                          "User-Agent": "betaflight-cli-flasher/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        raise FwError(f"{method} {path}: HTTP {e.code} {e.read().decode(errors='replace')[:500]}") from e
    except urllib.error.URLError as e:
        raise FwError(f"{method} {path}: {e.reason}") from e


def release_options(release: str) -> dict[str, str]:
    """Map of option define -> 'group / name' for a release."""
    groups = json.loads(http("GET", f"/options/{release}"))
    return {i["value"]: f"{g} / {i['name']}" for g, items in groups.items() for i in items if i.get("value")}


def cmd_releases(args: argparse.Namespace) -> None:
    info = json.loads(http("GET", f"/targets/{args.target}"))
    for r in info["releases"]:
        print(f"{r['release']}\t{r['type']}\t{r['date']}\tcloudBuild={r['cloudBuild']}")


def cmd_options(args: argparse.Namespace) -> None:
    for value, label in release_options(args.release).items():
        print(f"{value}\t{label}")


def cmd_build(args: argparse.Namespace) -> None:
    outdir = Path(args.out)
    if not outdir.is_dir():
        raise FwError(f"output directory does not exist: {outdir}")
    info = json.loads(http("GET", f"/targets/{args.target}"))
    offered = {r["release"]: r for r in info["releases"]}
    if args.release not in offered:
        raise FwError(f"{args.release} is not offered for {args.target}; offered: {', '.join(offered)}")
    if not offered[args.release]["cloudBuild"]:
        raise FwError(f"{args.release} has no cloud build for {args.target}")
    known = release_options(args.release)
    unknown = [o for o in args.option if o not in known]
    if unknown:
        raise FwError(f"options not valid for {args.release}: {', '.join(unknown)}; list them with 'options'")

    request = {"target": args.target, "release": args.release, "options": args.option, "client": CLIENT}
    reply = json.loads(http("POST", "/builds", request))
    if "key" not in reply:
        raise FwError(f"build request returned no key: {reply}")
    key = reply["key"]
    print(f"build key {key}")
    deadline = time.monotonic() + args.timeout
    while True:
        status = json.loads(http("GET", f"/builds/{key}/status"))
        state = status.get("status")
        print(f"  status: {state}")
        if state == "success":
            break
        if state not in ("queued", "processing"):
            log = http("GET", f"/builds/{key}/log").decode(errors="replace")[-2000:]
            raise FwError(f"build ended with status {state!r}: {status}\n{log}")
        if time.monotonic() > deadline:
            raise FwError(f"build not finished after {args.timeout}s (key {key})")
        time.sleep(5)

    hex_bytes = http("GET", f"/builds/{key}/hex")
    parse_hex(hex_bytes.decode("ascii"))  # reject anything that is not a valid Intel HEX file
    stem = f"betaflight_{args.release}_{args.target}_{key[:8]}"
    hex_path = outdir / f"{stem}.hex"
    json_path = outdir / f"{stem}.json"
    for p in (hex_path, json_path):
        if p.exists():
            raise FwError(f"refusing to overwrite {p}")
    hex_path.write_bytes(hex_bytes)
    json_path.write_text(json.dumps({"key": key, **request, "status": status}, indent=2) + "\n")
    print(f"wrote {hex_path} ({len(hex_bytes)} bytes)\nwrote {json_path}")


def parse_hex(text: str) -> list[tuple[int, bytearray]]:
    """Intel HEX -> list of contiguous (address, data) segments."""
    segments: list[tuple[int, bytearray]] = []
    base = 0
    eof = False
    for n, line in enumerate(text.split(), 1):
        if eof:
            raise FwError(f"hex line {n}: data after end-of-file record")
        if not line.startswith(":"):
            raise FwError(f"hex line {n}: missing ':'")
        try:
            raw = bytes.fromhex(line[1:])
        except ValueError:
            raise FwError(f"hex line {n}: not hexadecimal") from None
        if len(raw) < 5 or len(raw) != raw[0] + 5:
            raise FwError(f"hex line {n}: wrong length")
        if sum(raw) & 0xFF:
            raise FwError(f"hex line {n}: checksum mismatch")
        count, offset, rtype, data = raw[0], (raw[1] << 8) | raw[2], raw[3], raw[4:-1]
        if rtype == 0:
            addr = base + offset
            if segments and segments[-1][0] + len(segments[-1][1]) == addr:
                segments[-1][1].extend(data)
            else:
                segments.append((addr, bytearray(data)))
        elif rtype == 1:
            eof = True
        elif rtype == 4:
            base = int.from_bytes(data, "big") << 16
        elif rtype == 2:
            base = int.from_bytes(data, "big") << 4
        elif rtype not in (3, 5):
            raise FwError(f"hex line {n}: unsupported record type {rtype}")
    if not eof:
        raise FwError("hex file has no end-of-file record")
    if not segments:
        raise FwError("hex file contains no data")
    return segments


def dfu_util() -> str:
    exe = shutil.which("dfu-util")
    if exe is None:
        raise FwError("dfu-util not found in PATH (macOS: brew install dfu-util)")
    return exe


def dfu_present(exe: str) -> bool:
    out = subprocess.run([exe, "-l"], capture_output=True, text=True).stdout
    return DFU_ID in out.lower()


def run_dfu(cmd: list[str], log: Path) -> tuple[str, int | None]:
    """Run dfu-util and return (output, exit code). After ':leave' the device reboots and dfu-util
    can block forever on the vanished device; once the download-complete line is logged it gets
    5 s to exit and is then terminated (exit code None)."""
    with log.open("w") as fh:
        proc = subprocess.Popen(cmd, stdout=fh, stderr=subprocess.STDOUT)
        done_at = None
        while proc.poll() is None:
            time.sleep(0.5)
            if done_at is None and "File downloaded successfully" in log.read_text(errors="replace"):
                done_at = time.monotonic()
            if done_at is not None and time.monotonic() - done_at > 5:
                proc.terminate()
                proc.wait()
                return log.read_text(errors="replace"), None
    return log.read_text(errors="replace"), proc.returncode


def cmd_flash(args: argparse.Namespace) -> None:
    exe = dfu_util()
    segments = parse_hex(Path(args.hex).read_text())
    for addr, data in segments:
        if not 0x08000000 <= addr < 0x08200000:
            raise FwError(f"segment at 0x{addr:08x} is outside STM32 internal flash")
        print(f"segment 0x{addr:08x} {len(data)} bytes")
    deadline = time.monotonic() + args.timeout
    while not dfu_present(exe):
        if time.monotonic() > deadline:
            raise FwError(f"no DFU device {DFU_ID} within {args.timeout}s; put the FC in bootloader mode "
                          "(bf.py reboot --target bootloader, or hold BOOT while plugging in)")
        time.sleep(1)

    with tempfile.TemporaryDirectory() as tmp:
        for i, (addr, data) in enumerate(segments):
            last = i == len(segments) - 1
            mods = ""
            if i == 0 and args.erase:
                mods += ":mass-erase:force"
            if last:
                mods += ":leave"
            binfile = Path(tmp) / f"seg{i}.bin"
            binfile.write_bytes(data)
            cmd = [exe, "-d", DFU_ID, "-a", "0", "-s", f"0x{addr:08x}{mods}", "-D", str(binfile)]
            print(" ".join(cmd))
            out, code = run_dfu(cmd, Path(tmp) / f"seg{i}.log")
            tail = "\n".join(l for l in re.split(r"[\r\n]+", out) if l.strip())[-1500:]
            # With :leave the device resets before answering the final status request, so dfu-util
            # can exit non-zero after a complete download. The download-complete line is the criterion.
            if "File downloaded successfully" not in out:
                raise FwError(f"dfu-util failed (exit {code}) on segment 0x{addr:08x}:\n{tail}")
            print(f"  segment 0x{addr:08x} downloaded")
    print("flash complete; FC is rebooting" + (" with factory-default configuration" if args.erase else ""))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("releases", help="list releases offered for a target")
    p.add_argument("--target", required=True, help="board name, e.g. MATEKF405CTR")
    p.set_defaults(fn=cmd_releases)

    p = sub.add_parser("options", help="list build options of a release")
    p.add_argument("--release", required=True)
    p.set_defaults(fn=cmd_options)

    p = sub.add_parser("build", help="request a cloud build and download the hex")
    p.add_argument("--target", required=True)
    p.add_argument("--release", required=True)
    p.add_argument("--option", required=True, action="append", help="build option define, repeat for each")
    p.add_argument("--out", required=True, help="existing directory for the .hex and its .json description")
    p.add_argument("--timeout", required=True, type=float, help="seconds to wait for the build")
    p.set_defaults(fn=cmd_build)

    p = sub.add_parser("flash", help="flash a hex file to an FC that is in DFU mode")
    p.add_argument("--hex", required=True)
    p.add_argument("--timeout", required=True, type=float, help="seconds to wait for the DFU device")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--erase", action="store_true", help="full chip erase: configuration is wiped")
    g.add_argument("--keep-config", action="store_true", help="write firmware only, leave the config area")
    p.set_defaults(fn=cmd_flash)

    args = ap.parse_args()
    try:
        args.fn(args)
    except FwError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
