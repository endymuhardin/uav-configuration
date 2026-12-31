#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["pillow>=10.0"]
# ///
"""Walksnail footage processing: repair truncated recordings, burn .osd / .srt into a video."""

import argparse
import json
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OSD_HEADER_BYTES = 40
# Glyph cell size per video height, as drawn by the goggle.
GLYPH_SIZE_BY_HEIGHT = {540: (18, 27), 720: (24, 36), 1080: (36, 54), 1440: (48, 72), 2160: (72, 108)}
# Font PNG layouts: glyph cell sizes, tried in this order for 1..4 pages (same order as Walksnail OSD Tool).
FONT_CELL_SIZES = [(24, 36), (36, 54), (48, 72), (72, 108), (18, 27)]
BLANK_GLYPHS = {0x00, 0x20}
# SRT text placement, same as Walksnail OSD Tool: x/y in % of the frame, text height in px at 1080 lines.
SRT_X_PCT = 1.5
SRT_Y_PCT = 95.0
SRT_TEXT_PX_AT_1080 = 35.0
SRT_COLOR = (240, 240, 240, 255)
SRT_FIELDS = ("time", "sbat", "gbat", "signal", "latency", "bitrate", "distance")
SRT_LINE = re.compile(
    r"Signal:(?P<signal>\d+) CH:(?P<channel>\d+) FlightTime:(?P<time>\d+) SBat:(?P<sbat>[\d.]+)V "
    r"GBat:(?P<gbat>[\d.]+)V Delay:(?P<latency>\d+)ms Bitrate:(?P<bitrate>[\d.]+)Mbps Distance:(?P<distance>\d+)m"
)
SRT_TIME = re.compile(r"(\d+):(\d+):(\d+),(\d+) --> (\d+):(\d+):(\d+),(\d+)")
CODECS = ("h264_videotoolbox", "hevc_videotoolbox", "libx264", "libx265")
DURATION_TOLERANCE_S = 0.5


class FpvError(Exception):
    pass


@dataclass
class OsdFile:
    fc: str
    cols: int
    rows: int
    frames: list[tuple[int, tuple[int, ...]]]  # (time_ms, glyph indexes row-major)

    @property
    def duration_s(self) -> float:
        first, last = self.frames[0][0], self.frames[-1][0]
        interval = (last - first) / (len(self.frames) - 1)
        return (last + interval) / 1000.0


def read_osd(path: Path) -> OsdFile:
    data = path.read_bytes()
    if len(data) < OSD_HEADER_BYTES:
        raise FpvError(f"{path}: {len(data)} bytes, shorter than the {OSD_HEADER_BYTES}-byte header")
    fc = data[:4].decode("ascii", errors="replace")
    cols, rows = struct.unpack_from("<HH", data, 36)
    if cols == 0 or rows == 0:
        raise FpvError(f"{path}: header grid size is {cols}x{rows}")
    frame_bytes = 4 + cols * rows * 2
    body = len(data) - OSD_HEADER_BYTES
    if body % frame_bytes != 0:
        raise FpvError(f"{path}: {body} bytes of frames is not a multiple of {frame_bytes} (grid {cols}x{rows})")
    count = body // frame_bytes
    if count < 2:
        raise FpvError(f"{path}: {count} OSD frames, need at least 2")
    fmt = f"<I{cols * rows}H"
    frames = []
    for i in range(count):
        t, *glyphs = struct.unpack_from(fmt, data, OSD_HEADER_BYTES + i * frame_bytes)
        frames.append((t, tuple(glyphs)))
    times = [t for t, _ in frames]
    if times != sorted(times):
        raise FpvError(f"{path}: OSD frame timestamps are not ascending")
    return OsdFile(fc, cols, rows, frames)


class OsdFont:
    def __init__(self, path: Path, cell: tuple[int, int]):
        try:
            image = Image.open(path).convert("RGBA")
        except OSError as e:
            raise FpvError(f"cannot read font {path}: {e}") from e
        width, height = image.size
        layout = None
        for pages in (1, 2, 3, 4):
            for cw, ch in FONT_CELL_SIZES:
                if width == cw * pages and height % ch == 0 and (height // ch) % 256 == 0:
                    layout = (pages, cw, ch)
                    break
            if layout:
                break
        if layout is None:
            raise FpvError(f"{path}: {width}x{height} is not a Walksnail font layout")
        pages, cw, ch = layout
        per_page = height // ch
        self.path = path
        self.glyphs = []
        for page in range(pages):
            for i in range(per_page):
                glyph = image.crop((page * cw, i * ch, (page + 1) * cw, (i + 1) * ch))
                if (cw, ch) != cell:
                    glyph = glyph.resize(cell, Image.LANCZOS)
                self.glyphs.append(glyph)


@dataclass
class SrtEntry:
    start_s: float
    values: dict[str, str]


def read_srt(path: Path) -> list[SrtEntry]:
    entries = []
    blocks = re.split(r"\r?\n\r?\n", path.read_text(encoding="utf-8").strip())
    for n, block in enumerate(blocks, 1):
        lines = block.splitlines()
        if len(lines) < 3:
            raise FpvError(f"{path}: block {n} has {len(lines)} lines, expected index, time, data")
        tm = SRT_TIME.fullmatch(lines[1].strip())
        if not tm:
            raise FpvError(f"{path}: block {n} has an unreadable time line: {lines[1]!r}")
        h, m, s, ms = (int(x) for x in tm.groups()[:4])
        dm = SRT_LINE.search(lines[2])
        if not dm:
            raise FpvError(f"{path}: block {n} has an unreadable data line: {lines[2]!r}")
        entries.append(SrtEntry(h * 3600 + m * 60 + s + ms / 1000.0, dm.groupdict()))
    if not entries:
        raise FpvError(f"{path}: no SRT entries")
    return entries


def srt_text(values: dict[str, str], fields: list[str]) -> str:
    parts = []
    for f in fields:
        v = values[f]
        if f == "time":
            parts.append(f"Time:{int(v) // 60}:{int(v) % 60:02d}")
        elif f == "sbat":
            parts.append(f"SBat:{float(v):4.1f}V")
        elif f == "gbat":
            parts.append(f"GBat:{float(v):4.1f}V")
        elif f == "signal":
            parts.append(f"Signal:{v}")
        elif f == "latency":
            parts.append(f"Latency:{int(v):3d}ms")
        elif f == "bitrate":
            parts.append(f"Bitrate:{float(v):4.1f}Mbps")
        elif f == "distance":
            d = int(v)
            parts.append(f"Distance:{d / 1000:.2f}km" if d > 999 else f"Distance:{d:3d}m")
    return "  ".join(parts)


def probe_video(path: Path) -> dict:
    cmd = ["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets",
           "-show_entries", "stream=width,height,nb_read_packets:format=duration", "-of", "json", str(path)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise FpvError(f"ffprobe failed on {path}: {r.stderr.strip()}")
    info = json.loads(r.stdout)
    if not info.get("streams"):
        raise FpvError(f"{path}: no video stream")
    s = info["streams"][0]
    return {"width": int(s["width"]), "height": int(s["height"]), "frames": int(s["nb_read_packets"]),
            "duration": float(info["format"]["duration"])}


def find_freeze(video: Path, max_gap_s: float) -> tuple[float, int, float] | None:
    """First gap between frames longer than max_gap_s (goggle lost the link and kept recording).
    Returns (time the picture ends, frames before the gap, gap length)."""
    cmd = ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time",
           "-of", "csv=p=0", str(video)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise FpvError(f"ffprobe failed on {video}: {r.stderr.strip()}")
    times = sorted(float(x.strip(",")) for x in r.stdout.split())
    if len(times) < 3:
        raise FpvError(f"{video}: {len(times)} frames, cannot look for a freeze")
    deltas = sorted(b - a for a, b in zip(times, times[1:]))
    frame_s = deltas[len(deltas) // 2]
    for n, (a, b) in enumerate(zip(times, times[1:]), 1):
        if b - a > max_gap_s:
            return a + frame_s, n, b - a
    return None


def parse_position(text: str, video_w: int, video_h: int, grid_w: int, grid_h: int) -> tuple[int, int]:
    if text == "center":
        return (video_w - grid_w) // 2, (video_h - grid_h) // 2
    m = re.fullmatch(r"(-?\d+),(-?\d+)", text)
    if not m:
        raise FpvError(f"--osd-position must be 'center' or X,Y in pixels, got {text!r}")
    return int(m.group(1)), int(m.group(2))


def cmd_osd(args) -> None:
    for tool in ("ffmpeg", "ffprobe"):
        if shutil.which(tool) is None:
            raise FpvError(f"{tool} not found in PATH")
    video, out, work = Path(args.video), Path(args.out), Path(args.work)
    if not video.is_file():
        raise FpvError(f"video not found: {video}")
    if out.exists():
        raise FpvError(f"output already exists: {out}")
    if not out.parent.is_dir():
        raise FpvError(f"output directory does not exist: {out.parent}")
    if not work.is_dir():
        raise FpvError(f"work directory does not exist: {work}")

    info = probe_video(video)
    if info["height"] not in GLYPH_SIZE_BY_HEIGHT:
        raise FpvError(f"{video}: no OSD glyph size for a height of {info['height']} "
                       f"(known: {sorted(GLYPH_SIZE_BY_HEIGHT)})")
    cell = GLYPH_SIZE_BY_HEIGHT[info["height"]]

    osd = read_osd(Path(args.osd))
    font = OsdFont(Path(args.font), cell)
    pos = parse_position(args.osd_position, info["width"], info["height"], osd.cols * cell[0], osd.rows * cell[1])
    if args.osd_timing == "fit":
        scale = info["duration"] / osd.duration_s
    else:
        scale = 1.0
    osd_duration_s = osd.duration_s
    blank_frames = sum(1 for _, glyphs in osd.frames if all(g in BLANK_GLYPHS for g in glyphs))
    if args.osd_blank_frames == "skip":
        # The VTX records the screen clear that precedes every redraw; the previous frame stays up instead.
        osd.frames = [f for f in osd.frames if not all(g in BLANK_GLYPHS for g in f[1])]
        if not osd.frames:
            raise FpvError(f"{args.osd}: every OSD frame is blank")

    cut_s = None
    if args.cut_at_freeze_s != "none":
        try:
            max_gap_s = float(args.cut_at_freeze_s)
        except ValueError:
            raise FpvError(f"--cut-at-freeze-s must be seconds or 'none', got {args.cut_at_freeze_s!r}") from None
        freeze = find_freeze(video, max_gap_s)
        if freeze:
            cut_s, frames_before, gap_s = freeze
            print(f"freeze {video.name}: no frames for {gap_s:.3f} s after {cut_s:.3f} s; cutting there, "
                  f"{info['frames'] - frames_before} later frames ({info['duration'] - cut_s - gap_s:.3f} s) dropped")
            info["duration"], info["frames"] = cut_s, frames_before

    srt, srt_font, srt_fields = None, None, None
    if args.srt != "none":
        if args.srt_font is None or args.srt_fields is None:
            raise FpvError("--srt with a file needs --srt-font and --srt-fields")
        srt_fields = args.srt_fields.split(",")
        unknown = [f for f in srt_fields if f not in SRT_FIELDS]
        if unknown:
            raise FpvError(f"unknown --srt-fields {unknown}, known: {', '.join(SRT_FIELDS)}")
        srt = read_srt(Path(args.srt))
        try:
            srt_font = ImageFont.truetype(args.srt_font, round(SRT_TEXT_PX_AT_1080 / 1080 * info["height"]))
        except OSError as e:
            raise FpvError(f"cannot load --srt-font {args.srt_font}: {e}") from e
    elif args.srt_font is not None or args.srt_fields is not None:
        raise FpvError("--srt-font / --srt-fields given with --srt none")

    print(f"video  {video.name}: {info['width']}x{info['height']}, {info['frames']} frames, {info['duration']:.3f} s")
    print(f"osd    {Path(args.osd).name}: {osd.fc}, grid {osd.cols}x{osd.rows}, {len(osd.frames) + (blank_frames if args.osd_blank_frames == 'skip' else 0)} frames, "
          f"{osd_duration_s:.3f} s, {blank_frames} blank ({args.osd_blank_frames}), "
          f"time scale {scale:.5f}, position {pos[0]},{pos[1]}")
    if srt:
        print(f"srt    {Path(args.srt).name}: {len(srt)} entries, fields {','.join(srt_fields)}")

    # Timeline of overlay changes: (time_s, osd index or None, srt index or None).
    events = [(t / 1000.0 * scale, "osd", i) for i, (t, _) in enumerate(osd.frames)]
    if srt:
        events += [(e.start_s, "srt", i) for i, e in enumerate(srt)]
    events.sort(key=lambda e: e[0])
    if args.osd_timing == "raw" or cut_s is not None:
        # The video is shorter than its OSD (cut by power loss or at a freeze); what lies past it is not drawn.
        events = [e for e in events if e[0] < info["duration"]]
        if not events:
            raise FpvError(f"no OSD frame inside the {info['duration']:.3f} s of video")

    missing_glyphs = set()

    def render(osd_i, srt_i) -> Image.Image:
        img = Image.new("RGBA", (info["width"], info["height"]), (0, 0, 0, 0))
        if osd_i is not None:
            for n, g in enumerate(osd.frames[osd_i][1]):
                if g in BLANK_GLYPHS:
                    continue
                if g >= len(font.glyphs):
                    missing_glyphs.add(g)
                    continue
                x = pos[0] + (n % osd.cols) * cell[0]
                y = pos[1] + (n // osd.cols) * cell[1]
                img.alpha_composite(font.glyphs[g], (x, y)) if 0 <= x <= info["width"] - cell[0] and \
                    0 <= y <= info["height"] - cell[1] else img.paste(font.glyphs[g], (x, y), font.glyphs[g])
        if srt_i is not None:
            ImageDraw.Draw(img).text((SRT_X_PCT / 100 * info["width"], SRT_Y_PCT / 100 * info["height"]),
                                     srt_text(srt[srt_i].values, srt_fields), font=srt_font, fill=SRT_COLOR)
        return img

    with tempfile.TemporaryDirectory(prefix="osd-", dir=work) as tmp:
        tmp = Path(tmp)
        segments = []  # (png name, start time)
        osd_i = srt_i = None
        last_state = None
        if events[0][0] > 0:
            render(None, None).save(tmp / "blank.png", compress_level=1)
            segments.append(("blank.png", 0.0))
        for t, kind, i in events:
            if kind == "osd":
                osd_i = i
            else:
                srt_i = i
            state = (osd.frames[osd_i][1] if osd_i is not None else None, srt_i)
            if state == last_state:
                continue
            last_state = state
            if segments and t <= segments[-1][1]:
                # Same instant as the previous overlay: the later state replaces it.
                name = segments[-1][0]
            else:
                name = f"o{len(segments):06d}.png"
                segments.append((name, t))
            render(osd_i, srt_i).save(tmp / name, compress_level=1)
        if missing_glyphs:
            raise FpvError(f"{args.font} has {len(font.glyphs)} glyphs, the OSD uses indexes "
                           f"{sorted(missing_glyphs)}")
        if segments[-1][1] >= info["duration"]:
            raise FpvError(f"overlay timeline ({segments[-1][1]:.3f} s) runs past the video ({info['duration']:.3f} s)")

        lines = ["ffconcat version 1.0"]
        for n, (name, start) in enumerate(segments):
            end = segments[n + 1][1] if n + 1 < len(segments) else info["duration"]
            lines += [f"file '{name}'", f"duration {end - start:.6f}"]
        (tmp / "overlay.ffconcat").write_text("\n".join(lines) + "\n")
        print(f"overlay {len(segments)} images")

        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-stats", "-n",
               *(["-t", f"{cut_s:.6f}"] if cut_s is not None else []),
               "-i", str(video), "-f", "concat", "-safe", "0", "-i", str(tmp / "overlay.ffconcat"),
               "-filter_complex", "[1:v]format=rgba[o];[0:v][o]overlay=0:0:eof_action=repeat:format=auto[v]",
               "-map", "[v]", "-map", "0:a?", "-c:a", "copy",
               "-c:v", args.codec, "-b:v", f"{args.bitrate_mbps}M", "-pix_fmt", "yuv420p",
               "-fps_mode", "passthrough",
               # The overlay filter can emit one extra frame when the overlay stream outlasts the video.
               "-frames:v", str(info["frames"])]
        if args.codec in ("hevc_videotoolbox", "libx265"):
            cmd += ["-tag:v", "hvc1"]  # required for QuickTime playback of HEVC in mp4
        cmd.append(str(out))
        r = subprocess.run(cmd)
        if r.returncode != 0:
            raise FpvError(f"ffmpeg exited with {r.returncode}")

    result = probe_video(out)
    problem = None
    if result["frames"] != info["frames"]:
        problem = f"{result['frames']} frames, input has {info['frames']}"
    elif abs(result["duration"] - info["duration"]) > DURATION_TOLERANCE_S:
        problem = f"duration {result['duration']:.3f} s, input is {info['duration']:.3f} s"
    if problem:
        out.unlink()
        raise FpvError(f"{out}: {problem}; output deleted")
    print(f"wrote  {out}: {result['frames']} frames, {result['duration']:.3f} s")


def cmd_repair(args) -> None:
    """Rebuild an MP4 whose recording was cut by power loss: mdat without size, no moov atom.

    Walksnail writes H.264 as length-prefixed NAL units with SPS/PPS before every keyframe, so the
    stream is recoverable without a reference file. Only complete NAL units are kept.
    """
    if shutil.which("ffmpeg") is None:
        raise FpvError("ffmpeg not found in PATH")
    video, out = Path(args.video), Path(args.out)
    if not video.is_file():
        raise FpvError(f"video not found: {video}")
    if out.exists():
        raise FpvError(f"output already exists: {out}")
    if not out.parent.is_dir():
        raise FpvError(f"output directory does not exist: {out.parent}")
    size = video.stat().st_size
    with video.open("rb") as f:
        # Top-level atoms up to mdat.
        off = 0
        while True:
            f.seek(off)
            head = f.read(8)
            if len(head) < 8:
                raise FpvError(f"{video}: no mdat atom found")
            atom_size, atom_type = struct.unpack(">I4s", head)
            if atom_type == b"mdat":
                break
            if atom_size < 8:
                raise FpvError(f"{video}: atom {atom_type!r} at {off} has size {atom_size}")
            off += atom_size
        if atom_size != 0:
            raise FpvError(f"{video}: mdat has size {atom_size}, the file is not a truncated recording")
        off += 8
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-n", "-f", "h264", "-framerate", str(args.fps),
               "-i", "-", "-c", "copy",
               # Exact frame times; the recording has no B-frames, so pts equals dts.
               "-bsf:v", f"setts=pts=N/({args.fps}*TB):dts=N/({args.fps}*TB):duration=1/({args.fps}*TB)",
               "-video_track_timescale", str(args.fps * 1000), str(out)]
        ff = subprocess.Popen(cmd, stdin=subprocess.PIPE)
        frames = 0
        seen_sps = False
        try:
            while off + 5 <= size:
                f.seek(off)
                head = f.read(5)
                length = struct.unpack(">I", head[:4])[0]
                nal_type = head[4] & 0x1F
                if length == 0 or off + 4 + length > size or head[4] & 0x80 or nal_type not in (1, 5, 6, 7, 8, 9):
                    break
                if nal_type == 7:
                    seen_sps = True
                if not seen_sps:
                    raise FpvError(f"{video}: NAL type {nal_type} at {off} before any SPS")
                f.seek(off + 4)
                ff.stdin.write(b"\x00\x00\x00\x01" + f.read(length))
                if nal_type in (1, 5):
                    frames += 1
                off += 4 + length
        finally:
            ff.stdin.close()
            code = ff.wait()
    if code != 0:
        raise FpvError(f"ffmpeg exited with {code}")
    if frames == 0:
        raise FpvError(f"{video}: no complete frames found")
    result = probe_video(out)
    if result["frames"] != frames:
        raise FpvError(f"{out}: {result['frames']} frames, {frames} were recovered from the input")
    print(f"wrote  {out}: {frames} frames, {result['duration']:.3f} s; "
          f"{size - off} trailing bytes of an incomplete frame dropped")


GYROFLOW_CODECS = ("H.264/AVC", "H.265/HEVC", "ProRes", "AV1")
ANSI = re.compile(r"\x1b\[[0-9;]*m")
GF_OFFSET = re.compile(r"Setting offset at ([\d.]+): (-?[\d.]+) \(cost ([\d.]+)\)")
GF_LOG = re.compile(r"Blackbox log #\d+: .*")
GF_PROGRESS = re.compile(r"(Synchronization|Rendering) progress: .*?\(?([\d.]+)%")


def cmd_stabilize(args) -> None:
    """Stabilize with the Gyroflow CLI. The preset must carry the lens profile (calibration_data) and
    synchronization settings with do_autosync = true; Gyroflow ignores -s when a lens profile is loaded
    separately, so everything goes through the preset."""
    gyroflow, video, gyro, preset, out = (Path(x) for x in (args.gyroflow, args.video, args.gyro, args.preset, args.out))
    for label, path in (("gyroflow binary", gyroflow), ("video", video), ("gyro log", gyro), ("preset", preset)):
        if not path.is_file():
            raise FpvError(f"{label} not found: {path}")
    if out.exists():
        raise FpvError(f"output already exists: {out}")
    if not out.parent.is_dir():
        raise FpvError(f"output directory does not exist: {out.parent}")
    try:
        preset_data = json.loads(preset.read_text())
    except json.JSONDecodeError as e:
        raise FpvError(f"{preset}: not JSON: {e}") from e
    if "calibration_data" not in preset_data:
        raise FpvError(f"{preset}: no calibration_data (lens profile)")
    if preset_data.get("synchronization", {}).get("do_autosync") is not True:
        raise FpvError(f"{preset}: synchronization.do_autosync is not true, the gyro would not be synced to the video")

    info = probe_video(video)
    out_params = {"codec": args.codec, "bitrate": args.bitrate_mbps, "use_gpu": True, "audio": True,
                  "output_folder": str(out.parent.resolve()), "output_filename": out.name}
    cmd = [str(gyroflow), str(video.resolve()), "--preset", str(preset.resolve()), "-g", str(gyro.resolve()),
           "--stdout-progress", "-p", json.dumps(out_params)]
    offsets, tail, last_shown = [], [], None
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    for raw in proc.stdout:
        for line in raw.split("\r"):
            line = ANSI.sub("", line).strip()
            if not line:
                continue
            m = GF_PROGRESS.search(line)
            if m:
                shown = (m.group(1), int(float(m.group(2)) // 10) * 10)
                if shown != last_shown:
                    print(f"{shown[0].lower()} {shown[1]}%", flush=True)
                    last_shown = shown
                continue
            tail = (tail + [line])[-30:]
            m = GF_OFFSET.search(line)
            if m:
                offsets.append(tuple(float(x) for x in m.groups()))
                print(f"sync   at {offsets[-1][0] / 1000:8.3f} s: offset {offsets[-1][1]:9.3f} ms, cost {offsets[-1][2]:.1f}")
            elif GF_LOG.search(line):
                print("gyro   " + GF_LOG.search(line).group(0))
            elif "[WARN]" in line or ("[ERROR]" in line and "bookmark" not in line):
                print("gyroflow " + line.split("] ", 1)[-1])
    code = proc.wait()
    if code != 0:
        raise FpvError(f"gyroflow exited with {code}; last output:\n" + "\n".join(tail))
    if not out.is_file():
        raise FpvError(f"gyroflow exited with 0 but did not write {out}; last output:\n" + "\n".join(tail))
    if len(offsets) < args.min_sync_points:
        raise FpvError(f"{len(offsets)} sync points found, --min-sync-points is {args.min_sync_points}; "
                       f"{out} is not reliably stabilized")
    result = probe_video(out)
    if result["frames"] != info["frames"]:
        raise FpvError(f"{out}: {result['frames']} frames, input has {info['frames']}")
    print(f"wrote  {out}: {result['frames']} frames, {result['duration']:.3f} s, {len(offsets)} sync points")


def cmd_repair_osd(args) -> None:
    """Copy an .osd cut by power loss, without its incomplete last record."""
    src, out = Path(args.osd), Path(args.out)
    if not src.is_file():
        raise FpvError(f"osd not found: {src}")
    if out.exists():
        raise FpvError(f"output already exists: {out}")
    data = src.read_bytes()
    if len(data) < OSD_HEADER_BYTES:
        raise FpvError(f"{src}: {len(data)} bytes, shorter than the {OSD_HEADER_BYTES}-byte header")
    cols, rows = struct.unpack_from("<HH", data, 36)
    if cols == 0 or rows == 0:
        raise FpvError(f"{src}: header grid size is {cols}x{rows}")
    frame_bytes = 4 + cols * rows * 2
    extra = (len(data) - OSD_HEADER_BYTES) % frame_bytes
    if extra == 0:
        raise FpvError(f"{src}: no incomplete record, the file is not truncated")
    out.write_bytes(data[: len(data) - extra])
    osd = read_osd(out)
    print(f"wrote  {out}: {len(osd.frames)} frames, {osd.duration_s:.3f} s; {extra} trailing bytes dropped")


def is_truncated(video: Path) -> bool:
    """True when the MP4 has an mdat of size 0 (recording never finalized)."""
    with video.open("rb") as f:
        off = 0
        while True:
            f.seek(off)
            head = f.read(8)
            if len(head) < 8:
                raise FpvError(f"{video}: no mdat atom found")
            atom_size, atom_type = struct.unpack(">I4s", head)
            if atom_type == b"mdat":
                return atom_size == 0
            if atom_size < 8:
                raise FpvError(f"{video}: atom {atom_type!r} at {off} has size {atom_size}")
            off += atom_size


def blackbox_craft(log: Path) -> str:
    with log.open("rb") as f:
        head = f.read(65536)
    m = re.search(rb"H Craft name:([^\r\n]*)", head)
    if not m:
        raise FpvError(f"{log}: no 'H Craft name' header in the first 64 KiB")
    return m.group(1).decode("ascii", errors="replace").strip()


def blackbox_durations(gyroflow: Path, video: Path, log: Path, work: Path) -> list[float]:
    """Durations of the logs inside a blackbox file, as parsed by Gyroflow (project export, no render)."""
    with tempfile.TemporaryDirectory(prefix="probe-", dir=work) as tmp:
        params = {"output_folder": tmp, "output_filename": "probe.mp4"}
        r = subprocess.run([str(gyroflow), str(video.resolve()), "-g", str(log.resolve()), "--export-project", "1",
                            "-p", json.dumps(params)], capture_output=True, text=True, errors="replace")
    if r.returncode != 0:
        raise FpvError(f"gyroflow exited with {r.returncode} while reading {log}")
    return [float(x) for x in re.findall(r"Blackbox log #\d+: Timestamp [\d.]+ \| Duration ([\d.]+)", r.stdout + r.stderr)]


def osd_shows_text(osd_path: Path, text: str) -> bool:
    """True when a row of the OSD spells the text (Betaflight glyphs below 128 are ASCII)."""
    osd = read_osd(osd_path)
    wanted = text.upper()
    for _, glyphs in osd.frames[:: max(1, len(osd.frames) // 50)]:
        for row in range(osd.rows):
            cells = glyphs[row * osd.cols:(row + 1) * osd.cols]
            line = "".join(chr(g) if 32 < g < 127 else " " for g in cells)
            if wanted in line.upper().replace(" ", "") or wanted in line.upper():
                return True
    return False


PROCESS_CODECS = {"h264": ("H.264/AVC", "h264_videotoolbox"), "hevc": ("H.265/HEVC", "hevc_videotoolbox")}


def cmd_process(args) -> None:
    """Whole ingest folder: VTX recordings are repaired if truncated, stabilized and get their OSD;
    goggle recordings get OSD and SRT only."""
    ns = argparse.Namespace
    ingest, work, out_dir, gyroflow = Path(args.ingest), Path(args.work), Path(args.out_dir), Path(args.gyroflow)
    for label, path in (("ingest", ingest), ("work", work), ("output", out_dir)):
        if not path.is_dir():
            raise FpvError(f"{label} directory does not exist: {path}")
    gf_codec, ff_codec = PROCESS_CODECS[args.codec]
    vtx = sorted(ingest.glob("AvatarS*.mp4"))
    goggle = sorted(ingest.glob("AvatarG*.mp4"))
    logs = sorted(p for pat in ("LOG*.TXT", "*.bbl", "*.BBL", "*.bfl", "*.BFL") for p in ingest.glob(pat))
    if not vtx and not goggle:
        raise FpvError(f"no AvatarS*.mp4 or AvatarG*.mp4 in {ingest}")
    failures = []

    def step(name: str, func, namespace) -> bool:
        print(f"--- {name}", flush=True)
        try:
            func(namespace)
            return True
        except FpvError as e:
            print(f"ERROR: {name}: {e}", file=sys.stderr, flush=True)
            failures.append(f"{name}: {e}")
            return False

    # 1. VTX sources, repaired where the recording was cut.
    sources = {}  # stem -> (video, osd)
    cut = set()  # stems of repaired recordings: video shorter than its OSD, so OSD timestamps are used as recorded
    for video in vtx:
        osd = video.with_suffix(".osd")
        final = out_dir / f"{video.stem}_stab_osd.mp4"
        try:
            if not osd.is_file():
                raise FpvError(f"no {osd.name} next to {video.name}")
            truncated = is_truncated(video)
            if args.craft_in_osd == "require":
                check_osd = osd
                if truncated:
                    # read_osd needs whole records; a cut file is trimmed in memory via a temporary copy
                    with tempfile.TemporaryDirectory(prefix="osdchk-", dir=work) as tmp:
                        cmd_repair_osd(ns(osd=str(osd), out=str(Path(tmp) / "t.osd")))
                        shown = osd_shows_text(Path(tmp) / "t.osd", args.craft)
                else:
                    shown = osd_shows_text(check_osd, args.craft)
                if not shown:
                    print(f"skip   {video.name}: OSD does not show craft name {args.craft!r}")
                    continue
            if truncated:
                fixed_video, fixed_osd = work / f"{video.stem}_repaired.mp4", work / f"{video.stem}_repaired.osd"
                if not final.exists():
                    fixed_video.unlink(missing_ok=True)
                    fixed_osd.unlink(missing_ok=True)
                    print(f"--- repair {video.name}", flush=True)
                    cmd_repair(ns(video=str(video), fps=args.fps, out=str(fixed_video)))
                    cmd_repair_osd(ns(osd=str(osd), out=str(fixed_osd)))
                sources[video.stem] = (fixed_video, fixed_osd)
                cut.add(video.stem)
            else:
                sources[video.stem] = (video, osd)
        except FpvError as e:
            print(f"ERROR: {video.name}: {e}", file=sys.stderr, flush=True)
            failures.append(f"{video.name}: {e}")

    # 2. Blackbox logs of this craft, with their durations.
    candidates = {}  # log -> duration
    pending = {stem: src for stem, src in sources.items() if not (out_dir / f"{stem}_stab_osd.mp4").exists()}
    if pending:
        probe_video_file = next(iter(pending.values()))[0]
        for log in logs:
            if log.stat().st_size == 0:
                continue
            try:
                craft = blackbox_craft(log)
                if craft != args.craft:
                    print(f"log    {log.name}: craft {craft!r}, not {args.craft!r}")
                    continue
                durations = blackbox_durations(gyroflow, probe_video_file, log, work)
                if len(durations) != 1:
                    print(f"log    {log.name}: {len(durations)} logs in one file ({durations}), not used")
                    continue
                candidates[log] = durations[0]
                print(f"log    {log.name}: {durations[0]:.3f} s")
            except FpvError as e:
                print(f"ERROR: {log.name}: {e}", file=sys.stderr, flush=True)
                failures.append(f"{log.name}: {e}")

    # 3. Pair each recording with the log of the closest duration, closest pairs first.
    pairs = {}
    video_durations = {stem: probe_video(src[0])["duration"] for stem, src in pending.items()}
    ranked = sorted((abs(vd - ld), stem, log) for stem, vd in video_durations.items() for log, ld in candidates.items())
    used = set()
    for diff, stem, log in ranked:
        if stem in pairs or log in used or diff > args.max_gyro_duration_diff_s:
            continue
        pairs[stem] = log
        used.add(log)
        print(f"pair   {stem} ({video_durations[stem]:.3f} s) <-> {log.name} ({candidates[log]:.3f} s)")
    for stem in pending:
        if stem not in pairs:
            msg = (f"{stem}: no blackbox log of craft {args.craft!r} within {args.max_gyro_duration_diff_s} s of "
                   f"{video_durations[stem]:.3f} s")
            print(f"ERROR: {msg}", file=sys.stderr)
            failures.append(msg)

    # 4. Stabilize, then OSD.
    for stem, (video, osd) in sources.items():
        final = out_dir / f"{stem}_stab_osd.mp4"
        if final.exists():
            print(f"done   {final.name} exists")
            continue
        if stem not in pairs:
            continue
        stab = work / f"{stem}_stab.mp4"
        stab.unlink(missing_ok=True)
        if not step(f"stabilize {stem}", cmd_stabilize, ns(
                gyroflow=str(gyroflow), video=str(video), gyro=str(pairs[stem]), preset=args.preset, codec=gf_codec,
                bitrate_mbps=args.vtx_bitrate_mbps, min_sync_points=args.min_sync_points, out=str(stab))):
            continue
        step(f"osd {stem}", cmd_osd, ns(
            video=str(stab), osd=str(osd), font=args.font, osd_position=args.osd_position,
            osd_timing="raw" if stem in cut else "fit",
            osd_blank_frames="skip", cut_at_freeze_s="none", srt="none", srt_font=None, srt_fields=None, codec=ff_codec,
            bitrate_mbps=args.vtx_bitrate_mbps, work=str(work), out=str(final)))

    # 5. Goggle recordings: OSD and SRT only.
    for video in goggle:
        final = out_dir / f"{video.stem}_osd.mp4"
        if final.exists():
            print(f"done   {final.name} exists")
            continue
        step(f"osd {video.stem}", cmd_osd, ns(
            video=str(video), osd=str(video.with_suffix(".osd")), font=args.font, osd_position=args.osd_position,
            osd_timing="fit", osd_blank_frames="keep", cut_at_freeze_s=str(args.goggle_cut_at_freeze_s),
            srt=str(video.with_suffix(".srt")), srt_font=args.srt_font,
            srt_fields=args.srt_fields, codec=ff_codec, bitrate_mbps=args.goggle_bitrate_mbps, work=str(work),
            out=str(final)))

    if failures:
        raise FpvError(f"{len(failures)} failure(s):\n  " + "\n  ".join(failures))
    print("all done")


def cmd_osd_shows(args) -> None:
    """Exit 0 when the OSD shows the text (e.g. the craft name), 3 when it does not."""
    osd = Path(args.osd)
    if not osd.is_file():
        raise FpvError(f"osd not found: {osd}")
    sys.exit(0 if osd_shows_text(osd, args.text) else 3)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)

    o = sub.add_parser("osd", help="burn a Walksnail .osd (and .srt) into a video")
    o.add_argument("--video", required=True, help="input video")
    o.add_argument("--osd", required=True, help=".osd file recorded by the goggle")
    o.add_argument("--font", required=True, help="Walksnail OSD font PNG")
    o.add_argument("--osd-position", required=True, help="'center' or X,Y pixel offset of the OSD grid")
    o.add_argument("--osd-timing", required=True, choices=("fit", "raw"),
                   help="fit: scale OSD timestamps to the video duration; raw: use them as recorded")
    o.add_argument("--osd-blank-frames", required=True, choices=("keep", "skip"),
                   help="skip: ignore completely blank OSD frames (VTX recordings contain the clear before each redraw)")
    o.add_argument("--cut-at-freeze-s", required=True,
                   help="seconds or 'none': end the output at the first gap between frames longer than this "
                        "(goggle recording continues with a frozen picture after link loss)")
    o.add_argument("--srt", required=True, help=".srt file recorded by the goggle, or 'none'")
    o.add_argument("--srt-font", help="TTF/TTC font for the SRT text (with --srt FILE)")
    o.add_argument("--srt-fields", help=f"comma-separated, in display order: {','.join(SRT_FIELDS)} (with --srt FILE)")
    o.add_argument("--codec", required=True, choices=CODECS)
    o.add_argument("--bitrate-mbps", required=True, type=int)
    o.add_argument("--work", required=True, help="existing directory for temporary overlay images")
    o.add_argument("--out", required=True, help="output video, must not exist")
    o.set_defaults(func=cmd_osd)

    r = sub.add_parser("repair", help="rebuild a recording cut by power loss (no moov atom)")
    r.add_argument("--video", required=True, help="truncated MP4")
    r.add_argument("--fps", required=True, type=int, help="recording frame rate, as in an intact file of the same session")
    r.add_argument("--out", required=True, help="output video, must not exist")
    r.set_defaults(func=cmd_repair)

    ro = sub.add_parser("repair-osd", help="drop the incomplete last record of an .osd cut by power loss")
    ro.add_argument("--osd", required=True)
    ro.add_argument("--out", required=True, help="output .osd, must not exist")
    ro.set_defaults(func=cmd_repair_osd)

    sh = sub.add_parser("osd-shows", help="exit 0 if the OSD shows a text such as the craft name, 3 if not")
    sh.add_argument("--osd", required=True)
    sh.add_argument("--text", required=True)
    sh.set_defaults(func=cmd_osd_shows)

    g = sub.add_parser("stabilize", help="stabilize a video with the Gyroflow CLI and a blackbox log")
    g.add_argument("--gyroflow", required=True, help="Gyroflow executable, e.g. /Applications/Gyroflow.app/Contents/MacOS/gyroflow")
    g.add_argument("--video", required=True)
    g.add_argument("--gyro", required=True, help="blackbox log")
    g.add_argument("--preset", required=True, help=".gyroflow preset with calibration_data and synchronization.do_autosync")
    g.add_argument("--codec", required=True, choices=GYROFLOW_CODECS)
    g.add_argument("--bitrate-mbps", required=True, type=int)
    g.add_argument("--min-sync-points", required=True, type=int, help="fail if autosync finds fewer sync points")
    g.add_argument("--out", required=True, help="output video, must not exist")
    g.set_defaults(func=cmd_stabilize)

    b = sub.add_parser("process", help="process a whole ingest folder: VTX repair + stabilize + OSD, goggle OSD + SRT")
    b.add_argument("--gyroflow", required=True, help="Gyroflow executable")
    b.add_argument("--ingest", required=True, help="folder with AvatarS*/AvatarG* recordings and blackbox logs")
    b.add_argument("--work", required=True, help="existing directory for intermediate files")
    b.add_argument("--out-dir", required=True, help="existing directory for final videos")
    b.add_argument("--craft", required=True, help="Betaflight craft name; only blackbox logs with this name are used")
    b.add_argument("--preset", required=True, help=".gyroflow preset of this craft's camera")
    b.add_argument("--craft-in-osd", required=True, choices=("require", "ignore"),
                   help="require: only VTX recordings whose OSD shows the craft name are processed (mixed folders)")
    b.add_argument("--fps", required=True, type=int, help="VTX recording frame rate, used when repairing truncated files")
    b.add_argument("--min-sync-points", required=True, type=int)
    b.add_argument("--max-gyro-duration-diff-s", required=True, type=float,
                   help="largest accepted difference between a recording and its blackbox log")
    b.add_argument("--font", required=True, help="Walksnail OSD font PNG")
    b.add_argument("--osd-position", required=True, help="'center' or X,Y")
    b.add_argument("--srt-font", required=True, help="TTF/TTC font for the goggle SRT line")
    b.add_argument("--srt-fields", required=True, help=f"comma-separated: {','.join(SRT_FIELDS)}")
    b.add_argument("--codec", required=True, choices=tuple(PROCESS_CODECS))
    b.add_argument("--vtx-bitrate-mbps", required=True, type=int)
    b.add_argument("--goggle-bitrate-mbps", required=True, type=int)
    b.add_argument("--goggle-cut-at-freeze-s", required=True,
                   help="seconds or 'none': end a goggle recording at the first frame gap longer than this")
    b.set_defaults(func=cmd_process)

    args = p.parse_args()
    try:
        args.func(args)
    except FpvError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
