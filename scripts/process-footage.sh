#!/bin/zsh
# Runbook for Walksnail footage: process everything in the ingest folder for one craft.
#   1. Copy goggle recordings, VTX recordings and blackbox logs into $FOOTAGE/ingest
#   2. scripts/process-footage.sh <CraftName>     (once per craft, e.g. FlyLens75, FireflyNano2)
#   3. Results are in $FOOTAGE/output
set -eu

FOOTAGE="$HOME/Movies/fpv-footage"
GYROFLOW="/Applications/Gyroflow.app/Contents/MacOS/gyroflow"
OSD_FONT="$HOME/Downloads/Walksnail Avatar/Font/SNEAKY_FPV_BF_WS_Super_sneaky_v1.0/WS_BTFL_Super_sneaky_36.png"
SRT_FONT="/System/Library/Fonts/Menlo.ttc"

if [ $# -ne 1 ]; then
    echo "usage: $0 <CraftName>   (Betaflight craft name, as shown in the OSD)" >&2
    exit 2
fi
CRAFT="$1"
REPO="${0:A:h:h}"
PRESET="$REPO/gyroflow/${CRAFT:l}.gyroflow"
if [ ! -f "$PRESET" ]; then
    echo "ERROR: no Gyroflow preset for $CRAFT: $PRESET" >&2
    exit 1
fi

exec uv run "$REPO/scripts/fpv_video.py" process \
    --gyroflow "$GYROFLOW" \
    --ingest "$FOOTAGE/ingest" --work "$FOOTAGE/work" --out-dir "$FOOTAGE/output" \
    --craft "$CRAFT" --craft-in-osd require --preset "$PRESET" --fps 60 \
    --min-sync-points 3 --max-gyro-duration-diff-s 15 \
    --font "$OSD_FONT" --osd-position center \
    --srt-font "$SRT_FONT" --srt-fields signal,latency,bitrate,distance \
    --codec hevc --vtx-bitrate-mbps 50 --goggle-bitrate-mbps 25 --goggle-cut-at-freeze-s 5
