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
    password = serializers.CharField(min_length=12, write_only=True)

    def validate_password(self, value):
        from django.contrib.auth.password_validation import validate_password
        from django.core.exceptions import ValidationError as DjangoValidationError

        try:
            validate_password(value)
        except DjangoValidationError as e:
            raise serializers.ValidationError(list(e.messages))
        return value

    def validate_username(self, value):
        if User.objects.filter(username=value).exists():
            raise serializers.ValidationError("username taken")
        return value

    def create(self, validated_data):
        user = User.objects.create_user(
            username=validated_data["username"], password=validated_data["password"]
        )
        Profile.objects.create(user=user, tenant_id=str(uuid.uuid4()))
        return user


class SignupView(views.APIView):
    permission_classes = [permissions.AllowAny]
    throttle_scope = "auth"

    def post(self, request):
        s = SignupSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        user = s.save()
        login(request, user)
        return Response({"username": user.username})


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
            return Response({"detail": "invalid credentials"}, status=401)
        login(request, user)
        return Response({"username": user.username})


class LogoutView(views.APIView):
    def post(self, request):
        logout(request)
        return Response({"ok": True})


class MeView(views.APIView):
    def _profile(self, user):
        import uuid as _uuid
        from .models import Profile
        profile, _ = Profile.objects.get_or_create(
            user=user, defaults={"tenant_id": str(_uuid.uuid4())}
        )
        return profile

    def get(self, request):
        p = self._profile(request.user)
        return Response({
            "username": request.user.username,
            "spelling_enabled": p.spelling_enabled,
            "spelling_lang": p.spelling_lang,
        })

    def patch(self, request):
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


@method_decorator(ensure_csrf_cookie, name="dispatch")
class CsrfView(views.APIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        return Response({"ok": True})
