"""Activity-based backup dirty marker.

When NBAI_BACKUP_TRIGGER_FILE is set (production `/data/.nbai-backup-dirty` on the
shared data mount), any change to user content touches that marker file. A host cron
job (`infra/backup_if_dirty.sh`) checks the marker once per minute and runs
`infra/backup.sh` only when content changed after the last dump started.

Never performs a database dump inside a web request and never raises on I/O errors.
"""
import time
from pathlib import Path

from django.conf import settings

_LAST_TOUCH = 0.0
_MIN_INTERVAL_S = 2.0


def mark_backup_dirty(force: bool = False) -> None:
    global _LAST_TOUCH
    path_str = (getattr(settings, "BACKUP_TRIGGER_FILE", "") or "").strip()
    if not path_str:
        return
    now = time.monotonic()
    if not force and _LAST_TOUCH and (now - _LAST_TOUCH) < _MIN_INTERVAL_S:
        return
    try:
        Path(path_str).touch(exist_ok=True)
        _LAST_TOUCH = now
    except OSError:
        # Backups must never break user saves if the mount is temporarily read-only.
        pass
