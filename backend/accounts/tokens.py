"""Separate token generator for email verification.

Deliberately NOT the password-reset generator: a verify link must never be
usable as a password-reset link and vice versa (different key_salt).
"""
from django.contrib.auth.tokens import PasswordResetTokenGenerator


class EmailVerifyTokenGenerator(PasswordResetTokenGenerator):
    key_salt = "handwriting-ai-email-verify"


verify_token_generator = EmailVerifyTokenGenerator()
