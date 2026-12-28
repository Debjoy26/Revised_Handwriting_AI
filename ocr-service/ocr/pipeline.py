"""OCR pipeline constants ported 1:1 from Java engine/ (see docs/ENGINE.md §2).

Web runtime runs PP-OCRv6_medium (see MODEL_MANIFEST.md); DB postprocess params
match the medium det.yml exactly (thresh 0.2, box 0.45, unclip 1.4, 3000).
DET_LIMIT_SIDE is deliberately raised above upstream 736 to keep thin
handwriting strokes in the probability map; the frozen Java oracle stays 736.
"""
DET_LIMIT_SIDE = 1280          # web runtime (medium tier): thin handwriting strokes
DET_LIMIT_SIDE_SMALL = 736     # frozen Java-oracle parity value (small tier)
# Detector tensor budget: feeding a ~9 MP tensor (2240x4000 from a 2296x4080 photo)
# into medium det.onnx allocates >2 GB of ORT activations and cgroup-OOMs at 2 GiB.
# Cap both max side and total pixels (~3.5 MP) while keeping min side >=1280.
DET_MAX_SIDE = 2752
DET_MAX_PIXELS = 3_500_000
DET_THRESH = 0.2
DET_BOX_THRESH = 0.45
DET_UNCLIP_RATIO = 1.4
DET_MAX_CANDIDATES = 3000
DET_SCORE_MODE = "slow"  # polygon mean, not rect mean

REC_HEIGHT = 48
REC_BASE_WIDTH = 320
CTC_BLANK = 0
CTC_SPACE_CLASS = 18709
CTC_NUM_CLASSES = 18710
DROP_SCORE = 0.5
REC_BEAM_WIDTH = 8  # L4 CTC prefix beam search; 0/None falls back to greedy decode
REC_BEAM_TOP_K = 20
REC_MARGIN_FLAG = 0.5  # best-vs-runner-up path margin below this flags lowConfidence

WORD_GAP_FACTOR = 0.6
CROP_ROTATE_ASPECT = 1.5
EXIF_APPLY = True  # upstream ignores EXIF; we apply it deliberately

# L2 (WEB_PLAN §2b): low-rec-score lines are flagged, never silently dropped.
# L3 line-split pass: DB merges tight adjacent lines into one contour; split
# tall merged boxes by the probability-map row profile (web runtime only).
LINE_SPLIT_MIN_SHORT = 36.0    # min box short side (det-map px) to attempt a split
LINE_SPLIT_MIN_ASPECT = 2.0    # long/short ratio to look paragraph-shaped
LINE_SPLIT_T = 0.35            # row-profile threshold relative to the row max
LINE_SPLIT_MIN_ROWS = 8        # a band shorter than this is noise, not a line
LINE_SPLIT_GAP_ROWS = 2        # row-profile gaps shorter than this do not split
