# scripts

Command-line replacements for Betaflight Configurator (CLI tab) and Mission Planner (parameter list).
Requires `uv`; dependencies are declared inside each script and installed on first run.

Every option is mandatory. Nothing is auto-detected: a missing port, craft name or directory is an error.

## Betaflight: `bf.py`

Talks to the Betaflight CLI over USB. The configurator must be closed, it holds the port.
Every session ends with a reboot of the FC (that is how the Betaflight CLI exits). Props off.

```sh
uv run scripts/bf.py ports

# read-only commands
uv run scripts/bf.py run --port /dev/cu.usbmodemXXXX --timeout 10 "version" "serial" "resource"

# diff all + dump all -> BTFL_cli_<CRAFT>_<YYYYMMDD_HHMMSS>_<BOARD>-{diff,dump}.txt
uv run scripts/bf.py backup --port /dev/cu.usbmodemXXXX --timeout 10 --out betaflight/sector-30

# send a file of CLI commands; --discard checks them without saving, --save writes them
uv run scripts/bf.py apply --port /dev/cu.usbmodemXXXX --timeout 10 --file changes.txt --discard
uv run scripts/bf.py apply --port /dev/cu.usbmodemXXXX --timeout 10 --file changes.txt --save

# upload an OSD font to the analog OSD chip (fonts are in betaflight/osd-fonts)
uv run scripts/bf.py font --port /dev/cu.usbmodemXXXX --timeout 5 --file betaflight/osd-fonts/default.mcm

# fc | bootloader (DFU) | msc (USB mass storage)
uv run scripts/bf.py reboot --port /dev/cu.usbmodemXXXX --timeout 10 --target fc
```

`apply`: `#` comments and blank lines are skipped. If any command is rejected by the FC, nothing is
saved and the exit code is 1. A `save` line inside the file is not sent as-is; saving is decided by
`--save` / `--discard`, and a file containing `save` combined with `--discard` is an error.

Crafts: `sector-30` (Papatong, MATEKF405CTR), `firefly-nano-v2`, `flylens75`, `meteor75pro` (CRAZYBEEF4SX1280).

Not covered: motor direction / ESC settings, blackbox download.

## Betaflight firmware: `bf_fw.py`

Requests a build from build.betaflight.com and flashes it over USB DFU. Needs `dfu-util`
(`brew install dfu-util`).

```sh
uv run scripts/bf_fw.py releases --target MATEKF405CTR
uv run scripts/bf_fw.py options --release 2026.12.2

# writes betaflight_<release>_<target>_<key>.hex plus a .json with the build request
uv run scripts/bf_fw.py build --target MATEKF405CTR --release 2026.12.2 \
    --option USE_SERIALRX_CRSF --option USE_GPS --option USE_LED_STRIP \
    --option USE_OSD_SD --option USE_OSD_HD --option USE_VTX --option USE_DSHOT \
    --out betaflight/sector-30/firmware --timeout 600

# backup first, then bootloader, then flash
uv run scripts/bf.py backup --port /dev/cu.usbmodemXXXX --timeout 10 --out betaflight/sector-30
uv run scripts/bf.py reboot --port /dev/cu.usbmodemXXXX --timeout 10 --target bootloader
uv run scripts/bf_fw.py flash --hex betaflight/sector-30/firmware/<file>.hex --timeout 30 --erase

# --erase wipes the configuration; apply the craft's config file on the defaults
uv run scripts/bf.py apply --port /dev/cu.usbmodemXXXX --timeout 10 \
    --file betaflight/sector-30/config-analog-2026.12.txt --save
```

`flash` needs exactly one of `--erase` (full chip erase) or `--keep-config`. If the FC does not answer
on the CLI, hold the BOOT button while plugging in USB to reach DFU mode.

## ArduPilot: `ap.py`

Reads and writes parameters over MAVLink, for ArduCopter (`nazgul`, `rekon-10-pro`,
`speedybee-mario-8-fold`) and ArduPlane (`talon-250g`). Mission Planner / QGC must be disconnected.

```sh
uv run scripts/ap.py ports

# all parameters -> <YYYYMMDD_HHMMSS>-<name>.param, Mission Planner format (NAME,VALUE)
uv run scripts/ap.py backup --port /dev/cu.usbmodemXXXX --baud 115200 --timeout 10 \
    --out ardupilot/talon-250g/archives --name talon250g

# list parameters in a file that differ from the FC
uv run scripts/ap.py compare --port /dev/cu.usbmodemXXXX --baud 115200 --timeout 10 \
    --file ardupilot/osd-setting-walksnail.param

# write only the differing parameters, each one verified by read-back
uv run scripts/ap.py apply --port /dev/cu.usbmodemXXXX --baud 115200 --timeout 10 \
    --file ardupilot/osd-setting-walksnail.param
```

`apply` refuses to run when the vehicle is armed, stops at the first parameter the FC does not accept,
and fails if the file names a parameter the FC does not have. It does not reboot the FC.

`--port` also accepts pymavlink connection strings (`udpin:0.0.0.0:14550`, `tcp:host:5760`).

Not covered: firmware flashing, calibration (accel, compass, radio), motor test, mission upload.

## Walksnail footage: `fpv_video.py`

Needs `ffmpeg` and `ffprobe` in PATH. Work in progress: only the OSD step exists.

```sh
# burn the goggle .osd (and .srt line) into a video; replaces Walksnail OSD Tool
uv run scripts/fpv_video.py osd --video AvatarG0001.mp4 --osd AvatarG0001.osd \
    --font WS_BTFL_Super_sneaky_36.png --osd-position center --osd-timing fit \
    --srt AvatarG0001.srt --srt-font /System/Library/Fonts/Menlo.ttc \
    --srt-fields signal,latency,bitrate,distance \
    --codec hevc_videotoolbox --bitrate-mbps 25 --work work --out AvatarG0001_osd.mp4
```

`--srt none` skips the SRT line. `--osd-timing fit` scales the OSD timestamps to the video duration
(Walksnail OSD Tool's "adjust playback speed"); `raw` uses them as recorded. Frame timestamps of the
input are kept (goggle recordings can be variable frame rate). The output must not exist; the frame
count and duration of the result are checked against the input.

A card that macOS reports as "not readable" while the goggle plays it: exFAT filesystem with a FAT32
partition type in the MBR. Check with `sudo fsck_exfat -n /dev/rdiskNs1`, then set the type to 07
(`sudo fdisk -e /dev/diskN`: `setpid 1`, `07`, `write`, `quit`).

## Test status

- `bf.py` (all commands, including `font`) and `bf_fw.py` (all commands): run against a real FC, Sector 30,
  Betaflight 4.5.2 -> 2026.12.2 on 2026-12-28.
- `ap.py`: simulated MAVLink vehicle only.
- `fpv_video.py osd`: run on a Goggles X 1080p60 recording (Betaflight OSD, 53x20 grid) on 2026-12-31.
