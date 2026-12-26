"""Explicit Argon2id password hasher (never relies on library default variety)."""
from dataclasses import replace

from argon2 import Type
from django.contrib.auth.hashers import Argon2PasswordHasher


class Argon2idPasswordHasher(Argon2PasswordHasher):
    # Tuned so concurrent logins on a CPU VPS don't spin 8 threads each / 100MB each.
    # Existing hashes remain verifiable (params are stored in every encoded hash).
    time_cost = 2
    memory_cost = 65536  # 64 MiB
    parallelism = 2

    def params(self):
        p = super().params()
        return replace(
            p,
            type=Type.ID,
            time_cost=self.time_cost,
            memory_cost=self.memory_cost,
            parallelism=self.parallelism,
        )
