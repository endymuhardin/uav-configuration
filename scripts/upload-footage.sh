#!/bin/zsh
# Runbook: upload the processed videos of one craft and one session to YouTube.
#   scripts/upload-footage.sh <YYYYMMDD> "<Session>" <CraftName> <first-number> <private|unlisted|public> <plan|upload>
#   e.g. scripts/upload-footage.sh 20261231 "Latihan Pagi" FlyLens75 1 unlisted plan
# Titles: "<date> - <session> - Goggle DVR|Onboard DVR|Gyroflow - <n>", n in file order per craft,
# starting at <first-number> (a second craft in the same session continues the numbering).
# "plan" prints what would be uploaded; "upload" does it. A title that already exists on the channel is skipped,
# so two crafts flown in one session need different session names.
# One-time login for the channel:
#   uv run scripts/yt_upload.py auth --client-secret <OAuth client JSON> --token "$TOKEN"
set -eu

FOOTAGE="$HOME/Movies/fpv-footage"
CHANNEL="@simeutfpv"
TOKEN="$HOME/.config/simeutfpv-youtube/token.json"
CATEGORY_ID=2   # Autos & Vehicles
# Playlist per craft (existing playlists of the channel).
typeset -A PLAYLISTS=(
    FlyLens75    PLCsF5V7mnQu_h2E_gwRBTPJZbs_1aPLCQ   # "FlyLens75"
    FireflyNano2 PLCsF5V7mnQu_rg5nrCWVH87Vuzz6CEAo-   # "Flywoo Firefly Baby v2"
)

if [ $# -ne 6 ]; then
    echo "usage: $0 <YYYYMMDD> \"<Session>\" <CraftName> <first-number> <private|unlisted|public> <plan|upload>" >&2
    exit 2
fi
DATE="$1"; SESSION="$2"; CRAFT="$3"; FIRST="$4"; PRIVACY="$5"; MODE="$6"
REPO="${0:A:h:h}"
DESCRIPTION="$REPO/youtube/${CRAFT:l}.txt"
[[ "$DATE" =~ '^[0-9]{8}$' ]] || { echo "ERROR: date must be YYYYMMDD, got $DATE" >&2; exit 1; }
[[ "$FIRST" =~ '^[1-9][0-9]*$' ]] || { echo "ERROR: first number must be a positive integer, got $FIRST" >&2; exit 1; }
[[ "$PRIVACY" == private || "$PRIVACY" == unlisted || "$PRIVACY" == public ]] || { echo "ERROR: visibility must be private, unlisted or public" >&2; exit 1; }
[[ "$MODE" == plan || "$MODE" == upload ]] || { echo "ERROR: last argument must be plan or upload" >&2; exit 1; }
(( ${+PLAYLISTS[$CRAFT]} )) || { echo "ERROR: no playlist configured for $CRAFT in $0" >&2; exit 1; }
PLAYLIST="${PLAYLISTS[$CRAFT]}"
[ -f "$DESCRIPTION" ] || { echo "ERROR: no description for $CRAFT: $DESCRIPTION" >&2; exit 1; }

# Is this recording of the craft? Decided by the craft name shown in its OSD.
of_craft() {
    local osd="$FOOTAGE/ingest/$1.osd"
    [ -f "$FOOTAGE/work/$1_repaired.osd" ] && osd="$FOOTAGE/work/$1_repaired.osd"
    local code=0
    uv run -q "$REPO/scripts/fpv_video.py" osd-shows --osd "$osd" --text "$CRAFT" || code=$?
    [ $code -eq 0 ] && return 0
    [ $code -eq 3 ] && return 1
    echo "ERROR: cannot read $osd" >&2; exit 1
}

send() {  # file, kind, number
    local title="$DATE - $SESSION - $2 - $3"
    if [ "$MODE" = plan ]; then
        echo "plan   $title  <-  ${1#$FOOTAGE/}"
    else
        local code=0
        uv run -q "$REPO/scripts/yt_upload.py" upload --token "$TOKEN" --channel-handle "$CHANNEL" \
            --file "$1" --title "$title" --description-file "$DESCRIPTION" \
            --playlist-id "$PLAYLIST" --privacy "$PRIVACY" --category-id "$CATEGORY_ID" --made-for-kids no || code=$?
        # 4: a video with this title is already on the channel (earlier run); anything else is a failure
        [ $code -eq 0 ] || [ $code -eq 4 ] || exit $code
    fi
}

n=$((FIRST - 1))
for f in "$FOOTAGE"/ingest/AvatarG*.mp4(N); do
    stem="${f:t:r}"
    of_craft "$stem" || continue
    n=$((n + 1))
    out="$FOOTAGE/output/${stem}_osd.mp4"
    [ -f "$out" ] || { echo "ERROR: not processed yet: $out" >&2; exit 1; }
    send "$out" "Goggle DVR" $n
done
goggle=$((n - FIRST + 1))

n=$((FIRST - 1))
for f in "$FOOTAGE"/ingest/AvatarS*.mp4(N); do
    stem="${f:t:r}"
    of_craft "$stem" || continue
    n=$((n + 1))
    raw="$f"
    [ -f "$FOOTAGE/work/${stem}_repaired.mp4" ] && raw="$FOOTAGE/work/${stem}_repaired.mp4"
    out="$FOOTAGE/output/${stem}_stab_osd.mp4"
    [ -f "$out" ] || { echo "ERROR: not processed yet: $out" >&2; exit 1; }
    send "$raw" "Onboard DVR" $n
    send "$out" "Gyroflow" $n
done
[ $((goggle + n - FIRST + 1)) -gt 0 ] || { echo "ERROR: no recordings of $CRAFT in $FOOTAGE/ingest" >&2; exit 1; }
