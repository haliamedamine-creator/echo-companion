#!/data/data/com.termux/files/usr/bin/bash
# Snap one photo on demand, downscale it, and ask the local multimodal model about it.
# usage: vision-test.sh [camera_id=0] [max_dim=448]
CAM=${1:-0}
MAXDIM=${2:-448}
PHOTO=/sdcard/Download/cam-test.jpg
SMALL=/sdcard/Download/cam-small.jpg
rm -f "$PHOTO" "$SMALL"
termux-camera-photo -c "$CAM" "$PHOTO"
rc=$?
echo "camera=$CAM rc=$rc"
ls -la "$PHOTO" 2>&1
if [ $rc -ne 0 ] || [ ! -s "$PHOTO" ]; then echo "CAMERA FAILED"; exit 1; fi
# downscale so the vision encoder gets ~a few hundred tokens instead of 2000+
ffmpeg -y -loglevel error -i "$PHOTO" -vf "scale='min($MAXDIM,iw)':-2" -q:v 5 "$SMALL"
ls -la "$SMALL" 2>&1
python "$HOME/ai/scripts/vision_req.py" "$SMALL" "What do you see in this photo? Answer in one or two short sentences."
echo ===MEM===
free -m | head -2
