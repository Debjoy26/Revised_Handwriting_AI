from django.contrib.auth.models import User
from django.db import models


class Profile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE)
    tenant_id = models.CharField(max_length=64, db_index=True)
    spelling_enabled = models.BooleanField(default=True)
    spelling_lang = models.CharField(max_length=8, default="en-US")
    terms_accepted_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return f"{self.user.username}:{self.tenant_id}"
