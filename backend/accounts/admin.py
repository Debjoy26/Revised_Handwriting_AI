from django.contrib import admin
from .models import Profile


@admin.register(Profile)
class ProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "tenant_id")
    search_fields = ("user__username", "tenant_id")
    readonly_fields = ("tenant_id",)
