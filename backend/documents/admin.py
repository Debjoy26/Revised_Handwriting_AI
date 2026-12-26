from django.contrib import admin
from .models import Document, Page, Job, LaneTurn


@admin.register(Document)
class DocumentAdmin(admin.ModelAdmin):
    list_display = ("filename", "owner", "kind", "status", "created")
    search_fields = ("filename", "owner__username")
    readonly_fields = ("id", "created")


@admin.register(Page)
class PageAdmin(admin.ModelAdmin):
    list_display = ("document", "page_no", "status")
    readonly_fields = ("id", "raw_text")


@admin.register(Job)
class JobAdmin(admin.ModelAdmin):
    list_display = ("id", "lane", "kind", "priority", "status", "owner", "attempts", "created_at")
    list_filter = ("lane", "status", "kind")
    search_fields = ("owner__username",)
    readonly_fields = ("id", "created_at", "started_at", "finished_at", "payload", "result")


@admin.register(LaneTurn)
class LaneTurnAdmin(admin.ModelAdmin):
    list_display = ("lane", "owner", "last_at")
