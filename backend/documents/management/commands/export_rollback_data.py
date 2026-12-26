"""Export database data compatible with pre-Phase-1 (`pre-phase1-stable`, migration 0007).

- Excludes Phase-1-only tables (Job, LaneTurn, IdempotencyRecord) plus contenttypes/
  permissions/sessions.
- Drops post-0007 fields from shared models (Document.source_pdf) so the resulting
  JSON fixture loads cleanly via `loaddata` into a pre-Phase-1 codebase.
"""
import json

from django.core.management import call_command
from django.core.management.base import BaseCommand

# Fields added to shared models after 0007 (must be stripped for old-code loaddata).
STRIP_FIELDS = {
    "documents.document": {"source_pdf"},
}

def _excludes() -> list[str]:
    from django.apps import apps

    ex = []
    for model_name in ("Job", "LaneTurn", "IdempotencyRecord"):
        label = apps.get_model("documents", model_name)._meta.label_lower
        ex.extend(["--exclude", label])
    ex.extend([
        "--exclude", "contenttypes",
        "--exclude", "auth.permission",
        "--exclude", "sessions.session",
    ])
    return ex


class Command(BaseCommand):
    help = "Export pre-Phase-1-compatible JSON data fixture (for rollback or import)."

    def add_arguments(self, parser):
        parser.add_argument("--output", "-o", required=True)

    def handle(self, *args, **opts):
        out_path = opts["output"]
        tmp = out_path + ".raw.tmp"
        try:
            call_command("dumpdata", *_excludes(), format="json", output=tmp)
            with open(tmp, "r", encoding="utf-8") as f:
                data = json.load(f)
            for row in data:
                model_label = row.get("model", "").lower()
                drop = STRIP_FIELDS.get(model_label)
                if drop:
                    for fname in list(drop):
                        row.get("fields", {}).pop(fname, None)
            with open(out_path, "w", encoding="utf-8") as f:
                json.dump(data, f)
            self.stdout.write(self.style.SUCCESS(f"wrote {len(data)} objects to {out_path}"))
        finally:
            import os

            if os.path.exists(tmp):
                os.unlink(tmp)
