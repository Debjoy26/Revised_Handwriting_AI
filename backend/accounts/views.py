"""Simple username+password auth (session cookies). Superuser via createsuperuser sees all in /admin/."""
import uuid

from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.models import User
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import ensure_csrf_cookie
from rest_framework import permissions, serializers, views
from rest_framework.response import Response

from .models import Profile


class SignupSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=150)
    email = serializers.EmailField()
    password = serializers.CharField(min_length=8, write_only=True)
    accept_terms = serializers.BooleanField(required=True)

    def validate_password(self, value):
        from django.contrib.auth.password_validation import validate_password
        from django.core.exceptions import ValidationError as DjangoValidationError

        try:
            validate_password(value)
        except DjangoValidationError as e:
            raise serializers.ValidationError(list(e.messages))
        return value

    def validate_accept_terms(self, value):
        if value is not True:
            raise serializers.ValidationError("you must accept the Privacy Policy and Terms to sign up")
        return value

    def validate_username(self, value):
        if User.objects.filter(username=value).exists():
            raise serializers.ValidationError("username taken")
        return value

    def validate_email(self, value):
        if User.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError("email already registered")
        return value

    def create(self, validated_data):
        from django.utils import timezone

        user = User.objects.create_user(
            username=validated_data["username"],
            email=validated_data["email"],
            password=validated_data["password"],
            is_active=False,  # activated by the email-verification link
        )
        Profile.objects.create(user=user, tenant_id=str(uuid.uuid4()), terms_accepted_at=timezone.now())
        self._send_verification(user)
        return user

    @staticmethod
    def _send_verification(user):
        from django.conf import settings
        from django.core.mail import send_mail
        from django.utils.encoding import force_bytes
        from django.utils.http import urlsafe_base64_encode

        from .tokens import verify_token_generator

        uid = urlsafe_base64_encode(force_bytes(user.pk))
        token = verify_token_generator.make_token(user)
        link = settings.FRONTEND_URL.rstrip("/") + f"/#/verify?uid={uid}&token={token}"
        send_mail(
            "Verify your Handwriting AI email",
            f"Welcome! Confirm this address to activate your account:\n{link}\n"
            "If you did not sign up, ignore this email.",
            settings.DEFAULT_FROM_EMAIL,
            [user.email],
            fail_silently=False,
        )


class SignupView(views.APIView):
    permission_classes = [permissions.AllowAny]
    throttle_scope = "auth"

    def post(self, request):
        s = SignupSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        user = s.save()
        from audit.models import log
        log(request, "signup", user.username, user=user)
        return Response({
            "username": user.username,
            "detail": "account created — check your email for the verification link",
        })


class LoginView(views.APIView):
    permission_classes = [permissions.AllowAny]
    throttle_scope = "auth"

    def post(self, request):
        user = authenticate(
            request,
            username=request.data.get("username"),
            password=request.data.get("password"),
        )
        if user is None:
            from audit.models import log
            log(request, "login_failed", str(request.data.get("username", ""))[:150])
            return Response({"detail": "invalid credentials", "code": "invalid"}, status=401)
        if not user.is_active:
            from audit.models import log
            log(request, "login_blocked_unverified", user.username, user=user)
            return Response(
                {"detail": "email not verified — check your inbox for the verification link", "code": "unverified"},
                status=403,
            )
        login(request, user)
        # "Keep me signed in" unchecked -> session dies with the browser.
        # Coerce: multipart forms send booleans as strings ("False" is truthy).
        remember = request.data.get("remember", True)
        if isinstance(remember, str):
            remember = remember.strip().lower() not in ("", "0", "false", "no", "off")
        if not remember:
            request.session.set_expiry(0)
        from audit.models import log
        log(request, "login", user.username, user=user)
        return Response({"username": user.username})


class LogoutView(views.APIView):
    def post(self, request):
        from audit.models import log
        log(request, "logout")
        logout(request)
        return Response({"ok": True})


class PassphraseView(views.APIView):
    """Suggest a strong but typable passphrase: 3 common words + 2 digits.

    Long (16+ chars, 3 classes) so it scores Strong, but plain words so it
    is easy to type and remember. No account needed; throttled like auth.
    """

    permission_classes = [permissions.AllowAny]
    throttle_scope = "auth"

    def get(self, request):
        import random

        from spelling.words import get_variant

        common = [w for w in get_variant("en-US")["common"] if w.isalpha() and 4 <= len(w) <= 8]
        Words = random.SystemRandom().sample(common, 3)
        phrase = "-".join(Words) + f"-{random.SystemRandom().randrange(10, 100)}"
        return Response({"passphrase": phrase})


class PasswordResetRequestView(views.APIView):
    """Start a reset: always 200 (never reveal whether the email exists)."""

    permission_classes = [permissions.AllowAny]
    throttle_scope = "auth"

    def post(self, request):
        from django.conf import settings
        from django.contrib.auth.tokens import default_token_generator
        from django.core.mail import send_mail
        from django.utils.encoding import force_bytes
        from django.utils.http import urlsafe_base64_encode

        email = str(request.data.get("email", "")).strip()
        user = User.objects.filter(email__iexact=email).first()
        if user is not None:
            uid = urlsafe_base64_encode(force_bytes(user.pk))
            token = default_token_generator.make_token(user)
            link = settings.FRONTEND_URL.rstrip("/") + f"/#/reset?uid={uid}&token={token}"
            send_mail(
                "Handwriting AI password reset",
                f"Reset your password here (valid for a limited time, single use):\n{link}\n"
                "If you did not ask for this, ignore this email.",
                settings.DEFAULT_FROM_EMAIL,
                [user.email],
                fail_silently=False,
            )
            from audit.models import log
            log(request, "password_reset_requested", user.username, user=user)
        return Response({"ok": True})


class PasswordResetConfirmView(views.APIView):
    """Finish a reset with the uid+token from the email link."""

    permission_classes = [permissions.AllowAny]
    throttle_scope = "auth"

    def post(self, request):
        from django.contrib.auth.password_validation import validate_password
        from django.contrib.auth.tokens import default_token_generator
        from django.core.exceptions import ValidationError as DjangoValidationError
        from django.utils.encoding import force_str
        from django.utils.http import urlsafe_base64_decode

        try:
            uid = force_str(urlsafe_base64_decode(request.data.get("uid", "")))
            user = User.objects.get(pk=uid)
        except (User.DoesNotExist, ValueError, TypeError):
            return Response({"detail": "invalid link"}, status=400)
        token = str(request.data.get("token", ""))
        if not default_token_generator.check_token(user, token):
            return Response({"detail": "invalid or expired link"}, status=400)
        new_password = str(request.data.get("new_password", ""))
        try:
            validate_password(new_password, user)
        except DjangoValidationError as e:
            return Response({"detail": list(e.messages)}, status=400)
        user.set_password(new_password)
        user.save(update_fields=["password"])
        from audit.models import log
        log(request, "password_reset_completed", user.username, user=user)
        return Response({"ok": True})


def _user_from_uid_token(uid_b64: str, token: str, generator):
    from django.utils.encoding import force_str
    from django.utils.http import urlsafe_base64_decode

    try:
        uid = force_str(urlsafe_base64_decode(uid_b64 or ""))
        user = User.objects.get(pk=uid)
    except (User.DoesNotExist, ValueError, TypeError):
        return None
    if not generator.check_token(user, token or ""):
        return None
    return user


class VerifyEmailView(views.APIView):
    """Activate an account with the uid+token from the verification email."""

    permission_classes = [permissions.AllowAny]
    throttle_scope = "auth"

    def post(self, request):
        from .tokens import verify_token_generator

        user = _user_from_uid_token(request.data.get("uid", ""), request.data.get("token", ""), verify_token_generator)
        if user is None:
            return Response({"detail": "invalid or expired link"}, status=400)
        if not user.is_active:
            user.is_active = True
            user.save(update_fields=["is_active"])
        from audit.models import log
        log(request, "email_verified", user.username, user=user)
        return Response({"ok": True})


class ResendVerificationView(views.APIView):
    """Re-send the verification mail. Always 200 (no account enumeration)."""

    permission_classes = [permissions.AllowAny]
    throttle_scope = "auth"

    def post(self, request):
        user = User.objects.filter(email__iexact=str(request.data.get("email", "")).strip()).first()
        if user is not None and not user.is_active:
            SignupSerializer._send_verification(user)
        from audit.models import log
        log(request, "verification_resent" if user is not None and not user.is_active else "verification_resend_skip")
        return Response({"ok": True})


class MeView(views.APIView):
    def _profile(self, user):
        import time as _time
        import uuid as _uuid
        from django.db import IntegrityError
        from .models import Profile

        # Concurrent first-time /api/me/ calls for the same user can race the lazy
        # get_or_create INSERT: if another transaction hasn't committed yet when our
        # UNIQUE constraint fires, re-select briefly after it commits instead of 500ing.
        for attempt in range(3):
            try:
                profile, _ = Profile.objects.get_or_create(
                    user=user, defaults={"tenant_id": str(_uuid.uuid4())}
                )
                return profile
            except IntegrityError:
                if attempt == 2:
                    raise
                _time.sleep(0.03)

    def get(self, request):
        from .permissions import user_role

        p = self._profile(request.user)
        return Response({
            "username": request.user.username,
            "email": request.user.email or "",
            "role": user_role(request.user),
            "date_joined": request.user.date_joined.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "spelling_enabled": p.spelling_enabled,
            "spelling_lang": p.spelling_lang,
        })

    def patch(self, request):
        # RBAC anti-escalation: privilege fields are never client-editable here.
        if any(k in request.data for k in ("is_staff", "is_superuser", "role", "is_active", "permissions", "groups")):
            return Response({"detail": "role or privilege fields cannot be changed via profile"}, status=400)
        p = self._profile(request.user)
        if "spelling_enabled" in request.data:
            p.spelling_enabled = bool(request.data["spelling_enabled"])
        lang = request.data.get("spelling_lang")
        if lang is not None:
            if lang not in ("en-US", "en-GB", "en-CA"):
                return Response({"detail": "unsupported variant"}, status=400)
            p.spelling_lang = lang
        p.save(update_fields=["spelling_enabled", "spelling_lang"])
        return Response({"spelling_enabled": p.spelling_enabled, "spelling_lang": p.spelling_lang})

    def delete(self, request):
        """Full account deletion: user + documents + pages + dictionary (cascades)."""
        from audit.models import log
        log(request, "account_deleted", request.user.username)
        user = request.user
        logout(request)
        user.delete()
        return Response({"ok": True})


@method_decorator(ensure_csrf_cookie, name="dispatch")
class CsrfView(views.APIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        return Response({"ok": True})
