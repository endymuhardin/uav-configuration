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

# firmware version, git hash, APJ board id, status texts (read-only)
uv run scripts/ap.py info --port /dev/cu.usbmodemXXXX --baud 115200 --timeout 15

# mode, RC input, battery, unhealthy sensors, GPS, ESC RPM, status texts over N seconds (read-only)
uv run scripts/ap.py status --port /dev/cu.usbmodemXXXX --baud 115200 --timeout 15 --seconds 32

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
and fails if the file names a parameter the FC does not have. It does not reboot the FC. `reboot` does (refused when armed):

```sh
uv run scripts/ap.py reboot --port /dev/cu.usbmodemXXXX --baud 115200 --timeout 10
```

`--port` also accepts pymavlink connection strings (`udpin:0.0.0.0:14550`, `tcp:host:5760`).

Not covered: firmware flashing, calibration (accel, compass, radio), motor test, mission upload.

## Walksnail footage: `fpv_video.py`

Replaces the manual Gyroflow + Walksnail OSD Tool steps. Needs `ffmpeg`/`ffprobe` in PATH and Gyroflow
(`brew install --cask gyroflow`).

Copy everything into one folder: goggle recordings (`AvatarG*.mp4/.osd/.srt`), VTX recordings
(`AvatarS*.mp4/.osd`) and blackbox logs (`LOG*.TXT`, `*.bbl`). Files of several quads can share the
folder as long as their names do not collide; run `process` once per craft.

Runbook, once per craft (settings and paths are at the top of the script):

```sh
scripts/process-footage.sh FlyLens75
scripts/process-footage.sh FireflyNano2
```

It calls:

```sh
uv run scripts/fpv_video.py process \
    --gyroflow /Applications/Gyroflow.app/Contents/MacOS/gyroflow \
    --ingest ~/Movies/fpv-footage/ingest --work ~/Movies/fpv-footage/work \
    --out-dir ~/Movies/fpv-footage/output \
    --craft FlyLens75 --craft-in-osd require --preset gyroflow/flylens75.gyroflow --fps 60 \
    --min-sync-points 3 --max-gyro-duration-diff-s 10 \
    --font WS_BTFL_Super_sneaky_36.png --osd-position center \
    --srt-font /System/Library/Fonts/Menlo.ttc --srt-fields signal,latency,bitrate,distance \
    --codec hevc --vtx-bitrate-mbps 50 --goggle-bitrate-mbps 25 --goggle-cut-at-freeze-s 5
```

- VTX recording: repaired if truncated, stabilized with the blackbox log, OSD from its own `.osd`
  -> `<name>_stab_osd.mp4`.
- Goggle recording: OSD and SRT line only -> `<name>_osd.mp4`. After link loss (crash, battery out) the
  goggle keeps recording a frozen picture; the output ends at the first gap between frames longer than
  `--goggle-cut-at-freeze-s`.
- `--craft-in-osd require`: a VTX recording is processed only if its OSD shows the craft name (needs the
  craft name OSD element); `ignore` processes every VTX recording.
- Blackbox pairing: logs whose `Craft name` header equals `--craft`, matched to the recording with the
  closest duration. Files holding more than one log are listed and not used.
- A final output that already exists is skipped; a failed item is reported at the end, exit code 1.

Single steps: `repair` (MP4 cut by power loss: mdat without size, no moov), `repair-osd`, `stabilize`,
`osd`. See `--help` of each.

Gyroflow preset (`gyroflow/<craft>.gyroflow`): must contain `calibration_data` (lens profile) and
`synchronization.do_autosync = true`. The CLI drops `-s` sync settings when the lens profile is passed
as a separate file, so both go in the preset. Smoothing and other stabilization settings exported from
the GUI ("Export preset") can be merged into the same file.

VTX `.osd` files contain a blank frame before each redraw (about 40 % of frames); `osd
--osd-blank-frames skip` holds the previous frame instead.

A card that macOS reports as "not readable" while the goggle plays it: exFAT filesystem with a FAT32
partition type in the MBR. Check with `sudo fsck_exfat -n /dev/rdiskNs1`, then set the type to 07
(`printf 'setpid 1\n07\nwrite\nquit\n' | sudo fdisk -e /dev/diskN`).

## YouTube upload: `yt_upload.py`

YouTube Data API v3 with an OAuth client of type Desktop. The client JSON and the tokens live outside
the repo, in `~/.config/`; never copy them here. One token per channel: the
client is shared, the channel is chosen on the consent screen.

```sh
# once per channel; opens the browser, pick the channel there
uv run scripts/yt_upload.py auth --client-secret <client_secret.json> \
    --token ~/.config/simeutfpv-youtube/token.json
uv run scripts/yt_upload.py whoami --token ~/.config/simeutfpv-youtube/token.json

# runbook: titles "<date> - <session> - Goggle DVR|Onboard DVR|Gyroflow - <n>", description from
# youtube/<craft>.txt, added to the craft's playlist (table at the top of the script); "plan" lists what would be uploaded, "upload" does it
scripts/upload-footage.sh 20261231 "Latihan Pagi" FlyLens75 1 unlisted plan
scripts/upload-footage.sh 20261231 "Latihan Pagi" FlyLens75 1 unlisted upload
# second craft of the same session: continue the numbering
scripts/upload-footage.sh 20261231 "Latihan Pagi" FireflyNano2 3 unlisted upload
```

`upload` refuses a token of another channel than `--channel-handle`. A title that already exists on the
channel is skipped, so a rerun after a failure continues with the remaining videos. Quota: 100 uploads per day.

## Test status

- `bf.py` (all commands, including `font`) and `bf_fw.py` (all commands): run against a real FC, Sector 30,
  Betaflight 4.5.2 -> 2026.12.2 on 2026-12-28.
- `ap.py`: `ports`, `info`, `status`, `backup`, `compare`, `apply`, `reboot` run against a real FC (Nazgul, speedybeef4v4, ArduCopter 4.6.2 -> 4.7.3) on 2027-01-02.
- `fpv_video.py`: all commands run on FlyLens75 footage (1080p60 VTX + goggle recordings, OpenLager blackbox),
  Gyroflow 1.7.1, on 2026-12-31. Preset values (lens profile, pitch 10, smoothness 0.5)
  taken from the description of earlier FlyLens75 uploads; FireflyNano2 the same with pitch 20.
- `yt_upload.py`: `whoami` and the wrong-channel refusal run against the API on 2026-12-31; `auth` and public uploads
  to two playlists run on 2026-12-31.
