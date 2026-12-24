#!/bin/sh
# Download pinned PaddleOCR PP-OCRv6 ONNX assets and verify checksums.
# No Python, no model conversion, no runtime downloads: run once, mount read-only.
#
# Tiers (see MODEL_MANIFEST.md):
#   small  (default) -> models/         frozen Java desktop/installer flow; CI runs
#                                       this script bare, so the default pins, target
#                                       directory and verify-only behavior never change.
#   medium           -> models/medium/  web runtime (ocr-service); explicit opt-in.
#
# Usage (from the repository root):
#   sh tools/download-models.sh                          # small tier, verify only
#   sh tools/download-models.sh --tier medium            # download/verify models/medium
#   sh tools/download-models.sh --tier medium --record
#     --record re-downloads from the pinned commits and REGENERATES the target
#     directory's checksums.sha256. Only for a deliberate tier/revision switch;
#     normal runs verify the committed checksums and never rewrite them.
#     (--record is refused for the small tier: its checksums are committed and
#     the frozen Java installer flow depends on them.)
set -eu

# --- Java-oracle pins (frozen desktop/installer flow; do not change without re-verifying)
DET_SHA=28fe5895c24fd108c19eb3e8479f4ab385fbfc62
REC_SHA=b8f84f0b80c529de40b4fbb3544b84fa7233a513
DET_REPO=PP-OCRv6_small_det_onnx
REC_REPO=PP-OCRv6_small_rec_onnx
DEST=models

# --- Web-runtime medium tier (selected with --tier medium)
DET_SHA_MEDIUM=61323801669c338b7891481ec7bac61ce31b576a
REC_SHA_MEDIUM=50c7eacafc52fa7bcf4194e8cd08e46f8558504b
DET_REPO_MEDIUM=PP-OCRv6_medium_det_onnx
REC_REPO_MEDIUM=PP-OCRv6_medium_rec_onnx
DEST_MEDIUM=models/medium

TIER=small
RECORD=0
while [ $# -gt 0 ]; do
    case "$1" in
        --tier) TIER="$2"; shift ;;
        --tier=small) TIER=small ;;
        --tier=medium) TIER=medium ;;
        --record) RECORD=1 ;;
        -h|--help) sed -n '1,20p' "$0"; exit 0 ;;
        *) echo "unknown argument: $1 (see --help)" >&2; exit 2 ;;
    esac
    shift
done
case "$TIER" in
    small|medium) ;;
    *) echo "unknown tier: $TIER (small|medium)" >&2; exit 2 ;;
esac
if [ "$RECORD" = 1 ] && [ "$TIER" != medium ]; then
    echo "--record is only allowed with --tier medium (small checksums are committed and frozen)" >&2
    exit 2
fi
if [ "$TIER" = medium ]; then
    DET_SHA=$DET_SHA_MEDIUM
    REC_SHA=$REC_SHA_MEDIUM
    DET_REPO=$DET_REPO_MEDIUM
    REC_REPO=$REC_REPO_MEDIUM
    DEST=$DEST_MEDIUM
fi

DET_PINNED="https://huggingface.co/PaddlePaddle/$DET_REPO/resolve/$DET_SHA"
REC_PINNED="https://huggingface.co/PaddlePaddle/$REC_REPO/resolve/$REC_SHA"
DET_BRANCH="https://huggingface.co/PaddlePaddle/$DET_REPO/resolve/main"
REC_BRANCH="https://huggingface.co/PaddlePaddle/$REC_REPO/resolve/main"
FILES="det.onnx det.yml rec.onnx rec.yml"

mkdir -p "$DEST"
cd "$DEST"
CHECKSUMS="checksums.sha256"

want_hash() {
    awk -v f="$1" '$2 == f { print $1; exit }' "$CHECKSUMS" 2>/dev/null || true
}

have_hash() {
    sha256sum "$1" | awk '{ print $1 }'
}

get_one() {
    pinned="$1"
    branch="$2"
    dest="$3"
    tmp="$dest.part"
    rm -f "$tmp"
    if [ "$RECORD" != "1" ] && [ -f "$dest" ] && [ -f "$CHECKSUMS" ]; then
        want="$(want_hash "$dest")"
        if [ -n "$want" ] && [ "$want" = "$(have_hash "$dest")" ]; then
            echo " keeping existing valid $dest"
            return 0
        fi
    fi
    # Pinned commit SHA first; the host intermittently answers SHA resolves
    # with "Invalid rev id" while the branch ref works, so fall back to the
    # branch. Byte integrity is enforced by checksums.sha256 either way.
    if ! curl -fSL --retry 4 --retry-all-errors --retry-delay 10 -o "$tmp" "$pinned"; then
        echo " pinned revision failed for $dest, trying branch ref"
        curl -fSL --retry 4 --retry-all-errors --retry-delay 10 -o "$tmp" "$branch"
    fi
    mv "$tmp" "$dest"
    # Pace requests: the CDN answers rapid successive resolves with 404s.
    sleep 10
}

get_one "$DET_PINNED/inference.onnx" "$DET_BRANCH/inference.onnx" det.onnx
get_one "$DET_PINNED/inference.yml"  "$DET_BRANCH/inference.yml"  det.yml
get_one "$REC_PINNED/inference.onnx" "$REC_BRANCH/inference.onnx" rec.onnx
get_one "$REC_PINNED/inference.yml"  "$REC_BRANCH/inference.yml"  rec.yml

if [ "$RECORD" = "1" ]; then
    echo " RECORD MODE: regenerating $CHECKSUMS from the downloaded files."
    echo " This re-baselines trust for $(pwd) — verify the tier/revision switch is intended."
    sha256sum $FILES > "$CHECKSUMS"
    echo " Commit $(pwd)/checksums.sha256 together with this change."
else
    sha256sum -c "$CHECKSUMS"
fi
echo "Models ready in $(pwd)"
