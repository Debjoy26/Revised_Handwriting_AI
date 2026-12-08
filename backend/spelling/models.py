from django.contrib.auth.models import User
from django.db import models


class PersonalWord(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="personal_words")
    word = models.CharField(max_length=64)
    added = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("user", "word")]
        ordering = ["word"]

    def __str__(self) -> str:
        return f"{self.user.username}: {self.word}"
