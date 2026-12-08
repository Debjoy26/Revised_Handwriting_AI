"""OCR pipeline constants ported 1:1 from Java engine/ (see docs/ENGINE.md §2).

No tuning here. PP-OCRv6_small is a candidate until M0 verifies it.
"""
DET_LIMIT_SIDE = 736
DET_MAX_SIDE = 4000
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

WORD_GAP_FACTOR = 0.6
CROP_ROTATE_ASPECT = 1.5
EXIF_APPLY = True  # upstream ignores EXIF; we apply it deliberately
