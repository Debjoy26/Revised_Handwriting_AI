from django.contrib import admin
from .models import Document, Page


@admin.register(Document)
class DocumentAdmin(admin.ModelAdmin):
    list_display = ("filename", "owner", "kind", "status", "created")
    search_fields = ("filename", "owner__username")
    readonly_fields = ("id", "created")


@admin.register(Page)
class PageAdmin(admin.ModelAdmin):
    list_display = ("document", "page_no", "status")
    readonly_fields = ("id", "raw_text")
