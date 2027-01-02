# C5VRX bench bring-up, 2027-01-02

Bare Seeed XIAO ESP32-C5, FPC antenna, USB only. No resistor DAC, no goggle.
Source: Sector 30, props off, Raceband R7 5880 MHz, VTX 25 mW.

## Result

| Item | Result |
| --- | --- |
| Board | ESP32-C5HR8 revision v1.0, 8 MB flash, 8 MB PSRAM, 48 MHz crystal (esptool `flash-id`) |
| Port | `/dev/cu.usbmodem101` or `/dev/cu.usbmodem1101`, depends on the Mac port used (VID:PID 303A:1001) |
| Release firmware | `5.0.633+ba945b0e516c`, `tools/flash.py --check` result `pass`, `faults=0` |
| Scan (`s`) | `SCAN candidate R7 5880 MHz video=44 offset_khz=380 quality=60`, `F8 5880` quality 60, `E5 5885` quality 40; selected `[CHANNEL] R7 5880 MHz` |
| Status (`T`) | `channel=R7 freq=5880 standard=AUTO detected=PAL video=1` |
| Level, quad close | `carrier_dbm=-18.2`, gain 4 of 83, `two_sided=8643` saturated windows: overload |
| Level, quad moved away | `carrier_dbm=-44.8` (later `-39.1`), gain 38 (33), `clipped_pm=0`, `cn_db=51.9` |
| Decoder, single snapshots (`I`) | 5 snapshots decoded with U50P64-R1: H-sync spacing 63.98 to 64.06 us (PAL), sync tips, burst, picture |
| Decoder, frame sweep (`J`) | 3 sweeps, PAL, `line_us=63.9993`, frame filled 0.70 / 0.69 / 0.74, OSD text readable |

The camera outputs PAL, not NTSC as earlier notes said.

Frames, snapshots, logs and firmware images are kept locally, not in this repo.

## Differences from the README

1. **macOS: opening the port hangs the board.** pyserial's POSIX `open()` drops DTR
   before RTS. From the DTR=1/RTS=1 the kernel sets on open, that passes through
   DTR=0/RTS=1, the USB-Serial-JTAG reset. Seen on the factory firmware as
   `rst:0x15 (USB_UART_HPSYS)` after a plain open with `dtr=False, rts=False`.
   On a running C5VRX image that reset leaves the chip hung in ROM (upstream issue 298)
   until USB power is removed: no console, no loader, and the board runs hot.
   Every repo tool opens the port that way, so `flash.py --check`, the monitor and
   `frame_sweep.py` each hang the board on this Mac. The README names only Windows and
   Linux ports.
   Workaround: `c5vrx/quiet_serial.py` writes RTS first, then DTR.
   `python quiet_serial.py TOOL.py args...` runs an unmodified repo tool with it.
   Checked: five opens in a row, uptime kept counting (61, 70, 75, 86 s).
2. **The release has no `flash_args`.** `tools/flash.py` needs that file in `--build`;
   the release ships `flasher_args.json` only. File written by hand:

   ```
   --flash-mode dio --flash-size 8MB --flash-freq 80m
   0x2000 bootloader.bin
   0x8000 partition-table.bin
   0x10000 c5vrx5.bin
   ```
3. **`J` (frame sweep) needs the PSRAM build.** Release image answer:
   `IQSWEEP_REFUSED memory need=2203110 psram_free=0 (J needs the PSRAM build)`.
   No prebuilt PSRAM image exists (releases, web flasher, CI). Built from source at
   `ba945b0e` with ESP-IDF 6.0.2 and the README command; reports
   `5.0.0-dev+ba945b0e516c`, `heap_psram=8362280`, `--check` pass with `elf_match=1`.
4. **`frame_sweep.py` needs numba**, through `research/sim.py`, besides numpy and scipy.
5. **`frame_puzzle.py` is NTSC only** (525 lines, 63.5556 us, 2542 columns hard-coded).
   On the PAL sweeps it stops with `ValueError: need at least one array to concatenate`.
   No merged frame was made.
6. **`VIDEO_OUTPUT source=LIVE standard=NTSC` while `detected=PAL`**, and the scan
   labels its candidates NTSC. Not investigated; matters once the DAC is wired.
7. `T` has no usable chip temperature (`temp_c=-100.0`).

## Procedure that worked

```sh
# C5VRX = upstream clone, RELEASE = unpacked release plus the flash_args above,
# PSRAM = build-psram of a source build, python = a venv with pyserial, esptool,
# numpy, scipy, matplotlib, numba
Q="python quiet_serial.py $C5VRX/tools"
PORT=/dev/cu.usbmodem1101

# factory board: esptool's own reset into the loader is fine (not a C5VRX image yet)
python -m esptool --chip esp32c5 -p $PORT --before default-reset --after no-reset --no-stub flash-id
python $C5VRX/tools/flash.py $PORT --build $RELEASE --no-key
# as run today (with --check, without the wrapper) this needed one replug afterwards: item 1

# running C5VRX: always through quiet_serial.py
$Q/flash.py $PORT --monitor-only --check
$Q/flash.py $PORT --build $PSRAM --check      # download key, no button
$Q/capture_iq_snapshot.py $PORT s1.bin
$Q/frame_sweep.py $PORT sweep1
```

## Notes

- First flash: written and verified, then `--check` failed with no boot output. Cause was
  item 1 (the check's own port open), not the image or the watchdog reset.
- The board was hot while hung in ROM. Running normally it is warm and can be held
  without a fan.
- With the quad close to the board the 25 mW carrier overloads the receiver (gain at the
  floor, intermittent sync). Moved further away it decodes cleanly. Distances not measured.
- `afc_locked=0` throughout; on the PSRAM build the AFC was correcting
  (`afc_corrections=5`, `offset_khz=-824`).
- `RANGE_DIAG verdict=NOT_CALIBRATED DC row unmeasured`: factory baseline, CALIBRATE not run.
- Second XIAO ESP32-C5: still sealed.

## Not done

Resistor DAC, Goggle X sync test, control method, DVR: waiting for parts.
Nothing was reported upstream.
