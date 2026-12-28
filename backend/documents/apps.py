from django.apps import AppConfig


class DocumentsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "documents"

    def ready(self):
        from django.apps import apps as global_apps
        from django.db.models import signals

        from .backup_trigger import mark_backup_dirty

        def _on_content_change(sender, **kwargs):
            mark_backup_dirty()

        for label in ("documents.Document", "documents.Page", "spelling.PersonalWord"):
            model = global_apps.get_model(label)
            signals.post_save.connect(
                _on_content_change, sender=model, weak=False,
                dispatch_uid=f"backup_dirty_save_{label}",
            )
            signals.post_delete.connect(
                _on_content_change, sender=model, weak=False,
                dispatch_uid=f"backup_dirty_delete_{label}",
            )
