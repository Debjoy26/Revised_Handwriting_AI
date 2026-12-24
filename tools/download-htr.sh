#!/bin/sh
# Fetch the TrOCR tokenizer files (L5 targeted re-read, ocr-service/ocr/htr.py).
# Separate from tools/download-models.sh so the frozen Java installer flow is
# untouched. License: MIT (microsoft/trocr).
#
# The ONNX exports are NOT downloadable from the upstream repo (it ships PyTorch
# weights). Produce them once with Optimum, then place them in models/htr/:
#   pip install optimum[exporters]
#   optimum-cli export onnx -m microsoft/trocr-base-handwritten --task image-to-text <out-dir>
#   cp <out-dir>/encoder_model.onnx models/htr/encoder.onnx
#   cp <out-dir>/decoder_model.onnx models/htr/decoder.onnx
# Record checksums afterwards:
#   sh tools/download-htr.sh --record
#
# Usage: sh tools/download-htr.sh [--record]
set -eu

SRC="https://huggingface.co/microsoft/trocr-base-handwritten/resolve/main"
FILES="vocab.json merges.txt config.json"
DEST="models/htr"
RECORD=0
for arg in "$@"; do
    case "$arg" in
        --record) RECORD=1 ;;
        *) echo "unknown argument: $arg" >&2; exit 2 ;;
    esac
done

mkdir -p "$DEST"
cd "$DEST"
CHECKSUMS="checksums.sha256"

for f in $FILES; do
    [ -f "$f" ] || curl -fSL --retry 4 --retry-all-errors --retry-delay 10 -o "$f" "$SRC/$f"
    sleep 5
done

if [ "$RECORD" = "1" ]; then
    echo " RECORD MODE: regenerating $CHECKSUMS from the downloaded files."
    sha256sum $FILES > "$CHECKSUMS"
else
    sha256sum -c "$CHECKSUMS"
fi
echo "Tokenizer files ready in $(pwd). Place encoder.onnx and decoder.onnx here (see header)."
